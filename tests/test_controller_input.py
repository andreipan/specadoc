import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]/"skills/orchestrator/scripts"))
from controller import transition, prepare


class ControllerInputTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "coordination.md"
        self.log.write_text("### D1 — mandate [by user]\n- scope\n### D2 — 1.2 start\n- decided\n"
                            "### D3 — 1.20 start\n- unrelated\n")

    def test_context_at_entry(self):
        for size in (50000, 110000, 149999):
            self.assertEqual("continue", transition(self.log, size)["action"])
        self.assertEqual("continue", transition(self.log, 207000, True)["action"])
        for size in (150000, 207000):
            result = transition(self.log, size, False, "ctl", "clean", "go")
            self.assertEqual("successor", result["action"])
            self.assertIn("mandate", result["brief"])

    def test_step_decisions(self):
        (self.root/"brief.md").touch()
        data = prepare(self.log, "1.2", "demo", "D1", [], ["1.1"], self.log, [], self.log, "report")
        self.assertEqual(["D1", "D2"], list(data["decisions"]))
        self.assertIsNone(data["research"])
