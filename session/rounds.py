from dataclasses import asdict, dataclass
from urllib.parse import quote

from service import ApiError, identifier
from session.roster import build_roster


@dataclass(frozen=True)
class Round:
    round_id: str
    meeting_id: str
    position: int
    seat_id: str
    regular_seconds: int
    status: str
    meeting_closed: bool

    def public(self):
        return asdict(self)


def initialize_round_store(conn):
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS meetings (
            meeting_id TEXT PRIMARY KEY,
            closed INTEGER NOT NULL DEFAULT 0 CHECK (closed IN (0, 1))
        );
        CREATE TABLE IF NOT EXISTS rounds (
            round_id TEXT PRIMARY KEY,
            meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id),
            position INTEGER NOT NULL,
            seat_id TEXT NOT NULL,
            regular_seconds INTEGER NOT NULL CHECK (regular_seconds > 0),
            status TEXT NOT NULL CHECK (status IN ('waiting', 'current', 'finished')),
            UNIQUE (meeting_id, position),
            UNIQUE (meeting_id, seat_id)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS one_current_round
            ON rounds(meeting_id) WHERE status = 'current';
    ''')


def require_meeting(conn, meeting_id):
    row = conn.execute('SELECT closed FROM meetings WHERE meeting_id = ?', (meeting_id,)).fetchone()
    if row is None:
        raise ApiError(404, 'meeting_not_found')
    return bool(row['closed'])


def open_meeting(conn, meeting_id, entries):
    meeting_id = identifier(meeting_id)
    seats = build_roster(entries)
    if conn.execute('SELECT 1 FROM meetings WHERE meeting_id = ?', (meeting_id,)).fetchone():
        raise ApiError(409, 'meeting_exists')
    conn.execute('INSERT INTO meetings (meeting_id) VALUES (?)', (meeting_id,))
    prefix = quote(meeting_id, safe='')
    conn.executemany('INSERT INTO rounds VALUES (?, ?, ?, ?, ?, ?)', [
        (f'{prefix}:{seat.position}', meeting_id, seat.position, seat.seat_id,
         seat.rule.regular_seconds, 'current' if seat.position == 1 else 'waiting')
        for seat in seats
    ])
    rounds = read_meeting_rounds(conn, meeting_id)
    return {'meeting_id': meeting_id, 'current_round': rounds[0].round_id,
            'rounds': [item.public() for item in rounds]}


def _round(row):
    if row is None:
        return None
    fields = dict(row)
    fields['meeting_closed'] = bool(fields['meeting_closed'])
    return Round(**fields)


ROUND_QUERY = '''SELECT r.*, m.closed AS meeting_closed FROM rounds r
                 JOIN meetings m ON m.meeting_id = r.meeting_id'''


def read_round(conn, round_id):
    row = conn.execute(ROUND_QUERY + ' WHERE r.round_id = ?', (round_id,)).fetchone()
    if row is None:
        raise ApiError(404, 'round_not_found')
    return _round(row)


def get_current_round(conn, meeting_id):
    row = conn.execute(ROUND_QUERY + " WHERE r.meeting_id = ? AND r.status = 'current'",
                       (meeting_id,)).fetchone()
    return _round(row)


def read_meeting_rounds(conn, meeting_id):
    require_meeting(conn, meeting_id)
    rows = conn.execute(ROUND_QUERY + ' WHERE r.meeting_id = ? ORDER BY r.position', (meeting_id,))
    return [_round(row) for row in rows]


def advance_round(conn, current):
    updated = conn.execute("UPDATE rounds SET status = 'finished' WHERE round_id = ? AND status = 'current'",
                           (current.round_id,))
    if updated.rowcount != 1:
        raise ApiError(409, 'round_not_current')
    conn.execute("UPDATE rounds SET status = 'current' WHERE meeting_id = ? AND position = ?",
                 (current.meeting_id, current.position + 1))
    return get_current_round(conn, current.meeting_id)
