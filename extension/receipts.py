from dataclasses import asdict, dataclass
from urllib.parse import quote


@dataclass(frozen=True)
class ExtraReceipt:
    receipt_id: str
    round_id: str
    request_id: str
    approved_seconds: int
    started_at: int

    def public(self):
        return asdict(self)


def initialize_extra_receipt_store(conn):
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS extra_receipts (
            receipt_id TEXT NOT NULL UNIQUE,
            round_id TEXT NOT NULL,
            request_id TEXT NOT NULL,
            approved_seconds INTEGER NOT NULL CHECK (approved_seconds > 0),
            started_at TEXT NOT NULL,
            PRIMARY KEY (round_id, request_id),
            FOREIGN KEY (round_id, request_id) REFERENCES extra_requests(round_id, request_id)
        );
        CREATE TABLE IF NOT EXISTS extra_progress (
            round_id TEXT NOT NULL,
            request_id TEXT NOT NULL,
            elapsed_seconds INTEGER NOT NULL CHECK (elapsed_seconds >= 0),
            PRIMARY KEY (round_id, request_id),
            FOREIGN KEY (round_id, request_id) REFERENCES extra_receipts(round_id, request_id)
        );
        CREATE TABLE IF NOT EXISTS extra_clocks (
            round_id TEXT PRIMARY KEY REFERENCES rounds(round_id),
            second TEXT NOT NULL
        );
    ''')


def store_start_receipt(conn, request, second):
    receipt_id = f'extra:{request.round_id}:{quote(request.request_id, safe="")}'
    receipt = ExtraReceipt(receipt_id, request.round_id, request.request_id, request.seconds, second)
    conn.execute('INSERT INTO extra_receipts VALUES (?, ?, ?, ?, ?)',
                 (receipt_id, receipt.round_id, receipt.request_id, receipt.approved_seconds, str(second)))
    store_extra_progress(conn, receipt, 0)
    return receipt


def _receipt(row):
    data = dict(row)
    data['started_at'] = int(data['started_at'])
    return ExtraReceipt(**data)


def read_start_receipt(conn, round_id, request_id):
    row = conn.execute('SELECT * FROM extra_receipts WHERE round_id = ? AND request_id = ?',
                       (round_id, request_id)).fetchone()
    return _receipt(row) if row is not None else None


def read_round_extra_receipts(conn, round_id):
    rows = conn.execute('SELECT * FROM extra_receipts WHERE round_id = ? ORDER BY rowid', (round_id,))
    return [_receipt(row) for row in rows]


def store_extra_progress(conn, receipt, elapsed):
    conn.execute('''INSERT INTO extra_progress VALUES (?, ?, ?) ON CONFLICT (round_id, request_id)
                    DO UPDATE SET elapsed_seconds = excluded.elapsed_seconds''',
                 (receipt.round_id, receipt.request_id, elapsed))
