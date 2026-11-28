import json
import select
import socket
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from urllib.parse import urlsplit

from run import background
from service import ApiError, JsonHandler, LinkUnavailable, LoopbackServer, query_path, request_json

PROJECT = Path(__file__).resolve().parents[1]


class Child:
    def __init__(self, role, db, peer_port, port=0):
        command = [sys.executable, '-B', 'run.py', role, '--db', str(db), '--port', str(port),
                   '--peer-port', str(peer_port)]
        self.process = subprocess.Popen(command, cwd=PROJECT, stdout=subprocess.PIPE)
        try:
            readable, _, _ = select.select([self.process.stdout], [], [], 10)
            if not readable:
                raise RuntimeError(f'{role} did not announce readiness')
            message = self.process.stdout.readline().decode().strip()
            if not message.startswith('READY http://127.0.0.1:'):
                raise RuntimeError(f'{role} did not start: {message!r}')
            self.url = message.removeprefix('READY ')
            self.port = urlsplit(self.url).port
        except BaseException:
            self.stop()
            raise

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.process.stdout.close()


@dataclass
class Hook:
    action: str
    entered: Event = field(default_factory=Event)
    release: Event = field(default_factory=Event)
    response: dict | None = None


class RelayHandler(JsonHandler):
    def _handle(self):
        relay = self.server.settings['relay']
        key = (self.command, urlsplit(self.path).path)
        with relay.lock:
            hook = relay.hooks.pop(key, None)
        if hook is not None:
            hook.entered.set()
            if hook.action == 'hold' and not hook.release.wait(timeout=10):
                self._send(504, {'error': 'fixture_hold_timed_out'})
                return
        try:
            body = self._read_body() if self.command == 'POST' else None
            reply = request_json(relay.target, self.path, body)
        except ApiError as exc:
            self._send(exc.status, {'error': exc.code})
            return
        except LinkUnavailable:
            self._send(503, {'error': 'upstream_unavailable'})
            return
        if hook is not None:
            hook.response = reply
            if hook.action == 'drop':
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
        self._send(200, reply)


class Relay:
    def __init__(self):
        self.lock = Lock()
        self.hooks = {}
        self.target = None
        self.server = LoopbackServer(RelayHandler, 0, relay=self)

    @contextmanager
    def intercept(self, method, path, action):
        key = (method, path)
        hook = Hook(action)
        with self.lock:
            if key in self.hooks:
                raise RuntimeError('Relay route already has a hook')
            self.hooks[key] = hook
        try:
            yield hook
        finally:
            hook.release.set()
            with self.lock:
                if self.hooks.get(key) is hook:
                    del self.hooks[key]


class Harness:
    def __enter__(self):
        self.stack = ExitStack()
        self.timer = self.ruling = None
        try:
            self.directory = Path(self.stack.enter_context(TemporaryDirectory(prefix='debate-tests-')))
            self.relay = Relay()
            self.stack.enter_context(background(self.relay.server))
            self.stack.callback(self.stop_children)
            self.start_children()
        except BaseException:
            self.stack.close()
            raise
        return self

    def __exit__(self, *exc):
        return self.stack.__exit__(*exc)

    def start_children(self):
        self.ruling = Child('ruling', self.directory / 'ruling.sqlite', self.relay.server.server_port)
        self.timer = Child('timer', self.directory / 'timer.sqlite', self.ruling.port)
        self.relay.target = self.timer.url

    def stop_ruling(self):
        if self.ruling is not None:
            self.ruling.stop()
            self.ruling = None

    def stop_children(self):
        if self.timer is not None:
            self.timer.stop()
            self.timer = None
        self.stop_ruling()

    def reopen(self):
        self.stop_children()
        self.start_children()

    def call(self, role, route, data=None, **query):
        origins = {'timer': self.timer.url,
                   'ruling': self.ruling.url if self.ruling else None,
                   'relay': self.relay.server.url}
        path = query_path(route, **query) if query else route
        return request_json(origins[role], path, data, timeout=12)

    def open(self, meeting='M', seats=('A',)):
        return self.call('timer', '/open', {'meeting_id': meeting, 'seats': [
            {'seat_id': seat, 'regular_seconds': 8 if index == 0 else 6}
            for index, seat in enumerate(seats)
        ]})

    def floor(self, round_id, action, second):
        return self.call('timer', '/floor_event', {'round_id': round_id, 'action': action, 'second': second})

    def actual(self, round_id, pause=False, end=8):
        self.floor(round_id, 'on', 0)
        if pause:
            self.floor(round_id, 'off', 3)
            self.floor(round_id, 'on', 4)
        return self.floor(round_id, 'end', end)['actual']

    def claim(self, actual, claim_id, start, end):
        return self.call('ruling', '/ruling', {'round_id': actual['round_id'],
                         'receipt_id': actual['receipt_id'], 'claim_id': claim_id,
                         'start': start, 'end': end})

    def withdraw(self, round_id, claim_id='C1', request_id='W'):
        return self.call('ruling', '/withdraw', {'round_id': round_id, 'claim_id': claim_id,
                                                'request_id': request_id})

    def extra(self, round_id, request_id, action, value, role='timer'):
        field_name = 'second' if action == 'advance' else 'seconds'
        return self.call(role, '/extra', {'round_id': round_id, 'request_id': request_id,
                                         'action': action, field_name: value})

    def lookup(self, round_id, request_id):
        return self.call('timer', '/extra_lookup', round_id=round_id, request_id=request_id)

    def credit_case(self, second_span=(4, 6)):
        round_id = self.open()['current_round']
        actual = self.actual(round_id)
        first = self.claim(actual, 'C1', 2, 5)
        second = self.claim(actual, 'C2', *second_span)
        return actual, first, second

    def close(self, request_id='final', meeting_id='M'):
        return self.call('timer', '/close', {'meeting_id': meeting_id, 'request_id': request_id})


def published_fixture(harness):
    meeting = harness.open(seats=('A', 'B'))
    round_a, round_b = [item['round_id'] for item in meeting['rounds']]
    actual_a = harness.actual(round_a, pause=True)
    actual_b = harness.actual(round_b, end=6)
    ruling = harness.claim(actual_a, 'single', 2, 5)
    harness.extra(round_a, 'E', 'prepare', 2)
    extra = harness.extra(round_a, 'E', 'start', 2)
    return actual_a, actual_b, ruling, extra
