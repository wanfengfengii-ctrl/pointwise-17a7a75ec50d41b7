from extension.correction import (apply_correction_decision, credit_state,
                                  initialize_correction_store, read_correction_decision)
from extension.receipts import initialize_extra_receipt_store
from extension.requests import initialize_extra_request_store, load_extra_request, prepare_extra
from extension.start import (apply_credit_decision, initialize_start_store, lookup_extra,
                             read_credit_decision, start_extra)
from extension.timing import advance_extra_clock, read_extra_clock
from floor.microphone import apply_floor_event, initialize_floor_store
from floor.receipts import initialize_actual_store, read_actual_receipt, read_round_actual
from review.archive import initialize_review_store, lookup_excerpt
from review.publish import close_meeting
from service import ApiError, JsonHandler, LoopbackServer, identifier, peer_url, query_revision, store, transaction
from session.rounds import initialize_round_store, open_meeting, read_round


def initialize_timer_store(conn):
    initialize_round_store(conn)
    initialize_floor_store(conn)
    initialize_actual_store(conn)
    initialize_extra_request_store(conn)
    initialize_extra_receipt_store(conn)
    initialize_start_store(conn)
    initialize_correction_store(conn)
    initialize_review_store(conn)


class TimerHttpHandler(JsonHandler):
    def route(self, method, path, data):
        settings = self.server.settings
        with store(settings['db']) as conn:
            if method == 'POST' and path == '/close':
                return close_meeting(conn, settings['peer'], data.get('meeting_id'), data.get('request_id'))
            with transaction(conn, write=method == 'POST'):
                if method == 'POST':
                    return self._write(conn, path, data, settings['clock'])
                return self._read(conn, path, data)

    def _write(self, conn, path, data, clock):
        if path == '/open':
            return open_meeting(conn, data.get('meeting_id'), data.get('seats'))
        if path == '/floor_event':
            return apply_floor_event(conn, data.get('round_id'), data.get('action'), data.get('second'))
        if path == '/internal/credit':
            return apply_credit_decision(conn, data)
        if path == '/internal/correction':
            return apply_correction_decision(conn, data)
        if path == '/extra':
            round_id = identifier(data.get('round_id'))
            request_id = identifier(data.get('request_id'))
            action = data.get('action')
            if action == 'prepare':
                prepare_extra(conn, read_round(conn, round_id), request_id, data.get('seconds'),
                              read_round_actual(conn, round_id))
            elif action == 'start':
                return start_extra(conn, round_id, request_id, data.get('seconds'), clock)
            elif action == 'advance':
                request = load_extra_request(conn, round_id, request_id)
                if request.status != 'finished' or not read_round(conn, round_id).meeting_closed:
                    advance_extra_clock(conn, round_id, request_id, data.get('second'))
                else:
                    raise ApiError(409, 'meeting_closed')
            else:
                raise ApiError(400, 'invalid_extra_action')
            return lookup_extra(conn, round_id, request_id)
        raise ApiError(404, 'route_not_found')

    def _read(self, conn, path, data):
        if path == '/internal/actual':
            actual = read_actual_receipt(conn, identifier(data.get('receipt_id')))
            return {'actual': actual.public()}
        if path == '/internal/credit':
            decision = read_credit_decision(conn, identifier(data.get('round_id')),
                                            query_revision(data.get('revision')))
            if decision is None:
                raise ApiError(404, 'credit_decision_not_found')
            return decision
        if path == '/internal/correction':
            decision = read_correction_decision(conn, identifier(data.get('request_id')))
            if decision is None:
                raise ApiError(404, 'correction_decision_not_found')
            return decision
        if path == '/internal/credit_state':
            return credit_state(conn, identifier(data.get('round_id')))
        if path == '/extra_lookup':
            return lookup_extra(conn, identifier(data.get('round_id')), identifier(data.get('request_id')))
        if path == '/review_lookup':
            return lookup_excerpt(conn, identifier(data.get('meeting_id')), identifier(data.get('excerpt_id')))
        raise ApiError(404, 'route_not_found')


def serve_timer(db_path, ruling_origin, port=0, clock=read_extra_clock):
    origin = None if ruling_origin is None else peer_url(ruling_origin)
    with store(db_path) as conn:
        initialize_timer_store(conn)
    return LoopbackServer(TimerHttpHandler, port, db=db_path, peer=origin, clock=clock)
