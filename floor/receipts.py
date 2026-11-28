import json
from dataclasses import dataclass

from floor.intervals import spoken_seconds
from service import ApiError


@dataclass(frozen=True)
class ActualReceipt:
    receipt_id: str
    round_id: str
    meeting_id: str
    seat_id: str
    finish_second: int
    spans: tuple

    def public(self):
        return {'receipt_id': self.receipt_id, 'round_id': self.round_id,
                'meeting_id': self.meeting_id, 'seat_id': self.seat_id,
                'finish_second': self.finish_second, 'spans': [list(span) for span in self.spans],
                'spoken_seconds': spoken_seconds(self.spans)}


def initialize_actual_store(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS actual_receipts (
        receipt_id TEXT PRIMARY KEY,
        round_id TEXT NOT NULL UNIQUE REFERENCES rounds(round_id),
        meeting_id TEXT NOT NULL,
        seat_id TEXT NOT NULL,
        finish_second INTEGER NOT NULL,
        spans TEXT NOT NULL
    )''')


def store_actual_receipt(conn, round_item, finish_second, spans):
    receipt = ActualReceipt(f'actual:{round_item.round_id}', round_item.round_id,
                            round_item.meeting_id, round_item.seat_id, finish_second, spans)
    conn.execute('INSERT INTO actual_receipts VALUES (?, ?, ?, ?, ?, ?)',
                 (receipt.receipt_id, receipt.round_id, receipt.meeting_id,
                  receipt.seat_id, receipt.finish_second, json.dumps(receipt.spans)))
    return receipt


def _receipt(row):
    if row is None:
        return None
    fields = dict(row)
    fields['spans'] = tuple(map(tuple, json.loads(fields['spans'])))
    return ActualReceipt(**fields)


def read_actual_receipt(conn, receipt_id):
    row = conn.execute('SELECT * FROM actual_receipts WHERE receipt_id = ?', (receipt_id,)).fetchone()
    if row is None:
        raise ApiError(404, 'actual_not_found')
    return _receipt(row)


def read_round_actual(conn, round_id):
    row = conn.execute('SELECT * FROM actual_receipts WHERE round_id = ?', (round_id,)).fetchone()
    return _receipt(row)
