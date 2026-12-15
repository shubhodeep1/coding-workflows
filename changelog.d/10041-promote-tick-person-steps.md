<!-- changelog: fixed -->
- **The nightly promote cycle no longer marks a person's operator step done just because its merge reached `stable`.** An operator-step entry that asks for a secret, a repository variable, a Worker deploy or a ruleset change now stays open until someone does it.

`scripts/operator_step_issue.py tick` ran after each release and ticked every step of an entry whose merge commit `stable` contained. Activation verification records the steps it finds with that merge commit, so steps such as "set `SANDBOX_SOLC_VERSIONS`" or "deploy the claude-pool-broker Worker" were marked done at the next release, and the `ai:operator-step` tracker could close with real work outstanding. `tick` now uses the rule the poller's `resolve` step already used: it ticks an entry only when every unticked step is a release step, and logs `OPERATOR_STEP_TICK key=<key> outcome=not_release` for the rest.

| The numbers that matter | Value |
| --- | --- |
| Entries ticked by the promote cycle on tracker #10041 (2026-12-07) | 14 |
| Of those, steps nobody had done | 6 |
| New `OPERATOR_STEP_TICK` outcome | `not_release` |
| Extra GitHub API calls | 0 |

What this means for operators: the `ai:operator-step` tracker stays open while a person's step is unticked. Tick a step yourself, or run `/deploy-activate`, once it is done. Release-only entries are still ticked automatically, as before.
