import json
import subprocess
import sys
import unittest

import test_apply_reliability as reliability
from test_specadoc_step import SCRIPTS, SPEC

sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parents[1] / "orchestrator/scripts"))
import review_snapshot
import coordination_log


class CheckpointTest(unittest.TestCase):
    setUp = reliability.ApplyReliabilityTest.setUp
    tearDown = reliability.ApplyReliabilityTest.tearDown
    run_step = reliability.ApplyReliabilityTest.run_step

    def test_external_decision_and_missing_internal_reference(self):
        for text, expected in [("R21 of the decisions", True), ("see R21", False)]:
            (self.change/"spec.md").write_text(SPEC.replace("equal ready.", f"equal ready ({text})."))
            result = self.run_step("preflight", "demo", "T1")
            self.assertEqual(expected, result.returncode == 0, result.stdout)

    def test_deletion_is_exact_and_directional(self):
        old = {f"x{i}.py": "original" for i in range(13)}
        scope = ["!" + path for path in old]
        check = review_snapshot.scope_violations
        self.assertEqual([], check(old, {}, scope, "docs"))
        for a,b in [({}, old), (old, {"x0.py":"new"}), ({"other":"old"}, {})]:
            self.assertTrue(check(a,b,scope,"docs"))
        self.assertFalse(review_snapshot.attribute_violations(
            [dict(path="x0.py", change="removed", reason="outside the task's Files")],
            {"T2":(scope, [])})[0])

    def test_approval_builds_all_briefs_before_writing(self):
        (self.change/"spec.md").write_text(SPEC.replace("equal ready.", "equal ready (R21)."))
        preview = subprocess.run([sys.executable, str(SCRIPTS/"task_brief.py"), "demo", "check-all"],
                                 cwd=self.repo, capture_output=True, text=True)
        self.assertIn("T3", preview.stdout)
        self.assertNotEqual(0, preview.returncode)
        before = self.plan.read_bytes()
        result = self.run_step("approve", "demo", "--by", "user", "--source", "Go ahead")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("T3", result.stdout)
        self.assertEqual(before, self.plan.read_bytes())

    def test_blocked_dispatch_revokes_previous_worker_prompt(self):
        self.assertEqual(0, self.run_step("dispatch", "demo", "T1").returncode)
        self.assertNotEqual(0, self.run_step("dispatch", "demo", "T1", "--context-tokens", "300000").returncode)
        result = subprocess.run([sys.executable, str(SCRIPTS/"run_role.py"), "start", "--dry-run",
                                 "--prompt-file", str(self.change/"runs/T1-brief.md"), "--name", "T1",
                                 "--role", "worker", "--runtime", "codex", "--model", "test"],
                                cwd=self.repo, capture_output=True)
        self.assertNotEqual(0, result.returncode)

    def test_finished_reviewer_never_receives_checkpoint(self):
        log = self.repo / "coordination.md"
        for n in (76, 77):
            key = f"controller+slug+phase-{n}"
            with log.open("a") as out:
                print(f"### D{n} — approval [by orchestrator]\n- Checkpoint {key}. Go", file=out)
            decision = coordination_log.receive(log, key, "controller")
            self.assertEqual(decision["id"], f"D{n}")
            with self.assertRaises(ValueError):
                coordination_log.receive(log, key, "reviewer")
            self.assertTrue(coordination_log.ack(log, key, "controller", decision["digest"]))
            self.assertFalse(coordination_log.ack(log, key, "controller", decision["digest"]))
            self.assertTrue(coordination_log.receive(log, key, "controller")["acknowledged"])

    def test_receipt_requires_complete_key(self):
        log = self.repo / "coordination.md"
        log.write_text("### D76 — approval\n- Checkpoint ctl+slug+plan.r2. Go\n")
        self.assertIsNone(coordination_log.receive(log, "ctl+slug+plan", "ctl"))
        self.assertIsNotNone(coordination_log.receive(log, "ctl+slug+plan.r2", "ctl"))
