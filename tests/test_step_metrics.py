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

    def test_opencode_excludes_a_session_spanning_steps(self):
        import sqlite3
        from datetime import datetime, timezone
        from test_collect_tokens import CollectTokensTest
        collect = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp)/"db"
            fixture = CollectTokensTest()
            fixture.make_db(db, {"session_v2": [fixture.db_row("ses_old"), fixture.db_row("ses_new")]})
            with sqlite3.connect(db) as connection:
                connection.execute("alter table session_v2 add time_updated integer")
                connection.execute("update session_v2 set time_created=1000,time_updated=3000")
                connection.execute("update session_v2 set time_created=2100,time_updated=2200 where id='ses_new'")
                directory, = connection.execute("select directory from session_v2 limit 1").fetchone()
            span = tuple(datetime.fromtimestamp(t, timezone.utc) for t in (2, 4))
            runs = collect.collect_opencode(directory,db,["ses_old","ses_new"],span)
            self.assertEqual(["ses_new"], [run.execution_id for run in runs])
