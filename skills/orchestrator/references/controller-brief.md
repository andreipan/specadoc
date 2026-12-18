# Controller brief

Load this before sending a controller its first brief. Runs 3.7 and 3.8 sent
7–8k-character briefs that repeated the same prohibitions every time and glued
words together ("idle186k", "hashes2integrationfiles"); controllers had to
decode them, and every message stays in their context for the whole session.

Generate the step packet with
`scripts/controller.py brief <record> <step> <slug> --mandate D1 --source <step-file> --facts <known-facts> --report '<host report command>'`.
Add each applicable `--contract <path>`, `--dependency <step>` and
`--decision D2` including cross-step rulings and research resolutions.
Check automatic title matches and completeness against the mandate before
sending the file. Require bootstrap with this packet and full standing rules.
For shared hc/Claude checkpoints require the receipt protocol below.

Rules:

- Standing constraints live once in the coordination `brief.md`: forbidden
  operations (commit, stash or stack edits, push, archive, the next step),
  integration runs by the integration verifier only, no DDL or migrations on shared databases,
  the test database, preserved files, and memory use: a controller saves to
  persistent memory only knowledge (a defect with its cause, a rule) and one
  record when its phase ends; progress is in the envelope and the coordination
  record (6.7–6.10: 33 of 38 saves were progress notes, 39 turns that did
  nothing else). The brief cites them by path and decision id; it does not
  restate them.
- Write full sentences in the user's language with ordinary spacing. No
  abbreviations the controller must decode.
- Limits are not yours to invent: no context threshold and no token, time or
  step budget the user did not set. The controller follows `status` for context
  (Specadoc `model-routing.md` → Session boundaries) and does not stop early or
  skip work for a limit nobody set.
- Send it through a file or stdin (host notes), not as a shell argument.
- A replacement controller gets the same shape: what is done, the checkpoint it
  starts from (`status` and `runs/handoff.md`), and what changed since.
- Mandate, test database and routing are `brief.md D<n>` citations, never
  retold; 4.1/4.2 propose briefs were 2.7–2.8k because they retold them.
- Decision numbers come from `coordination_log.py` output (`last`, `get`).
- The step's source excerpt (roadmap row, sweep section) lives in a step file in
  the coordination directory; the brief cites it instead of quoting it. Name the
  decisions the step relies on; the controller reads each one, never the whole
  decision log (4.3–4.5 propose briefs were 2.8–3.6k characters and controllers
  read the 25 KB log whole).
- Name every file by its repository-relative path, the skill references too
  (`.claude/skills/orchestrator/references/controllers.md`, `roadmap.md` at the
  root). 4.6–4.8 controllers searched for an unnamed file with `find /`, which
  ran into the 120 s command timeout each time.
- After research (`research.md`) the brief names the step's research file and
  the decisions that answered its questions. The controller takes the file as
  explore evidence, rechecks what it marks `depends on <step>`, asks nothing a
  decision already answered, and returns each new divergence from a source in
  the envelope for the BA register.
- The brief names the known facts file (`state.md` → Known facts) on its own
  line. The controller reads it before the spec and the design and returns
  under `Facts for later steps` only what the file does not hold yet. Name
  the step's sections with `--facts-section`; the packet then lists line
  ranges, and the controller reads those ranges only.
- The plan checkpoint carries the bindings `role_routing.py` resolved; the
  approval message repeats them as `--bindings '<...>'` (4.6: `approve` without
  them was refused once).

Shape (keep under about 2,000 characters):

```markdown
# <step> <slug>: <one-line outcome>

Standing constraints: `<coordination dir>/brief.md` (mandate D<n>, test database D<m>).
Known facts: `<known facts file>`; read it before the spec and the design.
Use Specadoc for this change. Start from `specadoc_step.py status <slug>`.
Research: `<coordination dir>/research/<step>.md` (questions settled in D<n>, D<m>).

## Outcome and why
<two or three sentences; the roadmap row quoted verbatim>

## This step only
<what differs from the standing constraints: allowed dependency, external run,
files the integration verifier will run, anything newly authorized, with its D<n>>

## Authority
<decisions you may take; decisions that return to the parent; plan approval
under mandate D<n> is recorded with `specadoc_step.py approve --bindings`>

## Return
The envelope from `.claude/skills/orchestrator/references/controllers.md` at:
plan approval, locally-ready, review-ready with the external run pending, or a
blocker. At plan approval it lists under `Facts for later steps` each design
finding that states a fact about existing data, the platform or the framework
(one line, file:line), and each decided non-issue; it skips what the known
facts file already holds. <On a report-push host: write it to `<coordination dir>/<slug>-envelope.md`
and run `<report command> "<that path>"` before ending the turn.>
```

On a report-push host (`controllers.md` → Map to the current host) the Return
section is the only place the controller learns the report command and the
parent's address; without it a finished turn wakes nobody.

## Controller receipt protocol

Include these instructions in each shared hc/Claude brief. After sending an
envelope, the main controller runs
`coordination_log.py receive <log> <controller+slug+phase> --controller <controller> --timeout 90`.
The orchestrator records the decision once with a bullet starting
`- Checkpoint <key>. ` and checks the same receive command without waiting.
Use a fresh key for a new question. No hc send back into a Claude terminal.
On WAITING check host health and repeat a bounded wait. On error reconcile.
Read the entire decision, check mandate and key, then the main controller alone
runs `coordination_log.py ack <log> <key> --controller <controller> --digest <digest>`.
Receipt confirms delivery only. On acknowledged or resumed work reconcile
status before acting, never replay a completed action. The orchestrator checks
acknowledged, follows up on a stalled controller through status and recovery,
and requires the usual completion evidence. Keep hc events for reports,
errors and blockers. A child hand-back cannot authorize work.
