import json
import unittest

import test_review_state as fixtures


class ReviewPacketTest(unittest.TestCase):
    setUp = fixtures.ReviewStateTest.setUp
    tearDown = fixtures.ReviewStateTest.tearDown
    run_step = fixtures.ReviewStateTest.run_step
    begin = fixtures.ReviewStateTest.begin
    result = fixtures.ReviewStateTest.result

    def test_checkpoint_deduplicates_and_detects_changes(self):
        draft = self.repo / "draft"
        draft.write_text((self.change/"spec.md").read_text() + "\nNext T2")
        result = self.run_step("handoff", "demo", "--file", str(draft))
        self.assertEqual(0, result.returncode, result.stdout)
        self.assertNotIn("SHALL", (self.change/"runs/handoff.md").read_text())
        self.plan.write_text(self.plan.read_text()+"\n")
        data = json.loads(self.run_step("bootstrap", "demo", "--phase", "apply").stdout)
        self.assertEqual(["plan.md"],data["changed_since_checkpoint"])

    def test_bounded_corrections(self):
        self.check_packet(False)

    def test_expanded_scope_requires_full_review(self):
        self.check_packet(True)

    def check_packet(self, expanded):
        self.plan.write_text(self.plan.read_text().replace("- **Test first:", "- **Derived files:** `derived.py`\n- **Test first:", 1)
                             .replace("## Review scope\n", "## Review scope\n- `derived.py`\n"))
        (self.repo/"derived.py").write_text("before")
        import subprocess
        subprocess.run(["git", "add", "label.py", "derived.py", "check_label.py"], cwd=self.repo, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.test",
                        "commit", "-qm", "base"], cwd=self.repo, check=True)
        self.assertEqual(0,self.begin().returncode)
        self.assertEqual(0,self.run_step("review-result","demo","--result-file",self.result()).returncode)
        (self.repo/"derived.py").write_text("after")
        if expanded:
            self.plan.write_text(self.plan.read_text().replace("Replace the return", "Redesign the return"))
        result = self.begin("re-review", "--bounded-fix")
        self.assertEqual(0,result.returncode,result.stdout)
        packet = json.loads((self.change/"runs/G2-review.json").read_text())
        self.assertEqual("full" if expanded else "targeted",packet["scope"], packet)
        self.assertEqual(["R1"], packet["tasks"]["T1"]["requirements"])
