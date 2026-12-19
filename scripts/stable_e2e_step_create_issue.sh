#!/usr/bin/env bash
# shellcheck shell=bash
# Body of the "Create E2E test issue" step (id: create-issue) of the e2e-smoke-test job in
# .github/workflows/test-and-mark-stable.yml, moved here verbatim (#11167)
# to keep that workflow 50,000+ bytes under the 430,000-byte test ceiling
# (tests/test_test_and_mark_stable_step_scripts_contract.py). The step keeps
# its name, id, if and env in the workflow; its run: block checks
# STABLE_E2E_STEP_SCRIPTS_VERIFIED and sources a github.sha-pinned copy
# of this file from RUNNER_TEMP, so exit/GITHUB_OUTPUT act on the step.
set -euo pipefail
RUN_ID="${GITHUB_RUN_ID}"
TIMESTAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "created_after=${TIMESTAMP}" >> "$GITHUB_OUTPUT"

TITLE="[E2E Smoke Test] Update smoke-test canary (run ${RUN_ID})"
# Expose TITLE as a step output so Phase 2's plan-poller can scope its
# workflow_runs query to this specific issue (via display_title — which
# equals the issue title for issue_comment events). Without this scoping,
# the poller picks "the latest non-skipped Plan run globally" and is
# vulnerable to API per_page truncation when many parallel test workflows
# generate >100 workflow runs in the same window.
echo "title=${TITLE}" >> "$GITHUB_OUTPUT"

# Single source of truth for the canary spec lives in
# tests/e2e_smoke_canary_spec.txt with `__RUN_ID__` as the
# placeholder. Phase 4b's pytest reads the same file and
# substitutes the same way, so the issue body and the
# downstream byte-for-byte assertion can never drift.
SPEC_TEMPLATE_PATH="tests/e2e_smoke_canary_spec.txt"
if [ ! -f "${SPEC_TEMPLATE_PATH}" ]; then
  echo "::error::Canary spec template missing at ${SPEC_TEMPLATE_PATH}"
  exit 1
fi
# Substitute RUN_ID. Use the trailing-newline-preserving
# sentinel trick around `$(...)` because command substitution
# otherwise strips ALL trailing newlines, which would render
# the issue body's fenced code block one line shorter than
# the byte-for-byte spec the pytest verifier asserts. The
# `; echo X` appends a sentinel char so the trailing `\n`
# from the spec template survives, and `${var%X}` strips it
# back off — net result: SPEC_BLOCK ends in `\n` exactly as
# the template does.
SPEC_BLOCK=$(sed "s|__RUN_ID__|${RUN_ID}|g" "${SPEC_TEMPLATE_PATH}"; echo X)
SPEC_BLOCK="${SPEC_BLOCK%X}"
# Build a single-line printf-quoted form for the example shell
# command later in the body (newlines as literal `\n`).
SPEC_PRINTF=$(printf '%s' "${SPEC_BLOCK}" | awk 'BEGIN{ORS="\\n"}1' | sed 's/\\n$//')

BODY="## Task

The file \`tests/e2e_smoke_canary.txt\` already exists in the repository. Update its content so it is **exactly** these three lines (no more, no less, with a trailing newline after the final line per POSIX file convention):

\`\`\`text
${SPEC_BLOCK}\`\`\`

## How to do it

Overwrite the entire file. For example, the equivalent shell command would be:

\`\`\`bash
printf '${SPEC_PRINTF}\n' > tests/e2e_smoke_canary.txt
\`\`\`

## Constraints

- **Only** modify \`tests/e2e_smoke_canary.txt\` — do not touch any other file.
- The file already exists — do **not** create any new directories.
- Replace the file content completely with the three lines above.
- Do **not** add comments, headers, or any extra content.
- This is a fully-specified task — **no clarification is needed**."

# Create the issue and reuse the returned issue object for both
# the number and URL instead of immediately re-reading the issue.
ISSUE_CREATE_RESP="$(gh api "repos/${TEST_REPO}/issues" \
  -f title="${TITLE}" \
  -f body="${BODY}")"
ISSUE_NUMBER="$(printf '%s' "${ISSUE_CREATE_RESP}" | jq -r '.number')"
ISSUE_URL="$(printf '%s' "${ISSUE_CREATE_RESP}" | jq -r '.html_url')"

echo "issue_number=${ISSUE_NUMBER}" >> "$GITHUB_OUTPUT"
echo "Created test issue #${ISSUE_NUMBER}: ${ISSUE_URL}"
