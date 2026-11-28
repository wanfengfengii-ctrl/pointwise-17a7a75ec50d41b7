import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor

import correction_scenario as scenario
from service import ApiError
from tests.support import Harness


class CorrectionTests(unittest.TestCase):
    def test_insufficient_credit_rejects_whole_transfer(self):
        with Harness() as site:
            scene = scenario.prepare(site, 'refused')
            result = scenario.submit(site, scene)
            scenario.check_outcome(result, scene, False)
            self.assertEqual(scenario.timer_refunds(site, scene), (5, 0))
            a, b = scenario.ruling_states(site, scene)
            self.assertEqual(scenario.claim_status(a),
                             {'keep': 'active', 'mistake': 'active'})
            self.assertEqual(scenario.claim_status(b), {})
            self.assertEqual(site.extra(scene.b, 'EB', 'start', 3)['status'], 'rejected')
            self.assertEqual(scenario.lookup(site, scene), result)
            self.assertEqual(scenario.submit(site, scene), result)
            with self.assertRaises(ApiError) as changed:
                site.call('ruling', '/ruling_correction', {**scene.request, 'end': 4})
            self.assertEqual(changed.exception.status, 409)
            with self.assertRaises(ApiError) as unknown:
                site.call('ruling', '/ruling_correction', request_id='missing')
            self.assertEqual(unknown.exception.status, 404)

    def test_held_delivery_recomputes_basis(self):
        with Harness() as site:
            result = scenario.held_delivery(site, '/internal/correction')
            self.assertEqual(result['status'], 'applied')

    def test_lost_reply_recovers_and_publishes_once(self):
        with Harness() as site:
            result = scenario.lost_reply(site, '/internal/correction')
            self.assertEqual(result['outcome']['status'], 'applied')
            self.assertEqual(result['pending']['status'], 'pending')
            excerpt = result['review']
            a, b = excerpt['rounds']
            self.assertEqual(scenario.claim_status(a['ruling']),
                             {'keep': 'active', 'mistake': 'withdrawn', 'overlap': 'active'})
            self.assertEqual(scenario.claim_status(b['ruling']), {'corrected': 'active'})
            self.assertEqual((a['extras'][0]['receipt']['request_id'],
                              a['extras'][0]['receipt']['approved_seconds']), ('EA', 3))
    def test_write_failure_leaves_no_half(self):
        with Harness() as site:
            scene = scenario.prepare(site, 'failing')
            scenario.add_overlap(site, scene)
            db = site.directory / 'timer.sqlite'
            self._execute(db, '''
                CREATE TRIGGER fail_correction BEFORE INSERT ON credit_decisions
                WHEN NEW.decision LIKE '%correction:%'
                BEGIN SELECT RAISE(ABORT, 'injected write failure'); END;
            ''')
            pending = scenario.submit(site, scene)
            self.assertEqual(pending['status'], 'pending')
            self.assertEqual(scenario.lookup(site, scene)['status'], 'pending')
            self.assertEqual(scenario.timer_refunds(site, scene), (5, 0))
            a, b = scenario.ruling_states(site, scene)
            self.assertEqual(scenario.claim_status(a),
                             {'keep': 'active', 'mistake': 'active', 'overlap': 'active'})
            self.assertEqual(scenario.claim_status(b), {})
            self._execute(db, 'DROP TRIGGER fail_correction')
            result = scenario.submit(site, scene)
            scenario.check_outcome(result, scene, True)
            self.assertEqual(scenario.timer_refunds(site, scene), (4, 3))
            self.assertEqual(result['from']['refund_seconds'], 4)
            self.assertEqual(result['to']['refund_seconds'], 3)

    def test_independent_withdrawal_while_delivery_held(self):
        with Harness() as site:
            scene = scenario.prepare(site, 'withdrawn')
            with ThreadPoolExecutor(max_workers=1) as executor:
                with site.relay.intercept('POST', '/internal/correction', 'hold') as held:
                    future = executor.submit(scenario.submit, site, scene)
                    self.assertTrue(held.entered.wait(3))
                    withdrawn = site.withdraw(scene.a, 'mistake', 'W')
                    self.assertEqual(withdrawn['status'], 'withdrawn')
                    held.release.set()
                    result = future.result(timeout=12)
            self.assertEqual(result['status'], 'rejected')
            self.assertEqual(result['reason'], 'claim_not_active')
            a, b = scenario.ruling_states(site, scene)
            self.assertEqual(scenario.claim_status(a)['mistake'], 'withdrawn')
            self.assertNotIn('corrected', scenario.claim_status(b))
            self.assertEqual(scenario.timer_refunds(site, scene), (2, 0))
            self.assertEqual(scenario.submit(site, scene), result)

    def test_meeting_closed_rejects_correction(self):
        with Harness() as site:
            scene = scenario.prepare(site, 'sealed')
            site.extra(scene.a, 'EA', 'advance', 3)
            signed = site.close(meeting_id=scene.meeting)
            self.assertEqual(signed['status'], 'published')
            result = scenario.submit(site, scene)
            self.assertEqual(result['status'], 'rejected')
            self.assertEqual(result['reason'], 'meeting_closed')
            self.assertEqual(scenario.timer_refunds(site, scene), (5, 0))
            self.assertEqual(site.close(meeting_id=scene.meeting), signed)

    def test_reference_validation(self):
        with Harness() as site:
            scene = scenario.prepare(site, 'checks')
            actual_b = site.call('timer', '/internal/actual',
                                 receipt_id=scene.request['to_receipt'])['actual']
            site.claim(actual_b, 'taken', 0, 2)
            cases = [
                ({'from_claim': 'missing'}, 404),
                ({'to_receipt': scene.actual_a['receipt_id']}, 409),
                ({'to_claim': 'taken'}, 409),
            ]
            for change, status in cases:
                with self.subTest(change=change):
                    with self.assertRaises(ApiError) as error:
                        site.call('ruling', '/ruling_correction', {**scene.request, **change})
                    self.assertEqual(error.exception.status, status)
            with self.assertRaises(ApiError) as invalid:
                site.call('ruling', '/ruling_correction', {**scene.request, 'start': 3, 'end': 3})
            self.assertEqual((invalid.exception.status, invalid.exception.code),
                             (400, 'invalid_interval'))
            self.assertEqual(scenario.claim_status(scenario.ruling_states(site, scene)[1]),
                             {'taken': 'active'})

    def test_target_claim_used_independently_while_held(self):
        with Harness() as site:
            scene = scenario.prepare(site, 'taken')
            sc_b = site.call('timer', '/internal/actual',
                             receipt_id=scene.request['to_receipt'])['actual']
            with ThreadPoolExecutor(max_workers=1) as executor:
                with site.relay.intercept('POST', '/internal/correction', 'hold') as held:
                    future = executor.submit(scenario.submit, site, scene)
                    self.assertTrue(held.entered.wait(3))
                    site.claim(sc_b, 'corrected', 1, 2)
                    held.release.set()
                    result = future.result(timeout=12)
            self.assertEqual((result['status'], result['reason']), ('rejected', 'claim_id_used'))
            self.assertEqual(scenario.claim_status(scenario.ruling_states(site, scene)[1]),
                             {'corrected': 'active'})
            self.assertEqual(scenario.timer_refunds(site, scene), (5, 1))

    def test_independent_claim_on_target_folds_into_basis(self):
        with Harness() as site:
            scene = scenario.prepare(site, 'fold')
            scenario.add_overlap(site, scene)
            sc_b = site.call('timer', '/internal/actual',
                             receipt_id=scene.request['to_receipt'])['actual']
            with ThreadPoolExecutor(max_workers=1) as executor:
                with site.relay.intercept('POST', '/internal/correction', 'hold') as held:
                    future = executor.submit(scenario.submit, site, scene)
                    self.assertTrue(held.entered.wait(3))
                    added = site.claim(sc_b, 'pre', 3, 5)
                    self.assertEqual((added['status'], added['refund_seconds']), ('active', 2))
                    held.release.set()
                    result = future.result(timeout=12)
            self.assertEqual(result['status'], 'applied')
            self.assertEqual(result['from']['refund_seconds'], 4)
            self.assertEqual(result['to']['refund_seconds'], 5)
            self.assertEqual(scenario.timer_refunds(site, scene), (4, 5))
            self.assertEqual(scenario.claim_status(scenario.ruling_states(site, scene)[1]),
                             {'corrected': 'active', 'pre': 'active'})

    def test_new_claim_can_be_withdrawn_and_excerpt_resumes(self):
        with Harness() as site:
            scene = scenario.prepare(site, 'after')
            scenario.add_overlap(site, scene)
            result = scenario.submit(site, scene)
            self.assertEqual(result['status'], 'applied')
            withdrawn = site.withdraw(scene.b, 'corrected', 'W2')
            self.assertEqual((withdrawn['status'], withdrawn['refund_seconds']), ('withdrawn', 0))
            self.assertEqual(scenario.timer_refunds(site, scene), (4, 0))
            site.extra(scene.a, 'EA', 'advance', 3)
            signed = site.close(meeting_id=scene.meeting)
            self.assertEqual(signed['status'], 'published')
            excerpt = signed['excerpt']
            self.assertEqual(scenario.claim_status(excerpt['rounds'][0]['ruling']),
                             {'keep': 'active', 'mistake': 'withdrawn', 'overlap': 'active'})
            self.assertEqual(scenario.claim_status(excerpt['rounds'][1]['ruling']),
                             {'corrected': 'withdrawn'})
            site.reopen()
            self.assertEqual(site.call('timer', '/review_lookup', meeting_id=scene.meeting,
                                       excerpt_id=excerpt['excerpt_id']), excerpt)
            self.assertEqual(scenario.submit(site, scene), result)
            self.assertEqual(scenario.lookup(site, scene), result)
            with self.assertRaises(ApiError) as reused:
                site.claim(excerpt['rounds'][1]['actual'], 'corrected', 0, 3)
            self.assertEqual((reused.exception.status, reused.exception.code), (409, 'claim_id_used'))

    @staticmethod
    def _execute(path, sql):
        conn = sqlite3.connect(path, timeout=5, isolation_level=None)
        try:
            conn.executescript(sql)
        finally:
            conn.close()
