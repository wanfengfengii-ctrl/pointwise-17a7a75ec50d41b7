from service import ApiError
from session.rounds import read_meeting_rounds, require_meeting


def check_session_readiness(conn, meeting_id):
    if require_meeting(conn, meeting_id):
        raise ApiError(409, 'meeting_closed')
    rounds = read_meeting_rounds(conn, meeting_id)
    blockers = [{'round_id': item.round_id, 'reasons': ['regular_open']}
                for item in rounds if item.status != 'finished']
    return rounds, blockers


def mark_meeting_closed(conn, meeting_id):
    result = conn.execute('UPDATE meetings SET closed = 1 WHERE meeting_id = ? AND closed = 0',
                          (meeting_id,))
    if result.rowcount != 1:
        raise ApiError(409, 'meeting_closed')
