"""Record one step's host observations and update its local report without a model call."""
import argparse
import contextlib
import io
import fcntl
import json
from pathlib import Path
import time
import sys

KINDS = ("start", "message", "timeout", "handoff", "review", "rework", "accepted")


def record(path, kind, key=None):
    if kind == "message" and not key:
        raise ValueError("use a checkpoint or host state-change id")
    with path.open("a+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        rows = [json.loads(line) for line in stream]
        duplicate = key and any(r["key"] == key and r["kind"] == kind for r in rows)
        if duplicate and kind != "message":
            return "duplicate"
        if duplicate:
            kind = "redundant"
        if kind in ("start", "accepted") and any(r["kind"] == kind for r in rows):
            return "duplicate"
        if kind != "start" and not rows:
            raise ValueError("record start first")
        row = dict(kind=kind, key=key, time=time.time())
        stream.write(json.dumps(row) + "\n")
        stream.flush()
        rows.append(row)
        counts = {name: sum(r["kind"] == name for r in rows) for name in (*KINDS, "redundant")}
        end = next((r["time"] for r in rows if r["kind"] == "accepted"), None)
        summary = dict(events=counts, wall_seconds=end-rows[0]["time"] if end else None)
        path.with_suffix(".summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        return kind


def host_activity(path, terminal, start, end):
    """Count host transitions separately. Repeated status lines are not model wakes."""
    last = None
    changes = duplicates = errors = 0
    with path.open() as stream:
        for line in stream:
            event = json.loads(line)
            data = event.get("params", {})
            if data.get("terminal") != terminal or data.get("type") != "status":
                continue
            if not start <= event.get("at_ms", 0) / 1000 <= end:
                continue
            state = (data.get("data", {}).get("status") or {}).get("state")
            if state == last:
                duplicates += 1
                continue
            changes += 1
            errors += int(state in ("error", "blocked"))
            last = state
    return dict(transitions=changes, repeated_status=duplicates, blocked_or_error=errors)


def step_report(events, change, sessions, transcripts, terminal=None):
    """Build the whole-step report before the change directory is archived."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "specadoc/scripts"))
    import collect_tokens as counters
    from design_gate import round_state
    from validate_change import Document
    runs = change / "runs"
    ledger = runs / counters.SESSION_LEDGER
    if ledger.exists():
        transcripts = [*transcripts, *(Path(r["transcript"]) for r in json.loads(ledger.read_text()).get("claude", []))]
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    start = rows[0]["time"]
    end = next(row["time"] for row in rows if row["kind"] == "accepted")
    window = counters.event_window(events)
    native = counters.collect_claude(transcripts, {p: window for p in transcripts})
    missing_sessions = False
    if sessions:
        if counters.OPENCODE_DB.is_file():
            with contextlib.redirect_stderr(io.StringIO()) as diagnostics:
                observed = counters.collect_opencode(str(Path.cwd()), counters.OPENCODE_DB, sessions, window)
            native += observed
            missing_sessions = bool(diagnostics.getvalue())
            if missing_sessions:
                sys.stderr.write(diagnostics.getvalue())
        else:
            missing_sessions = True
    records = set(runs.glob("*.worker.run.json"))
    for claim in runs.glob("*.worker.claim"):
        records.add(Path(json.loads(claim.read_text())["record"]))
    external = counters.collect_external_runs(sorted(records))
    report = counters.metrics(counters.merge_runs(native, external), events)
    report["change"] = change.name
    report["incomplete"] = (missing_sessions or not native or len(external) < len({r.resolve() for r in records})
                            or any(not p.is_file() for p in transcripts))
    if (change / "plan.md").exists():
        plan = Document(change / "plan.md", "plan.md")
        report["rounds"] = dict(design=len(round_state(change)["rounds"]),
                                code=len(plan.blocks("Review result", "G")))
        report["reopened_tasks"] = sum(len(json.loads(p.read_text()).get("attempts", []))
                                       for p in runs.glob("T*-baseline.json"))
    if terminal:
        report["host"] = host_activity(events.with_name("hc-events.jsonl"), terminal, start, end)
    events.with_suffix(".metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("kind", choices=KINDS)
    parser.add_argument("--key")
    parser.add_argument("--change", type=Path, help="active change directory, before archival")
    parser.add_argument("--session", action="append", default=[], help="dedicated OpenCode root")
    parser.add_argument("--transcript", type=Path, action="append", default=[], help="additional Claude root")
    parser.add_argument("--terminal", help="controller address in the adjacent host event log")
    args = parser.parse_args()
    try:
        print(record(args.events, args.kind, args.key))
        if args.kind == "accepted" and args.change:
            step_report(args.events, args.change, args.session, args.transcript, args.terminal)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
