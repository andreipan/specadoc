"""Plan check: implementers of a listed interface must be in some task's Files (eb32973d: 6 of 10 amends)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/specadoc/scripts"))
import validate_change  # noqa: E402
from specadoc_config import validate_config  # noqa: E402

CONFIG = {"declares": r"^\s*(?:interface|abstract\s+class)\s+(\w+)",
          "uses": r"\b(?:implements|extends)\b[^{;]*\b{name}\b", "paths": ["src", "tests"], "glob": "*.php"}


class ImplementersTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name)
        for path, text in {
            "src/Contracts/Clients.php": "<?php\ninterface Clients\n{\n}\n",
            "src/Http/HttpClients.php": "<?php\nfinal class HttpClients implements Clients\n{\n}\n",
            "tests/Doubles/RecordingClients.php": "<?php\nfinal class RecordingClients implements \\App\\Clients {}\n",
            "tests/Other/ClientsFactoryDouble.php": "<?php\nclass X implements ClientsFactory {}\n",
            "vendor/pkg/Clients.php": "<?php\nclass V implements Clients {}\n",
        }.items():
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(text)
        (self.repo / "plan.md").write_text("")

    def tearDown(self):
        self.temp.cleanup()

    def messages(self, files: str, extra: str = "", config: dict | None = CONFIG) -> list[str]:
        if config is not None:
            (self.repo / ".specadoc.json").write_text(json.dumps({"implementers": config}))
        path = self.repo / "plan.md"
        path.write_text(f"# Plan\n\n## Tasks\n\n### T1 Change Clients\n- **Files:** {files}\n{extra}"
                        "\n### T2 Other\n- **Files:** `src/Http/HttpClients.php`\n")
        plan = validate_change.Document(path, "plan.md")
        return [v.message for v in validate_change.implementer_violations(plan, self.repo)]

    def test_unlisted_test_double_fails(self):
        messages = self.messages("`src/Contracts/Clients.php`")
        self.assertEqual(1, len(messages))
        self.assertIn("T1: Clients", messages[0])
        self.assertIn("tests/Doubles/RecordingClients.php", messages[0])
        self.assertNotIn("HttpClients", messages[0])        # another task's Files covers it
        self.assertNotIn("ClientsFactory", messages[0])     # a longer name is not a match
        self.assertNotIn("vendor", messages[0])

    def test_directory_or_listed_file_covers_it(self):
        self.assertEqual([], self.messages("`src/Contracts/Clients.php`, `tests/Doubles/`"))
        self.assertEqual([], self.messages("`src/Contracts/Clients.php`, `tests/Doubles/RecordingClients.php`"))

    def test_stated_reason_exempts_the_task(self):
        self.assertEqual([], self.messages("`src/Contracts/Clients.php`",
                                           "- **Implementers:** docblock only; no signature changes\n"))

    def test_off_without_configuration(self):
        self.assertEqual([], self.messages("`src/Contracts/Clients.php`", config=None))

    def test_config_is_validated(self):
        validate_config({"implementers": CONFIG})
        for broken in ({**CONFIG, "uses": "implements"}, {**CONFIG, "declares": "interface"},
                       {k: v for k, v in CONFIG.items() if k != "glob"}, {**CONFIG, "paths": []}):
            with self.assertRaises(ValueError):
                validate_config({"implementers": broken})


if __name__ == "__main__":
    unittest.main()
