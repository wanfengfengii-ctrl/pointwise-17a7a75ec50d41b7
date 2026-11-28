import argparse
import json
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from ruling.http import serve_ruling
from service import ApiError, query_path, request_json
from session.http import serve_timer


@contextmanager
def background(server):
    with server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def demo_pair(directory):
    with ExitStack() as stack:
        timer = stack.enter_context(serve_timer(directory / 'timer.sqlite', None))
        ruling = stack.enter_context(serve_ruling(directory / 'ruling.sqlite', timer.url))
        timer.settings['peer'] = ruling.url
        stack.enter_context(background(timer))
        stack.enter_context(background(ruling))
        yield timer.url, ruling.url


def emit_case(case_id, inputs, expected, actual, downstream_expected, downstream_actual, code_paths, oracle):
    if actual != expected or downstream_actual != downstream_expected:
        raise AssertionError({'case': case_id, 'actual': actual, 'downstream_actual': downstream_actual})
    payload = dict(case_id=case_id, input=inputs, expected=expected, actual=actual,
                   downstream_expected=downstream_expected, downstream_actual=downstream_actual,
                   code_paths=code_paths, oracle=oracle)
    print('POINTWISE_SCENARIO ' + json.dumps(payload, ensure_ascii=False), flush=True)


def play_sample(timer, ruling, sample):
    meeting = sample['meeting_id']
    opening = request_json(timer, '/open', {'meeting_id': meeting, 'seats': sample['seats']})
    receipts = []
    for round_item, events in zip(opening['rounds'], sample['events'], strict=True):
        for action, second in events:
            event = request_json(timer, '/floor_event', {'round_id': round_item['round_id'],
                                 'action': action, 'second': second})
        receipts.append(event['actual'])
    actual = receipts[0]
    round_id = actual['round_id']
    wrong = {'round_id': round_id, 'receipt_id': receipts[1]['receipt_id'], **sample['claim']}
    try:
        request_json(ruling, '/ruling', wrong)
    except ApiError as exc:
        if (exc.status, exc.code) != (409, 'wrong_actual_receipt'):
            raise
    else:
        raise AssertionError('A borrowed receipt was accepted')
    claim = {'round_id': round_id, 'receipt_id': actual['receipt_id'], **sample['claim']}
    credited = request_json(ruling, '/ruling', claim)
    extra = {'round_id': round_id, **sample['extra']}
    held = request_json(timer, '/extra', {**extra, 'action': 'prepare'})
    started = request_json(timer, '/extra', {**extra, 'action': 'start'})
    close = {'meeting_id': meeting, 'request_id': sample['close_request_id']}
    pending = request_json(timer, '/close', close)
    finished = request_json(timer, '/extra', {'round_id': round_id, 'request_id': extra['request_id'],
                                             'action': 'advance', 'second': 2})
    published = request_json(timer, '/close', close)
    emit_case('V2', {'events': sample['events'][0], 'claim': [2, 5]},
              {'spans': [[0, 3], [4, 8]], 'spoken_seconds': 7, 'refund_seconds': 2},
              {'spans': actual['spans'], 'spoken_seconds': actual['spoken_seconds'],
               'refund_seconds': credited['refund_seconds']},
              {'held_used': 0, 'approved': 2, 'pending': 'pending', 'elapsed': 2},
              {'held_used': held['used_seconds'], 'approved': started['receipt']['approved_seconds'],
               'pending': pending['status'], 'elapsed': finished['progress']['elapsed_seconds']},
              ['floor/microphone.py', 'ruling/coverage.py', 'extension/start.py', 'review/reconcile.py'],
              '手算第 2、4 秒开麦，第 3 秒停麦。两秒补时走完前收场待结。')
    return published['excerpt'], started['receipt']


def correction_demo():
    """Two-seat change, a lost-reply lookup and the closing receipts."""
    import correction_scenario

    report = correction_scenario.demo()
    applied = report['two_seat']
    resumed = report['lost_reply']
    close = report['close']
    emit_case('V9', {'correction': 'fix-demo', 'held_seconds': 3},
              {'status': 'applied', 'from_refund': 4, 'to_refund': 3,
               'pending': 'pending', 'seats': ['A', 'B']},
              {'status': resumed['outcome']['status'],
               'from_refund': applied['from']['refund_seconds'],
               'to_refund': applied['to']['refund_seconds'],
               'pending': resumed['pending']['status'], 'seats': close['seats']},
              {'from_start': 'extra:lost:1:EA', 'to_start': 'extra:lost:2:EB',
               'from_claims': {'keep': 'active', 'mistake': 'withdrawn', 'overlap': 'active'}},
              {'from_start': close['from_start'], 'to_start': close['to_start'],
               'from_claims': close['from_claims']},
              ['ruling/correction.py', 'extension/correction.py', 'review/publish.py'],
              '甲撤指定认定后保四秒、乙新增后三秒；回包失答时查单待办，'
              '查实后同次公布两席，原开讲实录按原号保留。')


def demo():
    sample = json.loads(Path(__file__).with_name('sample.json').read_text(encoding='utf-8'))
    with TemporaryDirectory(prefix='debate-demo-') as directory:
        root = Path(directory)
        with demo_pair(root) as (timer, ruling):
            excerpt, receipt = play_sample(timer, ruling, sample)
        with demo_pair(root) as (timer, _):
            review = request_json(timer, query_path('/review_lookup', meeting_id=excerpt['meeting_id'],
                                                    excerpt_id=excerpt['excerpt_id']))
            resumed = request_json(timer, query_path('/extra_lookup', round_id=receipt['round_id'],
                                                     request_id=receipt['request_id']))
            first = review['rounds'][0]
            expected = {'seats': ['A', 'B'], 'actual_id': excerpt['rounds'][0]['actual']['receipt_id'],
                        'extra_id': receipt['receipt_id'], 'refund': 2, 'finished': 'finished'}
            actual = {'seats': [item['seat_id'] for item in review['rounds']],
                      'actual_id': first['actual']['receipt_id'],
                      'extra_id': first['extras'][0]['receipt']['receipt_id'],
                      'refund': first['ruling']['refund_seconds'], 'finished': resumed['status']}
            emit_case('V8', sample, expected, actual, {'same_excerpt': True, 'same_start': True},
                      {'same_excerpt': excerpt == review, 'same_start': resumed['receipt'] == receipt},
                      ['review/publish.py', 'review/archive.py', 'extension/receipts.py'],
                      '按公布的 A、B 顺序及手算两秒核对，重开复领与首次取得的完整结果逐项比对。')
    correction_demo()


def main():
    parser = argparse.ArgumentParser(description='青禾社区辩论赛赛务服务')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('demo')
    for role in ('timer', 'ruling'):
        command = commands.add_parser(role)
        command.add_argument('--db', required=True, type=Path)
        command.add_argument('--port', type=int, default=0)
        command.add_argument('--peer-port', type=int, required=True)
    args = parser.parse_args()
    if args.command == 'demo':
        demo()
        return
    if not 1 <= args.peer_port <= 65535 or not 0 <= args.port <= 65535:
        parser.error('port out of range')
    factory = serve_timer if args.command == 'timer' else serve_ruling
    with factory(args.db, f'http://127.0.0.1:{args.peer_port}', args.port) as server:
        print('READY ' + server.url, flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
