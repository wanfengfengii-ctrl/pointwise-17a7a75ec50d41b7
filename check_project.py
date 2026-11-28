"""Run this project's full unittest suite and the correction scenarios.

The unittest discovery covers the complete original regression; the correction
scenarios exercise the two-seat transfer end to end over loopback HTTP.
Business assertion failures make the entry point exit non-zero.
"""
import sys
import unittest

import correction_scenario


def main():
    suite = unittest.defaultTestLoader.discover('tests', top_level_dir='.')
    if suite.countTestCases():
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    else:
        print('No tests discovered in tests/', file=sys.stderr)
        result = unittest.TestResult()
    for status, failed_cases in (
        ('FAIL', (test for test, _ in result.failures)),
        ('ERROR', (test for test, _ in result.errors)),
        ('UNEXPECTED_SUCCESS', result.unexpectedSuccesses),
    ):
        for test in failed_cases:
            print(f'{status} {test.id()}')
    successful = result.testsRun > 0 and result.wasSuccessful()
    print(f'TEST SUMMARY total={result.testsRun} failures={len(result.failures)} '
          f'errors={len(result.errors)} skipped={len(result.skipped)} '
          f'expected_failures={len(result.expectedFailures)} '
          f'unexpected_successes={len(result.unexpectedSuccesses)} '
          f'result={"PASS" if successful else "FAIL"}')
    if not successful:
        return 1
    try:
        correction_scenario.preflight()
        correction_scenario.basic()
        with correction_scenario.Harness() as site:
            correction_scenario.held_delivery(site, '/internal/correction')
            correction_scenario.lost_reply(site, '/internal/correction')
    except AssertionError as exc:
        print(f'CORRECTION FAIL {exc}', file=sys.stderr)
        return 1
    print('CORRECTION SUMMARY result=PASS')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
