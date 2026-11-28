import unittest

from run import emit_case
from service import ApiError
from tests.support import Harness


class RulingTests(unittest.TestCase):
    def test_clip_to_actual(self):
        with Harness() as site:
            actual = site.actual(site.open()['current_round'], pause=True)
            claim = site.claim(actual, 'C', 2, 5)
            self.assertEqual(claim['status'], 'active')
            self.assertEqual(claim['refund_seconds'], 2)
            site.extra(actual['round_id'], 'E', 'prepare', 2)
            start = site.extra(actual['round_id'], 'E', 'start', 2)
            self.assertEqual(start['status'], 'speaking')
            emit_case('V2', {'actual': actual['spans'], 'claim': [2, 5]}, 2, claim['refund_seconds'],
                      {'approved': 2, 'balance': 0},
                      {'approved': start['receipt']['approved_seconds'], 'balance': start['available_seconds']},
                      ['ruling/coverage.py', 'ruling/authority.py', 'extension/start.py'],
                      '逐秒取交只留下第 2 秒和第 4 秒。')

    def test_empty_intersection(self):
        with Harness() as site:
            round_id = site.open()['current_round']
            actual = site.actual(round_id, pause=True)
            claim = site.claim(actual, 'silent', 3, 4)
            self.assertEqual((claim['status'], claim['refund_seconds']), ('active', 0))
            site.extra(round_id, 'E', 'prepare', 1)
            result = site.extra(round_id, 'E', 'start', 1)
            self.assertEqual(result['reason'], 'insufficient_credit')
            self.assertIsNone(result['receipt'])

    def test_wrong_receipt_leaves_original_state(self):
        with Harness() as site:
            meeting = site.open(seats=('A', 'B'))
            round_a, round_b = [item['round_id'] for item in meeting['rounds']]
            actual_a = site.actual(round_a, pause=True)
            actual_b = site.actual(round_b, end=6)
            self.assertEqual(site.claim(actual_a, 'C1', 2, 5)['refund_seconds'], 2)
            before = site.call('ruling', '/ruling', round_id=round_a)
            with self.assertRaises(ApiError) as wrong:
                site.claim({**actual_b, 'round_id': round_a}, 'wrong', 0, 6)
            self.assertEqual((wrong.exception.status, wrong.exception.code), (409, 'wrong_actual_receipt'))
            with self.assertRaises(ApiError) as invalid:
                site.claim(actual_a, 'invalid', 5, 5)
            self.assertEqual((invalid.exception.status, invalid.exception.code), (400, 'invalid_interval'))
            after = site.call('ruling', '/ruling', round_id=round_a)
            self.assertEqual(after, before)
            self.assertEqual(after['refund_seconds'], 2)
            self.assertEqual([item['claim_id'] for item in after['claims']], ['C1'])
