from ruling.authority import initialize_authority_store, issue_ruling, read_ruling_state, withdraw_ruling
from ruling.withdrawal import read_withdrawal
from service import (ApiError, JsonHandler, LoopbackServer, identifier, peer_url, query_path,
                     request_json, store, transaction)


class TimerPeer:
    def __init__(self, origin):
        self.origin = peer_url(origin)

    def actual(self, receipt_id):
        path = query_path('/internal/actual', receipt_id=receipt_id)
        return request_json(self.origin, path)['actual']

    def credit_decision(self, round_id, revision):
        path = query_path('/internal/credit', round_id=round_id, revision=revision)
        try:
            return request_json(self.origin, path)
        except ApiError as exc:
            if exc.code == 'credit_decision_not_found':
                return None
            raise

    def apply_credit(self, instruction):
        return request_json(self.origin, '/internal/credit', instruction)


class RulingHttpHandler(JsonHandler):
    def route(self, method, path, data):
        settings = self.server.settings
        db_path = settings['db']
        peer = settings['peer']
        if method == 'POST' and path == '/ruling':
            return issue_ruling(db_path, peer, data)
        if method == 'POST' and path == '/withdraw':
            return withdraw_ruling(db_path, peer, data)
        if method == 'GET' and path in ('/ruling', '/withdraw'):
            round_id = identifier(data.get('round_id'))
            with store(db_path) as conn, transaction(conn):
                if path == '/ruling':
                    return read_ruling_state(conn, round_id)
                record = read_withdrawal(conn, round_id, identifier(data.get('request_id')))
                if record is None:
                    raise ApiError(404, 'withdrawal_not_found')
                return record.public()
        raise ApiError(404, 'route_not_found')


def serve_ruling(db_path, timer_origin, port=0):
    peer = TimerPeer(timer_origin)
    with store(db_path) as conn:
        initialize_authority_store(conn)
    return LoopbackServer(RulingHttpHandler, port, db=db_path, peer=peer)
