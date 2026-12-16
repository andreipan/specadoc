import json
import tempfile
import unittest
from pathlib import Path

from test_collect_tokens import load_module


class MetricsTest(unittest.TestCase):
    def test_streamed_reads_and_bootstrap(self):
        collect = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'controller.jsonl'
            rows = []
            for i, name in enumerate(['Read', 'Read', 'Agent', 'Read']):
                rows.append(dict(type='assistant', requestId=str(i), message=dict(
                    usage=dict(input_tokens=10), content=[dict(type='tool_use', id=str(i),
                    name=name, input=dict(file_path='x', subagent_type='scout'))])))
                rows.append(dict(type='user', message=dict(content=[dict(type='tool_result',
                    tool_use_id=str(i), content='abc' if i < 3 else 'changed')])))
            path.write_text(''.join(json.dumps(r)+'\n' for r in rows))
            run, = collect.collect_claude([path])
            self.assertEqual((3, 1, 16), (run.bootstrap_requests, run.repeated_reads, run.tool_result_bytes))

    def test_worker_session_owned_once(self):
        c = load_module()
        db = c.Execution('opencode', 'ses_1')
        ext = c.Execution('opencode', 'external:log', parent='external')
        ext.session_id = 'ses_1'
        self.assertEqual([ext], c.merge_runs([db], [ext, ext]))

    def test_explicit_transcripts_respect_step_window(self):
        from datetime import datetime, timezone
        from types import SimpleNamespace
        collect = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            transcript, events = root/"shared.jsonl", root/"step.jsonl"
            def line(record):
                return json.dumps(record) + "\n"
            transcript.write_text("".join(line(dict(type="assistant", requestId=str(t),
                timestamp=datetime.fromtimestamp(t, timezone.utc).isoformat(),
                message=dict(usage=dict(input_tokens=t)))) for t in (1, 2, 3)))
            events.write_text(line(dict(kind="start",time=2))+line(dict(kind="accepted",time=3)))
            run, = collect._collect(SimpleNamespace(harness="claude", sources=[str(transcript)],
                                                    external_run=[], events=events))
            self.assertEqual(2,run.unique)
