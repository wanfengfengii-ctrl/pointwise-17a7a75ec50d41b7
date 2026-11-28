from dataclasses import dataclass

from service import ApiError, identifier, integer


@dataclass(frozen=True)
class ExtraRequest:
    round_id: str
    request_id: str
    seconds: int
    status: str
    reason: str | None


def initialize_extra_request_store(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS extra_requests (
        round_id TEXT NOT NULL REFERENCES rounds(round_id),
        request_id TEXT NOT NULL,
        seconds INTEGER NOT NULL CHECK (seconds > 0),
        status TEXT NOT NULL CHECK (status IN ('prepared', 'speaking', 'finished', 'rejected')),
        reason TEXT,
        PRIMARY KEY (round_id, request_id)
    )''')


def load_extra_request(conn, round_id, request_id, seconds=None):
    row = conn.execute('SELECT * FROM extra_requests WHERE round_id = ? AND request_id = ?',
                       (round_id, request_id)).fetchone()
    if row is None:
        raise ApiError(404, 'extra_not_found')
    request = ExtraRequest(**dict(row))
    if seconds is not None and request.seconds != seconds:
        raise ApiError(409, 'extra_parameters_changed')
    return request


def prepare_extra(conn, round_item, request_id, seconds, actual):
    request_id = identifier(request_id)
    seconds = integer(seconds, minimum=1)
    try:
        return load_extra_request(conn, round_item.round_id, request_id, seconds)
    except ApiError as exc:
        if exc.code != 'extra_not_found':
            raise
    if round_item.meeting_closed:
        raise ApiError(409, 'meeting_closed')
    if actual is None:
        raise ApiError(409, 'regular_not_finished')
    conn.execute("INSERT INTO extra_requests VALUES (?, ?, ?, 'prepared', NULL)",
                 (round_item.round_id, request_id, seconds))
    return ExtraRequest(round_item.round_id, request_id, seconds, 'prepared', None)


def save_extra_status(conn, request, status, reason=None):
    updated = conn.execute('''UPDATE extra_requests SET status = ?, reason = ?
        WHERE round_id = ? AND request_id = ? AND status = ?''',
        (status, reason, request.round_id, request.request_id, request.status))
    if updated.rowcount != 1:
        raise ApiError(409, 'extra_state_changed')
    return ExtraRequest(request.round_id, request.request_id, request.seconds, status, reason)
