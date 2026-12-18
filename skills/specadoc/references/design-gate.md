# Design gate

Load when a plan adds new non-test files, before plan approval.

1. In `## Class inventory`, give each new non-test, non-prose file a row:
   backticked path or glob, layer, requirement or boundary, and kind (`port`,
   `concrete`, or `file` for config, migrations and routes). A port needs a
   real boundary or second implementation. The propose scout cites each row's
   folder and naming rule with file:line.
2. Before round 1 run `design-self-check.md`, then pass `--self-checked`.
   `specadoc_step.py design-brief <slug>` validates the plan and writes
   `runs/design-brief.md`. Use the strongest available `reviewer` binding:
   independent, read-only and fresh each round. After the first review, the brief
   contains findings, design diff and pointers; read only relevant sections.
   A `new` IMPORTANT or MINOR outside the delta is a note. Use `--full` if the
   contract expands the scope beyond the delta. Without a previous snapshot the
   brief is also full.
3. `specadoc_step.py design-review <slug> --from-agent <id>` (or `--result-file`)
   records the verdict in `## Design review`, bound to the inventory hash.
   A FAIL lists each blocking finding's items (`F1.2`): close them all in one
   pass, answer each with `design-resolve <slug> --file -`, then `design-brief`.
   A later inventory change invalidates the PASS. From round 3 a finding of
   class `other` is an apply obligation (`R3.1`), and open must-not-ship items
   need `--verify-by '<method or owner>'`. After four rounds
   `--attempt-decision 'continue: <source>'` makes open IMPORTANT items apply
   obligations; `accept: <source>` closes a round without a BLOCKER. A task
   names each obligation it meets in `**Obligations:**`.
4. Present the plan for approval with the design verdict. `dispatch` requires a
   current PASS.

Answer the brief's whole-design questions (data states, platform requirements,
input edge cases, error codes) in spec `Constraints` first.

In apply, `accept`, `report`, pre-review and the final gate fail on a non-test
file added since the first dispatch outside the inventory: add its row with a
reason and rerun the design review.
