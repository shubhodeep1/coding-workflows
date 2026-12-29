#!/usr/bin/env bash
# shellcheck shell=bash
# Body of the "Phase 3c: Inject editor bait commit on PR branch" step of the e2e-smoke-test job in
# .github/workflows/test-and-mark-stable.yml, moved here verbatim (issue #10344)
# to keep that workflow at or under the 430,000-byte headroom ceiling
# (tests/test_test_and_mark_stable_step_scripts_contract.py). The step keeps
# its name, id, if and env in the workflow; its run: block checks
# STABLE_E2E_STEP_SCRIPTS_VERIFIED and sources a github.sha-pinned copy
# of this file from RUNNER_TEMP, so exit/GITHUB_OUTPUT act on the step.
# The one edit: the inline body's first line sourced scripts/gh_helpers.sh
# before set -euo pipefail; here set -euo pipefail comes first and the
# helper is sourced right after it, as in stable_e2e_step_deep_verify.sh.
set -euo pipefail

# Issue #10225: reads below go through gh_api_retry (scripts/gh_helpers.sh),
# which waits for a rate-limit reset instead of failing. A missing helper
# fails the step (fail closed).
if ! declare -F gh_api_retry >/dev/null 2>&1; then
  source scripts/gh_helpers.sh
fi
BRANCH="ai/issue-${ISSUE_NUMBER}"
BAIT_MARKER="E2E_EDITOR_BAIT_${GITHUB_RUN_ID}"
CANARY_PATH="tests/e2e_smoke_canary.txt"

# Race protection: wait-implement reports the impl run completed
# but `gh api repos/.../contents/...?ref=BRANCH` reads can briefly
# return the pre-impl blob if the API hasn't indexed the
# implement push yet. Verify the PR head SHA is stable across
# two reads ≥3s apart before we PUT the bait commit; otherwise
# we'd race the implement push and inject the bait against a
# stale parent SHA, getting a 409 conflict from the contents
# PUT and skipping the editor exercise.
for stability_attempt in 1 2 3 4 5; do
  HEAD_A=$(gh_api_retry "repos/${TEST_REPO}/pulls/${PR_NUMBER}" --jq '.head.sha // ""' 2>/dev/null) || HEAD_A=""
  sleep 3
  HEAD_B=$(gh_api_retry "repos/${TEST_REPO}/pulls/${PR_NUMBER}" --jq '.head.sha // ""' 2>/dev/null) || HEAD_B=""
  if [ -n "${HEAD_A}" ] && [ "${HEAD_A}" = "${HEAD_B}" ]; then
    echo "  ✓ PR head SHA stable at ${HEAD_A:0:7} (attempt ${stability_attempt})"
    break
  fi
  echo "  … PR head SHA still moving (${HEAD_A:0:7} -> ${HEAD_B:0:7}); attempt ${stability_attempt}/5"
done

# Fail-fast guard: if the PR is already closed/merged, the
# bait push will land on the branch but `pull_request:
# synchronize` does NOT fire for closed PRs, so no
# review_autofix run will ever see the bait commit. Without
# this guard, wait-review (Phase 4) sits for the full
# REVIEW_TIMEOUT (30m) before exiting with the misleading
# `no_review_triggered` status — which sends investigators
# chasing a fan-out bug instead of the real cause.
#
# Run 25150961704 was the canonical failure: PR auto-merged
# at +50s by the deterministic-skip-merge job, bait pushed
# at +113s, then 30 minutes of polling for a workflow that
# could never come. The implement workflow now stamps E2E
# PRs with `force-review` + `e2e-smoke-test` at creation
# time to suppress that auto-merge — this guard exists as
# defense-in-depth in case (a) the labels fail to apply,
# (b) someone manually merges the PR mid-test, or (c) a
# future auto-merge path is added that doesn't honor the
# e2e-smoke-test label.
PR_META=$(gh_api_retry "repos/${TEST_REPO}/pulls/${PR_NUMBER}" 2>/dev/null) || PR_META=""
PR_STATE=$(printf '%s' "${PR_META}" | jq -r '.state // ""' 2>/dev/null || echo "")
PR_MERGED=$(printf '%s' "${PR_META}" | jq -r '.merged // false' 2>/dev/null || echo "false")
if [ "${PR_STATE}" = "closed" ] || [ "${PR_MERGED}" = "true" ]; then
  PR_MERGED_AT=$(printf '%s' "${PR_META}" | jq -r '.merged_at // ""' 2>/dev/null || echo "")
  PR_CLOSED_AT=$(printf '%s' "${PR_META}" | jq -r '.closed_at // ""' 2>/dev/null || echo "")
  echo "::error::PR #${PR_NUMBER} is already ${PR_STATE} (merged=${PR_MERGED}, merged_at=${PR_MERGED_AT}, closed_at=${PR_CLOSED_AT}) before bait could be injected — pushes to the head branch will not fan out a pull_request synchronize event, so no review_autofix run will be triggered. Likely cause: review_autofix.yml's deterministic-skip-merge job auto-merged the PR before the e2e gate's force-review/e2e-smoke-test labels took effect (see implement.yml steps 'Ensure E2E smoke-test labels exist on repo' / 'Backstop E2E smoke-test labels on PR after creation' and review_autofix.yml 'Enable auto-merge on PR' step's e2e-smoke-test guard)."
  echo "status=pr_already_closed" >> "$GITHUB_OUTPUT"
  # Fail fast. Phase 4 (wait-review), Phase 4b (verify-bait-
  # removed), Phase 5 (orchestrator-scripts), Phase 6
  # (review-blocked sim) and Phase 7 (cancel_on_pr_close)
  # all default to `if: success()` and will be skipped from
  # this point — appropriate, since their preconditions
  # (open PR / live bait commit / writeable head branch)
  # no longer hold once the PR is closed/merged. Exit 0
  # would let those phases run on a sabotaged main flow,
  # and on a busy repo wait-review's legacy-fallback could
  # latch onto an unrelated review_autofix run on the
  # branch and falsely report success. The `Verify all
  # phases passed` summary is now `if: always()`, so it
  # still consumes this output, hits the `pr_already_closed`
  # special-case, and reports the correct cause regardless
  # of which exit code we use here. (Copilot review #1+#2
  # on this PR: the original commit's exit 1 was right;
  # the prior fixup's exit 0 only made sense before
  # `if: always()` landed on verify.)
  exit 1
fi

echo "Fetching current canary blob on branch ${BRANCH}..."
# The implementer should have set the canary to exactly 3 lines.
# We fetch its SHA so we can PUT a 4-line
# version that adds one removable bait line at the end.
BLOB_JSON=$(gh_api_retry "repos/${TEST_REPO}/contents/${CANARY_PATH}?ref=${BRANCH}" 2>/dev/null) || BLOB_JSON=""
if [ -z "${BLOB_JSON}" ] || [ "${BLOB_JSON}" = "null" ]; then
  echo "::warning::Could not fetch ${CANARY_PATH} from branch ${BRANCH} — skipping bait injection (editor exercise not enforced this run)"
  echo "status=skipped" >> "$GITHUB_OUTPUT"
  exit 0
fi

BLOB_SHA=$(echo "${BLOB_JSON}" | jq -r '.sha // empty')
if ! [[ "${BLOB_SHA}" =~ ^[0-9a-fA-F]{40}$ ]]; then
  echo "::warning::Canary blob has no valid 40-hex SHA — skipping bait injection"
  echo "status=skipped" >> "$GITHUB_OUTPUT"
  exit 0
fi

# Build new content: a multi-line corruption that violates the
# linked issue's spec on every line, plus extra noise lines. The
# editor must restore the file to the issue's exact 3-line target
# — a single-line removal is no longer sufficient. This stresses
# more of the production review pipeline (reviewer consensus on
# multiple findings, multi-hunk apply_patch, post-edit validation)
# so failures here track real production-class regressions
# (Serena/MCP breakage, prompt-template drift, parser bugs)
# rather than just "did the model strip one line."
#
# The `# E2E_EDITOR_BAIT_<run>:` marker is preserved verbatim so
# the smoke override in scripts/review_apply_fixes.sh still
# triggers (it greps for `^# E2E_EDITOR_BAIT_[0-9]+:`).
NEW_CONTENT="status: BROKEN_BY_E2E_BAIT_${GITHUB_RUN_ID}"$'\n'
NEW_CONTENT+="run_id: WRONG_VALUE_SHOULD_BE_${GITHUB_RUN_ID}"$'\n'
NEW_CONTENT+="updated-by: e2e-bait-injector"$'\n'
NEW_CONTENT+="extra: this line violates the issue spec"$'\n'
NEW_CONTENT+="also: another line that must be removed"$'\n'
NEW_CONTENT+="# ${BAIT_MARKER}: canary corrupted; restore to linked issue spec (smoke gate)"$'\n'
NEW_B64=$(printf '%s' "${NEW_CONTENT}" | base64 -w0)

echo "Pushing bait commit to ${BRANCH}..."
# NOTE: this commit message is deliberately prefixed with
# `[E2E Smoke Test]`, NEVER `[ai-autofix]`. review_autofix.yml's
# gate (lines ~297-329) only fires `AUTOFIX_SKIP_SELF_TRIGGERED`
# when BOTH conditions hold:
#   (a) PR-head commit subject starts with `[ai-autofix]`, AND
#   (b) author/committer login equals AUTOFIX_BOT_LOGIN (default
#       `codex`).
# Our prefix fails (a) outright, so the skip path can never
# match this commit. Multiple PR-review rounds have flagged
# this as a HIGH-severity risk; the comment exists so future
# reviewers see the explicit guarantee and stop re-raising it.
if ! gh api -X PUT "repos/${TEST_REPO}/contents/${CANARY_PATH}" \
    -f message="[E2E Smoke Test] inject editor bait line (run ${GITHUB_RUN_ID})" \
    -f content="${NEW_B64}" \
    -f sha="${BLOB_SHA}" \
    -f branch="${BRANCH}" >/tmp/bait_resp.json 2>&1; then
  echo "::warning::Bait commit failed; editor exercise will not be enforced"
  cat /tmp/bait_resp.json >&2 || true
  echo "status=skipped" >> "$GITHUB_OUTPUT"
  exit 0
fi

BAIT_SHA=$(jq -r '.commit.sha // empty' /tmp/bait_resp.json)
if ! [[ "${BAIT_SHA}" =~ ^[0-9a-fA-F]{40}$ ]]; then
  echo "::warning::Bait commit response missing a valid 40-hex SHA"
  echo "status=skipped" >> "$GITHUB_OUTPUT"
  exit 0
fi

echo "✓ Bait commit ${BAIT_SHA:0:7} pushed to ${BRANCH}"
# Diagnostic dump of the Contents-API response. Run-25147636528
# surfaced a failure mode where the bait push succeeded
# (commit + PR head pointer updated) but no pull_request
# synchronize event fanned out, so no review_autofix run was
# ever created — masquerading as a bait-removal failure
# downstream. Logging the API author/committer/url makes it
# cheap to verify the push wasn't silently demoted (e.g. to
# a token whose identity can't trigger workflows) without an
# out-of-band gh api call.
jq '{commit_sha: .commit.sha, commit_url: .commit.html_url, author: .commit.author.name, committer: .commit.committer.name, verification: .commit.verification.verified, content_url: .content.html_url} | with_entries(select(.value != null))' /tmp/bait_resp.json 2>/dev/null \
  || echo "  (could not parse bait_resp.json)"
echo "status=injected" >> "$GITHUB_OUTPUT"
echo "bait_sha=${BAIT_SHA}" >> "$GITHUB_OUTPUT"

# Emit the bait commit's timestamp (ISO-8601 UTC, e.g.
# 2026-06-10T00:11:43Z) so wait-review (Phase 4) can consider
# the in-flight PR-open review run for bait coverage.
# That run is TRIGGERED on the pre-bait head SHA, so its
# run-level head_sha never equals BAIT_SHA and the strict
# head_sha pin excludes it. It may have checked out the live
# branch before OR after the bait push; only its job log's
# Captured INITIAL_HEAD_SHA proves which tree it reviewed. The
# only thing distinguishing it from the historical
# stale-implement-review false match (run 25147636528, which
# COMPLETED before the bait) is whether it was still in flight
# at bait-injection time. wait-review uses this timestamp as
# the lower bound: a run with created_at <= bait_created_at
# and updated_at >= bait_created_at was in flight when the
# bait landed and is a candidate, not proof of coverage (run
# 37395952357). A run that finished before the bait is not.
# committer.date is the
# GitHub-assigned push time for the Contents-API commit.
# Invalid/malformed values are cleared to empty so wait-review
# falls back to the strict head_sha pin instead of broadening
# leg (b) with a non-timestamp placeholder.
BAIT_CREATED_AT=$(jq -r '.commit.committer.date // .commit.author.date // empty | select(type == "string" and test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"))' /tmp/bait_resp.json 2>/dev/null || echo "")
if [ -z "${BAIT_CREATED_AT}" ]; then
  echo "::warning::bait_created_at is empty despite bait injection; wait-review leg (b) will be inert (strict head_sha pin only)"
fi
echo "bait_created_at=${BAIT_CREATED_AT}" >> "$GITHUB_OUTPUT"

# Defense-in-depth for "Bug B" (PR #1811): the Contents-API PUT
# above sometimes succeeds (commit + PR head pointer updated)
# without GitHub fanning out a `pull_request: synchronize`
# event, so the wrapper workflow (${REVIEW_WORKFLOW_FILE},
# default internal-review.yml) is never auto-triggered and
# wait-review (Phase 4) ages out at REVIEW_TIMEOUT minutes.
# Run 25204168842 was the most recent confirmed occurrence.
# Explicitly dispatch ${REVIEW_WORKFLOW_FILE} against the PR
# branch so a review run with head_sha=BAIT_SHA always exists
# — workflow_dispatch resolves the ref's tip SHA at dispatch
# time, and we just pushed the bait commit there, so the
# dispatched run carries head_sha=BAIT_SHA and is matched by
# wait-review's pinned filter without any extra logic.
# The dispatch is keyed on a separate concurrency group (in
# the source repo's internal-review.yml at lines 48-50,
# group `internal-review-dispatch-pr-N`; consumer repos with
# a renamed wrapper own the equivalent guard there), so if
# the synchronize event ever DID fire, both runs are
# serialised downstream by review_autofix.yml's `pr-autofix-N`
# group rather than racing — only one autofix proceeds.
# Fail-soft: if dispatch fails, the synchronize event (when
# it fires) still serves as the primary path; if neither
# fires, wait-review surfaces no_review_triggered as before.
# --repo "${TEST_REPO}" is required because this job supports
# dispatching E2E against any allowlisted `inputs.test_repo`
# (the `source` job's validate-test-repo step);
# without it, `gh workflow run` would target the default repo
# from the checkout/CLI context (shubhodeep1/coding-workflows
# itself, per the early checkout at line 316) instead of the
# repo we just pushed the bait commit to, leaving Phase 4
# still vulnerable to no_review_triggered.
# Exposure: BRANCH is the smoke issue's bait branch in TEST_REPO,
# not a protected default branch. Dispatching its workflow copy
# with inherited secrets is unsafe if another writer can change
# that branch; this E2E path needs its own default-ref migration.
if gh workflow run "${REVIEW_WORKFLOW_FILE}" \
    --repo "${TEST_REPO}" \
    --ref "${BRANCH}" \
    -f pr_number="${PR_NUMBER}" >/tmp/dispatch_resp.txt 2>&1; then
  echo "✓ Dispatched ${REVIEW_WORKFLOW_FILE} on ${BRANCH} for PR #${PR_NUMBER} (Bug B fallback)"
else
  echo "::warning::Could not dispatch ${REVIEW_WORKFLOW_FILE} as Bug B fallback; relying on pull_request:synchronize event only"
  cat /tmp/dispatch_resp.txt >&2 || true
fi
