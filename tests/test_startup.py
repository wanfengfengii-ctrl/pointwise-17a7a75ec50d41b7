import unittest

from service import ApiError
from tests.support import Harness, published_fixture


class StartupTests(unittest.TestCase):
    def test_repeat_initialization_preserves_user_records(self):
        with Harness() as site:
            actual_a, actual_b, ruling, started = published_fixture(site)
            round_id = actual_a['round_id']
            site.extra(round_id, 'E', 'advance', 2)
            published = site.close()
            checkpoint = site.open(meeting='user-draft', seats=('custom',))
            draft_round = checkpoint['current_round']
            site.floor(draft_round, 'on', 3)
            for cycle in range(2):
                with self.subTest(cycle=cycle):
                    site.reopen()
                    resumed = site.lookup(round_id, 'E')
                    self.assertEqual(resumed['status'], 'finished')
                    self.assertEqual(resumed['receipt'], started['receipt'])
                    self.assertEqual(site.claim(actual_a, 'single', 2, 5), ruling)
                    self.assertEqual(site.close(), published)
                    archive = site.call('timer', '/review_lookup', meeting_id='M',
                                        excerpt_id=published['excerpt']['excerpt_id'])
                    self.assertEqual(archive['rounds'][1]['actual'], actual_b)
                    with self.assertRaises(ApiError) as unchanged:
                        site.open(meeting='user-draft')
                    self.assertEqual(unchanged.exception.code, 'meeting_exists')
                    with self.assertRaises(ApiError) as no_seed:
                        site.close(meeting_id='weekend')
                    self.assertEqual(no_seed.exception.code, 'meeting_not_found')
            draft = site.floor(draft_round, 'end', 5)['actual']
            self.assertEqual(draft['seat_id'], 'custom')
            self.assertEqual(draft['spans'], [[3, 5]])

    def test_unknown_extra_and_unrecorded_floor(self):
        with Harness() as site:
            round_id = site.open()['current_round']
            with self.assertRaises(ApiError) as missing:
                site.lookup(round_id, 'unknown')
            self.assertEqual((missing.exception.status, missing.exception.code), (404, 'extra_not_found'))
            with self.assertRaises(ApiError) as unfinished:
                site.extra(round_id, 'E', 'prepare', 2)
            self.assertEqual(unfinished.exception.code, 'regular_not_finished')
