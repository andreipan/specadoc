"""Record one step's host observations and update its local report without a model call."""
import argparse
import fcntl
import json
from pathlib import Path
import time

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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("kind", choices=KINDS)
    parser.add_argument("--key")
    args = parser.parse_args()
    try:
        print(record(args.events, args.kind, args.key))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
