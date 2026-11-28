import json
from contextlib import contextmanager
from dataclasses import dataclass

from ruling.claims import (Claim, initialize_claim_store, read_claim, read_round_claims,
                           set_claim_status, store_claim, validate_claim_evidence)
from ruling.coverage import calculate_refund_seconds, validate_claim_interval
from ruling.withdrawal import (initialize_withdrawal_store, read_withdrawal, register_withdrawal,
                               save_withdrawal_outcome)
from service import ApiError, LinkUnavailable, identifier, store, transaction


@dataclass(frozen=True)
class CreditChange:
    round_id: str
    revision: int
    kind: str
    ref: str
    refund_seconds: int
    outcome: dict | None = None

    def instruction(self):
        return {'round_id': self.round_id, 'revision': self.revision, 'kind': self.kind,
                'ref': self.ref, 'refund_seconds': self.refund_seconds}


def initialize_authority_store(conn):
    initialize_claim_store(conn)
    initialize_withdrawal_store(conn)
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS ruling_evidence (
            round_id TEXT PRIMARY KEY,
            receipt_id TEXT NOT NULL,
            spans TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS credit_changes (
            round_id TEXT NOT NULL REFERENCES ruling_evidence(round_id),
            revision INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('claim', 'withdraw', 'correction')),
            ref TEXT NOT NULL,
            refund_seconds INTEGER NOT NULL,
            outcome TEXT,
            PRIMARY KEY (round_id, revision),
            UNIQUE (round_id, kind, ref)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS one_pending_change
            ON credit_changes(round_id) WHERE outcome IS NULL;
    ''')


@contextmanager
def _ledger(path, write=False):
    with store(path) as conn, transaction(conn, write):
        yield conn


def _change_from_row(row):
    if row is None:
        return None
    values = dict(row)
    if values['outcome'] is not None:
        values['outcome'] = json.loads(values['outcome'])
    return CreditChange(**values)


def _find_change(conn, round_id, kind, ref):
    row = conn.execute('SELECT * FROM credit_changes WHERE round_id = ? AND kind = ? AND ref = ?',
                       (round_id, kind, ref)).fetchone()
    return _change_from_row(row)


def _pending(conn, round_id):
    return conn.execute('SELECT kind, ref FROM credit_changes WHERE round_id = ? AND outcome IS NULL',
                        (round_id,)).fetchone()


def _pending_correction(conn, round_id):
    return conn.execute('''SELECT request_id FROM corrections
                           WHERE status = 'pending' AND (from_round = ? OR to_round = ?)
                           ORDER BY rowid LIMIT 1''', (round_id, round_id)).fetchone()


def _stage(conn, round_id, kind, ref, intervals):
    spans = conn.execute('SELECT spans FROM ruling_evidence WHERE round_id = ?', (round_id,)).fetchone()
    refund = calculate_refund_seconds(json.loads(spans['spans']), intervals)
    revision = conn.execute('SELECT COALESCE(MAX(revision), 0) FROM credit_changes WHERE round_id = ?',
                            (round_id,)).fetchone()[0] + 1
    conn.execute('INSERT INTO credit_changes VALUES (?, ?, ?, ?, ?, NULL)',
                 (round_id, revision, kind, ref, refund))
    return CreditChange(round_id, revision, kind, ref, refund)


def _live_intervals(conn, round_id, omit=None):
    return [(claim.start, claim.end) for claim in read_round_claims(conn, round_id)
            if claim.status == 'active' and claim.claim_id != omit]


def _existing_issue(conn, candidate):
    original = read_claim(conn, candidate.round_id, candidate.claim_id)
    if original is None:
        return None
    if (original.receipt_id, original.start, original.end) != (candidate.receipt_id, candidate.start, candidate.end):
        raise ApiError(409, 'claim_parameters_changed')
    change = _find_change(conn, candidate.round_id, 'claim', candidate.claim_id)
    if change is None:
        raise ApiError(409, 'claim_id_used')
    return change


def _busy(round_id):
    return {'round_id': round_id, 'status': 'pending', 'reason': 'ruling_busy'}


def issue_ruling(path, peer, data):
    round_id = identifier(data.get('round_id'))
    claim_id = identifier(data.get('claim_id'))
    receipt_id = identifier(data.get('receipt_id'))
    start, end = validate_claim_interval(data.get('start'), data.get('end'))
    claim = Claim(round_id, claim_id, receipt_id, start, end)
    with _ledger(path) as conn:
        change = _existing_issue(conn, claim)
    if change is None:
        try:
            actual = peer.actual(receipt_id)
        except LinkUnavailable:
            return {'round_id': round_id, 'claim_id': claim_id, 'status': 'pending',
                    'reason': 'evidence_unavailable'}
        validate_claim_evidence(actual, round_id, receipt_id)
        with _ledger(path, write=True) as conn:
            change = _existing_issue(conn, claim)
            if change is None:
                if _pending(conn, round_id) is not None:
                    return _busy(round_id)
                conn.execute('INSERT OR IGNORE INTO ruling_evidence VALUES (?, ?, ?)',
                             (round_id, receipt_id, json.dumps(actual['spans'])))
                store_claim(conn, claim)
                intervals = _live_intervals(conn, round_id)
                change = _stage(conn, round_id, 'claim', claim_id, [*intervals, (start, end)])
    return _deliver(path, peer, change)


def withdraw_ruling(path, peer, data):
    round_id = identifier(data.get('round_id'))
    claim_id = identifier(data.get('claim_id'))
    request_id = identifier(data.get('request_id'))
    with _ledger(path, write=True) as conn:
        original = read_withdrawal(conn, round_id, request_id)
        if original is None:
            if read_claim(conn, round_id, claim_id) is None:
                raise ApiError(404, 'claim_not_found')
            if _pending(conn, round_id) is not None:
                return _busy(round_id)
            register_withdrawal(conn, round_id, request_id, claim_id)
            change = _stage(conn, round_id, 'withdraw', request_id, _live_intervals(conn, round_id, claim_id))
        else:
            if original.claim_id != claim_id:
                raise ApiError(409, 'withdrawal_parameters_changed')
            change = _find_change(conn, round_id, 'withdraw', request_id)
    return _deliver(path, peer, change)


def _pending_reply(path, change):
    with _ledger(path) as conn:
        current = _find_change(conn, change.round_id, change.kind, change.ref)
        if current.outcome is not None:
            return current.outcome['reply']
        if change.kind == 'withdraw':
            return read_withdrawal(conn, change.round_id, change.ref).public()
        return {'round_id': change.round_id, 'claim_id': change.ref, 'status': 'pending'}


def _deliver(path, peer, change):
    if change.outcome is not None:
        return change.outcome['reply']
    try:
        decision = peer.credit_decision(change.round_id, change.revision)
        if decision is None:
            decision = peer.apply_credit(change.instruction())
    except LinkUnavailable:
        return _pending_reply(path, change)
    if (any(decision.get(key) != value for key, value in change.instruction().items())
            or decision.get('status') not in ('applied', 'closed')):
        raise ApiError(409, 'credit_decision_mismatch')
    with _ledger(path, write=True) as conn:
        current = _find_change(conn, change.round_id, change.kind, change.ref)
        if current.outcome is not None:
            return current.outcome['reply']
        reply = _finalize(conn, change, decision)
        conn.execute('UPDATE credit_changes SET outcome = ? WHERE round_id = ? AND revision = ?',
                     (json.dumps({'reply': reply, 'decision': decision}), change.round_id, change.revision))
        return reply


def _finalize(conn, change, decision):
    applied = decision['status'] == 'applied'
    reply = {'round_id': change.round_id, 'revision': change.revision}
    if applied:
        for key in ('refund_seconds', 'used_seconds', 'available_seconds'):
            reply[key] = decision[key]
    else:
        reply['reason'] = 'meeting_closed'
    if change.kind == 'claim':
        status = 'active' if applied else 'rejected'
        set_claim_status(conn, change.round_id, change.ref, status)
        reply.update(claim_id=change.ref, status=status)
        return reply
    request = read_withdrawal(conn, change.round_id, change.ref)
    if applied:
        set_claim_status(conn, change.round_id, request.claim_id, 'withdrawn', request.request_id)
    reply.update(request_id=request.request_id, claim_id=request.claim_id,
                 status='withdrawn' if applied else 'rejected')
    save_withdrawal_outcome(conn, request, reply)
    return reply


def read_ruling_state(conn, round_id):
    evidence = conn.execute('SELECT receipt_id FROM ruling_evidence WHERE round_id = ?', (round_id,)).fetchone()
    changes = conn.execute('''SELECT outcome FROM credit_changes
                             WHERE round_id = ? AND outcome IS NOT NULL ORDER BY revision DESC''', (round_id,))
    decision = None
    for row in changes:
        candidate = json.loads(row['outcome'])['decision']
        if candidate['status'] == 'applied':
            decision = candidate
            break
    pending = _pending(conn, round_id)
    claims = read_round_claims(conn, round_id)
    correction = _pending_correction(conn, round_id)
    return {'round_id': round_id, 'receipt_id': evidence['receipt_id'] if evidence else None,
            'revision': decision['revision'] if decision else 0,
            'refund_seconds': decision['refund_seconds'] if decision else 0,
            'decision': decision,
            'pending': dict(pending) if pending else (
                {'kind': 'correction', 'ref': correction['request_id']}
                if correction else None),
            'claims': [claim.reference() for claim in claims if claim.status in ('active', 'withdrawn')]}
