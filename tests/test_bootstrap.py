import json
import unittest

import test_apply_reliability as reliability


class BootstrapTest(unittest.TestCase):
    setUp = reliability.ApplyReliabilityTest.setUp
    tearDown = reliability.ApplyReliabilityTest.tearDown
    run_step = reliability.ApplyReliabilityTest.run_step

    def test_only_applicable_material(self):
        data = json.loads(self.run_step("bootstrap", "demo", "--phase", "apply").stdout)
        self.assertIn("Use ready", str(data["sections"]))
        self.assertNotIn("Expected RED", str(data["sections"]))
        self.assertIn("apply.md", str(data["required_in_full"]))
        self.assertFalse((self.change/"runs").exists())

    def test_new_change(self):
        result = self.run_step("bootstrap", "new", "--phase", "propose")
        self.assertEqual("explore", json.loads(result.stdout)["next"]["kind"])
        self.assertNotEqual(0, self.run_step("bootstrap", "new", "--phase", "apply").returncode)
