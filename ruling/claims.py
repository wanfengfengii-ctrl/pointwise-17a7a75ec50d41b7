from dataclasses import dataclass

from service import ApiError


@dataclass(frozen=True)
class Claim:
    round_id: str
    claim_id: str
    receipt_id: str
    start: int
    end: int
    status: str = 'pending'
    withdrawal_id: str | None = None

    def reference(self):
        return {'claim_id': self.claim_id, 'receipt_id': self.receipt_id,
                'status': self.status, 'withdrawal_id': self.withdrawal_id}


def initialize_claim_store(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS claims (
        round_id TEXT NOT NULL,
        claim_id TEXT NOT NULL,
        receipt_id TEXT NOT NULL,
        start TEXT NOT NULL,
        end TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('pending', 'active', 'withdrawn', 'rejected')),
        withdrawal_id TEXT,
        PRIMARY KEY (round_id, claim_id)
    )''')


def validate_claim_evidence(actual, round_id, receipt_id):
    if actual['round_id'] != round_id or actual['receipt_id'] != receipt_id:
        raise ApiError(409, 'wrong_actual_receipt')


def store_claim(conn, claim):
    conn.execute('INSERT INTO claims VALUES (?, ?, ?, ?, ?, ?, ?)',
                 (claim.round_id, claim.claim_id, claim.receipt_id, str(claim.start),
                  str(claim.end), claim.status, claim.withdrawal_id))


def _claim(row):
    if row is None:
        return None
    values = dict(row)
    values['start'], values['end'] = int(values['start']), int(values['end'])
    return Claim(**values)


def read_claim(conn, round_id, claim_id):
    row = conn.execute('SELECT * FROM claims WHERE round_id = ? AND claim_id = ?',
                       (round_id, claim_id)).fetchone()
    return _claim(row)


def read_round_claims(conn, round_id):
    rows = conn.execute('SELECT * FROM claims WHERE round_id = ? ORDER BY rowid', (round_id,))
    return [_claim(row) for row in rows]


def set_claim_status(conn, round_id, claim_id, status, withdrawal_id=None):
    conn.execute('UPDATE claims SET status = ?, withdrawal_id = ? WHERE round_id = ? AND claim_id = ?',
                 (status, withdrawal_id, round_id, claim_id))
