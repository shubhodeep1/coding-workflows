<!-- changelog: changed -->
- `/deploy-activate` and `/verify-activation` now start their activation-gate list from the plan's `## Activation Gates (human)` table when the plan has one, cross-check every row against the code, and note drift both ways (a row whose read site does not exist in the code, or a gate in the code that the table misses). `manual-qa` and `stable-release` rows become runbook steps (deploy) or `To activate` lines (verify), a single `None` row seeds nothing, and a plan without the section keeps the old code-only behaviour.

Refs #12776
Refs #12770
