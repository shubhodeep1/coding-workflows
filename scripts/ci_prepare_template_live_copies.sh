#!/usr/bin/env bash
# Body of the two identical `.github/workflows/ci.yml` steps "Prepare
# template-only PR live copies for parity tests" (tests-hooks-and-orchestrator)
# and "Prepare template-only PR live copies for system-Python tests"
# (tests-system-python), moved out of the workflow verbatim to keep ci.yml under
# its size budget (#11334). PR_BASE_SHA, PUSH_BEFORE_SHA and
# PYTHONDONTWRITEBYTECODE come from the step env:.
# tests/test_claude_template_live_parity.py and tests/test_ci_yml_step_scripts.py
# pin it.
set -euo pipefail
# Live copies are synced only after a push to main, so an
# orchestrator integration branch can carry template changes that
# earlier sub-issue PRs merged. The sync's drift recovery copies
# those too (template committed after its live copy), but only
# when --before is a reachable commit: the script skips an empty,
# all-zero or unreachable one. A push has no PR base, so it passes
# its own before; a branch-creation or force push falls back to
# the merge-base with main. Pull-request CI runs for every base
# since #7283, so a fix PR routed to a failing PR's ai/issue-* head
# is prepared too; only PRs into stable check the committed tree.
# Issue #12798: push-to-main CI and the release gates ("Claude asset tests")
# run with CLAUDE_LIVE_PREPARE_SCOPE=follow. Their checkouts are depth 1, so
# this copies, with no history and no fetch, only the follow class (`.md`
# files under commands/ and docs/ not in claude_template_divergence.json)
# template over live in the job's own checkout while the post-merge sync PR
# is pending. Hooks, settings.json and other drift still fail the parity test.
# CLAUDE_LIVE_FOLLOW_AFTER_MERGE_ENABLED=false copies nothing. Default `all`
# keeps the history-based preparation below unchanged.
if [ "${CLAUDE_LIVE_PREPARE_SCOPE:-all}" = "follow" ]; then
  python3 scripts/sync_claude_live_copies.py sync --dry-run --follow-class-only --before HEAD --after HEAD
  exit 0
fi
before="${PR_BASE_SHA:-${PUSH_BEFORE_SHA}}"
if [ -z "${before//0/}" ] || ! git cat-file -e "${before}^{commit}" 2>/dev/null; then
  fallback="$(git merge-base HEAD origin/main 2>/dev/null || true)"
  echo "::warning::Template parity preparation: before=${before:-empty} is not a reachable commit; using merge-base with main (${fallback:-unavailable})."
  before="${fallback}"
fi
python3 scripts/sync_claude_live_copies.py sync --dry-run --before "${before}" --after HEAD --keep-committed-security-paths
