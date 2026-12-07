# Implementation plan: __CHANGE_TITLE__

**Status:** Reconnaissance  
**Mode:** Propose  
**Specification:** `spec.md`  
**Risk:** __RISK__  
**Scout:** __SCOUT__  
**Created:** __DATE__

## Handoff

**Plan checkpoint:** Not ready

Session notes go to `runs/handoff.md` via `specadoc_step.py handoff` (overwritten,
at most 4 KiB); never append them here.

### Read before continuing

- `specadoc_step.py status <slug>` output, then `runs/handoff.md` when it exists
- `spec.md`
- `plan.md`
- <`design.md` or `research.md` when they exist>
- <at most five critical repository paths>

### Completed phases

- [ ] Explore evidence accepted or bounded reconnaissance complete
- [ ] Requirement clarification
- [ ] Behavioral specification
- [ ] Technical planning
- [ ] Plan approval
- [ ] TDD implementation
- [ ] Final review

### Continue with

`Continue from the plan checkpoint. Read the handoff files first and do not repeat completed reconnaissance. Do not resurrect approaches discarded in Confirmed decisions or chat summaries.`

## Reconnaissance evidence

<Decision-relevant only: at most 8 paths or symbols, 5 reusable patterns, exact
verification commands, and confirmed constraints. Not a repository tour.>

## Confirmed decisions

<One line per settled decision, with who settled it. Append as requirements
change; do not restate them elsewhere.>

## Technical approach

<Complete after the behavioral specification is ready.>

## Migration matrix

<Mechanical namespace, path, symbol, or type migrations only; delete this
section otherwise.>

| Legacy contract | Target contract | Consumer category | Semantic differences | Verification |
|---|---|---|---|---|
| Pending | Pending | Pending | Pending | Pending |

## Global constraints

- Tests precede behavior implementation unless an exception is recorded.
- Preserve existing public behavior unless the specification requires a change.
- Avoid unrelated refactoring.

## Files and interfaces

| Path or symbol | Action | Responsibility |
|---|---|---|
| Pending | Pending | Pending |

## Class inventory

Every new non-test file the change adds, before code. A port needs a real
boundary or a second implementation; mirroring an existing feature is not a
reason. Kind is `port`, `concrete`, or `file` (config, migration, route file).
Delete the example row when the change adds no such file.

| File | Layer | Why it exists | Kind |
|---|---|---|---|
| `<new/path/File.ext>` | <domain/application/infrastructure/ui/config> | <requirement or boundary it serves> | <port/concrete/file> |

## Design review

**Result:** Not run; `specadoc_step.py design-review` records an independent reviewer's verdict
on the Class inventory before plan approval.

## Tasks

### T1 — <Independently testable behavior this task delivers>

- [ ] Complete
- **Requirements:** R1
- **Depends on:** None
- **Decisions:** <settled technical choices needed for this task; reference only relevant design sections>
- **Interfaces:** <current contracts, exemplar paths and required wiring/exports/lockfiles/tests>
- **Open decisions:** None
- **Risk:** __RISK__
- **Decision risk:** <low|medium|high>
- **Owner:** <worker for a task with low decision risk, known Files and exact
  Verification; controller with a Controller justification otherwise>
- **Controller justification:** None; optional — why a task ready for a worker stays
  with the controller (an edit smaller than its brief, a decision made while editing)
- **Verification owner:** <worker|controller; worker tasks only — delete for controller tasks>
- **Files:** <backticked paths, directories, or globs; symbols in parentheses after a path>
- **Derived files:** None; optional — backticked generated or wiring paths the task may also
  touch (barrel exports, lockfiles of other ecosystems). Changes there are listed, not violations.
- **Test first:** <behavior this task delivers and how the test observes it>
- **Expected RED:** <why it initially fails>
- **TDD exception:** None; optional — an approved mechanical/documentation exception and its
  deterministic check. Keep None for behavior-changing work.
- **Implementation:** <minimum technical direction>
- **Verification:** `<exact command>`
- **Verification inputs:** None; optional — backticked read-only configs, test helpers,
  runtime/tool paths and dependency manifests used by Verification. Include ignored
  configs explicitly; this field grants no write permission.
- **Test context:** <optional: nearest verified test or entry point; required setup, baseline failures,
  test-only environment or permission limits; delete when not needed>
- **Surface:** <code|ui|mixed>
- **Delivery verification:** <For ui/mixed: final build, typecheck, and Browser URL/state check; for code: N/A>
- **Done when:** <objective condition>
- **External verification:** None; optional — a run the controller may not execute
  (integration on a shared database, a check allowed only after review): who runs it and
  when. Review may open before it; the final gate needs its recorded PASS.
- **Checkpoint:** None; optional — name an intermediate commit point after this
  task. It adds no review round; one final review still covers the diff.
- **Evidence:** Pending; keep final evidence to one or two lines.
- **Evidence hash:** Pending; optional — `validate_change.py --files-hash "<Files: value>"`
  computed when Evidence is recorded, so a later change to the same files before
  review is caught instead of trusted silently.
- **Accepted result:** None; `specadoc_step.py accept` records the delivered result.

## Requirement-to-check matrix

One row per requirement. The reviewer reads this instead of re-deriving coverage
from the diff; see `references/measurement.md`.

| Requirement | Acceptance scenarios | Exact check | Status |
|---|---|---|---|
| R1 | A1 | `<exact command or test>` | Pending |

## Plan approval

**Status:** Awaiting user approval  
**Bindings shown:** Pending  
**Approved at:** Pending

Do not begin RED or implementation until this checkpoint is approved.

## Review scope

<Populate immediately before each initial review from the actual executable
diff. Use one backticked repository-relative literal file path per bullet.
Use `!path/to/deleted-file` only for a file that no longer exists. Do not use
symbols, globs, brace expressions, directories, absolute paths, or `..`.>

- `path/to/reviewed-file`

## Final verification

- [ ] Every requirement maps to implementation.
- [ ] Every acceptance scenario has a test or deterministic verification.
- [ ] Focused tests pass.
- [ ] Relevant regression tests pass.
- [ ] Required build, lint, and type-check commands pass.
- [ ] Independent final review is complete.
- [ ] No BLOCKER findings remain.
- [ ] No IMPORTANT findings remain.

## Review result

**Result:** Pending
**Reviewed requirements:** Pending
**Reviewed tasks:** Pending

### Findings

- BLOCKER: None recorded.
- IMPORTANT: None recorded.
- MINOR: None recorded.

### Round log

<One `### G<n>` block per reviewer dispatch, oldest first. Absent entirely on a
change that predates this mechanism — that is a supported, unenforced state.
See `references/apply.md` and `references/subagent-routing.md`. Shape below is
indented so a copied template does not itself contain a live `G1` block —
un-indent it to four spaces less when you add the first real entry:

    ### G1

    - **Type:** initial|re-review
    - **Snapshot:** sha256:... (the `hash` from `review_snapshot.py compute`)
    - **Policy snapshot:** sha256:... (from `specadoc_step.py pre-review`)
    - **Previous:** none|G<n-1>
    - **Outcome:** PASS|FAIL
    - **Reason:** <one line, required on FAIL>
    - **Remaining findings:** documentation-only (only when code fixes passed and just evidence/handoff prose remains)
    - **Scope:** documentation-only (only for the one extra documentation follow-up)
    - **Round cap override:** Pending
    - **Review decision:** <only for a user-authorized extra re-review; actual decision plus bounded scope, never an inferred archive waiver>
    - **Snapshot waiver:** Pending (only for a technical read failure; never for a manifest mismatch)
    - **Manifest:** `runs/G1-manifest.json` (written by `pre-review`; never inline it here)
>

## Archive summary

<Durable outcome, accepted decisions, capability impact, and residual risks.
Keep this concise enough for a 16 KiB compact archive record.>

## Completion evidence

```text
Commands:
Pending

Requirement mapping:
R1 -> Pending

Execution tokens:
Pending

Review rounds:
Pending

Residual risks or waivers:
Pending
```
