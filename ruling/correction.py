"""Ruling-side handling for two-seat corrections.

A correction withdraws one active claim from its seat and creates a new claim
on another seat of the same meeting.  Both halves become formal together, at
the moment the timer has stored its decision; there is never a half-published
correction.

References are verified once, at acceptance, and the request is then bound to
its parameters.  While delivery to the timer is outstanding, ordinary claims
and withdrawals on either seat keep working.  Before each delivery the refund
basis is re-read from the latest active claims and the timer's latest credit
revisions are requested, so an independent change is folded in even when the
two totals happen to be equal; a stale basis is simply recomputed.  A lost
reply is recovered by reading the timer decision back under the correction
number, after which the stored terminal is returned for every replay.
"""

import json
from dataclasses import dataclass

from ruling.claims import Claim, read_claim, read_round_claims, set_claim_status, store_claim
from ruling.coverage import calculate_refund_seconds, validate_claim_interval
from service import ApiError, LinkUnavailable, identifier, store, transaction

MAX_ATTEMPTS = 10


@dataclass(frozen=True)
class Correction:
    request_id: str
    signature: str
    from_round: str
    from_claim: str
    to_round: str
    to_receipt: str
    to_claim: str
    start: int
    end: int
    status: str
    outcome: dict | None

    def public(self):
        if self.outcome is not None:
            return self.outcome
        return {'request_id': self.request_id, 'status': 'pending'}


def initialize_correction_store(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS corrections (
        request_id TEXT PRIMARY KEY,
        signature TEXT NOT NULL,
        from_round TEXT NOT NULL,
        from_claim TEXT NOT NULL,
        to_round TEXT NOT NULL,
        to_receipt TEXT NOT NULL,
        to_claim TEXT NOT NULL,
        start TEXT NOT NULL,
        end TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('pending', 'applied', 'rejected')),
        outcome TEXT
    )''')


def _correction(row):
    if row is None:
        return None
    values = dict(row)
    values['start'], values['end'] = int(values['start']), int(values['end'])
    if values['outcome'] is not None:
        values['outcome'] = json.loads(values['outcome'])
    return Correction(**values)


def read_correction(conn, request_id):
    return _correction(conn.execute('SELECT * FROM corrections WHERE request_id = ?',
                                    (request_id,)).fetchone())


def read_correction_reply(conn, request_id):
    correction = read_correction(conn, request_id)
    if correction is None:
        raise ApiError(404, 'correction_not_found')
    return correction.public()


def _params(data):
    request_id = identifier(data.get('request_id'))
    from_round = identifier(data.get('from_round'))
    from_claim = identifier(data.get('from_claim'))
    to_round = identifier(data.get('to_round'))
    to_receipt = identifier(data.get('to_receipt'))
    to_claim = identifier(data.get('to_claim'))
    if from_round == to_round:
        raise ApiError(400, 'correction_same_round')
    start, end = validate_claim_interval(data.get('start'), data.get('end'))
    signature = json.dumps([request_id, from_round, from_claim, to_round, to_receipt,
                            to_claim, start, end], ensure_ascii=False)
    return Correction(request_id, signature, from_round, from_claim, to_round, to_receipt,
                      to_claim, start, end, 'pending', None)


def _stored(conn, params):
    correction = read_correction(conn, params.request_id)
    if correction is not None and correction.signature != params.signature:
        raise ApiError(409, 'correction_parameters_changed')
    return correction


def _verify_references(path, peer, params):
    with store(path) as conn, transaction(conn):
        claim = read_claim(conn, params.from_round, params.from_claim)
        if claim is None:
            raise ApiError(404, 'claim_not_found')
        if claim.status != 'active':
            raise ApiError(409, 'claim_not_active')
        if read_claim(conn, params.to_round, params.to_claim) is not None:
            raise ApiError(409, 'claim_id_used')
        evidence = conn.execute('SELECT 1 FROM ruling_evidence WHERE round_id = ?',
                                (params.from_round,)).fetchone()
        if evidence is None:
            raise ApiError(409, 'claim_evidence_missing')
        receipt_id = claim.receipt_id
    actual_from = peer.actual(receipt_id)
    actual_to = peer.actual(params.to_receipt)
    if actual_from.get('round_id') != params.from_round or actual_from.get('receipt_id') != receipt_id:
        raise ApiError(409, 'wrong_actual_receipt')
    if actual_to.get('round_id') != params.to_round or actual_to.get('receipt_id') != params.to_receipt:
        raise ApiError(409, 'wrong_actual_receipt')
    if actual_from.get('meeting_id') != actual_to.get('meeting_id'):
        raise ApiError(409, 'correction_cross_meeting')
    if actual_from.get('seat_id') == actual_to.get('seat_id') or params.from_round == params.to_round:
        raise ApiError(409, 'correction_same_seat')
    with store(path) as conn, transaction(conn, write=True):
        conn.execute('INSERT OR IGNORE INTO ruling_evidence VALUES (?, ?, ?)',
                     (params.to_round, params.to_receipt, json.dumps(actual_to['spans'])))


def submit_correction(path, peer, data):
    params = _params(data)
    with store(path) as conn, transaction(conn):
        correction = _stored(conn, params)
    if correction is None:
        _verify_references(path, peer, params)
        with store(path) as conn, transaction(conn, write=True):
            correction = _stored(conn, params)
            if correction is None:
                conn.execute('INSERT INTO corrections VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)',
                             (params.request_id, params.signature, params.from_round,
                              params.from_claim, params.to_round, params.to_receipt,
                              params.to_claim, str(params.start), str(params.end), 'pending'))
                correction = read_correction(conn, params.request_id)
    if correction.outcome is not None:
        return correction.outcome
    return _deliver(path, peer, params)


def _evidence(conn, round_id):
    row = conn.execute('SELECT spans FROM ruling_evidence WHERE round_id = ?', (round_id,)).fetchone()
    return json.loads(row['spans']) if row else []


def _pending(conn, round_id):
    return conn.execute('SELECT 1 FROM credit_changes WHERE round_id = ? AND outcome IS NULL',
                        (round_id,)).fetchone()


def _basis(conn, params):
    from_intervals = [(claim.start, claim.end) for claim in read_round_claims(conn, params.from_round)
                      if claim.status == 'active' and claim.claim_id != params.from_claim]
    to_intervals = [(claim.start, claim.end) for claim in read_round_claims(conn, params.to_round)
                    if claim.status == 'active']
    return (calculate_refund_seconds(_evidence(conn, params.from_round), from_intervals),
            calculate_refund_seconds(_evidence(conn, params.to_round),
                                     [*to_intervals, (params.start, params.end)]))


def _instruction(params, from_refund, to_refund, from_revision, to_revision):
    return {
        'request_id': params.request_id,
        'from': {'round_id': params.from_round, 'claim_id': params.from_claim,
                 'expected_revision': from_revision, 'refund_seconds': from_refund},
        'to': {'round_id': params.to_round, 'claim_id': params.to_claim,
               'expected_revision': to_revision, 'refund_seconds': to_refund,
               'interval': [params.start, params.end]},
    }


def _terminal(params, status, from_side, to_side, reason=None):
    body = {'request_id': params.request_id, 'status': status,
            'from': {'round_id': from_side['round_id'], 'claim_id': from_side['claim_id'],
                     'refund_seconds': from_side['refund_seconds'],
                     'used_seconds': from_side['used_seconds']},
            'to': {'round_id': to_side['round_id'], 'claim_id': to_side['claim_id'],
                   'refund_seconds': to_side['refund_seconds'],
                   'used_seconds': to_side['used_seconds']}}
    if reason is not None:
        body['reason'] = reason
    return body


def _finish(path, params, body, decisions=None):
    with store(path) as conn, transaction(conn, write=True):
        correction = read_correction(conn, params.request_id)
        if correction.outcome is not None:
            return correction.outcome
        if body['status'] == 'applied':
            set_claim_status(conn, params.from_round, params.from_claim, 'withdrawn',
                             params.request_id)
            store_claim(conn, Claim(params.to_round, params.to_claim, params.to_receipt,
                                    params.start, params.end, 'active'))
            for side, decision in (('from', decisions['from']), ('to', decisions['to'])):
                conn.execute('INSERT INTO credit_changes VALUES (?, ?, ?, ?, ?, ?)',
                             (decision['round_id'], decision['revision'], 'correction',
                              params.request_id, decision['refund_seconds'],
                              json.dumps({'reply': body, 'decision': decision})))
        conn.execute('UPDATE corrections SET status = ?, outcome = ? WHERE request_id = ?',
                     (body['status'], json.dumps(body), params.request_id))
        return body


def _deliver(path, peer, params):
    for _ in range(MAX_ATTEMPTS):
        with store(path) as conn, transaction(conn):
            correction = read_correction(conn, params.request_id)
            if correction.outcome is not None:
                return correction.outcome
            blocked = _pending(conn, params.from_round) or _pending(conn, params.to_round)
            from_claim = read_claim(conn, params.from_round, params.from_claim)
            to_claim = read_claim(conn, params.to_round, params.to_claim)
        if blocked:
            return _busy(params)
        try:
            stored = peer.correction_decision(params.request_id)
            from_state = peer.credit_state(params.from_round)
            to_state = peer.credit_state(params.to_round)
        except LinkUnavailable:
            return _busy(params)
        if stored is not None:
            return _finish_stored(path, params, stored)
        if from_claim is None or from_claim.status != 'active':
            return _reject(path, params, from_state, to_state, 'claim_not_active')
        if to_claim is not None:
            return _reject(path, params, from_state, to_state, 'claim_id_used')
        with store(path) as conn, transaction(conn):
            from_refund, to_refund = _basis(conn, params)
        instruction = _instruction(params, from_refund, to_refund,
                                   from_state['revision'], to_state['revision'])
        try:
            decision = peer.apply_correction(instruction)
        except LinkUnavailable:
            return _busy(params)
        except ApiError as exc:
            if exc.code == 'credit_basis_changed':
                continue
            raise
        return _finish_stored(path, params, decision)
    return _busy(params)


def _busy(params):
    return {'request_id': params.request_id, 'status': 'pending', 'reason': 'ruling_busy'}


def _reject(path, params, from_state, to_state, reason):
    from_side = {'round_id': params.from_round, 'claim_id': params.from_claim,
                 'refund_seconds': from_state['refund_seconds'],
                 'used_seconds': from_state['used_seconds']}
    to_side = {'round_id': params.to_round, 'claim_id': params.to_claim,
               'refund_seconds': to_state['refund_seconds'],
               'used_seconds': to_state['used_seconds']}
    body = _terminal(params, 'rejected', from_side, to_side, reason)
    return _finish(path, params, body)


def _finish_stored(path, params, decision):
    status = decision.get('status')
    if status not in ('applied', 'rejected'):
        raise ApiError(409, 'correction_decision_mismatch')
    body = _terminal(params, status, decision['from'], decision['to'], decision.get('reason'))
    return _finish(path, params, body, decision.get('decisions'))
