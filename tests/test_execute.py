import json
import os
import unittest
from unittest.mock import patch

import test_apply_reliability as reliability
from test_run_role import FAKE_CODEX


class ExecuteTest(unittest.TestCase):
    tearDown = reliability.ApplyReliabilityTest.tearDown
    run_step = reliability.ApplyReliabilityTest.run_step

    def setUp(self):
        reliability.ApplyReliabilityTest.setUp(self)
        self.plan.write_text(self.plan.read_text().replace("worker claude/test/low", "worker codex/test/low")
                             .replace("[x] Complete", "[ ] Complete", 1))
        (self.repo/".specadoc.json").write_text('{"version":1,"roles":{"worker":{"runtime":"codex"}}}')
        role = self.repo/".codex/agents/worker.toml"
        role.parent.mkdir(parents=True)
        role.write_text('model="test"\nmodel_reasoning_effort="low"')
        self.fake = self.repo/"codex"
        self.fake.write_text(FAKE_CODEX.replace('cat > prompt.seen', 'cat > /dev/null; echo start >> "$CODEX_HOME/count"'))
        self.fake.chmod(0o755)
        self.result = dict(status="DONE", summary="label", files_changed=["label.py"], tests=dict(red="failed",
                           green="passed"), concerns=[], report="docs/specadoc/demo/runs/T1-report.md")

    def execute(self, *args):
        with patch.dict(os.environ, PATH=str(self.repo)+os.pathsep+os.environ["PATH"],
                        CODEX_HOME=str(self.repo), FAKE_RESULT=json.dumps(self.result)):
            return self.run_step("execute","demo","T1","--controller-runtime","claude",*args)

    def test_resume_and_no_accept(self):
        self.execute("--timeout","0")
        for _ in range(2):
            run = self.execute()
            self.assertEqual(0,run.returncode,run.stdout+run.stderr)
            self.assertEqual("DONE",json.loads(run.stdout)["status"])
        self.assertEqual("start\n",(self.repo/"count").read_text())
        self.assertIn("[ ] Complete",self.plan.read_text())

    def test_binding_drift_and_context_block(self):
        self.assertNotEqual(0,self.execute("--context-tokens","300000").returncode)
        self.plan.write_text(self.plan.read_text().replace("codex/test","codex/other"))
        self.assertNotEqual(0,self.execute().returncode)
        self.assertFalse((self.repo/"count").exists())

    def test_needs_decision(self):
        self.result["status"] = "NEEDS_CONTEXT"
        run = self.execute()
        self.assertNotEqual(0,run.returncode)
        self.assertEqual("NEEDS_CONTEXT",json.loads(run.stdout)["status"])

    def test_resume_custom_name_and_output_directory(self):
        (self.repo/".gitignore").write_text("count\n")
        import subprocess
        import sys
        from test_specadoc_step import SCRIPTS
        self.assertEqual(0, self.run_step("dispatch","demo","T1","--controller-runtime","claude").returncode)
        with patch.dict(os.environ, PATH=str(self.repo)+os.pathsep+os.environ["PATH"],
                        CODEX_HOME=str(self.repo), FAKE_RESULT=json.dumps(self.result)):
            started = subprocess.run([sys.executable,str(SCRIPTS/"run_role.py"),"start",
                "--role","worker","--controller-runtime","claude","--name","manual",
                "--out-dir",str(self.change/"runs/custom"),
                "--prompt-file",str(self.change/"runs/T1-brief.md")],cwd=self.repo,capture_output=True)
            self.assertEqual(0,started.returncode,started.stderr)
        run = self.execute()
        self.assertEqual(0,run.returncode,run.stdout)
        self.assertEqual("start\n",(self.repo/"count").read_text())
        self.assertIn("manual.worker.run.json", json.loads(run.stdout)["run"])
