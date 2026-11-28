import json
from dataclasses import dataclass

from floor.clock import FloorClock, observe_second, regular_seconds_remaining
from floor.intervals import append_spoken_span, spoken_seconds
from floor.receipts import store_actual_receipt
from service import ApiError, identifier
from session.rounds import advance_round, get_current_round, read_round


@dataclass(frozen=True)
class MicrophoneState:
    clock: FloorClock = FloorClock()
    opened_at: int | None = None
    spans: tuple = ()


def initialize_floor_store(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS microphones (
        round_id TEXT PRIMARY KEY REFERENCES rounds(round_id),
        last_second INTEGER NOT NULL,
        opened_at INTEGER,
        spans TEXT NOT NULL
    )''')


def _read_microphone(conn, round_id):
    row = conn.execute('SELECT * FROM microphones WHERE round_id = ?', (round_id,)).fetchone()
    if row is None:
        return MicrophoneState()
    return MicrophoneState(FloorClock(row['last_second']), row['opened_at'],
                           tuple(map(tuple, json.loads(row['spans']))))


def apply_floor_event(conn, round_id, action, second):
    round_id = identifier(round_id)
    if action not in ('on', 'off', 'end'):
        raise ApiError(400, 'invalid_floor_action')
    round_item = read_round(conn, round_id)
    current = get_current_round(conn, round_item.meeting_id)
    if round_item.meeting_closed or current is None or current.round_id != round_id:
        raise ApiError(409, 'round_not_current')
    before = _read_microphone(conn, round_id)
    clock = observe_second(before.clock, second)
    opened_at, spans = before.opened_at, before.spans
    if action == 'on' and opened_at is None:
        opened_at = clock.second
    elif action in ('off', 'end') and opened_at is not None:
        spans = append_spoken_span(spans, opened_at, clock.second)
        opened_at = None
    conn.execute('''INSERT INTO microphones VALUES (?, ?, ?, ?)
        ON CONFLICT(round_id) DO UPDATE SET last_second = excluded.last_second,
        opened_at = excluded.opened_at, spans = excluded.spans''',
        (round_id, clock.second, opened_at, json.dumps(spans)))
    settled = spoken_seconds(spans)
    result = {'round_id': round_id, 'floor': {
        'second': clock.second, 'microphone_on': opened_at is not None,
        'spoken_seconds': settled + (0 if opened_at is None else clock.second - opened_at),
        'remaining_seconds': regular_seconds_remaining(round_item.regular_seconds, settled, clock, opened_at),
    }}
    if action == 'end':
        receipt = store_actual_receipt(conn, round_item, clock.second, spans)
        following = advance_round(conn, round_item)
        result.update(actual=receipt.public(), next_round=following.round_id if following else None)
    return result
