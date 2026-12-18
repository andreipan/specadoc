# Design self-check before round 1

`design-brief` refuses the first round until the controller ran this list over
spec, design and plan and passes `--self-checked`. Round 1 failed in all nine
8.x changes (57 findings, 1 BLOCKER, 29 IMPORTANT); round 2 passed in minutes.
Most findings repeated a rule the reviewer brief already holds: the planner
checks it first.

1. Each requirement and acceptance clause names the test that fails without
   it, with one accepted and one rejected case (10 findings in 8 changes).
2. Each comparison or threshold has a test at the exact boundary and one that
   pins the default.
3. Each negative test cannot pass for the wrong reason: the test's own
   transaction, an earlier throw, fixtures that never reach the path.
4. Each changed or removed symbol, constraint or signature: every caller, test,
   test double and fixture is in `Files`, its suite in `Verification`, in the
   same task: callers left red "for a later task" stale an earlier task that
   verifies the whole module and block its dependents.
5. Each transaction lists the rows it locks, foreign-key parents too, their
   order against other writers, and what a deadlock or retry returns.
6. Each step that can throw, reads and prechecks too, has an outcome: code,
   log, retry.
7. Data states are listed and handled, or accepted as a bounded MAY in the
   spec: legacy rows, partial or marked rows, payloads queued before the
   deploy, restrict-on-delete foreign keys.
8. Each "like X" claim and file:line citation is checked against the code now.
9. Each new path and name follows the repository's folder and naming rules;
   an existing helper is reused before a new one.
10. Each spec constraint reads one way only, and the design agrees with it.
