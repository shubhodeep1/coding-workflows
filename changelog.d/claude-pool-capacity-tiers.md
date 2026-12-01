<!-- changelog: added -->
- **Claude pool capacity tiers: low-priority roles stop using an account before the core roles must.** Refs #10483.

  - `.github/ai/claude_engine.json` gains `tier_gates` (default `core` 0.95, `standard` 0.85, `utility` 0.75). `core` always equals `gate_utilization`, which keeps its name and wins when both are set and differ. Invalid gates, or gates that break core >= standard >= utility, are ignored with a warning.
  - Every Claude role has a tier (`claude_engine.py` `ROLE_TIERS`; `role_defaults.<ROLE>.tier` overrides it; any other role is `core`). `claude_engine.py resolve` reports `tier`, and `claude_engine.py tier-gates` prints the three gates.
  - The pool step writes `order.standard`, `order.utility`, `claude-pool-reason.standard` and `claude-pool-reason.utility` from the same probes. `claude_run` and the review sandbox use the role's tier list, log `AI_ENGINE_TIER role= tier= gate= accounts=`, and fall back with `all_gated` when the list is empty (a failed tier `choose` is `choose_failed`, i.e. `no_credential`, exit 76 under the `capacity` policy): the codex fallback (exit 75) while the core list still has accounts, so one tier never opens the pool-wide capacity wait. Tier lists leave out accounts without a usage reading, and a failed tier-list write fails the pool step. A missing tier file (an older pool action) falls back to `order`.
  - Rollback: set all three `tier_gates` to 0.95.

What this means for consumer repos: after the next `@stable` sync, standard and utility roles skip a pool account once its usage reaches 85% or 75%; core roles are unchanged. Set all three `tier_gates` to 0.95 to keep the previous behaviour.
