#!/usr/bin/env python3
"""One call per apply step: run the existing gate scripts and print a compact result.

Each step only composes `review_snapshot.py`, `task_brief.py`, and
`validate_change.py`; their logic and exit codes stay authoritative. The output
is five fields so the controller reads one short block instead of several raw
script outputs:

    checked: <what ran>
    result: PASS | FAIL | BLOCKED
    changed files: <paths or ->
    blocking reason: <reason or ->
    next: <the next allowed step>

Steps:

- `approve <slug> --by user|orchestrator --source '<decision>'` — record plan
  approval and provenance; hashes spec.md/design.md into `runs/approval.json`.
- `preflight <slug> T<n>` — read-only task validation, no Verification execution.
- `dispatch <slug> T<n>` — preflight, task baseline and brief; also supports a
  controller-owned task without launching a worker.
- `manifest <slug> T<n>` — JSON actual changed paths and suggested review bullets.
- `report <slug> T<n> --status … --summary … --red … --green …` — write the task
  report and its schema-valid result JSON from the actual delta.
- `deviation <slug> T<n> --text '<what and why>'` — a worker records a departure
  from its brief as it happens; `report` needs `--deviation '<id>: kept|reverted:
  <why>'` for each, and `accept` refuses an entry recorded after the report.
- `accept <slug> T<n>` — scope check, report validation, exact Verification
  commands, then a second scope check.
  Commands must occupy the entire field, backticked and separated by semicolons.
  Run from the repository root; accept executes shell commands with the
  caller's permissions. Inspect them first and follow host approval rules.
- `external-result <slug> T<n> --outcome PASS|FAIL --evidence '<run>'` — record
  the result of a task's `External verification:`. Its `accept` ends in
  EXTERNAL-PENDING: review may open, `--phase final` requires a PASS.
  `--supersede '<why>'` corrects a recorded result for the same content.
- `refresh <slug> [--controller-path <p> --reason '<finding>']` — re-accept every
  settled task whose evidence went stale, in dependency order, with the same
  report and frozen Verification; controller edits after review are recorded for
  every task first, and all failing tasks are listed at once.
- `design-brief <slug>` / `design-review <slug> --from-agent <id>|--result-file
  <reply>` — the design gate: a fresh independent reviewer checks `## Class
  inventory` before apply; dispatch needs a PASS bound to the current inventory.
- `design-resolve <slug> --file <path|->` — answer each item of a FAIL design round
  (`F1.2: resolved: <where>` or `rejected: <why>`); `design-brief` needs them all.
- `review-result <slug> --from-agent <id>|--result-file <reply>` — settle the
  pending round; a native reviewer's reply is saved verbatim under `runs/`, and
  a stale snapshot is reported with its cause.
- `status <slug> [--json]` — compact task states, latest review and the next allowed
  step; read it instead of plan.md when resuming. `--json` gives a driver `next.kind`.
- `scope <slug>` / `finalize <slug> [--run]` — fill Review scope from the diff; tick
  the proven Final verification boxes; `--run` executes `verification.final`.
- `handoff <slug> --file <path|->` — overwrite `runs/handoff.md` (at most 4 KiB);
  session notes never accumulate in plan.md.
- `wait <slug> T<n>|tidy [--timeout s]` — wait for a new task report of any status
  or for the tidy record (the worker answers asynchronously); prints the next step.
- `tidy <slug> [--record --summary '<...>' | --skip '<reason>']` — one worker
  pass of the tidy companion over Review scope before the first initial review;
  required by pre-review when `.specadoc.json` sets `review.tidy: required`.
- `pre-review <slug>` — the pre-review gate plus the snapshot manifest to record
  in the new `### G<n>` round.

Exit codes: 0 PASS, 1 FAIL (fixable finding), 2 BLOCKED (cannot evaluate).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from specadoc_root import ensure_runs, resolve_root  # noqa: E402
from specadoc_config import normalize_runtime  # noqa: E402
from host_clock import HostClock  # noqa: E402
from validate_change import SETTLED_STATES, TASK_CHECKBOX, Document, external_verification, task_fields, review_policy_hash, latest_review_round, round_is_stale  # noqa: E402
from review_snapshot import CONTRACT_KEY, diff, tree_manifest  # noqa: E402
from task_state import approval_error, digest, readiness, safe_path, save, task_block, timestamp, update_task  # noqa: E402

COMMAND = re.compile(r"`([^`]+)`")
AUTO_EVIDENCE = re.compile(r"`[^`]+` — PASS")
# A placeholder instead of a decision. Words such as "pending" inside a real
# reason ("integration pending user authorization") are allowed.
PLACEHOLDER = re.compile(r"\s*(?:pending|tbd|n/?a|none|todo|-|\?+)?\s*[.!]?\s*", re.I)


def placeholder(text: str | None) -> bool:
    return text is None or bool(PLACEHOLDER.fullmatch(text))
TAIL_LINES = 30
# Characters of a worker summary copied into plan.md's Accepted result.
ACCEPTED_SUMMARY_LIMIT = 400
# Controller context at which dispatch stops for a session boundary.
CONTEXT_GUARD = 200_000
# Context at a phase boundary from which a fresh session pays back before the next
# phase that dispatches workers (model-routing.md -> Session boundaries).
PHASE_BOUNDARY_CONTEXT = 120_000
# A review round plus MINOR fixes took about 40k in 4.1; above this, hand off before the review.
REVIEW_HANDOFF_CONTEXT = 160_000
# 7.1-8.2: controllers ran to 373k without compaction and a fresh one needs 60-100k before its first step,
# so the numbers depend on the model; `.specadoc.json` `context` may set each of them.
CONTEXT_KEYS = {"phase_boundary": PHASE_BOUNDARY_CONTEXT, "review_boundary": REVIEW_HANDOFF_CONTEXT,
                "dispatch_guard": CONTEXT_GUARD}


def context_limits() -> dict[str, int]:
    """Context boundaries in tokens: the defaults, or the project's `.specadoc.json` `context` values."""
    from specadoc_config import load_config
    configured = load_config(Path.cwd()).get("context") or {}
    return {key: int(configured.get(key, default)) for key, default in CONTEXT_KEYS.items()}


def boundary_refusal(slug: str, key: str, context_tokens: int | None, context_source: str,
                     past_boundary: str | None, what: str) -> tuple[int | None, list[str]]:
    """BLOCKED at a session boundary unless `--past-boundary` names why this step stays in this session.

    8.3: controllers saw the `status` advice at 120k/160k and went on to 185-222k. A model of 30 sessions
    (context >150k) put a fresh session at the boundary at about 10% cheaper than running on; a
    compaction kept 60-75k and saved nothing. Returns (exit code or None, checked lines)."""
    limit = context_limits()[key]
    if context_tokens is None or context_tokens < limit:
        return None, []
    if past_boundary is not None:
        if placeholder(past_boundary):
            raise ValueError("--past-boundary must name why this step stays in this session")
        return None, [f"past the {key} ({context_tokens} >= {limit}): {past_boundary}"]
    return emit([f"context budget ({context_source})"], "BLOCKED", [],
                f"controller context is {context_tokens} tokens, at least the {key} {limit // 1000}k; {what}",
                f"write the handoff (specadoc_step.py handoff {slug} --file -) and continue in a fresh session from "
                f"specadoc_step.py status {slug}; to stay, rerun with --past-boundary '<why>'"), []


def run_script(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / script), *args],
        capture_output=True,
        text=True,
    )


def tail(text: str) -> str:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return "\n".join(lines[-TAIL_LINES:])[-6000:]


def emit(checked: list[str], result: str, changed: list[str], reason: str, next_step: str, detail: str = "") -> int:
    print(f"checked: {'; '.join(checked)}")
    print(f"result: {result}")
    print(f"changed files: {', '.join(changed) if changed else '-'}")
    print(f"blocking reason: {' '.join(reason.split()) or '-'}")
    print(f"next: {next_step}")
    if detail:
        print(detail)
    return {"PASS": 0, "CHECKED": 0, "ACCEPTED": 0, "EXTERNAL-PENDING": 0, "FAIL": 1}.get(result, 2)


def root_args(root: str | None) -> list[str]:
    return ["--root", root] if root else []


DEFAULTED_CONTROLLER: list[str] = []


def default_controller(controller: str | None) -> str | None:
    """`--controller-runtime`, else the project's `roles.controller.runtime`; never a guess."""
    if controller:
        return controller
    from specadoc_config import load_config
    configured = ((load_config(Path.cwd()).get("roles") or {}).get("controller") or {}).get("runtime")
    if configured:
        DEFAULTED_CONTROLLER.append(f"controller runtime {configured} from .specadoc.json "
                                    "(pass --controller-runtime when this session runs elsewhere)")
    return configured


def binding_check(role: str, controller: str | None) -> list[str]:
    from specadoc_config import load_config
    if not (controller or "roles" in load_config(Path.cwd())):
        return []  # Legacy host/plugin registry fallback, unchanged.
    if not controller:
        raise ValueError("routed dispatch requires --controller-runtime or roles.controller.runtime")
    from role_routing import resolve_role
    route = resolve_role(Path.cwd(), role, controller)
    return [*DEFAULTED_CONTROLLER, f"resolved {role} {route['runtime']}/{route['model']}/{route['effort']}"]


def reopen_attempt(change: Path, task: str, reason: str) -> list[dict]:
    """Archive the current attempt so a later fix starts from today's tree.

    Retries keep the original baseline; a reopen is the explicit exception for
    corrective work after later tasks have changed the tree.
    """
    if placeholder(reason):
        raise ValueError("reopen needs the controller's concrete reason")
    baseline_path = change / "runs" / f"{task}-baseline.json"
    if not baseline_path.is_file():
        raise ValueError(f"{task} has no previous attempt to reopen; dispatch it normally")
    record = json.loads(baseline_path.read_text(encoding="utf-8"))
    attempts = record.pop("attempts", [])
    report = change / "runs" / f"{task}-report.md"
    archived_report = None
    if report.is_file():
        archived_report = report.with_name(f"{task}-report-a{len(attempts) + 1}.md")
        report.replace(archived_report)
    deviations = change / "runs" / f"{task}-deviations.md"
    archived_deviations = None
    if deviations.is_file():
        archived_deviations = deviations.with_name(f"{task}-deviations-a{len(attempts) + 1}.md")
        deviations.replace(archived_deviations)
    attempts.append({**{key: value for key, value in record.items() if key != "manifest"},
                     "reopened_at": timestamp(), "reopen_reason": " ".join(reason.split()),
                     "report": archived_report.name if archived_report else None,
                     "deviations": archived_deviations.name if archived_deviations else None})
    baseline_path.unlink()
    plan_path = change / "plan.md"
    plan_path.write_text(update_task(Document(plan_path, str(plan_path)), task, {}, reopen=True), encoding="utf-8")
    return attempts


def restore_attempt(change: Path, task: str, attempts: list[dict], manifest: dict | None) -> None:
    """Undo a reopen that did not dispatch: the previous attempt's baseline and report come back, so a
    refused reopen leaves no attempt behind (5.2: two refused reopens made T2's next try attempt 3)."""
    last = attempts[-1]
    previous = {key: value for key, value in last.items()
                if key not in ("reopened_at", "reopen_reason", "report", "deviations")}
    previous.update(attempts=attempts[:-1], manifest=manifest)
    if not previous["attempts"]:
        previous.pop("attempts")
    save(change / "runs" / f"{task}-baseline.json", previous)
    for key, name in (("report", f"{task}-report.md"), ("deviations", f"{task}-deviations.md")):
        if last.get(key):
            archived = change / "runs" / last[key]
            if archived.is_file():
                archived.replace(change / "runs" / name)


def preflight_checks(slug: str, task: str, root: str | None, controller: str | None) -> tuple[list[str], list[str]]:
    """Read-only validation. Collect errors before freezing any task state."""
    plan_path = Path(resolve_root(root).path) / slug / "plan.md"
    plan = Document(plan_path, str(plan_path))
    checked = ["apply readiness", "Files/Derived files", "Verification inputs", "Verification", "validate plan"]
    errors = readiness(plan, task)
    _, _, fields = task_block(plan, task)
    from verification_inputs import patterns
    for name in ("Files", "Derived files", "Verification inputs"):
        try:
            resolved = patterns(fields.get(name, ""))
            if name == "Files" and not resolved:
                errors.append("Files: at least one valid path is required")
        except ValueError as exc:
            errors.append(f"{name}: {exc}")
    try:
        verification_commands(slug, task, root)
    except ValueError as exc:
        errors.append(str(exc))
    try:
        if fields.get("Owner", "").lower() == "controller":
            from specadoc_config import load_config
            config = load_config(Path.cwd())
            if "roles" in config and not controller:
                raise ValueError("routed controller execution requires --controller-runtime or roles.controller.runtime")
            expected = config.get("roles", {}).get("controller", {}).get("runtime")
            if expected and expected != controller:
                raise ValueError(f"controller runtime is {controller}, binding expects {expected}")
            checked.append("controller execution; no worker dispatch")
        else:
            checked += binding_check("worker", controller)
    except ValueError as exc:
        errors.append(str(exc))
    gate = run_script("validate_change.py", slug, "--phase", "plan", *root_args(root))
    if gate.returncode:
        # Size warnings do not block; listing them first hid the real violation (4.4).
        output = tail(gate.stderr + gate.stdout)
        errors.append("\n".join(line for line in output.splitlines()
                                 if not line.strip().startswith("warning:")) or output)
    # Build in memory as well, so a missing requirement cannot leave a baseline.
    from task_brief import build_brief
    try:
        build_brief(plan_path.parent, task)
    except (OSError, ValueError, RuntimeError) as exc:
        errors.append(str(exc))
    return checked, list(dict.fromkeys(errors))


def preflight(slug: str, task: str, root: str | None, controller: str | None) -> int:
    checked, errors = preflight_checks(slug, task, root, controller)
    return emit(checked, "FAIL" if errors else "PASS", [], "; ".join(errors),
                "fix all reported task inputs before dispatch" if errors else
                "inputs valid; no commands executed and no state written")


def observed_context(controller: str | None, context_tokens: int | None) -> tuple[int | None, str]:
    """The controller's current context: the reported count, else its own Claude transcript."""
    # A Codex/OpenCode controller started from a Claude shell inherits its session
    # id; that transcript measures the launcher, not this controller.
    if context_tokens is None and controller in (None, "claude"):
        from collect_tokens import claude_context_tokens, current_claude_transcript
        if (transcript := current_claude_transcript()) is not None:
            # 7.1: an orchestrator ran `status` and read its own size as the controller's.
            return claude_context_tokens(transcript), f"read from this session's transcript {transcript.name}"
    return context_tokens, "reported"


def dispatch(slug: str, task: str, root: str | None, controller: str | None = None,
             context_tokens: int | None = None, reopen: str | None = None, past_boundary: str | None = None) -> int:
    runs = Path(resolve_root(root).path) / slug / "runs"
    permit = runs / f"{task}-dispatch.json"
    if permit.exists() and permit.parent.resolve().is_relative_to(Path(resolve_root(root).path).resolve()):
        permit.unlink()
    context_tokens, context_source = observed_context(controller, context_tokens)
    guard = context_limits()["dispatch_guard"]
    if context_tokens is not None and context_tokens >= guard:
        return emit([f"context budget ({context_source})"], "BLOCKED", [],
                    f"controller context is {context_tokens} tokens, at least {guard // 1000}k",
                    f"save the current handoff (specadoc_step.py handoff {slug} --file -) and resume apply in a "
                    f"fresh session from specadoc_step.py status {slug}")
    # The first dispatch of apply is the plan-approval phase boundary.
    apply_start = reopen is None and not any(runs.glob("*-baseline.json"))
    boundary = []
    if apply_start:
        code, boundary = boundary_refusal(slug, "phase_boundary", context_tokens, context_source, past_boundary,
                                          "apply starts here and a fresh session pays back within about 10 turns")
        if code is not None:
            return code
    plan_path = Path(resolve_root(root).path) / slug / "plan.md"
    plan = Document(plan_path, str(plan_path))
    checked, errors = preflight_checks(slug, task, root, controller)
    stale_only = bool(errors) and all("accepted evidence is stale" in error for error in errors)
    # 6.10: two plain dispatches were blocked because a later task had added a file under an accepted
    # task's folder. Only file drift is refreshed here; an environment or Verification change stays a stop.
    file_drift = stale_only and all(re.search(r"owned files changed|verification inputs changed", error)
                                    for error in errors)
    if stale_only and (reopen is not None or file_drift):
        # 4.11: a reopen after a failed task found its dependencies stale (shared files); refresh is what
        # the message asked for, so run it here instead of a second controller turn.
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()) as output:
            refreshed = refresh(slug, root)
        checked, errors = preflight_checks(slug, task, root, controller)
        checked.append("stale dependency evidence refreshed" if refreshed == 0 and not errors
                       else "refresh before dispatch: " + tail(output.getvalue()).replace("\n", " | "))
    if errors:
        return emit(checked, "FAIL" if any("paths" in error for error in errors) else "BLOCKED", [],
                    "; ".join(errors), "resolve all preflight errors before dispatch; no baseline written")
    checked.append(f"context {context_tokens} tokens ({context_source})" if context_tokens is not None
                   else "context not reported (pass --context-tokens from the host's observed count)")
    checked += boundary
    attempts = previous_manifest = None
    if reopen is not None:
        previous_manifest = json.loads((plan_path.parent / "runs" / f"{task}-baseline.json").read_text())["manifest"] \
            if (plan_path.parent / "runs" / f"{task}-baseline.json").is_file() else None
        attempts = reopen_attempt(plan_path.parent, task, reopen)
        checked.append(f"reopened as attempt {len(attempts) + 1}")
    checked += ["baseline", "brief"]
    baseline = run_script("review_snapshot.py", "baseline", slug, "--task", task, *root_args(root))
    if baseline.returncode != 0:
        if attempts:
            # Put the previous attempt back rather than lose its history.
            restore_attempt(plan_path.parent, task, attempts, previous_manifest)
        return emit(checked[:1], "BLOCKED", [], tail(baseline.stderr + baseline.stdout), "fix the plan task, then rerun dispatch")
    if attempts:
        baseline_path = plan_path.parent / "runs" / f"{task}-baseline.json"
        record = json.loads(baseline_path.read_text(encoding="utf-8"))
        record["attempts"] = attempts
        save(baseline_path, record)
    uncheckable = json.loads(baseline.stdout).get("uncheckable", [])
    brief = run_script("task_brief.py", slug, task, *root_args(root))
    if brief.returncode != 0:
        return emit(checked, "BLOCKED", [], tail(brief.stderr + brief.stdout), "fix the plan task, then rerun dispatch")
    brief_path = Path(brief.stdout.strip())
    checked += [line.strip() for line in brief.stderr.splitlines() if line.startswith("warning: brief")]
    if uncheckable:
        reason = f"Files items that are not paths: {', '.join(uncheckable)}"
        return emit(checked, "FAIL", [], reason, "make every Files item a path, then rerun dispatch")
    report = brief_path.with_name(f"{task}-report.md")
    _, violations, _, failure = scope_state(slug, task, root, checked)
    if failure is None and violations:
        if attempts:
            restore_attempt(plan_path.parent, task, attempts, previous_manifest)
            checked.append(f"reopen rolled back: attempt {len(attempts) + 1} not recorded")
        failure = emit(checked, "FAIL", violations, "changes outside the task scope",
                       "revert each path, list it in Derived files via amend, or amend --allow it with a reason")
    elif failure is not None and attempts:
        restore_attempt(plan_path.parent, task, attempts, previous_manifest)
        print(f"reopen rolled back: attempt {len(attempts) + 1} not recorded")
    if failure is not None:
        return failure
    owner = task_block(plan, task)[2].get("Owner", "worker").lower()
    finish = f"finish with specadoc_step.py report {slug} {task}, then accept"
    if owner == "controller":
        next_step = f"implement the controller task (brief {brief_path} is optional); {finish}"
    else:
        next_step = f"dispatch the worker with brief {brief_path}; it writes {report} with specadoc_step.py report; then accept"
        route = role_route("worker", controller)
        if route and route["dispatch"] == "external":
            next_step = (f"start the worker: python3 {SCRIPTS / 'run_role.py'} start --role worker --controller-runtime "
                         f"{controller} --prompt-file {brief_path} --name {task}; wait on its run file, then accept")
        from task_state import dispatch_identity
        save(permit, dispatch_identity(brief_path, task))
    return emit(checked, "PASS", [], "", next_step)


def role_route(role: str, controller: str | None) -> dict | None:
    from specadoc_config import load_config
    if not controller or "roles" not in load_config(Path.cwd()):
        return None
    from role_routing import resolve_role
    return resolve_role(Path.cwd(), role, controller)


# Words a worker uses when it admits the test came after the code (3.6, 5.2, 6.7, 6.8, 6.10).
RED_AFTER_CODE = re.compile(
    r"tests? (?:were |was |is |are )?(?:written|added|created|first run) (?:only )?(?:after|later)"
    r"|(?:written|added) after (?:the )?(?:code|implementation)"
    r"|\bred\b.{0,40}\bafter (?:the )?(?:code|implementation)"
    r"|\bred (?:step )?(?:was |is )?(?:skipped|not observed|not run)"
    r"|\b(?:no|without|skipped|not an?) (?:the )?(?:observed |real )?red\b"
    r"|post[- ]hoc red|retro(?:active|spective) red", re.I)


DEVIATION_LIMIT = 400
DEVIATION_LINE = re.compile(r"- (?P<id>T\d+\.d\d+) \((?P<at>[^)]*)\): (?P<text>.+)")
DISPOSITION = re.compile(r"\s*(?P<id>T\d+\.d\d+)\s*:\s*(?P<kind>kept|reverted)\s*:\s*(?P<why>\S.*?)\s*$", re.I)


def read_deviations(change: Path, task: str) -> dict[str, str]:
    """The task's recorded deviations by id (`runs/T<n>-deviations.md`)."""
    try:
        text = (change / "runs" / f"{task}-deviations.md").read_text(encoding="utf-8")
    except OSError:
        return {}
    return {m["id"]: m["text"] for line in text.splitlines() if (m := DEVIATION_LINE.fullmatch(line.strip()))}


def record_deviation(slug: str, task: str, root: str | None, text: str) -> int:
    """Append one departure from the brief as it happens, so it survives the worker's own compaction; the
    final report section alone lost them (AI Dev Live 2026, coordinator-mode: a live deviations file)."""
    change = Path(resolve_root(root).path) / slug
    text = " ".join(text.split())
    if placeholder(text) or len(text.split()) < 3:
        raise ValueError("--text names what departs from the brief and why, in three words or more")
    if len(text) > DEVIATION_LIMIT:
        raise ValueError(f"--text is at most {DEVIATION_LIMIT} characters: record one deviation per entry")
    if not (change / "runs" / f"{task}-baseline.json").is_file():
        raise ValueError(f"{task} is not dispatched; record a deviation while working on a dispatched task")
    identifier = f"{task}.d{len(read_deviations(change, task)) + 1}"
    path = change / "runs" / f"{task}-deviations.md"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"- {identifier} ({timestamp()}): {text}\n")
    return emit([f"recorded {identifier} in {path}"], "CHECKED", [], "",
                f"continue; report needs --deviation '{identifier}: kept|reverted: <why>'")


def write_report(slug: str, task: str, root: str | None, status: str, summary: str, red: str, green: str,
                 concerns: list[str], body_file: str | None = None, mutation: str | None = None,
                 deviations: list[str] | None = None) -> int:
    """Write the task report and its schema-valid result JSON; never hand-written JSON."""
    from run_role import schema_errors, schema_path
    from review_snapshot import _under
    checked = ["task delta"]
    changed, violations, _, failure = scope_state(slug, task, root, checked)
    if failure is not None:
        return failure
    artifact_root = resolve_root(root).path
    report = Path(artifact_root) / slug / "runs" / f"{task}-report.md"
    concerns = [" ".join(item.split()) for item in concerns if item.strip()]
    payload = {"status": status, "summary": " ".join(summary.split()),
               "files_changed": [path for path in changed if not _under(path, artifact_root)],
               "tests": {"red": " ".join(red.split()), "green": " ".join(green.split())},
               "concerns": concerns, "report": report.as_posix()}
    mutation = " ".join((mutation or "").split())
    if mutation:
        payload["tests"]["mutation"] = mutation
    recorded = read_deviations(Path(artifact_root) / slug, task)
    decided: dict[str, tuple[str, str]] = {}
    for raw in deviations or []:
        if not (match := DISPOSITION.fullmatch(raw)):
            raise ValueError(f"--deviation takes `<id>: kept|reverted: <why>`, e.g. `{task}.d1: kept: the brief's "
                             f"helper does not exist`; not: {raw.strip()}")
        if match["id"] not in recorded:
            raise ValueError(f"{match['id']} is not a recorded deviation of {task}; recorded: "
                             f"{', '.join(recorded) or 'none'}")
        decided[match["id"]] = (match["kind"].lower(), " ".join(match["why"].split()))
    undecided = [identifier for identifier in recorded if identifier not in decided]
    if status in ("DONE", "DONE_WITH_CONCERNS") and undecided:
        return emit(checked, "FAIL", [], f"deviation(s) {', '.join(undecided)} have no decision",
                    f"report not written: add --deviation '<id>: kept|reverted: <why>' for each entry of "
                    f"runs/{task}-deviations.md")
    # A kept deviation is a concern: `accept` then needs the controller's decision on it.
    concerns += [f"deviation {identifier} kept: {recorded[identifier]} — {why}"
                 for identifier, (kind, why) in decided.items() if kind == "kept"]
    payload["concerns"] = concerns
    admitted = next((found.group(0) for text in (payload["tests"]["red"], *concerns)
                     if (found := RED_AFTER_CODE.search(text))), None)
    if status in ("DONE", "DONE_WITH_CONCERNS") and admitted and not mutation:
        _, _, fields = task_block(Document(Path(artifact_root) / slug / "plan.md", "plan.md"), task)
        from task_brief import optional
        if not optional(fields.get("TDD exception")):
            return emit(checked, "FAIL", [], f"the report says the test did not fail first ({admitted!r})",
                        "report not written: break each behaviour once, note the test that fails, restore the file, "
                        "then report again with --mutation '<break -> failing test; ...>'")
    if placeholder(payload["summary"]):
        raise ValueError("--summary must describe the delivered result")
    if errors := schema_errors(payload, json.loads(schema_path("worker").read_text())):
        raise ValueError("invalid worker result: " + "; ".join(errors))
    body = safe_path(body_file, allow_missing=False, allow_absolute=True).read_text(encoding="utf-8") if body_file else ""
    sections = [f"# {task} report", "", "## Summary", "", payload["summary"], "", "## RED", "", payload["tests"]["red"],
                *(["", "## Mutation evidence", "", mutation] if mutation else []),
                "", "## GREEN", "", payload["tests"]["green"], "", "## Concerns", "",
                *([f"- {item}" for item in concerns] or ["None"]), "",
                *(["## Deviations", "",
                   *(f"- {identifier}: {decided[identifier][0] if identifier in decided else 'undecided'}: {text}"
                     + (f" — {decided[identifier][1]}" if identifier in decided else "")
                     for identifier, text in recorded.items()), ""] if recorded else [])]
    if body.strip():
        sections += ["## Notes", "", body.strip(), ""]
    # A completion report with a scope violation is not written: `wait` would release the controller
    # to accept while the worker still fixes it (6.1: accept raced the worker's edits). NEEDS_CONTEXT
    # and BLOCKED are written as-is so the controller learns about them.
    absent = planned_missing(slug, task, root) if status in ("DONE", "DONE_WITH_CONCERNS") else []
    if status in ("DONE", "DONE_WITH_CONCERNS") and (violations or absent):
        reasons = [*(["changes outside the task scope"] if violations else []), *([MISSING_REASON] if absent else [])]
        return emit(checked, "FAIL", [*violations, *absent], "; ".join(reasons),
                    "report not written: revert out-of-scope paths and create the planned files, then report again; "
                    "or rerun report with --status NEEDS_CONTEXT naming the required path")
    text = "\n".join(sections) + "\n```json\n" + json.dumps(payload, indent=1, ensure_ascii=False) + "\n```\n"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text, encoding="utf-8")
    checked.append(f"wrote {report}")
    detail = json.dumps(payload, ensure_ascii=False)
    if violations:
        return emit(checked, "FAIL", violations, "changes outside the task scope",
                    "revert those paths, or rerun report with --status NEEDS_CONTEXT naming the required path", detail)
    return emit(checked, "CHECKED", payload["files_changed"], "",
                "report written; return the JSON below as the result; the controller runs accept", detail)


def verification_commands(slug: str, task: str, root: str | None) -> list[str]:
    plan_path = Path(resolve_root(root).path) / slug / "plan.md"
    plan = Document(plan_path, str(plan_path))
    blocks = {identifier: (start, end) for identifier, start, end in plan.blocks("Tasks", "T")}
    if task not in blocks:
        raise ValueError(f"plan.md has no task {task}")
    field = task_fields(plan, *blocks[task]).get("Verification", "")
    from validate_change import VERIFICATION_COMMANDS
    if not VERIFICATION_COMMANDS.fullmatch(field):
        raise ValueError("Verification must contain only exact backticked commands separated by semicolons; "
                         "move manual or reserved checks to External verification (amend the plan)")
    return COMMAND.findall(field)


def scope_state(slug: str, task: str, root: str | None, checked: list[str]) -> tuple[list[str], list[str], list[str], int | None]:
    """Return (changed files, violations, derived files, blocking exit)."""
    scope = run_script("review_snapshot.py", "check-scope", slug, "--task", task, *root_args(root))
    if scope.returncode == 2:
        return [], [], [], emit(checked, "BLOCKED", [], tail(scope.stderr + scope.stdout), "run dispatch before the worker starts")
    try:
        payload = json.loads(scope.stdout)
    except ValueError:
        return [], [], [], emit(checked, "BLOCKED", [], "scope check did not return valid JSON", "inspect the baseline and plan, then retry")
    if payload.get("uncheckable"):
        return [], [], [], emit(checked, "BLOCKED", [], "Files items are not paths", "fix the plan before dispatch")
    violations = [f"{item['path']} ({item['reason']})" for item in payload.get("violations", [])]
    artifact_root = resolve_root(root).path
    baseline_path = Path(artifact_root) / slug / "runs" / f"{task}-baseline.json"
    baseline = json.loads(baseline_path.read_text())["manifest"]
    delta = diff(baseline, tree_manifest(Path.cwd(), artifact_root))
    attributed = payload.get("attributed") or {}
    later = {path for paths in attributed.values() for path in paths}
    if attributed:
        note = "attributed to later tasks: " + "; ".join(f"{owner} {', '.join(paths)}"
                                                        for owner, paths in sorted(attributed.items()))
        if note not in checked:
            checked.append(note)
    changed = sorted(path for paths in delta.values() for path in paths if path not in later)
    from design_gate import outside
    from review_snapshot import _under
    plan_path = Path(artifact_root) / slug / "plan.md"
    added = [path for path in delta["added"] if path not in later and not _under(path, artifact_root)]
    violations += [f"{path} (new file outside Class inventory)"
                   for path in outside(Document(plan_path, str(plan_path)), added)]
    return changed, violations, payload.get("derived", []), None


MISSING_REASON = "Class inventory files not created"
MISSING_NEXT = ("create each planned file, or amend the Class inventory and run a new design review; "
                "a file another unaccepted task creates is not counted")


def planned_missing(slug: str, task: str, root: str | None) -> list[str]:
    """Exact Class-inventory paths inside this task's Files that do not exist, unless another task that
    is not yet accepted also covers them (6.2: T2 left out both endpoint Mappers its Files glob covered)."""
    from design_gate import missing
    from review_snapshot import in_scope, task_scope
    change = Path(resolve_root(root).path) / slug
    plan = Document(change / "plan.md", "plan.md")
    absent = missing(plan)
    if not absent:
        return []
    own = task_scope(plan, task)[0]
    others: list[str] = []
    for identifier, _, _ in plan.blocks("Tasks", "T"):
        if identifier == task:
            continue
        try:
            state = json.loads((change / "runs" / f"{identifier}-baseline.json").read_text(encoding="utf-8")).get("state")
        except (OSError, ValueError, AttributeError):
            state = None
        if state not in SETTLED_STATES:
            try:
                others += task_scope(plan, identifier)[0]
            except RuntimeError:  # ScopeError: a task without Files covers nothing
                pass
    return [f"{path} (Class inventory file not created)" for path in absent
            if in_scope(path, own) and not in_scope(path, others)]


def check_scope(slug: str, task: str, root: str | None, checked: list[str]) -> tuple[list[str], int | None]:
    changed, violations, _, failure = scope_state(slug, task, root, checked)
    if failure is not None:
        return [], failure
    if violations:
        return [], emit(checked, "FAIL", violations, "changes outside the task scope",
                        "revert each path, list it in Derived files via amend, or amend --allow it with a reason")
    return changed, None


def worker_result(change: Path, task: str, result_file: str | None, resolved: str | None = None) -> tuple[dict, Path]:
    from run_role import _parse_json_text, schema_errors, schema_path
    report = change / "runs" / f"{task}-report.md"
    if not report.is_file():
        raise ValueError(f"worker report is missing: {report}")
    source = safe_path(result_file, allow_missing=False, allow_absolute=True) if result_file else report
    payload = _parse_json_text(source.read_text(encoding="utf-8"))
    if isinstance(payload, dict) and "result" in payload and "exit" in payload:
        if payload["exit"] != 0:
            raise ValueError("external worker exited unsuccessfully")
        payload = payload["result"]
    errors = schema_errors(payload, json.loads(schema_path("worker").read_text()))
    if errors:
        hint = ""
        if isinstance(payload, dict) and ({"task", "review_scope"} & payload.keys()):
            hint = "; this is `manifest` output, not a worker result"
        raise ValueError("invalid worker result: " + "; ".join(errors) + hint
                         + f"; write it with specadoc_step.py report {change.name} {task}")
    if safe_path(payload["report"], allow_missing=False, allow_absolute=True).resolve() != report.resolve():
        raise ValueError("worker result points to a different report")
    unfinished = payload["status"] not in ("DONE", "DONE_WITH_CONCERNS")
    if resolved and not unfinished:
        raise ValueError(f"--resolved applies only to a BLOCKED or NEEDS_CONTEXT report, not {payload['status']}")
    if unfinished and not resolved:
        raise ValueError(f"worker status {payload['status']} is not completion; when the parent or controller "
                         "removed the blocker, rerun accept with --resolved '<who removed it and how>' "
                         "(never rewrite the worker report)")
    for path in payload["files_changed"]:
        safe_path(path)
    return payload, report


# 8.3a: an integration run was accepted as "275 passed, 24 skipped"; 17 skipped tests covered the changed
# code because an environment variable was missing. A skip in Verification output is a finding, not a pass.
SKIPPED_PATTERNS = (
    re.compile(r"\bSkipped:\s*(\d+)"),                      # xUnit-style summary: Tests: 9, Skipped: 2.
    re.compile(r"\b(\d+)\s+skipped\b", re.I),               # "275 passed, 24 skipped" style summaries
)


def skipped_count(output: str) -> int:
    """Skipped tests reported by a test runner's summary; 0 when the output names none."""
    counts = [int(match) for pattern in SKIPPED_PATTERNS for match in pattern.findall(output)]
    if counts:
        return max(counts)
    return 1 if "OK, but some tests were skipped" in output else 0


def amendments_since_dispatch(slug: str, task: str, root: str | None) -> list[str]:
    path = Path(resolve_root(root).path) / slug / "runs" / f"{task}-baseline.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [f"{item.get('reason', '')} ({', '.join(item.get('allow', []) + item.get('derived', []) + item.get('controller_paths', [])) or 'no paths'})"
            for item in record.get("amendments", []) if isinstance(item, dict)]


def accept(slug: str, task: str, root: str | None, *, scope_only: bool = False, result_file: str | None = None,
           note: str | None = None, verification_timeout: float = 600, resolved: str | None = None,
           skipped_ok: str | None = None) -> int:
    checked = ["check-scope"]
    changed, violations, derived, failure = scope_state(slug, task, root, checked)
    if failure is not None:
        return failure
    if derived:
        checked.append("derived: " + ", ".join(derived))
    amendments = amendments_since_dispatch(slug, task, root)
    if amendments:
        # A shell-capable worker could call amend itself; make every amendment visible.
        checked.append("amendments: " + " | ".join(amendments))
    scope_next = ("revert each path, list it in Derived files via amend, or amend --allow it with a reason; "
                  "a new file outside Class inventory needs an inventory row and a new design review")
    # Before verification: a missing planned file fails without a suite run.
    if absent := planned_missing(slug, task, root):
        return emit(checked, "FAIL", [*violations, *absent],
                    MISSING_REASON + ("; also changes outside the task scope" if violations else ""), MISSING_NEXT)
    if scope_only:
        if violations:
            return emit(checked, "FAIL", violations, "changes outside the task scope", scope_next)
        return emit(checked, "CHECKED", changed, "", "scope only; not accepted: run accept without --scope-only")
    if verification_timeout <= 0:
        raise ValueError("verification timeout must be positive")
    if note is not None and placeholder(note):
        raise ValueError("--note must name the actual decision or accepted result")
    if resolved is not None and placeholder(resolved):
        raise ValueError("--resolved must name who removed the blocker and how")
    if skipped_ok is not None and placeholder(skipped_ok):
        raise ValueError("--skipped-ok must name why the skipped tests may stay skipped")

    change = Path(resolve_root(root).path) / slug
    plan_path = change / "plan.md"
    plan = Document(plan_path, str(plan_path))
    if error := approval_error(plan):
        return emit(checked, "BLOCKED", violations or changed, error, "obtain plan approval before acceptance")
    try:
        payload, report = worker_result(change, task, result_file, resolved)
        commands = verification_commands(slug, task, root)
    except (OSError, ValueError) as exc:
        return emit(checked, "BLOCKED", violations or changed, str(exc),
                    "supply a schema-valid worker report/result and exact Verification commands")
    report_text = Path(report).read_text(encoding="utf-8") if Path(report).is_file() else ""
    if late := [identifier for identifier in read_deviations(change, task)
                if not re.search(rf"\b{re.escape(identifier)}\b", report_text)]:
        return emit(checked, "BLOCKED", violations or changed,
                    f"deviation(s) {', '.join(late)} of runs/{task}-deviations.md were recorded after the report",
                    f"the worker reports {task} again with --deviation '<id>: kept|reverted: <why>' for each")
    if not commands:
        return emit(checked, "BLOCKED", violations, "Verification has no backticked command", "run the Verification yourself")
    baseline_path = change / "runs" / f"{task}-baseline.json"
    record = json.loads(baseline_path.read_text())
    _, _, fields = task_block(plan, task)
    from verification_inputs import capture, content_hash
    inputs = capture(fields, resolve_root(root).path)
    prior = record.get("verification", {})
    # A legacy Files hash alone cannot establish verifier input equivalence.
    reuse = (prior.get("inputs") == inputs
              and prior.get("commands") == commands and prior.get("passed") is True)
    logs = []
    skipped = 0
    for command in ([] if reuse else commands):
        checked.append(command)
        try:
            result = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=verification_timeout)
        except subprocess.TimeoutExpired:
            return emit(checked, "BLOCKED", violations, f"verification timed out after {verification_timeout:g}s",
                        "inspect the existing process/log before retrying; keep the same baseline")
        log = change / "runs" / f"{task}-verify.log"
        logs.append(f"$ {command}\n" + result.stdout + result.stderr)
        log.write_text("\n".join(logs), encoding="utf-8")
        if result.returncode != 0:
            detail = tail(result.stdout + result.stderr)
            reason = f"`{command}` exited {result.returncode}"
            if violations:
                reason += "; also changes outside the task scope"
            return emit(checked, "FAIL", violations, reason,
                        f"fix or re-dispatch with the failure (log: {log})", detail)
        skipped += skipped_count(result.stdout + result.stderr)
    if skipped and not skipped_ok:
        return emit(checked, "FAIL", violations, f"Verification skipped {skipped} test(s); a skipped test proves nothing",
                    f"name the skip reason in the log ({change / 'runs' / f'{task}-verify.log'}), then fix the "
                    f"environment or the test, or rerun accept with --skipped-ok '<why these may stay skipped>'")
    if skipped:
        checked.append(f"{skipped} skipped test(s) allowed: {skipped_ok}")
        record["skipped_ok"] = skipped_ok
    if reuse:
        checked.append("reused verification for unchanged files and commands")
    checked.append("check-scope after verification")
    changed, after, derived_after, failure = scope_state(slug, task, root, checked)
    if failure is not None:
        return failure
    violations = list(dict.fromkeys([*violations, *after]))
    after_inputs = capture(fields, resolve_root(root).path)
    if after_inputs != inputs:
        record.pop("verification", None)
        save(baseline_path, record)
        return emit(checked, "FAIL" if violations else "BLOCKED", violations or changed,
                    "verification inputs changed while commands ran" + ("; also changes outside scope" if violations else ""),
                    "inspect generated changes, then rerun verification on the stable inputs")
    record["verification"] = {"commands": commands, "files_hash": content_hash(inputs["owned"]),
                               "files": inputs["owned"], "inputs": inputs, "passed": True, "at": timestamp()}
    if violations:
        save(baseline_path, record)
        return emit(checked, "FAIL", violations, "verification passed, but changes are outside the task scope", scope_next)
    record["state"] = "verified"
    save(baseline_path, record)
    concerns = payload["concerns"]
    if (concerns or payload["status"] == "DONE_WITH_CONCERNS") and not (note or resolved):
        emit(checked, "NEEDS_DECISION", changed, "worker concerns require a controller disposition",
             "read the concerns; rerun accept with --note '<decision>' (verification is reused), or return to implementation")
        return 2
    evidence = "; ".join(f"`{cmd}` — PASS" for cmd in commands)
    if fields.get("Surface", "").lower() in ("ui", "mixed"):
        # Keep the controller's observed Build/Typecheck/Browser records; never fabricate them
        # from a build exit, and never repeat the command list written by an earlier accept.
        previous = [part.strip() for part in fields.get("Evidence", "").split(";")]
        kept = [part for part in previous if part and not AUTO_EVIDENCE.fullmatch(part)
                and re.match(r"(?:build|typecheck|browser):", part, re.I)]
        if kept:
            evidence += "; " + "; ".join(kept)
    summary = " ".join(payload["summary"].split())
    if len(summary) > ACCEPTED_SUMMARY_LIMIT:
        # plan.md is re-read at every task; the full summary stays in the report.
        summary = summary[:ACCEPTED_SUMMARY_LIMIT].rsplit(" ", 1)[0] + f" … (full: runs/{task}-report.md)"
    accepted = summary + (f"; controller: {note}" if note else "")
    if resolved:
        accepted = f"worker {payload['status']} → resolved: {resolved}; worker: {accepted}"
        record["blocker_resolution"] = {"worker_status": payload["status"], "resolution": " ".join(resolved.split()),
                                        "at": timestamp()}
    values = {"Evidence": evidence, "Evidence hash": content_hash(inputs["owned"]), "Accepted result": accepted}
    external = external_verification(fields)
    prior = record.get("external") or {}
    # A recorded external PASS holds while the task's own content is unchanged.
    awaiting = bool(external) and not (prior.get("outcome") == "PASS"
                                       and prior.get("files_hash") == values["Evidence hash"])
    plan_path.write_text(update_task(plan, task, values, complete=not awaiting, reopen=awaiting), encoding="utf-8")
    record.update(state="external-pending" if awaiting else "accepted", accepted_at=timestamp(),
                  accepted_result=values["Accepted result"], report_hash=digest(report), concerns=concerns, note=note)
    save(baseline_path, record)
    if awaiting:
        return emit(checked, "EXTERNAL-PENDING", changed, "",
                    f"local evidence saved; review may open. After the external run ({external}), record it: "
                    f"specadoc_step.py external-result {slug} {task} --outcome PASS|FAIL --evidence '<run and result>'")
    return emit(checked, "ACCEPTED", changed, "", "task evidence and accepted result saved; continue with the next ready task")


def external_result(slug: str, task: str, root: str | None, outcome: str, evidence: str, log: str | None = None,
                    supersede: str | None = None) -> int:
    """Record the result of a task's External verification; final requires PASS.

    `supersede` corrects an already recorded result (a wrong log or a garbled
    hash) for the same content; the replaced result stays in `external_history`.
    """
    from validate_change import evidence_staleness
    checked = ["external verification state"]
    if placeholder(evidence):
        raise ValueError("--evidence must name the actual run and its result")
    if supersede is not None and placeholder(supersede):
        raise ValueError("--supersede must name why the recorded result is wrong")
    change = Path(resolve_root(root).path) / slug
    baseline_path = change / "runs" / f"{task}-baseline.json"
    if not baseline_path.is_file():
        raise ValueError(f"{task} has no task state; dispatch and accept it first")
    record = json.loads(baseline_path.read_text(encoding="utf-8"))
    plan_path = change / "plan.md"
    plan = Document(plan_path, str(plan_path))
    _, _, fields = task_block(plan, task)
    if not external_verification(fields):
        raise ValueError(f"{task} has no External verification field")
    if supersede is not None:
        if record.get("state") != "accepted" or not record.get("external"):
            return emit(checked, "BLOCKED", [], f"{task} has no recorded external result to supersede "
                        f"(state {record.get('state')})", "record it with external-result without --supersede")
        if record["external"].get("files_hash") != (record.get("verification") or {}).get("files_hash"):
            return emit(checked, "BLOCKED", [], f"{task} recorded external result covers different content",
                        "accept the current content and rerun the external verification")
        checked.append("superseding the recorded external result")
    elif record.get("state") != "external-pending":
        hint = (f"; to correct a recorded result use --supersede '<why it is wrong>'"
                if record.get("state") == "accepted" and record.get("external") else "")
        return emit(checked, "BLOCKED", [], f"{task} state is {record.get('state')}, not external-pending",
                    f"accept {task} first; its local Verification must pass before the external result{hint}")
    fresh, reason = evidence_staleness(change / "runs", task, fields.get("Files", ""))
    if fresh is False:
        return emit(checked, "BLOCKED", [], f"{task} local evidence is stale ({reason})",
                    "run specadoc_step.py refresh, then rerun the external verification on that content")
    if log:
        safe_path(log, allow_missing=False, allow_absolute=True)
    files_hash = (record.get("verification") or {}).get("files_hash")
    text = " ".join(evidence.split())
    if supersede is not None:
        record.setdefault("external_history", []).append(
            {**record["external"], "superseded_at": timestamp(), "reason": " ".join(supersede.split())})
    record["external"] = {"outcome": outcome, "evidence": text, "log": log, "at": timestamp(), "files_hash": files_hash}
    value = f"{outcome}: {text}" + (f" (log `{log}`)" if log else "")
    if outcome == "PASS":
        plan_path.write_text(update_task(plan, task, {"External evidence": value}, complete=True), encoding="utf-8")
        record["state"] = "accepted"
        save(baseline_path, record)
        return emit(checked + ["external PASS recorded"], "ACCEPTED", [], "",
                    "external evidence saved; continue with review or the final gate")
    plan_path.write_text(update_task(plan, task, {"External evidence": value}, reopen=True), encoding="utf-8")
    record["state"] = "dispatched"
    save(baseline_path, record)
    return emit(checked + ["external FAIL recorded"], "FAIL", [], f"external verification failed: {text}",
                f"fix it with dispatch {slug} {task} --reopen '<reason>', accept, then rerun the external verification")


def dependency_order(plan: Document) -> list[str]:
    """Task ids with every dependency before its dependents; plan order otherwise."""
    from validate_change import ids_in
    depends = {identifier: ids_in(task_fields(plan, start, end).get("Depends on", ""), "T")
               for identifier, start, end in plan.blocks("Tasks", "T")}
    order: list[str] = []

    def visit(task: str, trail: frozenset[str]) -> None:
        if task in order or task in trail or task not in depends:
            return
        for dependency in depends[task]:
            visit(dependency, trail | {task})
        order.append(task)

    for task in depends:
        visit(task, frozenset())
    return order


def record_controller_changes(change: Path, artifact_root: str, paths: list[str], reason: str | None) -> list[str]:
    """Record controller edits after review for every task's scope check (`runs/controller-changes.json`)."""
    from review_snapshot import CONTROLLER_CHANGES, _under
    if not reason or placeholder(reason):
        raise ValueError("--controller-path needs --reason naming the review finding or decision")
    literal = [safe_path(path).as_posix() for path in paths]
    if inside := [path for path in literal if _under(path, artifact_root)]:
        raise ValueError(f"controller paths must be outside the artifact root: {', '.join(inside)}; "
                         "files in the change folder are not task scope and need no --controller-path")
    target = change / "runs" / CONTROLLER_CHANGES
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = {}
    changes = payload.setdefault("changes", {})
    for path in literal:
        changes[path] = digest(Path(path))
    payload.setdefault("history", []).append({"at": timestamp(), "paths": literal, "reason": " ".join(reason.split())})
    save(target, payload)
    return literal


def refresh(slug: str, root: str | None, verification_timeout: float = 600,
            controller_paths: list[str] | None = None, reason: str | None = None) -> int:
    """Re-verify every settled task whose evidence went stale, in dependency order.

    Stale evidence after later tasks is not corrective work: the same report and
    frozen Verification are re-accepted against today's tree, without --reopen.
    `controller_paths` first records controller edits made after review (MINOR
    fixes), so no task blames them as out of scope. Every stale task is tried;
    the result lists all that could not be re-accepted.
    """
    import contextlib
    import io
    from validate_change import evidence_staleness
    change = Path(resolve_root(root).path) / slug
    plan_path = change / "plan.md"
    checked: list[str] = []
    failures: list[tuple[str, int, str]] = []
    if controller_paths:
        recorded = record_controller_changes(change, resolve_root(root).path, controller_paths, reason)
        checked.append("controller changes recorded: " + ", ".join(recorded))
        from review_snapshot import NON_EXECUTABLE
        executable = [path for path in recorded if not NON_EXECUTABLE.search(path)]
        if executable and not (reason or "").lower().startswith("tidy"):
            # 4.6: a controller MINOR fix in production code introduced an IMPORTANT finding.
            checked.append("WARN executable controller edit: " + ", ".join(executable)
                           + "; prefer a worker (dispatch T<n> --reopen '<finding>') for production code")
    unsettled: list[str] = []
    for task in dependency_order(Document(plan_path, str(plan_path))):
        state_path = change / "runs" / f"{task}-baseline.json"
        try:
            record = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("state") not in SETTLED_STATES:
            # A report without acceptance: the worker finished or amend reset an accepted task. A task
            # still in its worker's hands has no report and is not listed.
            if isinstance(record, dict) and record.get("state") and (change / "runs" / f"{task}-report.md").is_file():
                unsettled.append(f"{task} ({record['state']})")
            continue
        _, _, fields = task_block(Document(plan_path, str(plan_path)), task)
        fresh, reason = evidence_staleness(change / "runs", task, fields.get("Files", ""))
        if fresh is not False:
            continue
        if reason.startswith("Verification changed"):
            failures.append((task, 2, f"{reason}; settle it with amend {slug} {task} --reason '<decision>', "
                                      f"or dispatch {task} --reopen for corrective work"))
            continue
        output = io.StringIO()
        resolution = (record.get("blocker_resolution") or {}).get("resolution")
        with contextlib.redirect_stdout(output):
            code = accept(slug, task, root, note=record.get("note"), verification_timeout=verification_timeout,
                          resolved=resolution, skipped_ok=record.get("skipped_ok"))
        if code != 0:
            lines = output.getvalue().splitlines()
            why = next((value for line in lines if line.startswith("blocking reason: ")
                        and (value := line.removeprefix("blocking reason: ").strip()) != "-"), "")
            files = next((value for line in lines if line.startswith("changed files: ")
                          and (value := line.removeprefix("changed files: ").strip()) != "-"), "")
            found = [files] if files else []
            hint = (f"edits outside {task}'s scope: rerun refresh --controller-path <path> --reason '<finding>' for "
                    "controller or tidy edits (tidy --record records its own); never amend --allow for them"
                    if "outside the task scope" in why else
                    f"fix {task} (dispatch {task} --reopen for code changes)")
            failures.append((task, code, f"{why or 'not re-accepted'} ({reason})"
                             + (f": {found[0]}" if found else "") + f"; {hint}"))
            continue
        result = next((line.removeprefix("result: ") for line in output.getvalue().splitlines()
                       if line.startswith("result: ")), "ACCEPTED")
        checked.append(f"{task} {result.lower()} ({reason})")
    if failures:
        status = "FAIL" if any(code == 1 for _, code, _ in failures) else "BLOCKED"
        return emit(checked + [f"{task}: {detail}" for task, _, detail in failures], status, [],
                    f"{len(failures)} task(s) not re-accepted: {', '.join(task for task, _, _ in failures)}",
                    "resolve each listed task as its line says, then rerun refresh")
    if unsettled:
        # 5.1: amend reset T2–T4 to dispatched; refresh said "continue", the whole suite ran (3 min) and
        # pre-review then refused the unaccepted tasks.
        return emit(checked + [f"not accepted: {', '.join(unsettled)}"], "CHECKED", [], "",
                    f"accept {slug} <task> for each task listed, then refresh again")
    if not checked:
        return emit(["evidence staleness"], "PASS", [], "", "no stale task evidence; continue")
    return emit(checked, "PASS", [], "", "stale evidence re-verified; continue with pre-review or the next task")


def design_brief(slug: str, root: str | None, controller: str | None, full: bool = False,
                 decision: str | None = None, context_tokens: int | None = None,
                 verify_by: str | None = None, past_boundary: str | None = None,
                 self_checked: bool = False) -> int:
    import design_gate
    change = Path(resolve_root(root).path) / slug
    plan = Document(change / "plan.md", "plan.md")
    authorization = None
    continue_source = None
    if design_gate.rows(plan) and (number := design_gate.needs_decision(change, plan)):
        if decision is None:
            return emit(["Class inventory", "design round cap"], "BLOCKED", [],
                        f"round {number} is past the cap of {design_gate.ROUND_CAP} recorded design rounds",
                        f"design-brief {slug} --attempt-decision 'continue: <source>' for one more round, or "
                        f"--attempt-decision 'accept: <source>' to carry the open IMPORTANT items into apply as "
                        "obligations (never a BLOCKER); <source> is the deciding record, e.g. `orchestrator D12 "
                        "under mandate D80`")
        kind, source = design_gate.parse_decision(decision)
        if kind == "accept":
            obligations = design_gate.accept(change, source)
            return emit(["design round cap", f"accepted by {source}"], "PASS", ["plan.md"], "",
                        "design gate accepted; the open items are apply obligations in Global constraints; present "
                        "the plan for approval (or apply the orchestrator mandate), then dispatch",
                        f"obligations: {len(obligations)}")
        authorization = f"round {number}, continue — {source}"
        continue_source = source
    elif decision is not None:
        design_gate.parse_decision(decision)
    # Past SHIP_ROUNDS a round with must-not-ship items open changes how they are verified (another method
    # or owner), not only the reviewer: 7.1 r4-r7 and 8.1 r5-r9 repeated the same check of one item.
    method_round = design_gate.needs_method(change, plan) if design_gate.rows(plan) and not full else None
    if method_round and not verify_by:
        return emit(["Class inventory", "round method"], "BLOCKED", [],
                    f"design round {method_round} follows {design_gate.SHIP_ROUNDS} rounds with "
                    f"{design_gate.open_ship_items(plan)} must-not-ship finding(s) open",
                    f"design-brief {slug} --verify-by '<how this round verifies them differently, or who owns "
                    "them>' (e.g. `spike test of the lock order`, `user decides the retry contract`), or drop the "
                    "claim with its residual risk recorded and design-resolve it")
    # 7.1-8.2: propose controllers entered design round 1 at 176-254k and ran rounds up to 373k; only
    # dispatch measured context. The refusal uses dispatch's guard: at the review boundary a fresh session
    # (60-100k before its first step) would leave room for two or three rounds; `status` advises there.
    context_tokens, context_source = observed_context(controller, context_tokens)
    guard = context_limits()["dispatch_guard"]
    if context_tokens is not None and context_tokens >= guard:
        return emit([f"context budget ({context_source})"], "BLOCKED", [],
                    f"controller context is {context_tokens} tokens, at least {guard // 1000}k; "
                    "a design round and its fixes need about 25-40k",
                    f"save the handoff (specadoc_step.py handoff {slug} --file -) and run this design round from a "
                    f"fresh session (specadoc_step.py status {slug})")
    code, _ = boundary_refusal(slug, "review_boundary", context_tokens, context_source, past_boundary,
                               "a design round and its fixes need about 25-40k")
    if code is not None:
        return code
    if not design_gate.rows(plan):
        return emit(["Class inventory"], "BLOCKED", [], "plan.md has no Class inventory rows",
                    "list every new non-test file (File | Layer | Why it exists | Kind) first")
    if violations := design_gate.check_inventory(plan):
        return emit(["Class inventory"], "FAIL", [], "; ".join(v.message for v in violations), "fix the inventory rows")
    if not full and (open_items := design_gate.unresolved(plan)):
        return emit(["Class inventory", "previous findings"], "BLOCKED", [],
                    f"{len(open_items)} item(s) of the recorded round have no resolution: "
                    f"{design_gate.short(open_items)}",
                    f"fix each in spec.md, plan.md or design.md, then design-resolve {slug} --file - with one line "
                    f"per item, {design_gate.RESOLVE_EXAMPLE}; the item list is under `## Design review` in plan.md")
    # 8.1: a reviewer started on a plan with `<...>` placeholders was stopped and run again.
    gate = run_script("validate_change.py", slug, "--phase", "plan", *root_args(root))
    if gate.returncode:
        output = tail(gate.stderr + gate.stdout)
        return emit(["Class inventory", "plan validation"], "FAIL", [],
                    "\n".join(line for line in output.splitlines() if not line.strip().startswith("warning:"))
                    or output, f"fix the plan, then design-brief {slug} again")
    checked = ["Class inventory", "plan validation", *binding_check("reviewer", controller)]
    if continue_source:
        carried = design_gate.carry_important(change, continue_source)
        checked.append(f"carried {len(carried)} IMPORTANT item(s) into Global constraints as apply obligations")
    method = None
    if not self_checked and design_gate.round_state(change)["recorded"] == 0:
        # 8.x: round 1 failed in all nine changes on rules the reviewer brief already held; round 2 passed.
        checklist = Path(__file__).resolve().parents[1] / "references" / "design-self-check.md"
        items = [line for line in checklist.read_text(encoding="utf-8").splitlines()
                 if re.match(r"\d+\. |   \S", line)]
        return emit(["Class inventory", "self-check before round 1"], "BLOCKED", [],
                    "the first design round runs after the controller's own pass over this list",
                    f"fix spec, design and plan for each item below, then design-brief {slug} --self-checked",
                    "\n".join(items))
    if method_round and verify_by:
        design_gate.record_method(change, method_round, verify_by)
        method = verify_by
        checked.append(f"recorded Design round method: round {method_round}")
    path, rereview = design_gate.write_brief(change, full, authorization, method)
    if authorization:
        design_gate.record_continue(change, authorization)
        checked.append(f"recorded Design round authorization: {authorization}")
    route = role_route("reviewer", controller)
    # A new name each round: the run record of the previous round refuses a changed prompt.
    name = f"design-r{design_gate.round_state(change)['recorded'] + 1}"
    start = (f"python3 {SCRIPTS / 'run_role.py'} start --role reviewer --controller-runtime {controller} "
             f"--prompt-file {path} --name {name}" if route and route["dispatch"] == "external"
             else f"the native reviewer with {path}")
    kind = ("re-review of the recorded findings and the changes since; --full for a whole review after a redesign"
            if rereview else "whole review")
    return emit(checked + [f"wrote {path} ({kind})"], "PASS", [], "",
                f"run {start} (strongest reviewer binding, a fresh agent each round); then design-review {slug} "
                "--from-agent <id> (native) or --result-file <reply> (external)")


def reviewer_source(change: Path, source: str | None, agent: str | None, name: str) -> str:
    """The result file to parse: --result-file as given, or the agent's own reply saved to runs/<name>."""
    if source:
        return source
    from reviewer_reply import save_reply
    return str(save_reply(agent, change / "runs" / name))


def design_review(slug: str, root: str | None, source: str | None, controller: str | None,
                  agent: str | None = None, same_reviewer_reason: str | None = None) -> int:
    import design_gate
    change = Path(resolve_root(root).path) / slug
    checked = binding_check("reviewer", controller)
    reviewer = next((item.removeprefix("resolved reviewer ") for item in checked if item.startswith("resolved ")),
                    "host reviewer")
    number = len(list((change / "runs").glob("design-review-*-reply.md"))) + 1
    source = reviewer_source(change, source, agent, f"design-review-{number}-reply.md")
    verdict = design_gate.record(change, source, reviewer, agent, same_reviewer_reason)
    checked += ["reviewer schema", "inventory hash", "recorded Design review"] + ([f"reply saved to {source}"] if agent else [])
    if verdict in ("PASS", design_gate.ACCEPTED):
        if shown := fill_bindings(change / "plan.md", controller):
            checked.append(f"Bindings shown: {shown}")
        text = (change / "plan.md").read_text(encoding="utf-8")
        notes = ("read `### Notes outside the re-review scope` in plan.md and fix the notes that hold before "
                 "approval; " if "### Notes outside the re-review scope" in text else "")
        if uncited := design_gate.uncited_obligations(Document(change / "plan.md", "plan.md")):
            notes += (f"name each design obligation ({design_gate.short(uncited)}, in Global constraints) in the "
                      "`**Obligations:**` field of the task that meets it; ")
        label = "passed" if verdict == "PASS" else f"accepted by the {design_gate.SHIP_RULE}"
        return emit(checked, "PASS", [], "", f"design gate {label}; {notes}present the plan for approval (or "
                    "apply the orchestrator mandate), then dispatch")
    plan = Document(change / "plan.md", "plan.md")
    return emit(checked, "FAIL", [], "design review FAIL; read its findings in plan.md",
                f"close every item ({', '.join(design_gate.unresolved(plan)) or 'none listed'}) in this pass, "
                f"record each with design-resolve {slug} --file -, then design-brief (it writes a re-review of "
                "these items and your changes) and review again")


def design_resolve(slug: str, root: str | None, source: str) -> int:
    """Record where each item of the FAIL design round is resolved, or why it is rejected."""
    import design_gate
    if source != "-" and not Path(source).is_file():
        raise ValueError(f"file does not exist: {source}")
    text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    change = Path(resolve_root(root).path) / slug
    recorded, missing = design_gate.resolve(change, text)
    checked = [f"recorded {', '.join(recorded)}"]
    if missing:
        return emit(checked, "CHECKED", [], "",
                    f"still without a resolution: {', '.join(missing)}; answer them, then design-brief")
    return emit(checked, "PASS", [], "", "every item answered; design-brief writes the re-review")


HANDOFF_LIMIT = 4096


def materials(change):
    return {name: digest(change / name) for name in (*APPROVAL_ARTIFACTS, "plan.md")}


def checkpoint(change):
    path = change / "runs/handoff.json"
    previous = json.loads(path.read_text()).get("materials", {}) if path.exists() else {}
    current = materials(change)
    return dict(materials=current, changed=[k for k in current if previous and current[k] != previous.get(k)])


def write_handoff(slug: str, root: str | None, source: str) -> int:
    """Overwrite the change's session handoff; plan.md keeps only its pointer."""
    if source != "-" and not Path(source).is_file():
        raise ValueError(f"file does not exist: {source}")
    # Input only: a draft in the session temp directory is fine (4.5 was refused for $TMPDIR).
    text = (sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")).strip()
    if not text:
        raise ValueError("handoff is empty")
    change = Path(resolve_root(root).path) / slug
    for name in materials(change):
        source_file = change / name
        if not source_file.is_file():
            continue
        original = source_file.read_text().strip()
        if original:
            text = text.replace(original, f"See {source_file}")
        for paragraph in re.split(r"\n\s*\n", original):
            if len(paragraph) >= 160:
                line = original[:original.index(paragraph)].count("\n") + 1
                text = text.replace(paragraph, f"See {source_file} line {line}")
    size = len((text + "\n").encode("utf-8"))
    if size > HANDOFF_LIMIT:
        return emit(["handoff size"], "FAIL", [], f"handoff is {size} bytes (> {HANDOFF_LIMIT})",
                    "keep current state, next step and open risks; move settled decisions to plan.md "
                    "Confirmed decisions and task results to Accepted result")
    path = Path(resolve_root(root).path) / slug / "runs" / "handoff.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
    info = checkpoint(change)
    approval = change / "runs/approval.json"
    info["approval"] = json.loads(approval.read_text()) if approval.exists() else None
    info["required"] = {phase: reading(phase) for phase in ("propose", "apply")}
    save(path.with_suffix(".json"), info)
    return emit(["handoff size", f"wrote {path} ({size} bytes)"], "CHECKED", [], "",
                "a new session runs status, then reads this file instead of re-reading plan.md")


def status(slug: str, root: str | None, controller: str | None = None,
           context_tokens: int | None = None, *, as_json: bool = False) -> int:
    """Compact read-only state for a controller or orchestrator; replaces re-reading plan.md.
    `as_json` prints one object with the same facts and a `next.kind` a driver script can branch on."""
    from validate_change import TASK_CHECKBOX, evidence_staleness, final_commands, final_run_problem, latest_review_round

    def done(data: dict, lines: list[str]) -> int:
        print(json.dumps({"change": slug, **data}, ensure_ascii=False) if as_json else "\n".join(lines))
        return 0
    change = Path(resolve_root(root).path) / slug
    plan_path = change / "plan.md"
    record = Path(resolve_root(root).path) / "archive" / slug / "record.md"
    if not plan_path.is_file() and record.is_file():
        return done({"result": "archived", "record": str(record), "next": {"kind": "none", "text": "none"}},
                    [f"change: {slug}; result: ARCHIVED ({record})", "next: none for this change"])
    if not plan_path.is_file():
        text = (f"explore, then init_change.py {slug} --risk <low|medium|high> --scout <report|agent id> "
                "and write spec.md and plan.md")
        return done({"result": "not-started", "next": {"kind": "explore", "text": text}},
                    [f"change: {slug}; result: NOT STARTED ({plan_path} does not exist)", f"next: {text}"])
    plan = Document(plan_path, str(plan_path))
    approval = approval_error(plan)
    import design_gate
    design = ("n/a (no Class inventory)" if not design_gate.rows(plan)
              else design_gate.review_error(plan) or design_gate.passed_label(plan))
    handoff = change / "runs" / "handoff.md"
    drift = approval_drift(change) if not approval else []
    approved = "approved" + (f"; changed since approval: {', '.join(drift)} (re-approve)" if drift else "")
    approval_changed = list(drift)
    lines = [f"change: {slug}; plan.md {plan_path.stat().st_size} bytes; approval: {approval or approved}",
             f"design: {design}",
             f"handoff: {handoff} ({handoff.stat().st_size} bytes)" if handoff.is_file() else "handoff: none"]
    from validate_change import plan_size_warnings
    lines += [f"size: {warning}" for warning in plan_size_warnings(plan)]
    working, stale, waiting, unstarted, task_rows = [], [], [], [], []
    for task, start, end in plan.blocks("Tasks", "T"):
        fields = task_fields(plan, start, end)
        owner = fields.get("Owner", "-").strip().lower() or "-"
        state_path = change / "runs" / f"{task}-baseline.json"
        try:
            state = json.loads(state_path.read_text(encoding="utf-8")).get("state", "unknown")
        except (OSError, ValueError, AttributeError):
            state = None
        stale_reason = None
        if state is None:
            marks = [m["mark"] for line in plan.lines[start:end] if (m := TASK_CHECKBOX.match(line))]
            state = "complete (no task state)" if marks and " " not in marks else "not started"
            if state == "not started":
                unstarted.append(task)
        elif state in SETTLED_STATES:
            fresh, reason = evidence_staleness(change / "runs", task, fields.get("Files", ""))
            if fresh is False:
                stale.append(task)
                stale_reason = reason
                state += f", stale: {reason}"
            if state.startswith("external-pending"):
                waiting.append(task)
        else:
            working.append(task)
        lines.append(f"  {task} {owner} {state}")
        task_rows.append({"id": task, "owner": owner, "state": state.split(",")[0], "stale": stale_reason})
    if tidy_state := tidy_status(change):
        lines.append(f"tidy: {tidy_state}")
    latest = latest_review_round(plan)
    outcome = latest[1].get("Outcome", "").strip() if latest else ""
    lines.append(f"review: {latest[0]} {outcome or 'missing'} ({latest[1].get('Type', '-').strip()}"
                 f"{', stale' if round_is_stale(latest[1]) else ''})" if latest else "review: none")
    pending = bool(latest) and outcome.upper() not in ("PASS", "FAIL")
    final = final_commands(Path.cwd())
    final_problem = final_run_problem(change, Path.cwd(), final) if final else None
    if final:
        lines.append(f"final run: {final_problem or 'PASS, covers the current Review scope'}")
    stale_round = bool(latest) and round_is_stale(latest[1])
    if design_gate.rows(plan) and design_gate.review_error(plan):
        next_kind = "design-review"
        next_step = f"design review: specadoc_step.py design-brief {slug}, reviewer, design-review"
    elif approval:
        next_kind = "approval"
        next_step = "obtain plan approval"
    elif drift and pending:
        next_kind = "withdraw-and-reapprove"
        next_step = (f"{', '.join(drift)} changed while {latest[0]} is pending: pre-review {slug} --withdraw, "
                     "then approve, then pre-review again")
    elif drift:
        next_kind = "re-approve"
        next_step = f"re-approve ({', '.join(drift)} changed): approve {slug} --by <user|orchestrator> --source '<decision>'"
    elif working:
        next_kind = "finish-task"
        next_step = f"finish {working[0]}: report, then accept"
    elif stale:
        next_kind = "refresh"
        next_step = f"specadoc_step.py refresh {slug} ({', '.join(stale)})"
    elif unstarted:
        errors = readiness(plan, unstarted[0])
        next_kind = "dispatch" if not errors else "task-not-ready"
        next_step = (f"dispatch {unstarted[0]}" if not errors
                     else f"{unstarted[0]} not ready: {'; '.join(errors)}")
    elif stale_round:
        cause = latest[1].get("Stale reason", "").split(";")[0].strip()
        kind = ("re-review" if "content changed" in cause
                else latest[1].get("Type", "re-review").strip() or "re-review")
        next_kind = "stale-round"
        next_step = f"pre-review --review-type {kind} ({latest[0]} stale: {cause}; it uses no review allowance)"
    elif not latest and tidy_missing(change):
        next_kind = "scope-and-tidy"
        next_step = (f"scope {slug} (Review scope from the diff), then tidy {slug}: one worker pass over it "
                     f"(runs/{TIDY_BRIEF}), then refresh {slug}, then pre-review")
    elif not latest and final_problem:
        next_kind = "final-run"
        next_step = (f"finalize {slug} --run: verification.final once before the first review ({final_problem}), "
                     "then pre-review")
    elif not latest or outcome.upper() == "FAIL":
        next_kind = "pre-review"
        next_step = "pre-review" + (" --review-type re-review after fixing the findings" if latest else "")
    elif outcome.upper() not in ("PASS", "FAIL"):
        next_kind = "reviewer"
        next_step = f"run the reviewer for {latest[0]}, then review-result"
    elif drift := review_drift(plan, change, latest):
        next_kind = "re-review"
        next_step = f"pre-review --review-type re-review ({drift})"
    elif capability := capability_gap(change, resolve_root(root).path, slug):
        next_kind = "capability-specs"
        next_step = f"apply step 9: update capability specs before the final gate ({capability})"
    elif waiting:
        next_kind = "external-result"
        next_step = f"external-result {waiting[0]} after its external run"
    elif final_problem:
        next_kind = "final-run"
        next_step = f"finalize {slug} --run ({final_problem}), then validate_change.py {slug} --phase final"
    else:
        next_kind = "final-gate"
        next_step = f"validate_change.py {slug} --phase final"
    lines.append(f"next: {next_step}")
    context_tokens, context_source = observed_context(controller, context_tokens)
    advice = ""
    if context_tokens is None:
        lines.append("context: not reported (pass --context-tokens from the host's observed count)")
    else:
        # Apply has not started yet: the plan-approval phase boundary.
        apply_start = next_step.startswith("dispatch ") and len(unstarted) == len(plan.blocks("Tasks", "T"))
        # Locally ready: review passed and only the final gate or an external run remains.
        locally_ready = bool(latest) and outcome.upper() == "PASS" and not (working or stale or unstarted)
        # A stale round re-run on an unchanged diff needs no fixes (~5–6k), not a fresh session.
        rerun = stale_round and "content changed" not in latest[1].get("Stale reason", "")
        limits = context_limits()
        phase, review = limits["phase_boundary"] // 1000, limits["review_boundary"] // 1000
        if context_tokens >= limits["phase_boundary"] and apply_start:
            advice = ("; phase boundary: write the handoff and dispatch from a fresh session; dispatch refuses "
                      f"here without --past-boundary (at least {phase}k)")
        elif context_tokens >= limits["review_boundary"] and next_kind == "design-review":
            advice = ("; review boundary: write the handoff and run the design round in a fresh session; "
                      f"design-brief refuses here without --past-boundary (at least {review}k)")
        elif context_tokens >= limits["review_boundary"] and next_step.startswith("pre-review") and not rerun:
            advice = ("; review boundary: write the handoff and review in a fresh session; pre-review refuses "
                      f"here without --past-boundary (at least {review}k)")
        elif context_tokens >= limits["phase_boundary"] and locally_ready:
            advice = ("; phase boundary: locally ready; continue for the final gate, but start a later fix "
                      f"in a fresh session (at least {phase}k)")
        lines.append(f"context: {context_tokens} tokens ({context_source}){advice}")
    return done({
        "result": "active", "plan_bytes": plan_path.stat().st_size,
        "approval": {"ok": not approval and not approval_changed, "error": approval or None, "changed": approval_changed},
        "design": design, "handoff": str(handoff) if handoff.is_file() else None,
        "size_warnings": plan_size_warnings(plan), "tasks": task_rows, "tidy": tidy_status(change) or None,
        "review": ({"round": latest[0], "outcome": outcome or None, "type": latest[1].get("Type", "-").strip(),
                    "stale": round_is_stale(latest[1])} if latest else None),
        "final_run": ({"commands": final, "ok": not final_problem, "problem": final_problem} if final else None),
        "next": {"kind": next_kind, "text": next_step},
        "context": {"tokens": context_tokens, "source": context_source, "advice": advice.lstrip("; ") or None},
    }, lines)


APPROVAL_ARTIFACTS = ("spec.md", "design.md")


def plan_bindings(plan_path: Path, controller: str | None) -> str:
    """`role runtime/model/effort` for the roles this plan dispatches, or "" when unresolvable."""
    try:
        from role_routing import plan_roles, resolve_role
        runtime = default_controller(controller)
        if not runtime:
            return ""
        routes = [resolve_role(Path.cwd(), role, runtime) for role in sorted(plan_roles(plan_path))]
    except (OSError, ValueError):
        return ""
    return ", ".join(f"{r['role']} {r['runtime']}/{r['model']}/{r['effort']}" for r in routes)


def fill_bindings(plan_path: Path, controller: str | None) -> str:
    """Write the resolved role bindings over a pending `Bindings shown` line; "" when nothing was written.
    Four runs in a row the controller replaced `Pending` with a heredoc before the plan checkpoint."""
    from validate_change import PENDING
    lines = plan_path.read_text(encoding="utf-8").splitlines()
    index = next((i for i, line in enumerate(lines) if line.startswith("**Bindings shown:**")), None)
    if index is None:
        return ""
    current = lines[index].removeprefix("**Bindings shown:**").strip()
    if not (placeholder(current) or PENDING.search(current)) or not (shown := plan_bindings(plan_path, controller)):
        return ""
    lines[index] = f"**Bindings shown:** {shown}  "
    plan_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return shown


def approve(slug: str, root: str | None, by: str, source: str, bindings: str | None = None,
            controller: str | None = None) -> int:
    """Record plan approval and its provenance; hash the approved spec and design.

    Replaces hand-written Status/Approved at lines and hand-computed sha256 sums
    (3.7, 3.8). `by` is `user` for a direct decision, `orchestrator` for a
    decision under a recorded user mandate, which `source` must name.
    """
    checked = ["approval source", "validate plan"]
    if placeholder(source):
        raise ValueError("--source must quote the user's decision or name the mandate and decision")
    change = Path(resolve_root(root).path) / slug
    plan_path = change / "plan.md"
    plan = Document(plan_path, str(plan_path))
    if "Plan approval" not in plan.sections:
        raise ValueError("plan.md has no Plan approval section")
    import design_gate
    if design_gate.rows(plan) and (error := design_gate.review_error(plan)):
        return emit(checked + ["design review"], "BLOCKED", [], error, "finish the design review before approval")
    # An obligation the design gate deferred or accepted is met by a named task, or nobody owns it
    # (8.2 r5: a real privacy defect would have survived only as such an obligation).
    if uncited := design_gate.uncited_obligations(plan):
        return emit(checked + ["design obligations"], "BLOCKED", [],
                    f"design obligation(s) {design_gate.short(uncited)} in Global constraints are named by no task",
                    "add each id to the `**Obligations:**` field of the task that meets it, then approve")
    latest = latest_review_round(plan)
    if latest and latest[1].get("Outcome", "").strip().upper() not in ("PASS", "FAIL"):
        return emit(checked + ["review round"], "BLOCKED", [],
                    f"{latest[0]} is recorded but not reviewed; an approval change now would make it stale",
                    f"pre-review {slug} --withdraw, then approve, then pre-review again")
    gate = run_script("validate_change.py", slug, "--phase", "plan", *root_args(root))
    if gate.returncode:
        return emit(checked, "BLOCKED", [], tail(gate.stderr + gate.stdout), "fix the plan, then approve")
    from task_brief import brief_errors
    errors = brief_errors(change, plan)
    checked.append("all task briefs")
    if errors:
        return emit(checked, "BLOCKED", [], "; ".join(errors), "fix task briefs before approval")
    start, end = plan.sections["Plan approval"]
    body = plan.lines[start:end]
    current = next((m[1].strip() for line in body if (m := re.match(r"\*\*Bindings shown:\*\*\s*(.*)", line))), "")
    shown = " ".join((bindings or current).split())
    from validate_change import PENDING
    if placeholder(shown) or PENDING.search(shown):
        suggested = plan_bindings(plan_path, controller)
        command = (f"approve {slug} --by {by} --source '<as before>' --bindings '{suggested}' (show these to the "
                   "approver)" if suggested else "role_routing.py --controller-runtime <rt> --change "
                   f"{slug} --dry-run --compact, then approve with --bindings '<role runtime/model/effort, ...>'")
        return emit(checked, "BLOCKED", [], "plan.md has no Bindings shown; pass --bindings", command)
    at = timestamp()
    provenance = (f"user decision: {' '.join(source.split())}" if by == "user"
                  else f"orchestrator decision under user mandate: {' '.join(source.split())}")
    values = {"Status": "Approved", "Bindings shown": shown, "Approved at": at, "Approval provenance": provenance}
    for key, value in values.items():
        pattern = re.compile(rf"\*\*{re.escape(key)}:\*\*")
        index = next((i for i, line in enumerate(body) if pattern.match(line)), None)
        line = f"**{key}:** {value}" + ("  " if key != "Approval provenance" else "")
        if index is None:
            last = max((i for i, text in enumerate(body) if text.startswith("**")), default=0)
            body.insert(last + 1, line)
        else:
            body[index] = line
    lines = plan.lines[:start] + body + plan.lines[end:]
    # 6.15: the controller set these two by `sed` after approving.
    first_section = next((i for i, line in enumerate(lines) if line.startswith("## ")), len(lines))
    for i in range(first_section):
        if lines[i].startswith("**Status:**"):
            lines[i] = "**Status:** Approved, apply not started  "
            break
    for i, line in enumerate(lines):
        if line.startswith("**Plan checkpoint:**"):
            lines[i] = f"**Plan checkpoint:** Approved ({' '.join(source.split())})"
            break
    text = "\n".join(lines).rstrip("\n") + "\n"
    plan_path.write_text(text, encoding="utf-8")
    record = {"by": by, "bindings": shown, "source": " ".join(source.split()), "at": at,
              "artifacts": {name: digest(change / name) for name in APPROVAL_ARTIFACTS if (change / name).is_file()}}
    (change / "runs").mkdir(exist_ok=True)
    save(change / "runs" / "approval.json", record)
    return emit(checked + ["recorded approval"], "PASS", ["plan.md", "runs/approval.json"], "",
                "approval recorded; start apply (status, then dispatch)")


def review_type_of(change: Path, identifier: str) -> str:
    """The Type of a recorded round (initial or re-review)."""
    plan = Document(change / "plan.md", "plan.md")
    for found, start, end in plan.blocks("Review result", "G"):
        if found == identifier:
            return task_fields(plan, start, end).get("Type", "re-review").strip() or "re-review"
    return "re-review"


def approval_drift(change: Path) -> list[str]:
    """Approved artifacts that changed after `approve`."""
    try:
        record = json.loads((change / "runs" / "approval.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [name for name, value in (record.get("artifacts") or {}).items() if digest(change / name) != value]


def capability_gap(change: Path, artifact_root: str, slug: str) -> str:
    """First capability promotion still missing after review (apply step 9), or ''."""
    spec_path = change / "spec.md"
    if not spec_path.is_file():
        return ""
    from archive_change import capability_findings
    _, messages = capability_findings(Document(spec_path, str(spec_path)), artifact_root.rstrip("/"), slug)
    return messages[0] if messages else ""


def review_drift(plan: Document, change: Path, latest: tuple) -> str:
    """Why the latest PASS no longer covers the change: a changed diff or an unreviewed task.

    Test- or prose-only MINOR fixes after a MINOR-only PASS need no round (`tdd-and-review.md`),
    the same rule the final gate applies (`review_snapshot.verify_latest`).
    """
    from review_snapshot import NON_EXECUTABLE, SnapshotError, compute, manifest_hash
    from validate_change import expand_ids, minor_only_pass
    reasons = []
    try:
        current = compute(change, Path.cwd())
        if manifest_hash(current) != latest[1].get("Snapshot", "").strip():
            paths = sorted({path for values in diff(latest[2] or {}, current).values() for path in values})
            exempt = (latest[2] is not None and minor_only_pass(plan, latest[0]) and CONTRACT_KEY not in paths
                      and paths and all(NON_EXECUTABLE.search(path) for path in paths))
            if not exempt:
                reasons.append(f"diff changed since {latest[0]}")
    except SnapshotError as exc:
        reasons.append(f"Review scope cannot be hashed: {exc}")
    header = "\n".join(line for _, line in plan.body("Review result"))
    if match := re.search(r"\*\*Reviewed tasks:\*\*\s*(.+)", header):
        unreviewed = [task for task, _, _ in plan.blocks("Tasks", "T") if task not in expand_ids(match[1], "T")]
        if unreviewed:
            reasons.append(f"{', '.join(unreviewed)} not reviewed")
    return "; ".join(reasons)


def amend(slug: str, task: str, root: str | None, allowed: list[str], controller_paths: list[str], reason: str,
          derived: list[str] | None = None) -> int:
    if placeholder(reason):
        raise ValueError("scope amendment needs the controller's concrete reason")
    change = Path(resolve_root(root).path) / slug
    baseline_path = change / "runs" / f"{task}-baseline.json"
    record = json.loads(baseline_path.read_text())
    plan_path = change / "plan.md"
    plan = Document(plan_path, str(plan_path))
    if error := approval_error(plan):
        raise ValueError(error)
    _, _, fields = task_block(plan, task)
    paths = [safe_path(path).as_posix() for path in allowed]
    derived_paths = [safe_path(path).as_posix() for path in derived or []]
    if any(path == resolve_root(root).path or path.startswith(resolve_root(root).path + "/") for path in paths + derived_paths):
        raise ValueError("worker scope cannot include the controller-owned artifact root")
    for path in controller_paths:
        safe_path(path)
    if controller_paths and not paths and not derived_paths and record.get("state") in SETTLED_STATES:
        # A controller edit on accepted work changes no scope: keep the acceptance, let refresh re-verify.
        changes = record.setdefault("controller_changes", {})
        for path in controller_paths:
            changes[path] = digest(Path(path))
        record.setdefault("amendments", []).append({"at": timestamp(), "allow": [], "derived": [],
                                                    "controller_paths": controller_paths, "reason": reason})
        save(baseline_path, record)
        return emit(["explicit controller amendment", f"{task} stays {record['state']}"], "CHECKED",
                    controller_paths, "", f"run refresh {slug} to re-verify stale evidence "
                    "(refresh --controller-path records edits for all tasks at once)")
    scope = record.get("scope", [])
    from validate_change import files_patterns
    if not scope:
        scope = files_patterns(fields["Files"])[0]
    new_scope = list(dict.fromkeys([*scope, *paths]))
    from review_snapshot import task_derived
    old_derived = record.get("derived", task_derived(plan, task)[0])
    new_derived = list(dict.fromkeys([*old_derived, *derived_paths]))
    values = {"Files": ", ".join(f"`{path}`" for path in new_scope), "Scope amendment": reason}
    if new_derived:
        values["Derived files"] = ", ".join(f"`{path}`" for path in new_derived)
    plan_path.write_text(update_task(plan, task, values, reopen=True), encoding="utf-8")
    changes = record.setdefault("controller_changes", {})
    for path in controller_paths:
        changes[path] = digest(Path(path))
    record["scope"] = new_scope
    record["derived"] = new_derived
    from review_snapshot import frozen_contract
    record["frozen"] = frozen_contract(Document(plan_path, str(plan_path)), task)
    record.setdefault("amendments", []).append({"at": timestamp(), "allow": paths, "derived": derived_paths,
                                                "controller_paths": controller_paths, "reason": reason})
    record["state"] = "dispatched"
    record.pop("verification", None)
    save(baseline_path, record)
    # The worker works from its brief: an amendment the brief does not carry is invisible to it.
    brief = run_script("task_brief.py", slug, task, *root_args(root))
    if brief.returncode != 0:
        return emit(["explicit controller amendment", "brief"], "BLOCKED", paths, tail(brief.stderr + brief.stdout),
                    "fix the plan task, then rerun amend")
    return emit(["explicit controller amendment", "brief regenerated"], "CHECKED", paths, "",
                f"retry the same task from the regenerated brief {brief.stdout.strip()}; original baseline is retained")


def task_manifest(slug: str, task: str, root: str | None) -> int:
    """Suggest literal deltas, never edit reports, scope or acceptance decisions."""
    changed, violations, _, failure = scope_state(slug, task, root, ["task manifest"])
    if failure is not None:
        return failure
    if violations:
        return emit(["task manifest"], "FAIL", violations, "changes outside the task scope",
                    "resolve the scope violation; no paths adopted automatically")
    if absent := planned_missing(slug, task, root):
        return emit(["task manifest"], "FAIL", absent, MISSING_REASON, MISSING_NEXT)
    artifact_root = resolve_root(root).path
    from review_snapshot import _under
    paths = [path for path in changed if not _under(path, artifact_root)]
    print(json.dumps({"task": task, "files_changed": paths,
                      "review_scope": [f"- `{path if Path(path).is_file() else '!' + path}`" for path in paths]}, indent=2))
    return 0


TIDY_FILE = "tidy.json"
TIDY_BRIEF = "tidy-brief.md"
TIDY_SKILL = Path(__file__).resolve().parents[2] / "tidy" / "SKILL.md"


def tidy_required() -> bool:
    from specadoc_config import load_config
    return ((load_config(Path.cwd()).get("review") or {}).get("tidy")) == "required"


def tidy_missing(change: Path) -> bool:
    """The project requires a tidy pass before the first initial review and none is recorded."""
    return tidy_required() and not (change / "runs" / TIDY_FILE).is_file()


def tidy_status(change: Path) -> str:
    try:
        record = json.loads((change / "runs" / TIDY_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "required, not recorded" if tidy_required() else ""
    return f"{record.get('outcome', 'recorded')}: {record.get('summary', '-')}"


def tidy(slug: str, root: str | None, *, record: bool = False, summary: str | None = None,
         agent: str | None = None, skip: str | None = None) -> int:
    """One behavior-preserving pass over the whole Review scope before the first initial review.

    Without flags: write runs/tidy-brief.md for one worker. `--record` (the worker's last step)
    or `--skip '<reason>'` (a trivial diff) writes runs/tidy.json, which pre-review requires when
    `.specadoc.json` sets review.tidy: required. Re-reviews never need another pass.
    """
    from review_snapshot import SnapshotError, review_scope
    artifact_root = resolve_root(root).path
    change = Path(artifact_root) / slug
    plan = Document(change / "plan.md", "plan.md")
    try:
        scope = review_scope(plan, Path.cwd(), change)
    except SnapshotError as exc:
        return emit(["review scope"], "BLOCKED", [], str(exc),
                    "fill ## Review scope from the executable diff (apply step 6), then tidy again")
    present = sorted(path for path, state in scope.items() if state == "present")
    target = change / "runs" / TIDY_FILE
    if record or skip is not None:
        if record and skip is not None:
            raise ValueError("use --record or --skip, not both")
        text = " ".join((skip or summary or "").split())
        if placeholder(text):
            raise ValueError("--record needs --summary 'fixed N: ...; skipped M: ... and why'"
                             if record else "--skip needs the reason the diff needs no tidy pass")
        ensure_runs(target.parent)
        changed = tidy_changes(change) if record else []
        checked = ["tidy " + ("skip" if skip is not None else "record")]
        if changed:
            # 5.1: tidy moved a helper into T1's base test class and edited T2's test; refresh then flagged
            # T2–T4 as out of scope and the controller ran amend --allow five times. Recorded tidy edits
            # are no task's scope violation, so refresh re-accepts the tasks unchanged.
            record_controller_changes(change, artifact_root, changed, f"tidy: {text}")
            checked.append("tidy edits recorded for every task's scope check: " + ", ".join(changed))
        save(target, {"at": timestamp(), "outcome": "skipped" if skip is not None else "recorded", "summary": text,
                      "agent": agent, "scope": present, "changed": changed})
        return emit(checked, "PASS", [f"runs/{TIDY_FILE}"], "",
                    f"refresh {slug} (re-accepts tasks whose evidence the tidy edits made stale), "
                    f"then finalize {slug} --run when verification.final is set, then pre-review {slug}")
    if not TIDY_SKILL.is_file():
        return emit(["tidy skill"], "BLOCKED", [], f"tidy skill not installed at {TIDY_SKILL}",
                    f"install the Specadoc tidy companion, or tidy {slug} --skip '<reason>'")
    if not present:
        return emit(["review scope"], "BLOCKED", [], "Review scope lists no present file",
                    f"tidy {slug} --skip 'deletions only'")
    commands: list[str] = []
    for task, _, _ in plan.blocks("Tasks", "T"):
        for command in verification_commands(slug, task, root):
            if command not in commands:
                commands.append(command)
    step = Path(__file__).resolve()
    root_flag = f"--root {root} " if root else ""
    brief = "\n".join([
        f"# Tidy brief: `{slug}`",
        "",
        f"Read and follow `{TIDY_SKILL}` for exactly the files below: the change's executable diff",
        "(Review scope), after every task was accepted and before the independent review.",
        "",
        *[f"- `{path}`" for path in present],
        "",
        "## Rules",
        "",
        "- Behavior-preserving only. Edit only the files above; never edit spec.md, plan.md or anything under "
        f"`{artifact_root}`. Do not commit, stash, reset or start other agents.",
        "- Look across files too: duplicated helpers or test doubles between tasks are in scope.",
        "- Do not fix a correctness or security defect or make an architecture choice; list it in your summary "
        "for the controller.",
        "- After your edits run the formatter once over the files you changed, then these checks:",
        *[f"  - `{command}`" for command in commands],
        f"- Finish with `python3 {step} {root_flag}tidy {slug} --record --summary 'fixed N: <what>; skipped M: "
        "<what and why>; for the controller: <defects or none>'` and return its output. Finding nothing is a "
        "valid result: say so in the summary.",
        "",
    ])
    path = change / "runs" / TIDY_BRIEF
    ensure_runs(path.parent)
    path.write_text(brief, encoding="utf-8")
    save(change / "runs" / TIDY_BASELINE, {"at": timestamp(), "digests": {item: digest(Path(item)) for item in present}})
    return emit(["review scope", "tidy skill", "brief"], "PASS", [f"runs/{TIDY_BRIEF}"], "",
                f"dispatch one worker with {path}; it ends with tidy {slug} --record; then refresh {slug}")


TIDY_BASELINE = "tidy-baseline.json"


def tidy_changes(change: Path) -> list[str]:
    """Review scope files the tidy pass changed or removed since its brief was written."""
    try:
        before = json.loads((change / "runs" / TIDY_BASELINE).read_text(encoding="utf-8")).get("digests", {})
    except (OSError, ValueError, AttributeError):
        return []
    return sorted(path for path, value in before.items()
                  if not Path(path).is_file() or digest(Path(path)) != value)


def review_packet(change, plan, round_id, manifest, files, bounded):
    """Provide a focused comparison without changing review history or round limits."""
    import hashlib
    import difflib
    from validate_change import ids_in
    from review_snapshot import allows_change, task_derived, task_scope
    runs = change / "runs"
    latest = latest_review_round(plan)
    previous = latest[0] if latest else None
    prior_path = runs / f"{previous}-review.json"
    prior = json.loads(prior_path.read_text()) if previous and prior_path.is_file() else {}
    sections = ("Technical approach", "Class inventory", "Files and interfaces", "Global constraints",
                "Confirmed decisions", "Review scope")
    boundary = {heading: list(line for _, line in plan.body(heading))
                for heading in sections if heading in plan.sections}
    tasks = {key: task_fields(plan, start, end) for key, start, end in plan.blocks("Tasks", "T")}
    boundary["tasks"] = {key: [row.get(k) for k in ("Files", "Derived files", "Requirements", "Depends on")]
                         for key, row in tasks.items()}
    boundary["design"] = digest(change / "design.md")
    boundary["contract"] = manifest[CONTRACT_KEY]
    signature = hashlib.sha256(json.dumps(boundary, sort_keys=True).encode()).hexdigest()
    delta = diff(prior.get("manifest", {}), manifest)
    paths = {path for group in delta.values() for path in group if path != CONTRACT_KEY}
    targeted = (bounded and prior.get("boundary") == signature and not delta["added"]
                and not delta["removed"] and not round_is_stale(latest[1]))
    findings = []
    if previous:
        for key, start, end in plan.blocks("Review result", "G"):
            if key == previous:
                findings = [line for line in plan.lines[start:end]
                            if re.match(r"- (BLOCKER|IMPORTANT|MINOR) ", line)]
    affected = {}
    covered = set()
    for key, fields in tasks.items():
        patterns, _ = task_scope(plan, key)
        derived, _ = task_derived(plan, key)
        owned = {path for kind, entries in delta.items() for path in entries
                 if path in paths and allows_change(path, kind, patterns, derived)}
        covered.update(owned)
        if owned:
            affected[key] = dict(requirements=ids_in(fields.get("Requirements", ""), "R"),
                                 verification=fields.get("Evidence"), checks=fields.get("Verification"))
    full = runs / f"{round_id}-head.diff"
    old = runs / f"{previous}-head.diff"
    comparison = None
    if previous and old.is_file() and full.is_file():
        comparison = runs / f"{round_id}-since-{previous}.diff"
        comparison.write_text("".join(difflib.unified_diff(old.read_text().splitlines(True),
                              full.read_text().splitlines(True), fromfile=old.name, tofile=full.name)))
    targeted = targeted and covered == paths and comparison is not None
    packet = dict(scope="targeted" if targeted else "full", previous=previous, findings=findings,
                  boundary=signature, manifest=manifest, changes=delta, tasks=affected,
                  contracts=f"{change}/spec.md#Affected capabilities", full_diff=str(full) if full.exists() else None,
                  comparison=str(comparison) if comparison else None, evidence=files,
                  instruction="Check all findings and changed lines. Expand to full review for any wider impact.")
    path = runs / f"{round_id}-review.json"
    save(path, packet)
    return path, packet["scope"]


def pre_review(slug: str, root: str | None, controller: str | None = None, *,
               review_type: str = "initial", reason: str | None = None,
               decision: str | None = None, record_round: bool = False, withdraw: bool = False, bounded: bool = False,
               context_tokens: int | None = None, past_boundary: str | None = None) -> int:
    change = Path(resolve_root(root).path) / slug
    if record_round and not withdraw:
        plan_path = change / "plan.md"
        latest = latest_review_round(Document(plan_path, str(plan_path)))
        # A stale round re-run on an unchanged diff needs no fixes (~5-6k), not a fresh session.
        rerun = bool(latest) and round_is_stale(latest[1]) and "content changed" not in latest[1].get("Stale reason", "")
        if not rerun:
            tokens, source = observed_context(controller, context_tokens)
            code, _ = boundary_refusal(slug, "review_boundary", tokens, source, past_boundary,
                                       "a review round and its fixes need about 40k")
            if code is not None:
                return code
    if withdraw:
        from review_state import withdraw_round
        identifier = withdraw_round(change)
        return emit(["withdraw pending round"], "PASS", ["plan.md"], "",
                    f"{identifier} withdrawn; settle the approval, then pre-review again")
    if drift := approval_drift(change):
        return emit(["approval current"], "BLOCKED", [],
                    f"{', '.join(drift)} changed since approval; a round recorded now would settle stale",
                    f"approve {slug} --by <user|orchestrator> --source '<decision that covers the change>', then pre-review")
    if record_round and review_type == "initial" and tidy_missing(change):
        return emit(["tidy pass"], "BLOCKED", [],
                    f"no tidy pass recorded (.specadoc.json review.tidy: required)",
                    f"tidy {slug}, dispatch one worker with runs/{TIDY_BRIEF}, refresh {slug}, then pre-review")
    checked = binding_check("reviewer", controller) + ["validate pre-review"]
    extras = ["--review-decision", decision] if decision else []
    gate = run_script("validate_change.py", slug, "--phase", "pre-review", "--next-review-type", review_type,
                      *extras, *root_args(root))
    if gate.returncode != 0:
        result = "BLOCKED" if gate.returncode == 2 else "FAIL"
        return emit(checked, result, [], tail(gate.stderr + gate.stdout), "fix the plan, then rerun pre-review")
    checked.append("snapshot compute")
    snapshot = run_script("review_snapshot.py", "compute", slug, *root_args(root))
    if snapshot.returncode != 0:
        return emit(checked, "BLOCKED", [], tail(snapshot.stderr + snapshot.stdout), "fix Review scope")
    payload = json.loads(snapshot.stdout)
    changed = sorted(path for path in payload["manifest"] if path != CONTRACT_KEY)
    plan = Document(Path(resolve_root(root).path) / slug / "plan.md", "plan.md")
    # 6.1: G2 opened without two files a reopened task added; `scope` then changed Review scope
    # under the open round and the round came back stale.
    from design_gate import added_since_start
    try:
        relative_root = Path(resolve_root(root).path).resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:  # artifact root outside the checkout: nothing of it is in the tree
        relative_root = resolve_root(root).path
    unscoped = [path for path in added_since_start(change, relative_root) or []
                if path not in payload["manifest"] and Path(path).name not in OS_JUNK]
    if unscoped:
        return emit(checked, "BLOCKED", unscoped, "files added during apply are missing from Review scope",
                    f"scope {slug} (or list them in Review scope), then pre-review; never change scope under an open round")
    if record_round:
        from review_state import insert_round
        identifier = insert_round(Path(resolve_root(root).path) / slug, payload, review_type,
                                  reason or ("corrections" if review_type == "re-review" else "implementation"), decision)
        files = review_files(change, identifier, changed)
        packet, scope_kind = review_packet(change, plan, identifier, payload["manifest"], files,
                                           bounded and review_type == "re-review")
        return emit(checked, "PASS", changed, "",
                    f"dispatch independent reviewer for recorded {identifier} ({scope_kind} review, {packet})"
                    + (f"; name {' and '.join(files)} in its brief (the diff against HEAD and git status"
                       f"{', plus design obligations or worker deviations to check' if len(files) > 2 else ''}; "
                       "the reviewer needs no shell)" if files else ""),
                    f"snapshot: {payload['hash']}\npolicy snapshot: {review_policy_hash(plan)}\nmanifest: recorded in plan.md")
    detail = f"snapshot: {payload['hash']}\npolicy snapshot: {review_policy_hash(plan)}\n```json\n{json.dumps(payload['manifest'])}\n```"
    return emit(checked, "PASS", changed, "", "record this snapshot in a new G<n> round and dispatch the reviewer", detail)


def review_files(change: Path, identifier: str, paths: list[str]) -> list[str]:
    """Write the round's diff against HEAD and its git status under runs/; [] outside a git checkout.
    6.7-6.10: the external reviewer's shell refused every git call, so one round could not see the diff
    and the controller prepared these files by hand in the next three steps."""
    literal = sorted({path.lstrip("!") for path in paths})
    if not literal:
        return []
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], capture_output=True, text=True, cwd=Path.cwd())
    try:
        status = git("status", "--short", "--", *literal)
        diff = git("diff", "HEAD", "--", *literal)
        untracked = git("ls-files", "--others", "--exclude-standard", "--", *literal)
    except OSError:
        return []
    if status.returncode or diff.returncode or untracked.returncode:
        return []
    text = diff.stdout
    for path in untracked.stdout.splitlines():
        text += git("diff", "--no-index", "--", "/dev/null", path).stdout
    runs = change / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    written = {runs / f"{identifier}-head.diff": text, runs / f"{identifier}-status.txt": status.stdout}
    from design_gate import obligation_lines
    if obligations := obligation_lines(Document(change / "plan.md", "plan.md")):
        written[runs / f"{identifier}-obligations.md"] = "\n".join([
            "# Design obligations", "", "Each must hold in this diff; an unmet one is an IMPORTANT finding.", "",
            *obligations.values()]) + "\n"
    decided: list[str] = []
    for report in sorted(runs.glob("T*-report.md"), key=lambda path: int(re.match(r"T(\d+)", path.name)[1])):
        parts = report.read_text(encoding="utf-8").split("\n## Deviations\n", 1)
        if len(parts) == 2:
            decided += [line for line in parts[1].split("\n## ", 1)[0].splitlines() if line.startswith("- ")]
    if decided:
        written[runs / f"{identifier}-deviations.md"] = "\n".join([
            "# Worker deviations from their briefs", "",
            "Check each kept one against the spec; a reverted one must be gone from the diff.", "", *decided]) + "\n"
    for path, content in written.items():
        path.write_text(content, encoding="utf-8")
    return [path.as_posix() for path in written]


REPORT_STATUS = re.compile(r'"status":\s*"(?P<status>DONE_WITH_CONCERNS|DONE|NEEDS_CONTEXT|BLOCKED)"')
WAIT_NEXT = {"DONE": "accept {slug} {task}",
             "DONE_WITH_CONCERNS": "resolve or record each concern, then accept {slug} {task}",
             "NEEDS_CONTEXT": "add exactly the named context and dispatch again (foreground)",
             "BLOCKED": "make the missing decision (or ask), update the plan, then dispatch again"}


def git_lines(*args: str) -> list[str]:
    result = subprocess.run(["git", *args], capture_output=True, text=True, cwd=Path.cwd())
    if result.returncode != 0:
        raise ValueError(f"git {' '.join(args)}: {(result.stderr or result.stdout).strip()}")
    return [line for line in result.stdout.splitlines() if line.strip()]


OS_JUNK = {".DS_Store", "Thumbs.db", "desktop.ini"}


def scope(slug: str, root: str | None, *, base: str = "HEAD", dry_run: bool = False,
          exclude: list[str] | None = None) -> int:
    """Fill `## Review scope` from the executable diff: tracked changes since `base` plus untracked
    files, relative to the current directory, without Specadoc artifacts (4.9–4.11: every apply
    controller wrote the section by hand, and tidy refused the template paragraph left in it)."""
    artifact_root = Path(resolve_root(root).path).resolve()
    change = artifact_root / slug
    plan_path = change / "plan.md"
    plan = Document(plan_path, str(plan_path))
    if "Review scope" not in plan.sections:
        return emit(["review scope"], "BLOCKED", [], "plan.md has no ## Review scope section",
                    "add the section from assets/plan-template.md, then rerun scope")
    try:
        changed = git_lines("diff", "--name-status", "--relative", "--no-renames", base)
        untracked = git_lines("ls-files", "--others", "--exclude-standard")
    except ValueError as exc:
        return emit(["git"], "BLOCKED", [], str(exc), "run scope from the repository the plan describes")
    present: set[str] = set()
    deleted: set[str] = set()
    for line in changed:
        status, _, path = line.partition("\t")
        (deleted if status.startswith("D") else present).add(path.strip())
    present.update(path.strip() for path in untracked)
    cwd = Path.cwd().resolve()

    def artifact(path: str) -> bool:
        return (cwd / path).resolve().is_relative_to(artifact_root)
    import fnmatch

    def unwanted(path: str) -> bool:
        # 5.1: an untracked .DS_Store entered Review scope and was removed with sed over plan.md.
        return Path(path).name in OS_JUNK or any(fnmatch.fnmatch(path, pattern) for pattern in exclude or [])
    skipped = sorted(path for path in present | deleted if artifact(path))
    dropped = sorted(path for path in present | deleted if not artifact(path) and unwanted(path))
    present = {path for path in present if not artifact(path) and not unwanted(path) and (cwd / path).is_file()}
    deleted = {path for path in deleted if not artifact(path) and not unwanted(path) and not (cwd / path).exists()}
    checked = [f"git diff vs {base} + untracked", f"{len(present)} present, {len(deleted)} deleted"]
    if skipped:
        checked.append(f"artifacts left out: {', '.join(skipped)}")
    if dropped:
        checked.append(f"excluded: {', '.join(dropped)}")
    if not present and not deleted:
        return emit(checked, "BLOCKED", [], f"no executable diff against {base}",
                    "pass --base <rev> when the step's changes are already committed")
    bullets = [f"- `{path}`" for path in sorted(present)] + [f"- `!{path}`" for path in sorted(deleted)]
    if dry_run:
        return emit(checked + ["dry run"], "CHECKED", [], "", "rerun without --dry-run to write plan.md",
                    "\n".join(bullets))
    start, end = plan.sections["Review scope"]
    text = "\n".join(plan.lines[:start + 1] + [""] + bullets + [""] + plan.lines[end:]).rstrip("\n") + "\n"
    plan_path.write_text(text, encoding="utf-8")
    return emit(checked, "PASS", ["plan.md"], "", f"tidy {slug} when it is not recorded yet, else pre-review {slug}",
                "\n".join(bullets))


FINAL_PROOFS = (
    ("requirement maps", "matrix"), ("acceptance scenario", "matrix"), ("focused", "tasks"),
    ("regression", "observed"), ("lint", "observed"), ("build", "observed"),
    ("independent", "review"), ("blocker", "blocker"), ("important", "important"),
)


def unaccepted_tasks(plan: Document, change: Path) -> list[str]:
    """Tasks whose recorded state does not prove them: not complete, not accepted, or stale."""
    from validate_change import evidence_staleness
    unproven = []
    for task, t_start, t_end in plan.blocks("Tasks", "T"):
        fields = task_fields(plan, t_start, t_end)
        try:
            state = json.loads((change / "runs" / f"{task}-baseline.json").read_text(encoding="utf-8")).get("state")
        except (OSError, ValueError, AttributeError):
            state = None
        if state is None:
            marks = [m["mark"] for line in plan.lines[t_start:t_end] if (m := TASK_CHECKBOX.match(line))]
            if not marks or " " in marks:
                unproven.append(f"{task} not complete")
            continue
        if state != "accepted":
            unproven.append(f"{task} {state}")
            continue
        fresh, reason = evidence_staleness(change / "runs", task, fields.get("Files", ""))
        if fresh is False:
            unproven.append(f"{task} stale ({reason})")
    return unproven


def run_final(slug: str, change: Path, timeout: float) -> tuple[str | None, int | None]:
    """Run `.specadoc.json` `verification.final` once and record it in runs/final-verification.json with
    the Review scope snapshot it proves. Returns (observed text, None) or (None, emitted exit code)."""
    from validate_change import FINAL_RUN, final_commands, snapshot_hash
    try:
        commands = final_commands(Path.cwd())
    except ValueError as exc:
        return None, emit(["verification.final"], "BLOCKED", [], str(exc), "fix .specadoc.json")
    if not commands:
        return None, emit(["verification.final"], "BLOCKED", [], ".specadoc.json sets no verification.final",
                          "run the whole suite and gates yourself, then finalize --observed '<command, result>'")
    plan_path = change / "plan.md"
    if unproven := unaccepted_tasks(Document(plan_path, str(plan_path)), change):
        # 5.1: the whole suite ran (3 min) while three tasks waited for re-acceptance after amend.
        return None, emit(["task states"], "BLOCKED", [], "the whole suite runs once over accepted code; "
                          + "; ".join(unproven), f"accept or refresh {slug} first, then finalize --run")
    snapshot = snapshot_hash(change, Path.cwd())
    if snapshot is None:
        return None, emit(["review scope"], "BLOCKED", [], "Review scope cannot produce a snapshot",
                          f"specadoc_step.py scope {slug}, then finalize --run")
    results, logs = [], []
    for command in commands:
        started = time.monotonic()
        try:
            result = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=timeout)
            code, output = result.returncode, result.stdout + result.stderr
        except subprocess.TimeoutExpired:
            code, output = None, f"timed out after {timeout:g}s"
        results.append({"command": command, "exit": code, "seconds": round(time.monotonic() - started)})
        logs.append(f"$ {command}\n{output}")
    runs = ensure_runs(change / "runs")
    log = runs / "final-verification.log"
    log.write_text("\n".join(logs), encoding="utf-8")
    passed = all(item["exit"] == 0 for item in results)
    record = {"at": timestamp(), "commands": commands, "results": results, "passed": passed, "snapshot": snapshot}
    (runs / FINAL_RUN).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    summary = "; ".join(f"`{item['command']}` exit {item['exit']} ({item['seconds']} s)" for item in results)
    if not passed:
        failed = next(i for i, item in enumerate(results) if item["exit"] != 0)
        return None, emit(commands, "FAIL", [f"runs/{FINAL_RUN}"], summary,
                          f"fix the failure (executable fixes go to a worker; log: {log}), then finalize --run again",
                          tail(logs[failed]))
    return f"{summary} (finalize --run, runs/final-verification.log)", None


def collect_execution_tokens(slug: str, root: str | None, change: Path) -> list[str]:
    """Append this Claude controller's and the settled external runs' tokens before the evidence is read
    (6.13: collected by hand; passing an external run alone dropped the controller transcript)."""
    import os
    if not os.environ.get("CLAUDE_CODE_SESSION_ID"):
        return []
    from collect_tokens import current_claude_transcript, ledger_sessions
    plan = (change / "plan.md").read_text(encoding="utf-8")
    block = plan.split("Execution tokens:", 1)[1].split("\n\n", 1)[0] if "Execution tokens:" in plan else ""
    if "Execution tokens:" in plan and not PENDING_TOKENS.search(block):
        return []
    def settled(path: Path) -> bool:
        try:
            return "usage" in json.loads(path.read_text(encoding="utf-8") or "{}")
        except (OSError, ValueError):
            return False  # a half-written record is not evidence; collect_tokens names it when passed alone
    runs = sorted(path for path in (change / "runs").glob("*.run.json") if settled(path))
    sources = [str(path) for path in ledger_sessions(change, "apply")]
    if (current := current_claude_transcript()) and str(current) not in sources:
        sources.append(str(current))
    if not sources and not runs:
        return []
    args = [slug, *sources, "--mode", "apply", "--harness", "claude", "--append", *root_args(root),
            *[item for path in runs for item in ("--external-run", str(path))]]
    collected = run_script("collect_tokens.py", *args)
    if collected.returncode:
        return [f"execution tokens not collected: {tail(collected.stderr + collected.stdout)}"]
    return [f"execution tokens collected ({len(sources)} session(s), {len(runs)} external run(s))"]


PENDING_TOKENS = re.compile(r"Pending|<per-execution", re.I)


def finalize(slug: str, root: str | None, *, observed: str | None = None, requirements: str | None = None,
             run: bool = False, timeout: float = 1800, residual: str | None = None) -> int:
    """Tick the `## Final verification` boxes the recorded state proves, drop the Round log template
    example, and name what the controller still owns (4.9–4.11: three apply controllers edited the
    checklist, the matrix and the template placeholders with python heredocs). `--run` executes
    `verification.final` itself, so the whole-suite proof is a record, not a claim."""
    from validate_change import CHECKBOX, RECORDED_FINDING
    change = Path(resolve_root(root).path) / slug
    plan_path = change / "plan.md"
    checked: list[str] = collect_execution_tokens(slug, root, change)
    plan = Document(plan_path, str(plan_path))
    if run:
        ran, failure = run_final(slug, change, timeout)
        if failure is not None:
            return failure
        observed = f"{ran}; {observed}" if observed else ran
        checked.append(f"verification.final PASS: {ran}")
    lines = list(plan.lines)
    # 1. The Round log guidance and its indented example are template text once a real round exists.
    if "Review result" in plan.sections:
        start, end = plan.sections["Review result"]
        log = next((i for i in range(start, end) if lines[i].strip() == "### Round log"), None)
        if log is not None:
            first = next((i for i in range(log + 1, end) if re.match(r"^###\s+G\d+\b", lines[i])), end)
            keep, guidance, dropped = [], False, 0
            for line in lines[log + 1:first]:
                stripped = line.strip()
                if guidance or stripped.startswith("<") or line.startswith("    ") or stripped == ">":
                    guidance = (guidance or stripped.startswith("<")) and not stripped.endswith(">")
                    dropped += 1
                    continue
                keep.append(line)
            if dropped:
                lines[log + 1:first] = [""] + [line for line in keep if line.strip()] + [""]
                checked.append(f"round log template dropped ({dropped} lines)")
    plan = Document(plan_path, str(plan_path), text="\n".join(lines))
    # 2. Proofs from the recorded state.
    why: dict[str, str] = {}
    unproven = unaccepted_tasks(plan, change)
    proofs = {"tasks": not unproven}
    if unproven:
        why["tasks"] = "; ".join(unproven)
    latest = latest_review_round(plan)
    outcome = latest[1].get("Outcome", "").strip().upper() if latest else ""
    proofs["review"] = bool(latest) and outcome == "PASS" and not round_is_stale(latest[1])
    if not proofs["review"]:
        why["review"] = (f"{latest[0]} {outcome or 'pending'}" + (", stale" if latest and round_is_stale(latest[1]) else "")
                         if latest else "no review round")
    remaining = {"BLOCKER": False, "IMPORTANT": False}
    if "Review result" in plan.sections:
        for _, line in plan.body("Review result"):
            if line.strip() == "### Round log":
                break
            match = re.match(r"^- (BLOCKER|IMPORTANT)\b(.*)$", line.strip())
            if match and "none recorded" not in match[2].lower():
                remaining[match[1]] = True
    if latest and outcome == "PASS":
        _, r_start, r_end = plan.blocks("Review result", "G")[-1]
        for line in plan.lines[r_start:r_end]:
            if (m := RECORDED_FINDING.match(line)) and m["severity"] in remaining:
                remaining[m["severity"]] = True
    for severity in ("BLOCKER", "IMPORTANT"):
        key = severity.lower()
        proofs[key] = proofs["review"] and not remaining[severity]
        if not proofs[key]:
            why[key] = f"{severity} findings recorded" if remaining[severity] else why.get("review", "")
    rows = plan.rows("Requirement-to-check matrix")
    if requirements:
        m_start, m_end = plan.sections["Requirement-to-check matrix"]
        filled = 0
        for i in range(m_start + 1, m_end):
            cells = [cell.strip() for cell in lines[i].strip().strip("|").split("|")] if lines[i].strip().startswith("|") else []
            if len(cells) >= 4 and cells[0] not in ("Requirement", "") and not cells[0].startswith("-") \
                    and PENDING_MATRIX.match(cells[-1]):
                cells[-1] = "PASS"
                lines[i] = "| " + " | ".join(cells) + " |"
                filled += 1
        checked.append(f"matrix: {filled} Pending status(es) set to PASS ({' '.join(requirements.split())})")
        plan = Document(plan_path, str(plan_path), text="\n".join(lines))
        rows = plan.rows("Requirement-to-check matrix")
    pending_rows = [cells[0] for _, cells in rows if cells and PENDING_MATRIX.match(cells[-1])]
    proofs["matrix"] = bool(rows) and not pending_rows
    if not proofs["matrix"]:
        why["matrix"] = (f"rows still Pending: {', '.join(pending_rows)}; finalize {slug} --requirements "
                         "'<the evidence that proves them>'") if pending_rows else "no matrix rows"
    proofs["observed"] = bool(observed)
    if not observed:
        why["observed"] = "pass --observed '<full suite and gates: command, result>'"
    # 3. Tick what is proven; record the observed run.
    if "Final verification" not in plan.sections:
        return emit(checked + ["final verification"], "BLOCKED", [], "plan.md has no ## Final verification section",
                    "add the section from assets/plan-template.md")
    f_start, f_end = plan.sections["Final verification"]
    ticked, left = [], []
    for i in range(f_start + 1, f_end):
        match = CHECKBOX.match(lines[i].strip())
        if not match:
            continue
        label = match["label"].strip()
        if match["mark"] != " ":
            continue
        proof = next((key for needle, key in FINAL_PROOFS if needle in label.lower()), None)
        if proof and proofs.get(proof):
            lines[i] = lines[i].replace("[ ]", "[x]", 1)
            ticked.append(label.rstrip("."))
        else:
            left.append(f"{label.rstrip('.')} ({why.get(proof, 'no recorded proof; tick it by evidence')})")
    if observed:
        text = " ".join(observed.split())
        insert = f_end
        while insert > f_start + 1 and not lines[insert - 1].strip():
            insert -= 1
        lines[insert:insert] = ["", f"Observed ({timestamp()}): {text}"]
        checked.append("observed run recorded")
    filled, pending = fill_completion(lines, plan_path, change, slug, residual)
    if filled:
        checked.append("Completion evidence filled: " + ", ".join(filled))
    left += [f"Completion evidence {label}" for label in pending]
    plan_path.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
    if ticked:
        checked.append("ticked: " + ", ".join(ticked))
    if left:
        checked.append("left to the controller: " + "; ".join(left))
    if left:
        # 6.13, 6.15: a generic hint ended in plan.md edited by heredoc; name each command instead.
        commands = [command for item in left for command in re.findall(r"(?:finalize|collect_tokens\.py) [^;)]*", item)]
        steps = "; ".join(dict.fromkeys(commands)) or "tick the remaining boxes by evidence"
        return emit(checked, "CHECKED", ["plan.md"], "",
                    f"run {steps} (no hand edits of plan.md), then validate_change.py {slug} --phase final")
    return emit(checked, "PASS", ["plan.md"], "", f"validate_change.py {slug} --phase final")


PENDING_MATRIX = re.compile(r"^\s*(Pending|TBD)\b", re.I)
COMPLETION_LABELS = ("Commands:", "Requirement mapping:", "Execution tokens:", "Review rounds:",
                     "Residual risks or waivers:")
PENDING_EVIDENCE = re.compile(r"^(?:Pending|TBD|R\d+\s*->\s*Pending|<[^>\n]+>)$", re.I)
ROUND_FIELD = re.compile(r"^- \*\*(?P<key>[^*]+):\*\*\s*(?P<value>.*)$")


def fill_completion(lines: list[str], plan_path: Path, change: Path, slug: str,
                    residual: str | None = None) -> tuple[list[str], list[str]]:
    """Write the blocks of `## Completion evidence` that recorded state owns, in place: Commands from the
    `finalize --run` record (else the Observed line), Requirement mapping from the matrix, Review rounds
    from the G blocks, Residual risks from `--residual`. Each call rewrites them from that state, so a later
    round or run replaces an earlier fill (5.2: G2 PASS never reached Review rounds and the run time stayed
    the first one). Execution tokens stay with `collect_tokens.py --append` (4.9–5.2: apply controllers
    filled this section with python heredocs)."""
    plan = Document(plan_path, str(plan_path), text="\n".join(lines))
    if "Completion evidence" not in plan.sections:
        return [], []
    start, end = plan.sections["Completion evidence"]
    content: dict[str, list[str]] = {}
    try:
        record = json.loads((change / "runs" / "final-verification.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    if isinstance(record, dict) and record.get("passed"):
        content["Commands:"] = [f"{item['command']}: exit {item['exit']} ({item['seconds']} s), finalize --run "
                                f"{record.get('at', '')}" for item in record.get("results", [])]
    elif "Final verification" in plan.sections:
        observed = [line.strip() for _, line in plan.body("Final verification") if line.startswith("Observed (")]
        if observed:
            content["Commands:"] = [observed[-1]]
    rows = [cells for _, cells in plan.rows("Requirement-to-check matrix") if cells]
    if rows and not any(PENDING_MATRIX.match(cells[-1]) for cells in rows):
        content["Requirement mapping:"] = [f"{cells[0]} -> {' / '.join(cells[1:-1])}: {cells[-1]}" for cells in rows]
    rounds = []
    for identifier, r_start, r_end in plan.blocks("Review result", "G"):
        fields = {m["key"].strip(): m["value"].strip() for line in plan.lines[r_start:r_end]
                  if (m := ROUND_FIELD.match(line.strip()))}
        found = sum(1 for line in plan.lines[r_start:r_end] if line.strip().startswith(("- BLOCKER (", "- IMPORTANT (",
                                                                                        "- MINOR (")))
        rounds.append(f"{identifier} {fields.get('Type', '?')}: {fields.get('Outcome', '?')}"
                      + (f", {found} finding(s)" if found else ""))
    if rounds:
        content["Review rounds:"] = rounds
    if residual and residual.strip():
        content["Residual risks or waivers:"] = [" ".join(residual.split())]
    filled, pending = [], []
    i = start + 1
    while i < end:
        label = lines[i].strip()
        if label not in COMPLETION_LABELS:
            i += 1
            continue
        j = i + 1
        while j < end and lines[j].strip() and not lines[j].strip().startswith("```") \
                and lines[j].strip() not in COMPLETION_LABELS:
            j += 1
        block = [line.strip() for line in lines[i + 1:j]]
        unfilled = not block or all(PENDING_EVIDENCE.match(line) for line in block)
        if label in content and block != content[label]:
            lines[i + 1:j] = content[label]
            end += len(content[label]) - (j - i - 1)
            j = i + 1 + len(content[label])
            filled.append(label.rstrip(":") + ("" if unfilled else " (refreshed)"))
        elif unfilled and label not in content:
            if label == "Execution tokens:":
                import os
                command = (f"collect_tokens.py {slug} --mode apply --harness claude --append"
                           if os.environ.get("CLAUDE_CODE_SESSION_ID")
                           else f"collect_tokens.py {slug} --mode <mode> --harness <h> --append")
                pending.append(f"Execution tokens ({command})")
            elif label == "Requirement mapping:":
                pending.append(f"Requirement mapping (finalize {slug} --requirements '<the evidence that proves the "
                               "matrix rows>')")
            elif label == "Residual risks or waivers:":
                pending.append(f"Residual risks or waivers (finalize {slug} --residual '<risks and waivers, or none>')")
            else:
                pending.append(label.rstrip(":") + " (no recorded source yet)")
        i = j
    return filled, pending


def wait_slice(timeout: float, shell_budget: float | None) -> float:
    """The wait time, leaving headroom below a host's per-command limit (as run_role.py wait)."""
    if shell_budget is None:
        return timeout
    if shell_budget <= 0:
        raise ValueError("--shell-budget must be positive")
    return min(timeout, max(0.0, shell_budget - min(5.0, shell_budget * 0.1)))


def wait_report(slug: str, task: str, root: str | None, timeout: float, interval: float = 5.0,
                shell_budget: float | None = None) -> int:
    """Wait until a worker writes a new task report, whatever its status.

    For a worker answering asynchronously (a resumed agent). A sub-agent's reply reaches the
    controller only after the running command returns, so a long blocking loop that waits for
    DONE alone hid a NEEDS_CONTEXT for ten minutes in 4.5.

    `tidy` waits for the tidy worker's record instead: 6.5 waited 540 s for a `tidy-report.md` nobody
    writes while runs/tidy.json was there after two minutes.
    """
    runs = Path(resolve_root(root).path) / slug / "runs"
    timeout = wait_slice(timeout, shell_budget)
    if task == "tidy":
        return wait_tidy(slug, runs, timeout, interval)
    if not re.fullmatch(r"T\d+", task):
        return emit(["task id"], "BLOCKED", [], f"wait knows task reports (T<n>) and `tidy`, not `{task}`",
                    "end the turn and take the host's completion notice for this agent")
    report = runs / f"{task}-report.md"

    def snapshot() -> tuple[float, str]:
        try:
            text = report.read_text(encoding="utf-8")
        except OSError:
            return 0.0, ""
        found = REPORT_STATUS.findall(text)
        return report.stat().st_mtime, (found[-1] if found else "")

    start_mtime, start_status = snapshot()
    clock = HostClock(time)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
        clock.tick()
        mtime, status = snapshot()
        if status and mtime != start_mtime:
            return emit(["task report"], "CHECKED", [], "", WAIT_NEXT[status].format(slug=slug, task=task),
                        f"report: {status} ({report}){clock.note()}")
    before = f"still {start_status or 'no report'}"
    # A timeout is a check-in, not a blocker: the worker may simply still be running (6.4: five
    # "BLOCKED" results for one live worker). Exit code stays 2 so a command chain stops here.
    return emit(["task report"], "WAITING", [],
                f"no new {task} report within {int(timeout)}s ({before}){clock.note()}",
                f"read any sub-agent reply that arrived, then wait again or inspect the worker")


def wait_tidy(slug: str, runs: Path, timeout: float, interval: float) -> int:
    """Wait until the tidy worker's `tidy --record` (or a `--skip`) writes runs/tidy.json."""
    record, brief = runs / TIDY_FILE, runs / TIDY_BRIEF

    def mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    def done() -> int:
        return emit(["tidy record"], "CHECKED", [], "", f"refresh {slug}, then finalize {slug} --run or pre-review {slug}",
                    f"tidy: {tidy_status(runs.parent)}")

    start = mtime(record)
    if start and start >= mtime(brief):
        return done()
    clock = HostClock(time)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
        clock.tick()
        if mtime(record) != start:
            return done()
    return emit(["tidy record"], "WAITING", [], f"no tidy record within {int(timeout)}s{clock.note()}",
                "read any sub-agent reply that arrived, then wait again or inspect the worker")


def execute(args):
    """Compose the existing gates. A resumed run never re-dispatches its brief."""
    import contextlib
    import io
    from run_role import STILL_RUNNING, existing_worker
    slug, task, controller = args.change_slug, args.task, args.controller_runtime
    change = Path(resolve_root(args.root).path) / slug
    runs = change / "runs"
    plan = Document(change / "plan.md", "plan.md")
    if task_block(plan, task)[2].get("Owner", "").lower() != "worker":
        raise ValueError("controller task: use dispatch")
    route = role_route("worker", controller)
    if not route or route["dispatch"] != "external":
        raise ValueError("use dispatch and the native role mechanism")
    binding = f"worker {route['runtime']}/{route['model']}/{route['effort']}"
    shown = next((line.split("**Bindings shown:**", 1)[1] for _, line in plan.body("Plan approval")
                  if line.startswith("**Bindings shown:**")), "")
    approval_path = runs / "approval.json"
    if approval_path.exists():
        approval = json.loads(approval_path.read_text())
        if approval.get("bindings", shown.strip()) != shown.strip():
            raise ValueError("recorded bindings differ from plan; obtain approval")
    if binding not in re.split(r"\s*[,;]\s*", shown.strip()) or approval_error(plan) or approval_drift(change):
        raise ValueError("worker binding or approval changed; obtain approval before execution")
    baseline = runs / f"{task}-baseline.json"
    previous = json.loads(baseline.read_text()) if baseline.exists() else {}
    if previous.get("state") in SETTLED_STATES:
        raise ValueError("task already settled")
    attempt = len(previous.get("attempts", [])) + 1
    name = task if attempt == 1 else f"{task}-a{attempt}"
    record = runs / f"{name}.worker.run.json"
    brief = runs / f"{task}-brief.md"
    if baseline.is_file():
        record = existing_worker(brief, task) or record

    def finish(code, status, **fields):
        print(json.dumps(dict(status=status, run=str(record), **fields), ensure_ascii=False))
        return code

    if not record.exists():
        if (runs / f"{task}-report.md").exists():
            raise ValueError("report already exists; reconcile before dispatch")
        with contextlib.redirect_stdout(io.StringIO()) as checks:
            code = dispatch(slug, task, args.root, controller, args.context_tokens)
        if code:
            return finish(code, "BLOCKED", reason=checks.getvalue())
        started = run_script("run_role.py", "start", "--role", "worker", "--controller-runtime", controller,
                             "--prompt-file", str(brief), "--name", name)
        if started.returncode:
            return finish(started.returncode, "BLOCKED", reason=started.stderr or started.stdout)
    current = json.loads(record.read_text())
    if (current.get("role") != "worker" or current.get("prompt_file") != str(brief.resolve())
            or current.get("binding") != route or current.get("prompt_sha256") != digest(brief)
            or not baseline.is_file() or current.get("cwd") != str(Path.cwd())):
        raise ValueError("conflicting worker record; inspect before continuing")
    command = [sys.executable, "-B", str(SCRIPTS / "run_role.py"), "wait", str(record),
               "--follow", "--timeout", str(args.timeout), "--shell-budget", str(args.shell_budget)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as wait:
        reason = ""
        for line in wait.stdout:
            print(line, end="", file=sys.stderr, flush=True)
            reason = line.strip()
        code = wait.wait()
    if code:
        waiting = code == STILL_RUNNING and "no-progress" not in reason
        return finish(code, "WAITING" if waiting else "BLOCKED", reason=reason)
    result = run_script("run_role.py", "result", str(record))
    if result.returncode:
        error = runs / f"{name}.worker.error.txt"
        error.write_text(result.stderr + result.stdout)
        return finish(result.returncode, "ERROR", reason=tail(error.read_text()), evidence=str(error))
    payload = json.loads(result.stdout)["result"]
    full = Path(current["result"])
    if json.loads(full.read_text()) != payload:
        raise ValueError("worker result and stored evidence disagree")
    report = runs / f"{task}-report.md"
    if report.exists():
        from run_role import _parse_json_text
        if _parse_json_text(report.read_text()) != payload:
            raise ValueError("worker report differs from the returned result")
    state = payload["status"]
    def compact(value):
        return value if len(value) <= 400 else value[:400] + "… (see full evidence)"

    return finish(0 if state == "DONE" and not payload["concerns"] else 2, state, files=payload["files_changed"],
                  tests={k: compact(v) for k, v in payload["tests"].items()},
                  findings=payload["concerns"], summary=compact(payload["summary"]),
                  checks=verification_commands(slug, task, args.root),
                  unchecked=["controller verification and acceptance"] + ([] if report.exists() else ["report"]),
                  evidence=[str(full), str(report)] if report.exists() else [str(full)],
                  next="inspect evidence; reconcile report and decide whether to accept")


def reading(phase):
    required = [Path(name) for name in ("AGENTS.md", "CLAUDE.md") if Path(name).is_file()]
    for path in required.copy():
        for name in re.findall(r"^@([^\s]+\.md)$", path.read_text(), re.M):
            source = Path(name)
            for item in (source, source.with_suffix(".local.md")):
                if item.is_file() and item not in required:
                    required.append(item)
    skill = SCRIPTS.parent
    required += [skill / "SKILL.md", skill / "references" / (phase + ".md"),
                 skill / "references/subagent-routing.md", skill / "references/model-routing.md"]
    return list(map(str, required))


def bootstrap(args):
    import contextlib
    import io
    slug = args.change_slug
    change = Path(resolve_root(args.root).path) / slug
    with contextlib.redirect_stdout(io.StringIO()) as stream:
        status(slug, args.root, args.controller_runtime, args.context_tokens, as_json=True)
    state = json.loads(stream.getvalue())
    packet = dict(phase=args.phase, state=state, required_in_full=reading(args.phase),
                  roles={}, sections={}, next=state["next"])
    if args.brief:
        brief = json.loads(args.brief.read_text())
        if brief["slug"] != slug:
            raise ValueError("brief belongs to a different change")
        packet["coordination"] = brief
        facts = brief["known_facts"]
        # A brief with --facts-section names line ranges of the known-facts file, not the whole file.
        packet["required_in_full"].extend([brief["standing"], brief["source"],
                                           *(facts["read"] if isinstance(facts, dict) else [facts]),
                                           *brief["contracts"]])
    if args.controller_runtime:
        from role_routing import resolve_role
        for role in ("scout", "worker", "reviewer"):
            try:
                packet["roles"][role] = resolve_role(Path.cwd(), role, args.controller_runtime)
            except ValueError as exc:
                packet["roles"][role] = {"blocked": str(exc)}
    else:
        packet["routing"] = "resolve with host registry before dispatch"
    if state["result"] == "active":
        for name, headings in (("plan.md", ("Confirmed decisions", "Global constraints", "Plan approval",
                                             "Reconnaissance evidence")),
                               ("spec.md", ("Affected capabilities", "Constraints"))):
            doc = Document(change / name, name)
            for heading in headings:
                if heading in doc.sections:
                    start, end = doc.sections[heading]
                    packet["sections"][f"{change / name}:{start+1}-{end}"] = "\n".join(doc.lines[start:end])
        packet["contracts"] = [str(change / name) for name in APPROVAL_ARTIFACTS if (change/name).is_file()]
        if args.phase == "apply":
            packet["required_in_full"].extend(packet["contracts"])
        if state["handoff"]:
            packet["checkpoint"] = Path(state["handoff"]).read_text()
            packet["changed_since_checkpoint"] = checkpoint(change)["changed"]
            packet["handoff_manifest"] = str(change / "runs/handoff.json")
        if args.phase == "propose" and state["approval"]["ok"]:
            packet["next"] = {"kind": "apply", "text": "switch to apply before implementation"}
    elif state["result"] == "not-started" and args.phase == "apply":
        packet["next"] = {"kind": "blocked", "text": "propose and obtain approval first"}
    packet["report"] = "status, files, RED/GREEN, checks, findings, unchecked conditions, evidence paths"
    print(json.dumps(packet, ensure_ascii=False))
    return 2 if packet["next"]["kind"] == "blocked" else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", help="Artifact root (default: resolved, see specadoc_root.py)")
    steps = parser.add_subparsers(dest="step", required=True)
    from run_role import _nonnegative, _positive
    execute_step = steps.add_parser("execute")
    execute_step.add_argument("change_slug")
    execute_step.add_argument("task")
    execute_step.add_argument("--context-tokens", type=int)
    execute_step.add_argument("--timeout", type=_nonnegative, default=120)
    execute_step.add_argument("--shell-budget", type=_positive, default=120)
    boot = steps.add_parser("bootstrap")
    boot.add_argument("change_slug")
    boot.add_argument("--phase", choices=("propose", "apply"), required=True)
    boot.add_argument("--context-tokens", type=int)
    boot.add_argument("--brief", type=Path)
    for name in ("preflight", "dispatch", "accept", "amend", "manifest"):
        step = steps.add_parser(name)
        step.add_argument("change_slug")
        step.add_argument("task", help="Task id such as T3")
        if name == "accept":
            step.add_argument("--scope-only", action="store_true", help="Check scope only; never accepts")
            step.add_argument("--verify", action="store_true", help=argparse.SUPPRESS)  # default since 2026-10
            step.add_argument("--result-file", help="Schema-valid worker JSON; default: fenced JSON in its report")
            step.add_argument("--note", help="Controller decision on concerns or corrections to the accepted result")
            step.add_argument("--resolved", metavar="HOW",
                              help="Accept a BLOCKED/NEEDS_CONTEXT report whose blocker the parent or controller "
                                   "removed: who did it and how; the worker report stays unchanged")
            step.add_argument("--verification-timeout", type=float, default=600)
            step.add_argument("--skipped-ok", metavar="WHY",
                              help="Accept although Verification skipped tests: why they may stay skipped")
        if name == "dispatch":
            step.add_argument("--context-tokens", type=int, help="Observed current controller input context")
            step.add_argument("--past-boundary", metavar="WHY",
                              help="Stay in this session past a context boundary: why a fresh session does not pay back")
            step.add_argument("--reopen", metavar="REASON",
                              help="Start a new attempt of an earlier task from the current tree (corrective work)")
        if name == "amend":
            step.add_argument("--allow", action="append", default=[], help="Additional literal worker path")
            step.add_argument("--derived", action="append", default=[], help="Generated/wiring path the task may touch")
            step.add_argument("--controller-path", action="append", default=[], help="Current content explicitly changed by controller")
            step.add_argument("--reason", required=True)
    scoped = steps.add_parser("scope", help="Fill ## Review scope from the executable diff (tracked changes "
                                            "since --base plus untracked files, Specadoc artifacts left out)")
    scoped.add_argument("change_slug")
    scoped.add_argument("--base", default="HEAD", help="Revision the step's diff is measured against (default HEAD)")
    scoped.add_argument("--dry-run", action="store_true", help="Print the bullets without writing plan.md")
    scoped.add_argument("--exclude", action="append", default=[], metavar="PATH",
                        help="Leave out a path or glob that is not part of the change (OS files are always left out)")
    final = steps.add_parser("finalize", help="Tick the Final verification boxes the recorded state proves, drop the "
                                              "Round log template, and list what the controller still owns")
    final.add_argument("change_slug")
    final.add_argument("--observed", metavar="RUN",
                       help="The full suite and gates the controller ran once: command and result (ticks regression, "
                            "build/lint boxes)")
    final.add_argument("--requirements", metavar="WHY",
                       help="Set every Pending matrix Status to PASS, with the evidence in one line")
    final.add_argument("--run", action="store_true",
                       help="Run .specadoc.json verification.final once, record it with the Review scope snapshot "
                            "(validate --phase final requires a fresh passing record when the key is set)")
    final.add_argument("--timeout", type=float, default=1800, help="Seconds per verification.final command")
    final.add_argument("--residual", metavar="TEXT",
                       help="Residual risks or waivers for Completion evidence, one line ('none' when there are none)")
    waited = steps.add_parser("wait", help="Wait for a new task report of any status, or for the tidy record")
    waited.add_argument("change_slug")
    waited.add_argument("task", help="T<n> or tidy")
    waited.add_argument("--timeout", type=float, default=540.0, help="Seconds (default 540)")
    waited.add_argument("--interval", type=float, default=5.0, help=argparse.SUPPRESS)
    waited.add_argument("--shell-budget", type=float,
                        help="Host per-command limit in seconds; the wait ends a few seconds before it")
    waited.add_argument("--controller-runtime", choices=("codex", "claude", "opencode"), type=normalize_runtime)
    review = steps.add_parser("pre-review")
    review.add_argument("change_slug")
    review.add_argument("--bounded-fix", action="store_true",
                        help="attest fixes preserve architecture, public contracts and task scope")
    review.add_argument("--review-type", choices=("initial", "re-review"), default="initial")
    review.add_argument("--reason", choices=("implementation", "corrections", "minor-fixes", "requirements", "polish"))
    review.add_argument("--review-decision", help="Decision authorizing a bounded extra round, with its author: the user's words, "
                             "or 'orchestrator D<n> under mandate D<m>: <scope>'")
    review.add_argument("--dry-run", action="store_true", help="Run the gate and print the snapshot without recording a round")
    review.add_argument("--context-tokens", type=int, help="Observed current controller input context")
    review.add_argument("--past-boundary", metavar="WHY",
                       help="Stay in this session past a context boundary: why a fresh session does not pay back")
    review.add_argument("--withdraw", action="store_true",
                        help="Remove the latest round while it is Pending (before an approval change)")
    review.add_argument("--record-round", action="store_true", help=argparse.SUPPRESS)  # default since 2026-10
    tidied = steps.add_parser("tidy", help="Tidy pass over Review scope before the first initial review: "
                                           "write the worker brief, or record its result")
    tidied.add_argument("change_slug")
    tidied.add_argument("--record", action="store_true", help="Record the tidy worker's result (its last step)")
    tidied.add_argument("--summary", help="With --record: fixed N: ...; skipped M: ... and why")
    tidied.add_argument("--from-agent", help="With --record: the tidy worker's agent id, if known")
    tidied.add_argument("--skip", metavar="REASON", help="Record that this diff needs no tidy pass, and why")
    brief = steps.add_parser("design-brief", help="Write the design reviewer prompt from the Class inventory")
    brief.add_argument("change_slug")
    brief.add_argument("--full", action="store_true",
                       help="A whole review again instead of a re-review of the recorded round (after a redesign)")
    brief.add_argument("--attempt-decision", metavar="KIND: SOURCE",
                       help="Past the design round cap: `continue: <source>` (the open IMPORTANT items become "
                            "apply obligations; the round checks the BLOCKER items) or `accept: <source>`")
    brief.add_argument("--context-tokens", type=int, help="Observed current controller input context")
    brief.add_argument("--past-boundary", metavar="WHY",
                       help="Stay in this session past a context boundary: why a fresh session does not pay back")
    brief.add_argument("--self-checked", action="store_true",
                       help="Round 1 only: spec, design and plan passed references/design-self-check.md")
    brief.add_argument("--verify-by", metavar="METHOD",
                       help="Past the second design round with must-not-ship items open: how this round verifies "
                            "them differently, or who owns them (recorded in Confirmed decisions)")
    reviewed = steps.add_parser("design-review", help="Record the design reviewer's result against the inventory")
    reviewed.add_argument("change_slug")
    resolved = steps.add_parser("design-resolve", help="Answer each item of the recorded FAIL design round")
    resolved.add_argument("change_slug")
    resolved.add_argument("--file", required=True,
                          help="Lines `F1.2: resolved: <where>` or `F1.2: rejected: <why>`, or - for stdin")
    for step in (brief, reviewed):
        step.add_argument("--controller-runtime", choices=("codex", "claude", "opencode"), type=normalize_runtime)
    approved = steps.add_parser("approve", help="Record plan approval, its provenance and the approved spec/design hashes")
    approved.add_argument("change_slug")
    approved.add_argument("--by", choices=("user", "orchestrator"), required=True,
                          help="user: a direct decision; orchestrator: a decision under a recorded user mandate")
    approved.add_argument("--source", required=True, help="The user's words, or the mandate and decision id")
    approved.add_argument("--bindings", help="Role bindings shown at approval (default: keep the recorded line)")
    handoff = steps.add_parser("handoff", help="Overwrite runs/handoff.md (session notes) from a file or stdin")
    handoff.add_argument("change_slug")
    handoff.add_argument("--file", required=True, help="Notes file, or - for stdin")
    state = steps.add_parser("status", help="Compact read-only state and the next allowed step")
    state.add_argument("change_slug")
    state.add_argument("--context-tokens", type=int, help="Observed current controller input context")
    state.add_argument("--controller-runtime", choices=("codex", "claude", "opencode"), type=normalize_runtime)
    state.add_argument("--json", action="store_true",
                       help="One JSON object (stable keys, next.kind) for a driver script instead of text")
    reported = steps.add_parser("report", help="Write the task report with its schema-valid result JSON")
    reported.add_argument("change_slug")
    reported.add_argument("task", help="Task id such as T3")
    reported.add_argument("--status", choices=("DONE", "DONE_WITH_CONCERNS", "NEEDS_CONTEXT", "BLOCKED"), required=True)
    reported.add_argument("--summary", required=True, help="Delivered result: behavior and interfaces, one or two sentences")
    reported.add_argument("--red", required=True, help="Observed failing test, or the approved TDD exception")
    reported.add_argument("--green", required=True, help="Observed passing checks")
    reported.add_argument("--mutation", help="When a test did not fail before the code: each break made and the "
                                             "test that then failed")
    reported.add_argument("--concern", action="append", default=[], help="One concern; repeat as needed")
    reported.add_argument("--deviation", action="append", default=[], metavar="ID: kept|reverted: WHY",
                          help="Decision on one recorded deviation (runs/T<n>-deviations.md); one per entry")
    reported.add_argument("--body-file", help="Optional longer notes appended to the report")
    deviated = steps.add_parser("deviation", help="Record one departure from the task brief as it happens")
    deviated.add_argument("change_slug")
    deviated.add_argument("task", help="Task id such as T3")
    deviated.add_argument("--text", required=True, help="What departs from the brief and why (at most 400 characters)")
    external = steps.add_parser("external-result", help="Record a task's External verification result")
    external.add_argument("change_slug")
    external.add_argument("task", help="Task id such as T6")
    external.add_argument("--outcome", choices=("PASS", "FAIL"), required=True)
    external.add_argument("--evidence", required=True, help="The actual run (command, run id) and its result")
    external.add_argument("--log", help="Repository path of the run log")
    external.add_argument("--supersede", metavar="REASON",
                          help="Replace the recorded result of an accepted task for the same content; "
                               "the old one is kept in external_history")
    refreshed = steps.add_parser("refresh", help="Re-verify stale accepted task evidence without --reopen")
    refreshed.add_argument("change_slug")
    refreshed.add_argument("--verification-timeout", type=float, default=600)
    refreshed.add_argument("--controller-path", action="append", default=[],
                           help="A file the controller changed after review (e.g. a MINOR fix); repeatable")
    refreshed.add_argument("--reason", help="The finding or decision behind --controller-path")
    settled = steps.add_parser("review-result")
    settled.add_argument("change_slug")
    for step in (reviewed, settled):
        source = step.add_mutually_exclusive_group(required=True)
        source.add_argument("--result-file", help="Reviewer reply file (external runs); it ends in the result JSON")
        source.add_argument("--from-agent", metavar="ID",
                            help="Native reviewer agent id: its final reply is saved verbatim under runs/")
        step.add_argument("--same-reviewer-reason",
                          help="Why the previous round's reviewer agent reviews again (default: refused)")
    for step in (steps.choices["preflight"], steps.choices["dispatch"], review):
        step.add_argument("--controller-runtime", choices=("codex", "claude", "opencode"), type=normalize_runtime)
    # Accept the flag on every step, so a controller can pass it uniformly (3.7: amend rejected it).
    for step in steps.choices.values():
        if "--controller-runtime" not in step._option_string_actions:
            step.add_argument("--controller-runtime", choices=("codex", "claude", "opencode"), type=normalize_runtime,
                              help="Not used by this step; accepted so every call can pass it")
    return parser


PROPOSE_STEPS = ("approve", "design-brief", "design-review", "design-resolve")
# Read-only steps also run by an orchestrator; they must not record its session.
UNRECORDED_STEPS = ("bootstrap", "status", "preflight", "manifest", "deviation")


def record_session(args: argparse.Namespace) -> None:
    """Remember the controller's Claude transcript for token collection (`runs/sessions.json`)."""
    if args.step in UNRECORDED_STEPS:
        return
    runtime = args.controller_runtime
    if runtime is None:
        from specadoc_config import load_config
        try:
            runtime = ((load_config(Path.cwd()).get("roles") or {}).get("controller") or {}).get("runtime")
        except ValueError:
            return
    if runtime not in (None, "claude"):
        return  # a Codex/OpenCode controller started from a Claude shell inherits the launcher's id
    try:
        change = Path(resolve_root(args.root).path) / args.change_slug
        from collect_tokens import remember_session
        # A handoff before the first dispatch closes propose (4.2 counted it, and the
        # whole propose session, as apply).
        dispatched = any((change / "runs").glob("T*-baseline.json"))
        before_apply = args.step == "handoff" and not dispatched
        # A re-approval during apply (4.8: Decision risk changed after T1) stays apply; recording it
        # as propose ended the apply token window there and dropped every later worker and round.
        propose = args.step in PROPOSE_STEPS and not (args.step == "approve" and dispatched)
        remember_session(change, "propose" if propose or before_apply else "apply")
    except (OSError, ValueError):
        pass  # bookkeeping never blocks a step


def main() -> int:
    args = build_parser().parse_args()
    if args.step in ("execute", "preflight", "dispatch", "accept", "amend", "manifest", "external-result", "report",
                     "deviation") and not re.fullmatch(r"T\d+", args.task):
        print("error: task must look like T<n>", file=sys.stderr)
        return 2
    try:
        if args.step in ("execute", "bootstrap") and (args.change_slug in (".", "..") or
                Path(args.change_slug).name != args.change_slug):
            raise ValueError("expected a single change slug")
        if args.step in ("execute", "bootstrap", "preflight", "dispatch", "pre-review", "design-brief", "design-review", "status"):
            args.controller_runtime = default_controller(args.controller_runtime)
        if args.step == "bootstrap":
            return bootstrap(args)
        record_session(args)
        if args.step == "execute":
            return execute(args)
        if args.step == "preflight":
            return preflight(args.change_slug, args.task, args.root, args.controller_runtime)
        if args.step == "manifest":
            return task_manifest(args.change_slug, args.task, args.root)
        if args.step == "dispatch":
            return dispatch(args.change_slug, args.task, args.root, args.controller_runtime, args.context_tokens,
                            args.reopen, args.past_boundary)
        if args.step == "accept":
            return accept(args.change_slug, args.task, args.root, scope_only=args.scope_only,
                          result_file=args.result_file, note=args.note,
                          verification_timeout=args.verification_timeout, resolved=args.resolved,
                          skipped_ok=args.skipped_ok)
        if args.step == "amend":
            return amend(args.change_slug, args.task, args.root, args.allow, args.controller_path, args.reason, args.derived)
        if args.step == "design-brief":
            return design_brief(args.change_slug, args.root, args.controller_runtime, args.full,
                                args.attempt_decision, args.context_tokens, args.verify_by, args.past_boundary,
                                args.self_checked)
        if args.step == "design-review":
            return design_review(args.change_slug, args.root, args.result_file, args.controller_runtime,
                                 args.from_agent, args.same_reviewer_reason)
        if args.step == "design-resolve":
            return design_resolve(args.change_slug, args.root, args.file)
        if args.step == "approve":
            return approve(args.change_slug, args.root, args.by, args.source, args.bindings, args.controller_runtime)
        if args.step == "handoff":
            return write_handoff(args.change_slug, args.root, args.file)
        if args.step == "tidy":
            return tidy(args.change_slug, args.root, record=args.record, summary=args.summary,
                        agent=args.from_agent, skip=args.skip)
        if args.step == "wait":
            return wait_report(args.change_slug, args.task, args.root, args.timeout, args.interval,
                               args.shell_budget)
        if args.step == "scope":
            return scope(args.change_slug, args.root, base=args.base, dry_run=args.dry_run, exclude=args.exclude)
        if args.step == "finalize":
            return finalize(args.change_slug, args.root, observed=args.observed, requirements=args.requirements,
                            run=args.run, timeout=args.timeout, residual=args.residual)
        if args.step == "status":
            return status(args.change_slug, args.root, args.controller_runtime, args.context_tokens,
                          as_json=args.json)
        if args.step == "report":
            return write_report(args.change_slug, args.task, args.root, args.status, args.summary, args.red,
                                args.green, args.concern, args.body_file, args.mutation, args.deviation)
        if args.step == "deviation":
            return record_deviation(args.change_slug, args.task, args.root, args.text)
        if args.step == "external-result":
            return external_result(args.change_slug, args.task, args.root, args.outcome, args.evidence, args.log,
                                   args.supersede)
        if args.step == "refresh":
            return refresh(args.change_slug, args.root, args.verification_timeout, args.controller_path, args.reason)
        if args.step == "review-result":
            from review_state import record_result
            change = Path(resolve_root(args.root).path) / args.change_slug
            pending = latest_review_round(Document(change / "plan.md", "plan.md"))
            source = reviewer_source(change, args.result_file, args.from_agent,
                                     f"{pending[0] if pending else 'G0'}-reply.md")
            identifier, stale = record_result(change, source, args.from_agent, args.same_reviewer_reason)
            checked = ["review schema", "snapshot", "persist result"] + ([f"reply saved to {source}"] if args.from_agent else [])
            if stale:
                kind = review_type_of(change, identifier)
                if "content changed" in stale or "unresolvable" in stale:
                    advice = ("reconcile Review scope (only the executable diff), then pre-review "
                              "--review-type re-review")
                else:
                    advice = (f"the diff is unchanged: pre-review --review-type {kind} and dispatch a fresh "
                              "reviewer on the same diff")
                return emit(checked + [f"stale: {stale}"], "CHECKED", [], "",
                            f"{identifier} recorded FAIL against a stale snapshot ({stale}); a stale round "
                            f"uses no review allowance; {advice}")
            return emit(checked, "CHECKED", [], "",
                        f"{identifier} saved; read findings before a user question or further edits")
        return pre_review(args.change_slug, args.root, args.controller_runtime,
                          review_type=args.review_type, reason=args.reason, decision=args.review_decision,
                          record_round=not args.dry_run, withdraw=args.withdraw, bounded=args.bounded_fix,
                          context_tokens=args.context_tokens, past_boundary=args.past_boundary)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        if args.step in ("execute", "bootstrap"):
            print(json.dumps({"status": "BLOCKED", "reason": str(exc)}))
            return 2
        return emit([args.step], "BLOCKED", [], str(exc), "inspect the plan and handoff files, then retry")


if __name__ == "__main__":
    raise SystemExit(main())
