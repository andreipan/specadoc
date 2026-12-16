# Propose mode

Load this reference only for `specadoc propose`.

1. Give the foreground scout the bootstrap packet's scout evidence and
   dependency list when available. Recheck source hashes on the actual checkout,
   changed sources, dependencies, contradictions and incomplete evidence.
   Research independently wherever coverage or freshness is uncertain.
   Reuse accepted explore evidence; do not repeat reconnaissance. A foreground
   scout maps the local code to change and any external contract; open only
   the files a decision turns on (4.9–5.2: self-reading reached 144–191k).
2. Initialize `docs/specadoc/<slug>/spec.md` and `plan.md` with
   `scripts/init_change.py --scout <report|agent id>` from the repository root.
   Add design/research only when the artifact rules require them.
3. Resolve behavior-changing questions; fill requirements, acceptance
   scenarios, non-goals, constraints, assumptions and capability operations
   in `spec.md`.
4. Run `validate_change.py <slug> --phase spec` and clear violations. Record
   one risk in the spec, design and plan headers. Never stop for model
   approval: Specadoc fixes no model level.
5. In `plan.md`, define tasks (usually three to eight) and a requirement-to-check
    matrix. Each task delivers a verifiable outcome across layers. In `Depends on`,
    name only tasks whose results it needs.
    A task with low decision risk (left to the implementer, not task risk),
    known Files and exact Verification gets `Owner: worker` (`--phase plan`
    requires `low`); else the controller keeps it with a `Controller
    justification`. Merge adjacent mechanical steps with shared files/checks.
    Keep `plan.md` to decisions, tasks, one-line evidence and current state
    (warning above 48 KiB). In `Test first`, name the behavior under test.
    In `Test context`, give the nearest verified test or entry point, setup and
    limits. Put exact commands in `Verification` and their read-only
    dependencies in `Verification inputs`. Resolve worker blockers before preview:
    - check each requirement against its acceptance scenarios and the
      contracts it touches; record every conflict and its choice in
      `Decisions`;
    - give each task's `Files`/`Derived files` the registration and wiring
      its new code needs (container bindings, providers of contextual
      bindings, mappers, exports), asking the scout to list them;
    - copy each `External verification` command from the project notes or a
      recorded run, never from memory;
    - put the repository's static and style gates for the task's files in
      its `Verification`, so step 6 does not find them late.
   Use an architecture-design companion only for unresolved interface choices,
   domain modeling when meanings or invariants need sharpening. The controller
   decides; workers do not choose architecture. Keep one source of truth per
   concern and the repository's artifact locations.
6. List every new non-test file in `## Class inventory` and pass the design
   gate (`design-gate.md`) before approval.
7. Run `validate_change.py <slug> --phase plan`, present a compact plan preview
   with the role bindings line, any binding advice (`model-routing.md` →
   Bindings at plan approval, Binding advice) and the context figure from
   `status`, never an estimate, and stop for plan approval;
   record it with `specadoc_step.py approve`, never by hand. When `status`
   advises it, offer `apply <slug>` in a new controller session that starts
   from the plan's `### Read before continuing` list (`model-routing.md`).

Plan approval is the only approval stop; an explicit uninterrupted execution
request may waive it, never specification or validation.

Read `artifacts.md`, `model-routing.md` and `design-gate.md` to propose.
