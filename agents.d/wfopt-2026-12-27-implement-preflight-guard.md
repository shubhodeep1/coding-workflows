<!-- agents: section="Stable log prefixes (contractual)" -->
- `IMPLEMENT_PREFLIGHT_GUARD` (`scripts/implement_step_preflight_destructive_guard.sh`, implement "Preflight destructive-commit guard"): one stdout line `outcome=rejected reason=<token>` printed immediately before every non-zero exit, with `reason` one of `canonical_delete`, `bulk_delete`, `ledger_missing`, `base_missing`, `ledger_invalid`, `automation_path`, `heal_scope_empty`, `out_of_scope`, `heal_scope_error`; no other fields and no user-controlled values. Issue #12503.
LOG_PREFIX.name=IMPLEMENT_PREFLIGHT_GUARD
