import json
from dataclasses import dataclass

from ruling.claims import read_claim
from service import ApiError


@dataclass(frozen=True)
class WithdrawalRequest:
    round_id: str
    request_id: str
    claim_id: str
    outcome: dict | None

    def public(self):
        if self.outcome is not None:
            return self.outcome
        return {'round_id': self.round_id, 'request_id': self.request_id,
                'claim_id': self.claim_id, 'status': 'pending'}


def initialize_withdrawal_store(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS withdrawals (
        round_id TEXT NOT NULL,
        request_id TEXT NOT NULL,
        claim_id TEXT NOT NULL,
        outcome TEXT,
        PRIMARY KEY (round_id, request_id),
        FOREIGN KEY (round_id, claim_id) REFERENCES claims(round_id, claim_id)
    )''')


def read_withdrawal(conn, round_id, request_id):
    row = conn.execute('SELECT * FROM withdrawals WHERE round_id = ? AND request_id = ?',
                       (round_id, request_id)).fetchone()
    if row is None:
        return None
    outcome = None if row['outcome'] is None else json.loads(row['outcome'])
    return WithdrawalRequest(round_id, request_id, row['claim_id'], outcome)


def register_withdrawal(conn, round_id, request_id, claim_id):
    previous = read_withdrawal(conn, round_id, request_id)
    if previous is not None:
        if previous.claim_id != claim_id:
            raise ApiError(409, 'withdrawal_parameters_changed')
        return previous
    claim = read_claim(conn, round_id, claim_id)
    if claim is None:
        raise ApiError(404, 'claim_not_found')
    if claim.status != 'active':
        raise ApiError(409, 'claim_not_active')
    conn.execute('INSERT INTO withdrawals VALUES (?, ?, ?, NULL)', (round_id, request_id, claim_id))
    return WithdrawalRequest(round_id, request_id, claim_id, None)


def save_withdrawal_outcome(conn, request, outcome):
    result = conn.execute('UPDATE withdrawals SET outcome = ? WHERE round_id = ? AND request_id = ? AND outcome IS NULL',
                          (json.dumps(outcome), request.round_id, request.request_id))
    if result.rowcount != 1:
        raise RuntimeError('Withdrawal already finalized or missing')
