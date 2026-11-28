from extension.receipts import read_round_extra_receipts, read_start_receipt, store_extra_progress
from extension.requests import load_extra_request, save_extra_status
from service import ApiError, integer


def read_extra_clock(conn, round_id):
    point = conn.execute('SELECT second FROM extra_clocks WHERE round_id = ?', (round_id,)).fetchone()
    return int(point['second']) if point else 0


def read_extra_progress(conn, receipt):
    row = conn.execute('SELECT elapsed_seconds FROM extra_progress WHERE round_id = ? AND request_id = ?',
                       (receipt.round_id, receipt.request_id)).fetchone()
    elapsed = row['elapsed_seconds']
    complete = elapsed == receipt.approved_seconds
    return {'elapsed_seconds': elapsed, 'remaining_seconds': receipt.approved_seconds - elapsed,
            'finished_at': receipt.started_at + receipt.approved_seconds if complete else None}


def advance_extra_clock(conn, round_id, request_id, second):
    second = integer(second, maximum=None)
    receipt = read_start_receipt(conn, round_id, request_id)
    if receipt is None:
        raise ApiError(409, 'extra_not_started')
    if second < read_extra_clock(conn, round_id):
        raise ApiError(409, 'extra_clock_reversed')
    conn.execute('''INSERT INTO extra_clocks VALUES (?, ?) ON CONFLICT (round_id)
                    DO UPDATE SET second = excluded.second''', (round_id, str(second)))
    for active in read_round_extra_receipts(conn, round_id):
        request = load_extra_request(conn, round_id, active.request_id)
        if request.status != 'speaking':
            continue
        elapsed = min(active.approved_seconds, second - active.started_at)
        store_extra_progress(conn, active, elapsed)
        if elapsed == active.approved_seconds:
            save_extra_status(conn, request, 'finished')
    return read_extra_progress(conn, receipt)
