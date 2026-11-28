"""Timer-side handling for two-seat ruling corrections.

A correction withdraws one claim from a seat and creates a new claim on another
seat of the same meeting.  The timer decides the whole transfer at once: it
reads the started seconds of both seats at the instant it receives the
instruction and either applies both credit changes or neither of them.

The instruction carries the revision each seat is expected to be at.  A stale
expectation is answered with ``credit_basis_changed`` before any write, so the
ruling desk can re-read the independent claims, recompute both refunds and
retry.  An accepted decision is kept under the correction number so a lost
reply can be read back later and the same terminal result is returned on any
replay of the same business request.
"""

import json

from extension.start import current_credit
from extension.usage import approved_seconds_used, available_extra_seconds
from floor.receipts import read_round_actual
from service import ApiError, identifier, integer
from session.rounds import read_round


def initialize_correction_store(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS correction_decisions (
        request_id TEXT PRIMARY KEY,
        signature TEXT NOT NULL,
        body TEXT NOT NULL
    )''')


def _latest_revision(conn, round_id):
    return conn.execute('SELECT COALESCE(MAX(revision), 0) FROM credit_decisions WHERE round_id = ?',
                        (round_id,)).fetchone()[0]


def _formal_refund(conn, round_id):
    credit = current_credit(conn, round_id)
    return 0 if credit is None else credit['refund_seconds']


def _used(conn, round_id):
    return approved_seconds_used(conn, round_id)


def credit_state(conn, round_id):
    round_item = read_round(conn, round_id)
    return {'round_id': round_id, 'revision': _latest_revision(conn, round_id),
            'refund_seconds': _formal_refund(conn, round_id),
            'used_seconds': _used(conn, round_id),
            'meeting_closed': round_item.meeting_closed}


def read_correction_decision(conn, request_id):
    row = conn.execute('SELECT body FROM correction_decisions WHERE request_id = ?',
                       (request_id,)).fetchone()
    return None if row is None else json.loads(row['body'])


def _side(data, name):
    side = data.get(name)
    if not isinstance(side, dict):
        raise ApiError(400, 'invalid_correction_sides')
    return side


def _validate_side(side):
    round_id = identifier(side.get('round_id'))
    claim_id = identifier(side.get('claim_id'))
    expected = integer(side.get('expected_revision'), minimum=0)
    refund = integer(side.get('refund_seconds'))
    return round_id, claim_id, expected, refund


def _signature(data):
    from_side, to_side = _side(data, 'from'), _side(data, 'to')
    interval = to_side.get('interval')
    if not isinstance(interval, list) or len(interval) != 2:
        raise ApiError(400, 'invalid_correction_interval')
    return json.dumps([identifier(data.get('request_id')),
                       identifier(from_side.get('round_id')), identifier(from_side.get('claim_id')),
                       identifier(to_side.get('round_id')), identifier(to_side.get('claim_id')),
                       integer(interval[0], maximum=None), integer(interval[1], maximum=None)],
                      ensure_ascii=False)


def _terminal(request_id, status, from_side, to_side, reason=None, decisions=None):
    body = {'request_id': request_id, 'status': status, 'from': from_side, 'to': to_side}
    if reason is not None:
        body['reason'] = reason
    if decisions is not None:
        body['decisions'] = decisions
    return body


def _public_side(conn, round_id, claim_id, refund=None):
    return {'round_id': round_id, 'claim_id': claim_id,
            'refund_seconds': _formal_refund(conn, round_id) if refund is None else refund,
            'used_seconds': _used(conn, round_id)}


def _reject(conn, request_id, signature, from_round, from_claim, to_round, to_claim, reason):
    body = _terminal(request_id, 'rejected', _public_side(conn, from_round, from_claim),
                     _public_side(conn, to_round, to_claim), reason=reason)
    conn.execute('INSERT INTO correction_decisions VALUES (?, ?, ?)',
                 (request_id, signature, json.dumps(body)))
    return body


def apply_correction_decision(conn, data):
    request_id = identifier(data.get('request_id'))
    signature = _signature(data)
    prior = conn.execute('SELECT signature, body FROM correction_decisions WHERE request_id = ?',
                         (request_id,)).fetchone()
    if prior is not None:
        if prior['signature'] != signature:
            raise ApiError(409, 'correction_parameters_changed')
        return json.loads(prior['body'])

    from_side, to_side = _side(data, 'from'), _side(data, 'to')
    from_round, from_claim, from_expected, from_refund = _validate_side(from_side)
    to_round, to_claim, to_expected, to_refund = _validate_side(to_side)
    if from_round == to_round:
        raise ApiError(400, 'correction_same_round')
    from_item = read_round(conn, from_round)
    to_item = read_round(conn, to_round)
    from_actual = read_round_actual(conn, from_round)
    to_actual = read_round_actual(conn, to_round)
    if from_actual is None or to_actual is None:
        raise ApiError(409, 'regular_not_finished')
    for refund, actual in ((from_refund, from_actual), (to_refund, to_actual)):
        if refund > actual.public()['spoken_seconds']:
            raise ApiError(409, 'invalid_credit_evidence')

    if from_item.meeting_closed or to_item.meeting_closed:
        return _reject(conn, request_id, signature, from_round, from_claim,
                       to_round, to_claim, 'meeting_closed')

    if (_latest_revision(conn, from_round) != from_expected
            or _latest_revision(conn, to_round) != to_expected):
        raise ApiError(409, 'credit_basis_changed')

    from_used = _used(conn, from_round)
    to_used = _used(conn, to_round)
    if from_refund < from_used or to_refund < to_used:
        return _reject(conn, request_id, signature, from_round, from_claim,
                       to_round, to_claim, 'insufficient_credit')

    from_revision = from_expected + 1
    to_revision = to_expected + 1
    from_decision = {'round_id': from_round, 'revision': from_revision, 'kind': 'withdraw',
                     'ref': 'correction:' + request_id, 'refund_seconds': from_refund,
                     'status': 'applied', 'used_seconds': from_used,
                     'available_seconds': available_extra_seconds(from_refund, from_used)}
    to_decision = {'round_id': to_round, 'revision': to_revision, 'kind': 'claim',
                   'ref': to_claim, 'refund_seconds': to_refund, 'status': 'applied',
                   'used_seconds': to_used,
                   'available_seconds': available_extra_seconds(to_refund, to_used)}
    for decision in (from_decision, to_decision):
        conn.execute('INSERT INTO credit_decisions VALUES (?, ?, ?, ?)',
                     (decision['round_id'], decision['revision'], 'applied', json.dumps(decision)))
    body = _terminal(
        request_id, 'applied',
        _public_side(conn, from_round, from_claim),
        _public_side(conn, to_round, to_claim),
        decisions={'from': from_decision, 'to': to_decision})
    conn.execute('INSERT INTO correction_decisions VALUES (?, ?, ?)',
                 (request_id, signature, json.dumps(body)))
    return body
