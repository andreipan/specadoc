"""Accept and amend gates: skipped tests are not a pass (8.3a), an amendment reaches the brief (8.3)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

import test_apply_reliability as reliability

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/specadoc/scripts"))
from specadoc_step import skipped_count  # noqa: E402


class SkippedCountTest(unittest.TestCase):
    def test_runner_summaries(self):
        self.assertEqual(3, skipped_count("OK, but there were issues!\nTests: 9, Assertions: 9, Skipped: 3."))
        self.assertEqual(1, skipped_count("OK, but some tests were skipped!\nTests: 4, Assertions: 4"))
        self.assertEqual(24, skipped_count("Tests:    24 skipped, 275 passed (900 assertions)"))
        self.assertEqual(2, skipped_count("==== 10 passed, 2 skipped in 0.12s ===="))
        self.assertEqual(0, skipped_count("OK (9 tests, 9 assertions)"))
        self.assertEqual(0, skipped_count("==== 10 passed, 0 skipped ===="))


class SkippedAcceptTest(unittest.TestCase):
    setUp = reliability.ApplyReliabilityTest.setUp
    tearDown = reliability.ApplyReliabilityTest.tearDown
    run_step = reliability.ApplyReliabilityTest.run_step
    report = reliability.ApplyReliabilityTest.report

    def reported(self, output: str):
        self.repo.joinpath('check_label.py').write_text(f'print({output!r})\n')
        result = self.run_step('dispatch', 'demo', 'T1')
        self.assertEqual(0, result.returncode, result.stdout)
        self.report()

    def test_skipped_tests_fail_acceptance(self):
        self.reported('Tests: 9, Assertions: 9, Skipped: 2.')
        result = self.run_step('accept', 'demo', 'T1')
        self.assertEqual(1, result.returncode, result.stdout)
        self.assertIn('skipped 2 test(s)', result.stdout)
        self.assertIn('--skipped-ok', result.stdout)

    def test_named_reason_accepts_and_is_recorded(self):
        self.reported('Tests: 9, Assertions: 9, Skipped: 2.')
        result = self.run_step('accept', 'demo', 'T1', '--skipped-ok',
                               'Live API tests need production credentials; D12 keeps them out of CI')
        self.assertEqual(0, result.returncode, result.stdout)
        self.assertIn('2 skipped test(s) allowed', result.stdout)
        record = json.loads(self.change.joinpath('runs/T1-baseline.json').read_text())
        self.assertIn('production credentials', record['skipped_ok'])

    def test_placeholder_reason_is_refused(self):
        self.reported('Tests: 9, Assertions: 9, Skipped: 2.')
        result = self.run_step('accept', 'demo', 'T1', '--skipped-ok', 'TBD')
        self.assertNotEqual(0, result.returncode)

    def test_run_without_skips_accepts(self):
        self.reported('OK (9 tests, 9 assertions)')
        result = self.run_step('accept', 'demo', 'T1')
        self.assertEqual(0, result.returncode, result.stdout)


class AmendBriefTest(unittest.TestCase):
    setUp = reliability.ApplyReliabilityTest.setUp
    tearDown = reliability.ApplyReliabilityTest.tearDown
    run_step = reliability.ApplyReliabilityTest.run_step

    def test_amend_regenerates_the_brief(self):
        result = self.run_step('dispatch', 'demo', 'T1')
        self.assertEqual(0, result.returncode, result.stdout)
        result = self.run_step('amend', 'demo', 'T1', '--allow', 'tests/doubles/fake_label.py',
                               '--reason', 'The label double implements the changed interface')
        self.assertEqual(0, result.returncode, result.stdout)
        self.assertIn('brief regenerated', result.stdout)
        self.assertIn('tests/doubles/fake_label.py', self.change.joinpath('runs/T1-brief.md').read_text())


class ContextBoundaryTest(unittest.TestCase):
    """8.3: controllers saw the boundary advice at 120k/160k and went on to 185-222k."""
    setUp = reliability.ApplyReliabilityTest.setUp
    tearDown = reliability.ApplyReliabilityTest.tearDown
    run_step = reliability.ApplyReliabilityTest.run_step

    def test_first_dispatch_stops_at_the_phase_boundary_unless_a_reason_is_given(self):
        refused = self.run_step('dispatch', 'demo', 'T1', '--context-tokens', '125000')
        self.assertEqual(2, refused.returncode, refused.stdout)
        self.assertIn('handoff demo --file -', refused.stdout)
        self.assertEqual(2, self.run_step('dispatch', 'demo', 'T1', '--context-tokens', '125000',
                                          '--past-boundary', 'TBD').returncode)
        allowed = self.run_step('dispatch', 'demo', 'T1', '--context-tokens', '125000', '--past-boundary',
                                'single-task change; the fresh session would reread more than is left')
        self.assertEqual(0, allowed.returncode, allowed.stdout)
        self.assertIn('past the phase_boundary', allowed.stdout)
        self.assertEqual(0, self.run_step('dispatch', 'demo', 'T1', '--context-tokens', '119000').returncode)

    def test_pre_review_stops_at_the_review_boundary(self):
        refused = self.run_step('pre-review', 'demo', '--context-tokens', '165000')
        self.assertEqual(2, refused.returncode, refused.stdout)
        self.assertIn('review_boundary 160k', refused.stdout)
        dry = self.run_step('pre-review', 'demo', '--dry-run', '--context-tokens', '165000')
        self.assertNotIn('review_boundary', dry.stdout)


if __name__ == '__main__':
    unittest.main()
