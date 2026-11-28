import unittest

from run import emit_case
from service import ApiError
from tests.support import Harness


class FloorTests(unittest.TestCase):
    def test_actual_intervals(self):
        with Harness() as site:
            round_id = site.open()['current_round']
            actual = site.actual(round_id, pause=True)
            self.assertEqual(actual['spans'], [[0, 3], [4, 8]])
            self.assertEqual(actual['spoken_seconds'], 7)
            self.assertEqual(actual['finish_second'], 8)
            self.assertEqual(actual['round_id'], round_id)
            reread = site.call('timer', '/internal/actual', receipt_id=actual['receipt_id'])['actual']
            emit_case('V1', {'events': [['on', 0], ['off', 3], ['on', 4], ['end', 8]]},
                      {'spans': [[0, 3], [4, 8]], 'seconds': 7},
                      {'spans': actual['spans'], 'seconds': actual['spoken_seconds']},
                      True, reread == actual, ['floor/microphone.py', 'floor/receipts.py'],
                      '手算两段分别长三秒和四秒，取证读取比对原录。')

    def test_invalid_open_does_not_replace_roster(self):
        with Harness() as site:
            first = site.open(seats=('A', 'B'))
            bad_rosters = [([{'seat_id': 'X', 'regular_seconds': 2}] * 2, 'duplicate_seat'),
                           ([{'seat_id': 'X', 'regular_seconds': 0}], 'invalid_integer'),
                           ([{'seat_id': 'X', 'regular_seconds': True}], 'invalid_integer')]
            for seats, code in bad_rosters:
                with self.subTest(code=code, seats=seats):
                    with self.assertRaises(ApiError) as error:
                        site.call('timer', '/open', {'meeting_id': 'M', 'seats': seats})
                    self.assertEqual((error.exception.status, error.exception.code), (400, code))
            with self.assertRaises(ApiError) as duplicate:
                site.open(seats=('X',))
            self.assertEqual(duplicate.exception.code, 'meeting_exists')
            event = site.floor(first['current_round'], 'on', 0)
            self.assertEqual(event['floor']['remaining_seconds'], 8)
            result = site.floor(first['current_round'], 'end', 8)
            self.assertEqual(result['actual']['seat_id'], 'A')
            self.assertEqual(result['next_round'], first['rounds'][1]['round_id'])

    def test_next_slot_and_old_round_actions(self):
        with Harness() as site:
            meeting = site.open(seats=('A', 'B'))
            first, second = [item['round_id'] for item in meeting['rounds']]
            with self.assertRaises(ApiError) as early:
                site.floor(second, 'on', 0)
            self.assertEqual(early.exception.code, 'round_not_current')
            site.floor(first, 'on', 0)
            ended = site.floor(first, 'end', 9)
            self.assertEqual(ended['actual']['spans'], [[0, 9]])
            self.assertEqual(ended['floor']['remaining_seconds'], 0)
            self.assertEqual(ended['next_round'], second)
            with self.assertRaises(ApiError) as old:
                site.floor(first, 'end', 10)
            self.assertEqual(old.exception.code, 'round_not_current')
            self.assertEqual(site.call('timer', '/internal/actual', receipt_id=ended['actual']['receipt_id'])['actual'],
                             ended['actual'])
            self.assertEqual(site.floor(second, 'on', 0)['floor']['remaining_seconds'], 6)
            self.assertIsNone(site.floor(second, 'end', 6)['next_round'])

    def test_same_state_event_advances_clock(self):
        with Harness() as site:
            round_id = site.open()['current_round']
            site.floor(round_id, 'on', 0)
            same = site.floor(round_id, 'on', 3)['floor']
            self.assertEqual((same['second'], same['spoken_seconds']), (3, 3))
            with self.assertRaises(ApiError) as reversed_time:
                site.floor(round_id, 'off', 2)
            self.assertEqual(reversed_time.exception.code, 'floor_clock_reversed')
            site.floor(round_id, 'off', 3)
            site.floor(round_id, 'on', 4)
            actual = site.floor(round_id, 'end', 8)['actual']
            self.assertEqual(actual['spans'], [[0, 3], [4, 8]])
            self.assertEqual(actual['spoken_seconds'], 7)
