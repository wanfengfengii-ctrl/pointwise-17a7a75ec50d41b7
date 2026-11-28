import unittest

from run import emit_case
from service import ApiError
from tests.support import Harness, published_fixture


class ReviewTests(unittest.TestCase):
    def test_close_waits_for_regular_and_started_extra(self):
        with Harness() as site:
            upcoming = site.open(meeting='unfinished')['current_round']
            early = site.close(meeting_id='unfinished')
            self.assertEqual(early, {'status': 'pending', 'blockers': [
                {'round_id': upcoming, 'reasons': ['regular_open']}]})
            actual, _, _, extra = published_fixture(site)
            round_id = actual['round_id']
            self.assertEqual(extra['status'], 'speaking')
            unfinished = site.close()
            self.assertEqual(unfinished, {'status': 'pending', 'blockers': [
                {'round_id': round_id, 'reasons': ['extra_speaking']}]})
            with self.assertRaises(ApiError) as absent:
                site.call('timer', '/review_lookup', meeting_id='M', excerpt_id='review:M')
            self.assertEqual((absent.exception.status, absent.exception.code), (404, 'excerpt_not_found'))
            site.extra(round_id, 'E', 'advance', 2)
            site.extra(round_id, 'unused', 'prepare', 1)
            signed = site.close()
            self.assertEqual(signed['status'], 'published')
            self.assertEqual(len(signed['excerpt']['rounds'][0]['extras']), 1)
            emit_case('V7', {'approved_seconds': 2, 'close_at_elapsed': 0},
                      {'status': 'pending', 'has_excerpt': False},
                      {'status': unfinished['status'], 'has_excerpt': 'excerpt' in unfinished},
                      {'status': 'published', 'elapsed': 2, 'extra_count': 1},
                      {'status': signed['status'],
                       'elapsed': signed['excerpt']['rounds'][0]['extras'][0]['progress']['elapsed_seconds'],
                       'extra_count': len(signed['excerpt']['rounds'][0]['extras'])},
                      ['review/reconcile.py', 'review/publish.py', 'review/archive.py'],
                      '尚未经过两秒时待结。两秒走完且另一申请仅预领时只归档一个实开段。')

    def test_publish_reopen_lookup_and_scope(self):
        with Harness() as site:
            actual_a, actual_b, ruling, extra = published_fixture(site)
            self.assertEqual(ruling['refund_seconds'], 2)
            site.extra(actual_a['round_id'], 'E', 'advance', 2)
            signed = site.close()
            excerpt = signed['excerpt']
            round_a, round_b = excerpt['rounds']
            self.assertEqual([round_a['seat_id'], round_b['seat_id']], ['A', 'B'])
            self.assertEqual(round_a['actual'], actual_a)
            self.assertEqual(round_b['actual'], actual_b)
            self.assertEqual(round_b['extras'], [])
            self.assertEqual(round_a['ruling']['claims'], [{'claim_id': 'single',
                'receipt_id': actual_a['receipt_id'], 'status': 'active', 'withdrawal_id': None}])
            self.assertEqual(round_a['extras'][0]['receipt'], extra['receipt'])
            site.reopen()
            restored = site.call('timer', '/review_lookup', meeting_id='M', excerpt_id=excerpt['excerpt_id'])
            self.assertEqual(restored, excerpt)
            self.assertEqual(site.lookup(actual_a['round_id'], 'E')['receipt'], extra['receipt'])
            site.open(meeting='other')
            for meeting_id, excerpt_id in (('other', excerpt['excerpt_id']), ('M', 'unknown')):
                with self.subTest(meeting=meeting_id, excerpt=excerpt_id):
                    with self.assertRaises(ApiError) as missing:
                        site.call('timer', '/review_lookup', meeting_id=meeting_id, excerpt_id=excerpt_id)
                    self.assertEqual((missing.exception.status, missing.exception.code), (404, 'excerpt_not_found'))
            site.stop_ruling()
            self.assertEqual(site.close(), signed)
            with self.assertRaises(ApiError) as duplicate:
                site.close('another')
            self.assertEqual(duplicate.exception.code, 'meeting_closed')

    def test_unapplied_ruling_cannot_change_published_history(self):
        with Harness() as site:
            round_id = site.open()['current_round']
            actual = site.actual(round_id)
            original = site.close()['excerpt']
            after = site.claim(actual, 'late', 2, 5)
            self.assertEqual((after['status'], after['reason']), ('rejected', 'meeting_closed'))
            self.assertEqual(site.claim(actual, 'late', 2, 5), after)
            self.assertEqual(site.call('ruling', '/ruling', round_id=round_id)['claims'], [])
            self.assertEqual(site.close()['excerpt'], original)
