import json

from extension.receipts import read_start_receipt, store_start_receipt
from extension.requests import load_extra_request, save_extra_status
from extension.timing import read_extra_progress
from extension.usage import approved_seconds_used, available_extra_seconds
from floor.receipts import read_round_actual
from service import ApiError, identifier, integer
from session.rounds import read_round


def initialize_start_store(conn):
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS credit_decisions (
            round_id TEXT NOT NULL REFERENCES rounds(round_id),
            revision INTEGER NOT NULL CHECK (revision > 0),
            status TEXT NOT NULL CHECK (status IN ('applied', 'closed')),
            decision TEXT NOT NULL,
            PRIMARY KEY (round_id, revision)
        );
        CREATE INDEX IF NOT EXISTS applied_credit ON credit_decisions(round_id, revision)
            WHERE status = 'applied';
    ''')


def read_credit_decision(conn, round_id, revision):
    row = conn.execute('SELECT decision FROM credit_decisions WHERE round_id = ? AND revision = ?',
                       (round_id, revision)).fetchone()
    return json.loads(row['decision']) if row else None


def current_credit(conn, round_id):
    row = conn.execute('''SELECT decision FROM credit_decisions WHERE round_id = ? AND status = 'applied'
                          ORDER BY revision DESC LIMIT 1''', (round_id,)).fetchone()
    return json.loads(row['decision']) if row else None


def _balance(conn, round_id):
    credit = current_credit(conn, round_id)
    refund = 0 if credit is None else credit['refund_seconds']
    used = approved_seconds_used(conn, round_id)
    return refund, used, available_extra_seconds(refund, used)


def apply_credit_decision(conn, data):
    round_id = identifier(data.get('round_id'))
    revision = integer(data.get('revision'), minimum=1)
    kind = data.get('kind')
    if kind not in ('claim', 'withdraw'):
        raise ApiError(400, 'invalid_credit_kind')
    ref = identifier(data.get('ref'))
    refund = integer(data.get('refund_seconds'))
    instruction = {'round_id': round_id, 'revision': revision, 'kind': kind,
                   'ref': ref, 'refund_seconds': refund}
    prior = read_credit_decision(conn, round_id, revision)
    if prior is not None:
        if any(prior[key] != value for key, value in instruction.items()):
            raise ApiError(409, 'credit_parameters_changed')
        return prior
    round_item = read_round(conn, round_id)
    actual = read_round_actual(conn, round_id)
    if actual is None or refund > actual.public()['spoken_seconds']:
        raise ApiError(409, 'invalid_credit_evidence')
    latest = conn.execute('SELECT COALESCE(MAX(revision), 0) FROM credit_decisions WHERE round_id = ?',
                          (round_id,)).fetchone()[0]
    if revision != latest + 1:
        raise ApiError(409, 'credit_out_of_order')
    status = 'closed' if round_item.meeting_closed else 'applied'
    decision = {**instruction, 'status': status}
    if status == 'applied':
        used = approved_seconds_used(conn, round_id)
        decision.update(used_seconds=used, available_seconds=available_extra_seconds(refund, used))
    conn.execute('INSERT INTO credit_decisions VALUES (?, ?, ?, ?)',
                 (round_id, revision, status, json.dumps(decision)))
    return decision


def start_extra(conn, round_id, request_id, seconds, clock):
    seconds = integer(seconds, minimum=1)
    request = load_extra_request(conn, round_id, request_id, seconds)
    if request.status == 'prepared':
        round_item = read_round(conn, round_id)
        if round_item.meeting_closed:
            raise ApiError(409, 'meeting_closed')
        _, _, available = _balance(conn, round_id)
        if seconds > available:
            save_extra_status(conn, request, 'rejected', 'insufficient_credit')
        else:
            store_start_receipt(conn, request, clock(conn, round_id))
            save_extra_status(conn, request, 'speaking')
    return lookup_extra(conn, round_id, request_id)


def lookup_extra(conn, round_id, request_id):
    request = load_extra_request(conn, round_id, request_id)
    receipt = read_start_receipt(conn, round_id, request_id)
    refund, used, available = _balance(conn, round_id)
    return {'round_id': round_id, 'request_id': request_id, 'seconds': request.seconds,
            'status': request.status, 'reason': request.reason,
            'refund_seconds': refund, 'used_seconds': used, 'available_seconds': available,
            'receipt': receipt.public() if receipt else None,
            'progress': read_extra_progress(conn, receipt) if receipt else None}
