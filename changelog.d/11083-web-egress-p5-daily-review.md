<!-- changelog: added -->
- **Agent web egress, phase 5: a daily allowlist review learns probation hosts from refused demand.** Refs #10805 (issue #11083, plan `docs/plans/agent-web-egress-self-learning-allowlist-plan.md`).

  - New `scripts/web_egress_allowlist_review.py` runs as steps of the existing `collect-logs` job in `workflow-log-analysis.yml` (06:00 UTC, or a dispatch with `web_egress_review=true|dry_run`). It reads the last 7 days of `web-egress-*` artifacts of this repository and the consumer repositories, keeps hosts refused often enough (`WEB_EGRESS_AUTO_MIN_*`), and passes them through the denylist, the Public Suffix List, a Tranco rank (`WEB_EGRESS_TRANCO_MAX_RANK`, 100000) and an RDAP domain age (`WEB_EGRESS_MIN_DOMAIN_AGE_DAYS`, 365). It adds at most 3 hosts a day, or none and an alert when more qualify. Entries are refreshed when used and expire after `WEB_EGRESS_PROBATION_EXPIRY_DAYS` (90).
  - Changes reach the default branch through a PR from `auto/web-egress-review-<run>-<attempt>` with a report in `analysis/web-egress-review-<date>.md`. A refused delivery logs `WEB_EGRESS_REVIEW outcome=push_refused` and sends a Telegram alert.
  - `scripts/web_egress_config.py`: probation entries may be objects with `added_at`, `last_seen_at` and a bounded `evidence` object; plain host strings stay valid, and the curated list, the denylist and the broker config are unchanged.
  - `scripts/workflow_log_analysis_deliver_report.sh`: new `WLA_DELIVER_CONFIG_FILES` (empty by default) that admits only `.github/ai/web_egress_probation.json` as a regular-file change, and a new `earlier_config_pr_open` refusal. Every other caller is unchanged.
  - Kill switch: repository variable `WEB_EGRESS_AUTO_ALLOWLIST_ENABLED=false` keeps the review read-only.

What this means for consumer repos: nothing to change. The review runs only in coding-workflows; probation hosts it adds reach consumers with the next `@stable` sync, together with the parser that reads them.
