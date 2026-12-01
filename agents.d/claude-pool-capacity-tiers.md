<!-- agents: section="Workflow architecture" -->
- **Claude pool capacity tiers (Phase 1 of `docs/plans/claude-pool-capacity-tiers-remaining-callers-plan.md`, Refs #10483).** `claude_engine.json` `tier_gates` (default `core` 0.95, `standard` 0.85, `utility` 0.75; `core` always equals `gate_utilization`, which wins when both are set and differ) gives each Claude role a capacity tier (`claude_engine.py` `ROLE_TIERS`, overridable by `role_defaults.<ROLE>.tier`; a role in neither is `core`). `scripts/claude_pool_token.sh` probes once and runs `choose` once per gate, writing `order` (core, unchanged), `order.standard`, `order.utility` and `claude-pool-reason.<tier>` next to `claude-pool-reason`; with `CLAUDE_POOL_PROBE=false` all three lists are the broker order. `claude_run` and the review sandbox's Claude branch read `order.<tier>` (falling back to `order` when missing) and `ai_engine_no_account_reason <tier>`. Fallback policy: an empty tier list is `all_gated`, the existing capacity fallback (exit 75, or 80 while `CLAUDE_POOL_CAPACITY_WAIT_ENABLED` is on); a failed tier `choose` is `choose_failed`, i.e. `no_credential` (exit 76 under the `capacity` policy). `AI_ENGINE_FALLBACK_POLICY` semantics and `claude_pool_health_alert.sh` (core gate) are unchanged. Rollback: set all three `tier_gates` to 0.95.

<!-- agents: section="Models in use (defaults; overridable via repo-vars)" -->
**Capacity tier per Claude role** (`claude_engine.py` `ROLE_TIERS`; the role uses only pool accounts below its tier's gate):

| Tier | Gate | Roles |
|---|---|---|
| `core` | 0.95 (`gate_utilization`) | `CLARIFY`, `CLARIFY_RESPOND`, `PLAN`, `IMPLEMENT`, `IMPLEMENT_REPAIR`, `IMPLEMENT_DIAGNOSE`, `ORCHESTRATE`, `REVIEW_EDITOR`, `REVIEW_CONSOLIDATOR`, `CONFLICT_RESOLVER`, `RB_JUDGE`, `WAVE_JUDGE`, `STALL_JUDGE`, `INTEGRATION_JUDGE`, `SECURITY_JUDGE`, `SECURITY_AUDIT`, any role not listed |
| `standard` | 0.85 | `VALIDATE`, `VALIDATE_SELF_HEAL`, `VALIDATION_REFRESH`, `CHECK_TRIAGE`, `WORKFLOW_HEAL`, `ACTIVATION_VERIFY`, `UNBLOCK_JUDGE`, `LOG_ANALYSIS`, `LOG_AUDIT` |
| `utility` | 0.75 | `LOG_SUMMARY`, `RETRO`, `MATERIALITY`, `SUMMARISER`, `BEHAVIOURAL_SMOKE`, `PANEL_REVIEWER`, `MEMORY_LEARNINGS`, `SOFT_ERROR_ANALYZER`, `JUDGE_INTERIM` |

<!-- agents: section="Stable log prefixes (contractual)" -->
- `AI_ENGINE_TIER` (`scripts/ai_engine.sh` `claude_run`: `role=<ROLE> tier=<core|standard|utility> gate=<g|unknown> accounts=<n>`, once per role per shell, before the account loop or the empty-list fallback). The pool step's tier lines extend the existing `CLAUDE_POOL` prefix: `CLAUDE_POOL tier=<t> gate=<g> outcome=<o> accounts=<n>` and `CLAUDE_POOL tier_gates_unavailable fallback=core`.
LOG_PREFIX.name=AI_ENGINE_TIER
