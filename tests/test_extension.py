import unittest
from concurrent.futures import ThreadPoolExecutor

from run import emit_case
from service import ApiError, LinkUnavailable
from tests.support import Harness


class ExtensionTests(unittest.TestCase):
    def test_overlapping_claims_deny_five(self):
        with Harness() as site:
            actual, first, second = site.credit_case()
            round_id = actual['round_id']
            self.assertEqual(first['refund_seconds'], 3)
            self.assertEqual(second['refund_seconds'], 4)
            site.extra(round_id, 'E', 'prepare', 5)
            result = site.extra(round_id, 'E', 'start', 5)
            self.assertEqual(result['reason'], 'insufficient_credit')
            self.assertIsNone(site.lookup(round_id, 'E')['receipt'])
            emit_case('V4', {'actual': actual['spans'], 'claims': [[2, 5], [4, 6]]},
                      4, second['refund_seconds'], {'status': 'rejected', 'used': 0, 'receipt': None},
                      {'status': result['status'], 'used': result['used_seconds'], 'receipt': result['receipt']},
                      ['ruling/coverage.py', 'ruling/authority.py', 'extension/start.py'],
                      '第 2、3、4、5 秒各退一次，所以不能开讲五秒。')

    def test_equal_lengths_distinguish_coverage(self):
        for second_span, requested, expected in (((4, 6), 4, 4), ((6, 8), 5, 5)):
            with self.subTest(second_span=second_span), Harness() as site:
                actual, first, second = site.credit_case(second_span)
                round_id = actual['round_id']
                self.assertEqual(first['refund_seconds'], 3)
                self.assertEqual(second['refund_seconds'], expected)
                site.extra(round_id, 'E', 'prepare', requested)
                result = site.extra(round_id, 'E', 'start', requested)
                self.assertEqual(result['status'], 'speaking')
                self.assertEqual(result['receipt']['approved_seconds'], expected)
                self.assertEqual(result['used_seconds'], expected)
                self.assertEqual(result['available_seconds'], 0)

    def test_withdrawal_wins_against_delayed_start(self):
        with Harness() as site:
            actual, _, credit = site.credit_case()
            self.assertEqual(credit['refund_seconds'], 4)
            round_id = actual['round_id']
            hold = site.extra(round_id, 'E', 'prepare', 3)
            self.assertEqual((hold['status'], hold['used_seconds'], hold['available_seconds']), ('prepared', 0, 4))
            self.assertIsNone(hold['receipt'])
            with ThreadPoolExecutor(max_workers=1) as workers:
                with site.relay.intercept('POST', '/extra', 'hold') as gate:
                    start = workers.submit(site.extra, round_id, 'E', 'start', 3, 'relay')
                    self.assertTrue(gate.entered.wait(timeout=5))
                    self.assertEqual(site.lookup(round_id, 'E')['status'], 'prepared')
                    withdrawn = site.withdraw(round_id)
                    self.assertEqual(withdrawn['status'], 'withdrawn')
                    self.assertEqual(withdrawn['available_seconds'], 2)
                    gate.release.set()
                    late = start.result(timeout=5)
            self.assertEqual(late['reason'], 'insufficient_credit')
            lookup = site.lookup(round_id, 'E')
            self.assertIsNone(lookup['receipt'])
            self.assertEqual(lookup['available_seconds'], 2)
            self.assertEqual(lookup['used_seconds'], 0)
            site.extra(round_id, 'new', 'prepare', 2)
            fresh = site.extra(round_id, 'new', 'start', 2)
            emit_case('V5', {'claims': [[2, 5], [4, 6]], 'held_seconds': 3, 'withdraw_first': 'C1'},
                      {'status': 'withdrawn', 'remaining': 2},
                      {'status': withdrawn['status'], 'remaining': withdrawn['available_seconds']},
                      {'late': 'rejected', 'late_receipt': None, 'new_approved': 2},
                      {'late': late['status'], 'late_receipt': lookup['receipt'],
                       'new_approved': fresh['receipt']['approved_seconds']},
                      ['ruling/authority.py', 'extension/requests.py', 'extension/start.py'],
                      '撤单后只剩第 4、5 秒，且未有任何实开耗用。')

    def test_withdrawal_replay_binds_parameters(self):
        with Harness() as site:
            actual, _, _ = site.credit_case()
            round_id = actual['round_id']
            withdrawn = site.withdraw(round_id)
            self.assertEqual(withdrawn['status'], 'withdrawn')
            self.assertEqual(site.withdraw(round_id), withdrawn)
            self.assertEqual(site.call('ruling', '/withdraw', round_id=round_id, request_id='W'), withdrawn)
            with self.assertRaises(ApiError) as changed:
                site.withdraw(round_id, claim_id='C2')
            self.assertEqual(changed.exception.code, 'withdrawal_parameters_changed')
            state = site.call('ruling', '/ruling', round_id=round_id)
            self.assertEqual([(claim['claim_id'], claim['status']) for claim in state['claims']],
                             [('C1', 'withdrawn'), ('C2', 'active')])

    def test_unconfirmed_withdrawal_recovers_after_reopen(self):
        with Harness() as site:
            actual, _, _ = site.credit_case()
            round_id = actual['round_id']
            site.extra(round_id, 'E', 'prepare', 3)
            with site.relay.intercept('POST', '/internal/credit', 'drop') as loss:
                pending = site.withdraw(round_id)
                self.assertIsNotNone(loss.response)
                self.assertEqual(loss.response['status'], 'applied')
            self.assertEqual(pending['status'], 'pending')
            self.assertEqual(site.call('ruling', '/withdraw', round_id=round_id, request_id='W'), pending)
            state = site.call('ruling', '/ruling', round_id=round_id)
            self.assertEqual(state['refund_seconds'], 4)
            self.assertEqual(state['pending'], {'kind': 'withdraw', 'ref': 'W'})
            self.assertEqual(site.lookup(round_id, 'E')['available_seconds'], 2)
            self.assertEqual(site.close()['blockers'], [{'round_id': round_id, 'reasons': ['ruling_pending']}])
            site.reopen()
            self.assertEqual(site.call('ruling', '/withdraw', round_id=round_id, request_id='W'), pending)
            formal = site.withdraw(round_id)
            self.assertEqual((formal['status'], formal['available_seconds']), ('withdrawn', 2))
            self.assertEqual(site.call('ruling', '/withdraw', round_id=round_id, request_id='W'), formal)
            denied = site.extra(round_id, 'E', 'start', 3)
            self.assertIsNone(denied['receipt'])
            self.assertEqual(denied['reason'], 'insufficient_credit')

    def test_started_before_withdrawal_lost_reply(self):
        with Harness() as site:
            actual, _, approval = site.credit_case()
            self.assertEqual(approval['refund_seconds'], 4)
            round_id = actual['round_id']
            site.extra(round_id, 'E', 'prepare', 3)
            with site.relay.intercept('POST', '/extra', 'drop') as loss:
                with self.assertRaises(LinkUnavailable):
                    site.extra(round_id, 'E', 'start', 3, 'relay')
                self.assertIsNotNone(loss.response)
                original = loss.response['receipt']
                self.assertEqual(loss.response['status'], 'speaking')
            self.assertEqual(original['approved_seconds'], 3)
            before = site.lookup(round_id, 'E')
            self.assertEqual(before['receipt'], original)
            self.assertEqual((before['used_seconds'], before['progress']['elapsed_seconds']), (3, 0))
            withdrawal = site.withdraw(round_id)
            self.assertEqual((withdrawal['refund_seconds'], withdrawal['used_seconds'],
                              withdrawal['available_seconds']), (2, 3, 0))
            first_tick = site.extra(round_id, 'E', 'advance', 1)
            self.assertEqual(first_tick['progress']['elapsed_seconds'], 1)
            site.reopen()
            self.assertEqual(site.lookup(round_id, 'E')['progress']['elapsed_seconds'], 1)
            site.stop_ruling()
            with self.assertRaises(ApiError) as reverse:
                site.extra(round_id, 'E', 'advance', 0)
            self.assertEqual(reverse.exception.code, 'extra_clock_reversed')
            walked = site.extra(round_id, 'E', 'advance', 8)
            self.assertEqual(walked['status'], 'finished')
            self.assertEqual(walked['progress']['finished_at'], original['started_at'] + 3)
            self.assertEqual(walked['progress']['elapsed_seconds'], 3)
            self.assertEqual(walked['receipt'], original)
            site.reopen()
            resumed = site.extra(round_id, 'E', 'start', 3)
            self.assertEqual(site.lookup(round_id, 'E'), resumed)
            self.assertEqual(resumed['status'], 'finished')
            with self.assertRaises(ApiError) as different:
                site.extra(round_id, 'E', 'start', 2)
            self.assertEqual(different.exception.code, 'extra_parameters_changed')
            emit_case('V6', {'claims': [[2, 5], [4, 6]], 'started': 3, 'lost_reply': True},
                      {'refund': 2, 'used': 3, 'balance': 0, 'initial_elapsed': 0},
                      {'refund': withdrawal['refund_seconds'], 'used': withdrawal['used_seconds'],
                       'balance': withdrawal['available_seconds'], 'initial_elapsed': before['progress']['elapsed_seconds']},
                      {'same_receipt': True, 'elapsed': 3, 'used': 3},
                      {'same_receipt': resumed['receipt'] == original,
                       'elapsed': resumed['progress']['elapsed_seconds'], 'used': resumed['used_seconds']},
                      ['extension/start.py', 'extension/usage.py', 'extension/timing.py', 'ruling/authority.py'],
                      '先实开三秒即用三秒，撤后两秒减三秒截零。对照丢弃的首次响应逐项复领。')
