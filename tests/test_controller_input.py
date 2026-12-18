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

    def test_brief_refuses_past_the_handoff_size(self):
        import subprocess
        (self.root/"brief.md").touch()
        script = Path(__file__).parents[1]/"skills/orchestrator/scripts/controller.py"
        args = [sys.executable, str(script), "brief", str(self.log), "1.2", "demo", "--mandate", "D1",
                "--report", "r", "--facts", str(self.log), "--source", str(self.log)]
        refused = subprocess.run(args + ["--context-tokens", "150000"], capture_output=True, text=True)
        self.assertEqual(2, refused.returncode)
        self.assertIn("hand over first", refused.stderr)
        allowed = subprocess.run(args + ["--context-tokens", "149999"], capture_output=True, text=True)
        self.assertEqual(0, allowed.returncode, allowed.stderr)

    def test_brief_names_sections_by_line_range(self):
        (self.root/"brief.md").touch()
        facts = self.root/"known-facts.md"
        facts.write_text("# Known facts\n\n## Identity\n- a\n- b\n\n## Audit\n- c\n```\n## not a heading\n```\n"
                         "### Audit detail\n- d\n## Framework\n- e\n")
        data = prepare(self.log, "1.2", "demo", "D1", [], [], facts, [], self.log, "report",
                       ["Audit", "Identity"])
        self.assertEqual([f"{facts}:7-13", f"{facts}:3-6"], data["known_facts"]["read"])
        self.assertRegex(data["envelope"], r"controllers\.md:\d+-\d+$")
        self.assertRegex(data["checkpoints"], r"controller-brief\.md:\d+-\d+$")
        with self.assertRaises(ValueError):
            prepare(self.log, "1.2", "demo", "D1", [], [], facts, [], self.log, "report", ["Billing"])
        whole = prepare(self.log, "1.2", "demo", "D1", [], [], facts, [], self.log, "report")
        self.assertEqual(str(facts), whole["known_facts"])

    def test_step_decisions(self):
        (self.root/"brief.md").touch()
        data = prepare(self.log, "1.2", "demo", "D1", [], ["1.1"], self.log, [], self.log, "report")
        self.assertEqual(["D1", "D2"], list(data["decisions"]))
        self.assertIsNone(data["research"])

    def test_scout_and_changed_input(self):
        import hashlib
        import json
        from controller import research_input
        source = Path("skills/orchestrator/SKILL.md")
        data = dict(files={str(source):hashlib.sha256(source.read_bytes()).hexdigest()},
                    facts=[dict(claim="rule",source="SKILL.md:1")], dependencies=["1.1"],
                    assumptions=[], questions=[], contracts=[])
        self.assertIn("independent",research_input(self.log)["action"])
        for expected in [[], [str(source)]]:
            self.log.write_text("## Scout evidence\n\x60\x60\x60json\n"+json.dumps(data)+"\n\x60\x60\x60")
            self.assertEqual(expected,research_input(self.log)["changed"])
            data["files"][str(source)] = "old"

    def test_duplicate_wake(self):
        import json
        from step_events import record
        log = self.root/"events.jsonl"
        record(log,"start")
        for _ in range(2):
            record(log,"message","controller+demo+ready")
        record(log,"timeout")
        record(log,"accepted")
        counts = json.loads(log.with_suffix(".summary.json").read_text())["events"]
        self.assertEqual([1,1,1], [counts[k] for k in ("message","redundant","timeout")])

    def test_accepted_step_report(self):
        import json
        from datetime import datetime, timezone
        from step_events import record, step_report
        log = self.root / "step.jsonl"
        record(log, "start")
        record(log, "accepted")
        start = json.loads(log.read_text().splitlines()[0])["time"]
        event = dict(at_ms=start*1000, params=dict(terminal="t1", type="status",
                     data=dict(status=dict(state="blocked"))))
        (self.root/"hc-events.jsonl").write_text((json.dumps(event)+"\n")*2)
        session = self.root/"controller.jsonl"
        session.write_text(json.dumps(dict(type="assistant",timestamp=datetime.fromtimestamp(start, timezone.utc).isoformat(),requestId="1",message=dict(usage=dict(input_tokens=42)))))
        report = step_report(log,self.root,[],[session],"t1")
        self.assertEqual(42,report["environments"]["claude/native"]["unique"])
        self.assertEqual(1,report["host"]["repeated_status"])
        self.assertEqual(1,report["host"]["blocked_or_error"])
        self.assertEqual(0,report["events"]["redundant"])
