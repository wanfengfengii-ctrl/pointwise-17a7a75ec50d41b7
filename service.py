import json
import sqlite3
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

MAX_SECOND = 2**63 - 1


class ApiError(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status
        self.code = code


class LinkUnavailable(Exception):
    pass


def identifier(value):
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise ApiError(400, 'invalid_identifier')
    try:
        value.encode('utf-8')
    except UnicodeError as exc:
        raise ApiError(400, 'invalid_identifier') from exc
    return value


def integer(value, minimum=0, maximum=MAX_SECOND):
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise ApiError(400, 'invalid_integer')
    return value


def query_revision(value):
    if not isinstance(value, str) or len(value) > 19 or not value.isascii() or not value.isdecimal():
        raise ApiError(400, 'invalid_revision')
    return integer(int(value), minimum=1)


@contextmanager
def store(path):
    conn = sqlite3.connect(path, timeout=5, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA foreign_keys = ON')
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(conn, write=False):
    conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def query_path(path, **params):
    return f'{path}?{urlencode(params)}'


def peer_url(url):
    parts = urlsplit(url)
    if (parts.scheme != 'http' or parts.hostname != '127.0.0.1'
            or parts.username is not None or parts.port is None
            or parts.path not in ('', '/') or parts.query or parts.fragment):
        raise ValueError('A peer must be an explicit loopback HTTP origin')
    return f'http://127.0.0.1:{parts.port}'


class NoRedirect(ProxyHandler):
    def __init__(self):
        super().__init__({})


class LinkRedirectError(HTTPError):
    pass


def request_json(url, path, payload=None, timeout=5):
    body = None if payload is None else json.dumps(payload).encode('utf-8')
    request = Request(url + path, data=body, headers={'Content-Type': 'application/json'})
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            reply = json.load(response)
            if not isinstance(reply, dict):
                raise ValueError('Expected a JSON object')
            return reply
    except HTTPError as exc:
        with exc:
            try:
                reply = json.load(exc)
                code = reply['error']
                if not isinstance(code, str):
                    raise ValueError('Expected an error code')
            except (ValueError, TypeError, KeyError, OSError) as parse_error:
                raise LinkUnavailable(path) from parse_error
        if exc.code >= 500:
            raise LinkUnavailable(path) from exc
        raise ApiError(exc.code, code) from exc
    except (URLError, OSError, ValueError) as exc:
        raise LinkUnavailable(path) from exc
    except EOFError as exc:
        raise LinkUnavailable(path) from exc
    except Exception as exc:
        from http.client import HTTPException
        if isinstance(exc, HTTPException):
            raise LinkUnavailable(path) from exc
        raise


class LoopbackServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, handler, port, **settings):
        self.settings = settings
        super().__init__(('127.0.0.1', port), handler)

    @property
    def url(self):
        return f'http://127.0.0.1:{self.server_port}'


class JsonHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def _handle(self):
        try:
            parts = urlsplit(self.path)
            if self.command == 'GET':
                values = parse_qs(parts.query, keep_blank_values=True)
                if any(len(items) != 1 for items in values.values()):
                    raise ApiError(400, 'duplicate_query_parameter')
                data = {name: items[0] for name, items in values.items()}
            else:
                data = self._read_body()
            response = self.route(self.command, parts.path, data)
            self._send(200, response)
        except ApiError as exc:
            self._send(exc.status, {'error': exc.code})
        except LinkUnavailable:
            self._send(503, {'error': 'peer_unavailable'})
        except sqlite3.Error:
            self.log_error('Database operation failed')
            self._send(500, {'error': 'store_error'})

    def _read_body(self):
        length = self.headers.get('Content-Length', '')
        if not length.isascii() or not length.isdecimal() or len(length) > 7:
            raise ApiError(400, 'invalid_content_length')
        size = int(length)
        if size > 65536:
            raise ApiError(413, 'body_too_large')
        try:
            payload = json.loads(self.rfile.read(size))
        except (ValueError, RecursionError) as exc:
            raise ApiError(400, 'invalid_json') from exc
        if not isinstance(payload, dict):
            raise ApiError(400, 'invalid_object')
        return payload

    def _send(self, status, payload):
        data = json.dumps(payload, ensure_ascii=True).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_request(self, code='-', size='-'):
        pass
