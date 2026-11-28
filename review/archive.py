import json

from service import ApiError


def initialize_review_store(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS meeting_excerpts (
        meeting_id TEXT PRIMARY KEY REFERENCES meetings(meeting_id),
        excerpt_id TEXT NOT NULL UNIQUE,
        request_id TEXT NOT NULL,
        excerpt TEXT NOT NULL
    )''')


def store_excerpt(conn, excerpt):
    body = excerpt.public()
    conn.execute('INSERT INTO meeting_excerpts VALUES (?, ?, ?, ?)',
                 (excerpt.meeting_id, excerpt.excerpt_id, excerpt.request_id, json.dumps(body)))
    return body


def find_published_close(conn, meeting_id, request_id):
    row = conn.execute('SELECT excerpt FROM meeting_excerpts WHERE meeting_id = ? AND request_id = ?',
                       (meeting_id, request_id)).fetchone()
    return json.loads(row['excerpt']) if row else None


def lookup_excerpt(conn, meeting_id, excerpt_id):
    row = conn.execute('SELECT excerpt FROM meeting_excerpts WHERE meeting_id = ? AND excerpt_id = ?',
                       (meeting_id, excerpt_id)).fetchone()
    if row is None:
        raise ApiError(404, 'excerpt_not_found')
    return json.loads(row['excerpt'])
