# Apply mode

Load only for `specadoc apply <slug>`.

1. Require validated spec/plan and recorded approval before edits. A fresh
   session orients from `specadoc_step.py status <slug>`, `runs/handoff.md` and
   the task brief, not whole spec/plan/design. `status` prints observed context;
   `dispatch` blocks near 200k: `handoff <slug> --file -`, then a
   new session. Other hosts pass `--context-tokens <n>`.
2. Close material decisions before RED. A ready task goes to a worker; the
   controller keeps tasks with open decisions or a Controller justification
   (`subagent-routing.md`). A worker task names bounded `Decisions`,
   `Interfaces`, `Depends on` and `Test context`; `Files` cover code and tests,
   `Derived files` generated or wiring paths (a lockfile whose manifest is in
   scope). `low` risk authorizes no architecture or compatibility decision.
3. For an approved external worker use
   `specadoc_step.py execute <slug> T<n> --controller-runtime <runtime>`
   after checking permissions. Repeat the same command after WAITING or interruption.
   Stop on error, concerns, BLOCKED or NEEDS_CONTEXT. Inspect evidence and retain
   control of report and acceptance. Use native dispatch for native roles.
   `specadoc_step.py dispatch <slug> T<n>` checks readiness, paths, commands,
   routing and a current design review (`design-gate.md`), then writes
   baseline/brief. Stop on any nonzero exit, BLOCKED or FAIL. Chain commands
   with `&&` only. Never reuse a previous brief after a failed dispatch. Dispatch runs no Verification. `preflight` is a dry check; retries
   keep the first baseline. A controller task uses the same gates without a
   worker. One worker task at a time; serialize overlapping writers. Routed
   projects pass `--controller-runtime` or rely on `roles.controller.runtime`.
4. Use RED-GREEN-REFACTOR and focused task checks. For mechanical work a
   `TDD exception` names the deterministic check. Record reusable fixes in
   `runs/lessons.md` for later briefs.
5. The implementer ends with `report <slug> T<n> --status … --summary … --red …
   --green …`. Read the report, then `accept <slug> T<n>`: it validates the
   result JSON, runs Verification (reused for unchanged inputs), checks scope
   and on **ACCEPTED** records Evidence. For **NEEDS_DECISION**, rerun with
   `--note '<decision>'`; reopen for a forbidden step, not a late test with
   `mutation` evidence. For a cleared BLOCKED report use `--resolved '<who and how>'`.
   With `External verification:` (**EXTERNAL-PENDING**), dependents and review may
   start; record the run with `external-result <slug> T<n> --outcome PASS|FAIL
   --evidence '<run>'` (FAIL returns it to work; correct a recorded result with
   `--supersede '<why>'`, never edit `runs/*.json`).
6. `scope <slug>` fills Review scope from the `--base` (HEAD) diff. If needed,
   one worker runs `tidy <slug>`'s brief, then `refresh`. Then the whole suite and
   gates run once via `finalize <slug> --run` (`verification.final` in
   `.specadoc.json`), or run them and pass `--observed '<run>'` (and Browser state
   for UI). For PASS give the reviewer the Evidence or command, exit and time.
   For FAIL use the excerpt and log path; read more only for diagnosis
   or critical evidence.
7. On a stable diff, `pre-review <slug>` records the round and writes
   `runs/G<n>-head.diff` and `-status.txt` for the brief of one
   independent read-only `reviewer`, a fresh agent. Then run
   `review-result <slug> --from-agent <id>` (native) or `--result-file <reply>`
   (external); never transcribe the reply.
8. Fix confirmed findings in scope, then one targeted `pre-review <slug>
   --review-type re-review` on prior findings and changed files, without waiting
   for the user. After a PASS with only MINOR findings, fix them: test/doc-only
   fixes need no round, executable ones one `re-review` (`minor-fixes`, outside the
   cap). An executable fix, comments and docblocks in source files included,
   goes to a worker (`--reopen`, batched), never the controller. Defer a MINOR
   only by a parent or user decision, as a residual risk (`tdd-and-review.md`).
   New BLOCKER/IMPORTANT after a re-review: stop and ask.
9. On PASS, update the capability specs spec.md declares (`status` names a
   missing one), the Archive summary (name post-review MINOR fixes) and residual
   risks, collect tokens after all rounds, then `finalize <slug>` (ticks the
   proven boxes, fills Completion evidence; `--run` again if code changed) and
   `validate_change.py <slug> --phase final`. Archive only when asked.

### Exceptions

- **Scope.** Fix a missing-context brief and resume the same worker. A required
  path outside the task: `amend <slug> T<n> --allow|--derived <path> --reason
  '<decision>'`; controller prose edits after review: `refresh <slug>
  --controller-path <p> --reason '<finding>'` (acceptances kept). Verification
  and plan approval are frozen at dispatch; only `amend` changes them.
- **Stale evidence.** `refresh <slug>` re-accepts stale tasks in dependency
  order with their report and frozen Verification, listing every failure. Without `Verification inputs` any later edit
  makes a task stale; declare them when checks are narrow.
- **Corrective work.** `dispatch <slug> T<n> --reopen '<reason>'` archives the
  attempt and starts from the current tree (stale dependencies refreshed first);
  only for code fixes, not staleness.
- **Review rounds.** New requirements: `--review-type initial --reason
  requirements`; polish: `--reason polish`; corrections stay `re-review`. A
  fourth `initial` needs `--review-decision '<decision, author, scope>'`. One
  documentation-only follow-up may follow a documentation-only FAIL.
- **Size.** Over eight tasks warns; add T9 rather than fold work into a done task.
  A plan.md over 48 KiB is a warning: no step, worker or archive waits for it.
- `pre-review --dry-run` prints the snapshot without recording;
  `review_snapshot.py diff <slug> --previous G<n>` lists changes since G<n>.

## Reading order

| Reference | Read it when |
|---|---|
| `spec.md`, the task's `plan.md` section, its `Files:`, the relevant `AGENTS.md` | Before RED for that task |
| `subagent-routing.md` | Before dispatching a worker or reviewer |
| `runners.md` | Before the first dispatch to another runtime |
| `measurement.md` | Before recording final evidence/tokens |
| `tdd-and-review.md` | Before a review round |
| `artifacts.md` | Only when changing spec.md/plan.md structure |
