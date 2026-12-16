#!/usr/bin/env python3
"""Write a self-contained brief for one delegated plan task.

The brief carries exactly what a worker on any runtime needs: the task block
from plan.md verbatim, the spec requirements it names, the acceptance
scenarios that cover them (from spec.md's Requirement coverage table), the
spec's Constraints, and the handoff contract (report path, result schema,
scope rules). It is written to `<root>/<slug>/runs/T<n>-brief.md`, so the
dispatch prompt only needs that path and the run survives a context reset.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from specadoc_root import ensure_runs, legacy_warning, resolve_root  # noqa: E402
from validate_change import Document, ids_in, task_fields  # noqa: E402

RUNS_DIR = "runs"
SCHEMA = Path(__file__).resolve().parent.parent / "assets" / "worker-result.schema.json"


class BriefError(RuntimeError):
    pass



def optional(value: str | None) -> str | None:
    """An optional field left at its template default (`None; ...`) is absent."""
    if not value or re.match(r"(?:none|n/a|-)\b", value.strip(), re.I):
        return None
    return value

def _block(document: Document, section: str, prefix: str, identifier: str) -> list[str]:
    for found, start, end in document.blocks(section, prefix):
        if found == identifier:
            return document.lines[start:end]
    raise BriefError(f"{document.display}: no {identifier} under ## {section}")


def _coverage(spec: Document) -> dict[str, list[str]]:
    table: dict[str, list[str]] = {}
    for _, cells in spec.rows("Requirement coverage"):
        requirement = next(iter(ids_in(cells[0], "R")), None)
        if requirement and len(cells) > 1:
            table[requirement] = ids_in(cells[1], "A")
    return table


LESSONS_FILE = "lessons.md"
LESSONS_LIMIT = 2048


def run_lessons(change: Path) -> list[str]:
    """`runs/lessons.md`: mistakes a worker already fixed in this change, so a later worker
    does not repeat them (4.7: T3 fixed an object-identity assert, T4 wrote it again)."""
    try:
        text = (change / RUNS_DIR / LESSONS_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return []
    if len(text.encode("utf-8")) > LESSONS_LIMIT:
        text = text.encode("utf-8")[:LESSONS_LIMIT].decode("utf-8", "ignore").rsplit("\n", 1)[0]
        text += f"\n(truncated at {LESSONS_LIMIT} bytes; keep {RUNS_DIR}/{LESSONS_FILE} short)"
    return text.splitlines()


def reopen_lines(change: Path, task_id: str) -> list[str]:
    """`## Reopen` for a reopened task: the controller's reason and the previous report. 6.16: the reason
    stayed in the baseline, the worker guessed the fix and the controller corrected it by message."""
    runs = change / RUNS_DIR
    try:
        attempts = json.loads((runs / f"{task_id}-baseline.json").read_text(encoding="utf-8")).get("attempts") or []
    except (OSError, ValueError, AttributeError):
        return []
    last = attempts[-1] if attempts and isinstance(attempts[-1], dict) else {}
    reason = str(last.get("reopen_reason") or "").strip()
    if not reason:
        return []
    lines = [f"## Reopen (attempt {len(attempts) + 1})", "",
             "The controller reopened this task. Fix what the reason names; the earlier attempt's changes are "
             "already in the tree.", "", f"- Reason: {reason}"]
    if last.get("report"):
        lines.append(f"- Previous report: `{runs / str(last['report'])}`")
    return lines + [""]


def build_brief(change: Path, task_id: str) -> str:
    plan_path, spec_path = change / "plan.md", change / "spec.md"
    if not plan_path.is_file() or not spec_path.is_file():
        raise BriefError(f"missing spec.md/plan.md under {change}")
    plan = Document(plan_path, "plan.md")
    spec = Document(spec_path, "spec.md")

    task = _block(plan, "Tasks", "T", task_id)
    start = next(start for found, start, _ in plan.blocks("Tasks", "T") if found == task_id)
    fields = task_fields(plan, start, start + len(task))
    requirements = ids_in(fields.get("Requirements", ""), "R")
    if not requirements:
        raise BriefError(f"{task_id}: Requirements names no requirement")
    # Include explicit transitive references, not the entire specification.
    for requirement in requirements:
        body = "\n".join(_block(spec, "Requirements", "R", requirement))
        # Only an explicitly qualified decision is external. Preserve the original prose.
        local = re.sub(r"\bR\d+\b(?=\s+of\s+(?:the\s+)?decisions\b)", "", body)
        for related in ids_in(local, "R"):
            if related not in requirements:
                requirements.append(related)
    coverage = _coverage(spec)
    scenarios: list[str] = []
    for requirement in requirements:
        for scenario in coverage.get(requirement, []):
            if scenario not in scenarios:
                scenarios.append(scenario)

    runs = change / RUNS_DIR
    lines = [
        f"# Brief: {task_id} of `{change.name}`",
        "",
        "## Task",
        "",
        *task,
        "",
        *reopen_lines(change, task_id),
    ]
    context = []
    for dependency in ids_in(fields.get("Depends on", ""), "T"):
        block = _block(plan, "Tasks", "T", dependency)
        position = next(start for found, start, _ in plan.blocks("Tasks", "T") if found == dependency)
        result = optional(task_fields(plan, position, position + len(block)).get("Accepted result"))
        context.append(f"- {dependency}: {result or 'accepted result not recorded; ask the controller for its current interfaces.'}")
    if not fields.get("Decisions"):
        context.extend(line for _, line in plan.body("Confirmed decisions") if task_id in ids_in(line, "T"))
    if context:
        lines += ["## Accepted dependency context", "", *context, ""]
    lines += [
        "## Contract",
        "",
        "- Work only on this task. Change only paths named in its **Files:** field, plus its **Derived files:** and the lockfile of a manifest in Files.",
        f"- Do not edit `spec.md`, `plan.md`, baseline or other briefs/reports. Only your report and `{runs}/{task_id}-*.log` diagnostics may change under the artifact root.",
        "- Do not commit, push, stash, reset, or switch branches. Do not start other agents.",
        "- Follow the repository agent instructions (for example AGENTS.md or CLAUDE.md) that apply to the files you touch.",
        (f"- Approved TDD exception: {fields['TDD exception']}" if optional(fields.get("TDD exception"))
         else "- Test first: write the failing test and run it before any production file exists or changes; that "
              "failing output is RED and goes into `--red`. Then implement and show GREEN. A test first run after "
              "the code is not RED: before you report, break each behaviour once, note the test that fails, "
              "restore the file, and pass `--mutation '<break -> failing test; ...>'`; `report` refuses a report "
              "that admits a late test without it."),
        # 6.13: a worker invented a log text the design fixed and its test asserted the invented text.
        "- A message, error code or log text that spec.md or design.md fixes goes into the code and its test word "
        "for word; never paraphrase it.",
        # 6.14: pint got the file list as one quoted string and rewrote five config files; 6.13: mutants were
        # made by `sed` on production code and restored from a copy in /tmp.
        "- Give a formatter or fixer each changed file as its own argument: never one quoted list, a directory or "
        "the whole tree. For a mutation check, break one behaviour, run the test, restore the file, and confirm "
        "`git diff --stat` matches the state before the break.",
        f"- Finish with `python3 {Path(__file__).with_name('specadoc_step.py').resolve()} report {change.name} {task_id} --status DONE --summary '<delivered behavior and interfaces>' --red '<observed failing test>' --green '<observed passing checks>'` (pass `--root <root>` before `report` for a custom artifact root). Status is DONE, DONE_WITH_CONCERNS (add `--concern '<text>'` per concern), NEEDS_CONTEXT, or BLOCKED; `--body-file <path>` appends longer notes. It records your actual changed paths, writes `{runs / f'{task_id}-report.md'}` with the validated JSON, and prints that JSON: return it unchanged as your result. Never write the result JSON by hand.",
        f"- Only without a shell: write the report yourself and return JSON matching `{SCHEMA.resolve()}`, embedded as the report's last fenced block.",
        "- Run focused task checks; the controller owns the final integration suite. Keep verbose output in a permitted "
        "task log and check the exit code. For a pass, record the command, result and evidence path without reading the "
        "log body. For a failure, read the diagnostic excerpt and keep the path; reuse the saved log for another view.",
        "- Order: finish RED, implement to GREEN, then run the formatter/style fixer once over all your changed files, then the Verification commands. Do not alternate fixer and tests file by file.",
        "- Start with the test exemplar and setup named in Test context. Use the exact Verification commands. "
        "Verification inputs are read-only. Report missing context instead of guessing a formatter or broad test suite.",
        "- Stop at NEEDS_CONTEXT before required wiring, exports or dependent tests outside Files and Derived files; stop at BLOCKED for a new architecture, compatibility or catalog decision, or when requirements conflict. Never weaken, delete or skip a test or assertion to make a check pass (4.11: a worker removed an assertion); a check you cannot satisfy is a BLOCKED report. Show RED without moving, renaming or stubbing production files (4.10: a worker set one aside); a test that fails against the current code is the RED. Check the exit code of every command in a chain. Disclosing a deviation is not approval to make it.",
        # AI Dev Live 2026 (coordinator-mode): deviations kept only for the final report are lost when the
        # worker's own context is compacted.
        f"- When you depart from this brief (another helper, file, name, order or check), record it at once with "
        f"`python3 {Path(__file__).with_name('specadoc_step.py').resolve()} deviation {change.name} {task_id} --text "
        "'<what and why>'`, one entry per departure, before you go on. `report` then needs "
        "`--deviation '<id>: kept|reverted: <why>'` for every entry; a kept one is a concern for the controller.",
        *(["- The real run of this task is External verification, so nothing executes your queries before it: "
           "check every table, column and stored value the test uses against the schema source in Test context "
           "(migrations or a schema dump). Rows the test commits carry a run-unique marker and are deleted by "
           "recorded ids in a finally block, so a failed run leaves no residue. Compare query results by value, "
           "not object identity (database rows are often plain objects), and leave per-request values (ids, "
           "trace ids, timestamps) out of whole-response comparisons (4.7 and 4.8 failed their first real run "
           "on exactly these)."]
          if optional(fields.get("External verification")) else []),
        "",
    ]
    lines += ["## Requirements", ""]
    if lessons := run_lessons(change):
        lines += ["## Lessons from earlier tasks of this change", "", *lessons, ""]
    for requirement in requirements:
        lines += _block(spec, "Requirements", "R", requirement) + [""]
    if scenarios:
        lines += ["## Acceptance scenarios", ""]
        for scenario in scenarios:
            lines += _block(spec, "Acceptance scenarios", "A", scenario) + [""]
    constraints = [line for _, line in spec.body("Constraints")]
    if any(line.strip() for line in constraints):
        lines += ["## Constraints", "", *constraints, ""]
    # Design-gate obligations this task meets (deferred or accepted findings of the design review).
    from design_gate import obligation_lines
    known = obligation_lines(plan)
    named = [known[item] for item in re.findall(r"[A-Z]\d+(?:\.\d+)+", fields.get("Obligations", ""))
             if item in known]
    if named:
        lines += ["## Design obligations", "",
                  "Meet each in this task and test it; the code reviewer checks every one.", "", *named, ""]
    return "\n".join(lines).rstrip() + "\n"


BRIEF_SIZE_WARNING = 16000


def brief_size_warning(brief: str) -> str | None:
    """A long brief is re-read on every worker turn (4.1 T1: 9.4k); name what to shorten in plan.md."""
    size = len(brief.encode("utf-8"))
    if size <= BRIEF_SIZE_WARNING:
        return None
    parts: list[tuple[int, str]] = []
    for chunk in brief.split("\n## ")[1:]:
        title, _, body = chunk.partition("\n")
        parts.append((len(body.encode("utf-8")), title.strip()))
    largest = ", ".join(f"{title} {size_} B" for size_, title in sorted(parts, reverse=True)[:3])
    return (f"brief is {size} bytes (> {BRIEF_SIZE_WARNING}); shorten the task's plan fields or the spec text "
            f"it pulls in. Largest: {largest}")


def brief_errors(change: Path, plan: Document) -> list[str]:
    errors = []
    for task, _, _ in plan.blocks("Tasks", "T"):
        try:
            build_brief(change, task)
        except (OSError, ValueError, RuntimeError) as exc:
            errors.append(f"{task}: {exc}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("change_slug")
    parser.add_argument("task", help="Task id such as T3")
    parser.add_argument("--root", help="Artifact root (default: resolved, see specadoc_root.py)")
    args = parser.parse_args()
    try:
        choice = resolve_root(args.root)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if warning := legacy_warning(choice):
        print(warning, file=sys.stderr)
    change = Path(choice.path) / args.change_slug
    if args.task == "check-all":
        plan = Document(change / "plan.md", "plan.md")
        errors = brief_errors(change, plan)
        print("\n".join(errors) if errors else "all task briefs: PASS")
        return 2 if errors else 0
    try:
        brief = build_brief(change, args.task)
    except BriefError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    target = change / RUNS_DIR / f"{args.task}-brief.md"
    ensure_runs(target.parent)
    target.write_text(brief, encoding="utf-8")
    if warning := brief_size_warning(brief):
        print(f"warning: {warning}", file=sys.stderr)
    print(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
