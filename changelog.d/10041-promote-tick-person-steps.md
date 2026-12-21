<!-- changelog: fixed -->
- **Activation steps that wait for a person after a release stay open on the operator-steps tracker.** The `human_steps` guard in `scripts/operator_step_issue.py tick` (see the #11185 entry) also covers the activation entries that `scripts/activation_verify.sh` records with a merge commit, such as "set `SANDBOX_SOLC_VERSIONS` after this reaches `@stable`".

On 2026-12-07 the nightly promote cycle ticked 14 entries on tracker #10041 when their merges reached `stable`, six of them steps nobody had done, and the tracker auto-closed. The open entries were re-posted unticked on tracker #10858, and a regression test now pins that a sourced variable step with a dormant line logs `OPERATOR_STEP_TICK key=<key> outcome=human_steps` and is not ticked.

What this means for operators: tick a person's step yourself, or run `/deploy-activate`, once it is done. Release-only entries are still ticked automatically.
