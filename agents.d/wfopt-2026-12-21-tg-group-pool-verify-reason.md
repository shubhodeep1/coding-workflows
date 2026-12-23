<!-- agents: section="Stable log prefixes (contractual)" -->
- `TG_GROUP_POOL_SUPPORT_VERIFY` (`.github/workflows/tg_group_pool.yml` step `Verify trusted Telegram group pool support`, issue #11679: printed only on failure, once, right before the unchanged `::error::` line and `exit 1`; format `TG_GROUP_POOL_SUPPORT_VERIFY outcome=fail reason=sha_format|head_mismatch|script_missing`, checks in that order; a failing `git rev-parse` counts as `head_mismatch`; no SHA or path is printed; the pass path prints nothing).
LOG_PREFIX.name=TG_GROUP_POOL_SUPPORT_VERIFY
