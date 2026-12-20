#!/usr/bin/env bash
# validate_scheduled_sink.sh — report the result of a scheduled validation run
# (issue #7553).
#
# Runs from the "Report scheduled validation result" step of
# .github/workflows/validate.yml, only when VALIDATE_SCHEDULED_MODE is true (the
# opt-in weekly schedule of workflow-templates/ai-validate.yml validating the
# default branch with tracking_issue=0 and no target_ref). The step runs this
# file from the trusted support checkout (VALIDATE_HELPER_STAGE_DIR), never from
# the checkout being validated.
#
# One issue per repository carries the failure: its body starts with the line
# <!-- ai:scheduled-validation:v1 --> and it has the label
# ai:scheduled-validation-failed, which the clarify predicate excludes, so the
# issue never enters clarify -> plan -> implement. Only an issue the GH_PAT
# login wrote with that exact first line counts; others are ignored.
#   - red run, no open issue:   open one and send one Telegram WARNING;
#   - red run, open issue:      edit its body in place (no comment, no alert);
#   - green run, open issue:    close it first, then post one comment (a retry
#                               after a failed comment never duplicates it);
#   - green run, no open issue: nothing.
# A failed identity or issue-list read writes nothing, so a read failure can
# never open a duplicate issue.
#
# Fix issue hand-off (issue #10740). Line 2 of the sink body,
# <!-- ai:scheduled-validation-failures:v1 count=<k> -->, counts consecutive
# failing scheduled runs (a sink body without it counts as 1). When a red run
# brings k to SCHEDULED_VALIDATION_FIX_AFTER_FAILURES, the sink opens one fix
# issue labelled ai:engine-claude (never ai:scheduled-validation-failed), whose
# first body line is <!-- ai:scheduled-validation-fix:v1 sink=<n> -->, so the
# pipeline picks it up. It quotes the app container's last 200 log lines from
# validation_result.json after workflow_failure_heal.py redact-stream; if that
# redaction is unavailable no log is posted. One open fix issue per sink issue,
# found by that marker. When a later run passes, the fix issue gets one
# comment before the sink issue closes and stays open (its pull request may
# still be open); a failed lookup or comment leaves the sink issue open so the
# next passing run retries.
# SCHEDULED_VALIDATION_FIX_ISSUE_ENABLED other than "true" turns all of this
# off and leaves the calls above unchanged.
#
# API calls (unattended §14): 1 /user read, 1 paginated read of the open
# ai:scheduled-validation-failed issues (one page below 100), at most 1 label
# create, and at most one of: issue create, body PATCH, close PATCH + comment.
# The fix hand-off adds, on a red run at or above the threshold, at most 1
# paginated read of the open ai:engine-claude issues, 1 label create and
# 1 issue create; on a green run that closed the sink issue, at most 1
# paginated read and 1 comment. No earlier call in the validate job reads
# these issues.
#
# Environment:
#   GH_TOKEN, GITHUB_REPOSITORY   required (SINK_REPOSITORY overrides the repo)
#   SINK_STATUS                   validation status (pass|fail|error); empty is red
#   SINK_RAW_STATUS               raw status (harness_missing, tests_failed, ...)
#   SINK_SUMMARY, SINK_FAILURE_SUMMARY
#   SINK_RESULT_FILE              validation_result.json (optional; failing tests,
#                                 app_log_tail)
#   SINK_RUN_URL                  link to this run
#   SINK_DEFAULT_BRANCH           default branch name
#   SINK_HEAD_SHA                 validated commit (optional)
#   SCHEDULED_VALIDATION_FIX_ISSUE_ENABLED   "true" (default) opens fix issues
#   SCHEDULED_VALIDATION_FIX_AFTER_FAILURES  consecutive failing runs before a
#                                 fix issue opens (default 2; 1-9999)
#   TG_BOT_SECRET, TG_ADMIN_CHAT_ID, ALERT_MSG_LEVEL  Telegram (optional)
#
# Logs (stable prefix VALIDATE_SCHEDULED_SINK):
#   VALIDATE_SCHEDULED_SINK outcome=opened|updated|closed|noop issue=<n>
#   VALIDATE_SCHEDULED_SINK outcome=closed issue=<n> comment=failed
#   VALIDATE_SCHEDULED_SINK outcome=skip reason=identity_unavailable|list_failed|repository_invalid
#   VALIDATE_SCHEDULED_SINK outcome=failed reason=create_failed|update_failed|close_failed|body_failed
# Logs (stable prefix SCHEDULED_VALIDATION_FIX_ISSUE):
#   SCHEDULED_VALIDATION_FIX_ISSUE outcome=opened|exists|below_threshold|disabled|commented|none sink=<n> fix=<m> failures=<k>
#   SCHEDULED_VALIDATION_FIX_ISSUE outcome=failed sink=<n> fix=<m> failures=<k> reason=sink_unavailable|list_failed|body_failed|create_failed|comment_failed
# Every path exits 0.

set -uo pipefail

SINK_MARKER='<!-- ai:scheduled-validation:v1 -->'
SINK_LABEL='ai:scheduled-validation-failed'
SINK_BODY_MAX_BYTES=60000
SINK_FAILURES_MARKER_PREFIX='<!-- ai:scheduled-validation-failures:v1 count='
SINK_FIX_MARKER_PREFIX='<!-- ai:scheduled-validation-fix:v1 sink='
SINK_FIX_LABEL='ai:engine-claude'
SINK_FIX_REDACT_ENV='GH_TOKEN,GH_PAT,GITHUB_TOKEN,OPENROUTER_API_KEY,AI_COMMENT_SIGNING_SECRET,AI_COMMENT_JOB_TOKEN,TG_BOT_SECRET'

sink_log()
{
	echo "VALIDATE_SCHEDULED_SINK $*"
}

sink_warn()
{
	echo "::warning::VALIDATE_SCHEDULED_SINK $*"
}

sink_fix_log()
{
	echo "SCHEDULED_VALIDATION_FIX_ISSUE $*"
}

sink_fix_warn()
{
	echo "::warning::SCHEDULED_VALIDATION_FIX_ISSUE $*"
}

SINK_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
# shellcheck source=/dev/null
source "${SINK_SCRIPT_DIR}/gh_helpers.sh" 2>/dev/null || true
type gh_retry >/dev/null 2>&1 || gh_retry() { "$@"; }
# shellcheck source=/dev/null
source "${SINK_SCRIPT_DIR}/tg_helpers.sh" 2>/dev/null || true
type tg_send_msg >/dev/null 2>&1 || tg_send_msg() { :; }
# shellcheck source=/dev/null
source "${SINK_SCRIPT_DIR}/label_helpers.sh" 2>/dev/null || true
type ensure_label_exists >/dev/null 2>&1 || ensure_label_exists() { :; }

sink_repo="${SINK_REPOSITORY:-${GITHUB_REPOSITORY:-}}"
if ! [[ "${sink_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
	sink_log "outcome=skip reason=repository_invalid"
	sink_warn "outcome=skip reason=repository_invalid"
	exit 0
fi

sink_status="${SINK_STATUS:-}"
sink_red=true
if [ "${sink_status}" = "pass" ]; then
	sink_red=false
fi
if [ -z "${sink_status}" ]; then
	sink_status="unknown"
fi

# Fix issue switch and threshold (issue #10740). Only the exact value "true"
# turns the hand-off on, matching the stage switch watch.
sink_fix_enabled=false
if [ "${SCHEDULED_VALIDATION_FIX_ISSUE_ENABLED:-true}" = "true" ]; then
	sink_fix_enabled=true
fi
sink_fix_threshold="${SCHEDULED_VALIDATION_FIX_AFTER_FAILURES:-2}"
if ! [[ "${sink_fix_threshold}" =~ ^[0-9]{1,4}$ ]] || [ "$((10#${sink_fix_threshold}))" -lt 1 ]; then
	sink_fix_warn "SCHEDULED_VALIDATION_FIX_AFTER_FAILURES must be an integer from 1 to 9999; using 2"
	sink_fix_threshold=2
fi
sink_fix_threshold=$((10#${sink_fix_threshold}))

sink_work="$(mktemp -d 2>/dev/null || true)"
if [ -z "${sink_work}" ] || [ ! -d "${sink_work}" ]; then
	sink_log "outcome=failed reason=tmpdir_unavailable"
	sink_warn "outcome=failed reason=tmpdir_unavailable"
	exit 0
fi
trap 'rm -rf "${sink_work}"' EXIT

sink_login="$(gh_retry gh api user --jq .login 2>/dev/null || true)"
sink_login="$(printf '%s' "${sink_login}" | tr -d '\r\n')"
if ! [[ "${sink_login}" =~ ^[A-Za-z0-9-]+(\[bot\])?$ ]]; then
	sink_log "outcome=skip reason=identity_unavailable"
	sink_warn "outcome=skip reason=identity_unavailable; the run conclusion still shows the result"
	exit 0
fi

# Selects the lowest-numbered open issue the GH_PAT login wrote whose first
# body line is exactly SINK_MARKER_LINE, from `gh api --paginate` output (one
# JSON array per page). Mode "sink" prints "<number> <prior failing runs>"
# (read from line 2; a body without the counter line counts as 1); mode "fix"
# prints "<number>". Prints an empty line when nothing matches. jq is not
# needed: Python is already a dependency of this script.
cat > "${sink_work}/select_issue.py" <<'PY'
import json
import os
import re
import sys

text = open(sys.argv[1], encoding="utf-8").read()
mode = sys.argv[2]
decoder = json.JSONDecoder()
position = 0
issues = []
while True:
	while position < len(text) and text[position].isspace():
		position += 1
	if position >= len(text):
		break
	page, position = decoder.raw_decode(text, position)
	if not isinstance(page, list):
		sys.exit(1)
	issues.extend(page)
counter = re.compile(r"<!-- ai:scheduled-validation-failures:v1 count=([0-9]{1,6}) -->")
matches = {}
for issue in issues:
	if not isinstance(issue, dict) or issue.get("pull_request") is not None:
		continue
	if (issue.get("user") or {}).get("login") != os.environ["SINK_LOGIN"]:
		continue
	body = issue.get("body") or ""
	lines = body.split("\n")
	if lines[0].rstrip("\r") != os.environ["SINK_MARKER_LINE"]:
		continue
	number = issue.get("number")
	if not isinstance(number, int) or isinstance(number, bool):
		continue
	prior = 1
	if len(lines) > 1:
		found = counter.fullmatch(lines[1].rstrip("\r"))
		if found:
			prior = int(found.group(1))
	matches[number] = prior
if not matches:
	print("")
elif mode == "sink":
	number = min(matches)
	print("%d %d" % (number, matches[number]))
else:
	print(min(matches))
PY

sink_list_url="repos/${sink_repo}/issues?state=open&labels=ai%3Ascheduled-validation-failed&per_page=100"
if [[ "${sink_login}" =~ ^[A-Za-z0-9-]+$ ]]; then
	sink_list_url="${sink_list_url}&creator=${sink_login}"
fi
sink_selected=""
if ! gh_retry gh api --paginate "${sink_list_url}" > "${sink_work}/pages.json" 2>/dev/null \
	|| ! sink_selected="$(SINK_LOGIN="${sink_login}" SINK_MARKER_LINE="${SINK_MARKER}" \
		python3 -I "${sink_work}/select_issue.py" "${sink_work}/pages.json" sink 2>/dev/null)"; then
	sink_log "outcome=skip reason=list_failed"
	sink_warn "outcome=skip reason=list_failed; no issue is opened so a read failure cannot duplicate it"
	exit 0
fi
sink_issue=""
sink_prior_failures=0
read -r sink_issue sink_prior_failures <<< "${sink_selected}"
sink_issue="${sink_issue:-}"
if ! [[ "${sink_prior_failures:-}" =~ ^[0-9]{1,6}$ ]]; then
	sink_prior_failures=1
fi

# Prints the lowest-numbered open fix issue for sink issue $1 (or an empty
# line); returns non-zero when the read or the parse fails.
sink_find_fix_issue()
{
	local fix_sink_number="$1"
	local fix_list_url="repos/${sink_repo}/issues?state=open&labels=ai%3Aengine-claude&per_page=100"
	if [[ "${sink_login}" =~ ^[A-Za-z0-9-]+$ ]]; then
		fix_list_url="${fix_list_url}&creator=${sink_login}"
	fi
	gh_retry gh api --paginate "${fix_list_url}" > "${sink_work}/fix_pages.json" 2>/dev/null || return 1
	SINK_LOGIN="${sink_login}" SINK_MARKER_LINE="${SINK_FIX_MARKER_PREFIX}${fix_sink_number} -->" \
		python3 -I "${sink_work}/select_issue.py" "${sink_work}/fix_pages.json" fix 2>/dev/null
}

if [ "${sink_red}" = false ]; then
	if [ -z "${sink_issue}" ]; then
		sink_log "outcome=noop status=${sink_status}"
		exit 0
	fi
	# Fix issue hand-off first (issue #10740): tell an open fix issue the sink
	# is closing. The fix issue stays open, because its pull request may still
	# be open. A failed lookup or comment leaves the sink issue open, so the
	# next green run retries the whole sequence; once the sink is closed no
	# later run comes back here. If the comment lands but the close fails, the
	# next green run comments again (a duplicate comment, never a lost one).
	if [ "${sink_fix_enabled}" != true ]; then
		sink_fix_log "outcome=disabled sink=${sink_issue} fix=0 failures=0"
	elif ! sink_fix_number="$(sink_find_fix_issue "${sink_issue}")"; then
		sink_fix_log "outcome=failed sink=${sink_issue} fix=0 failures=0 reason=list_failed"
		sink_fix_warn "outcome=failed sink=${sink_issue} reason=list_failed; the sink issue stays open so the next passing run retries"
		exit 0
	elif [ -z "${sink_fix_number}" ]; then
		sink_fix_log "outcome=none sink=${sink_issue} fix=0 failures=0"
	else
		sink_fix_comment="Scheduled validation of the default branch passed again: ${SINK_RUN_URL:-this run}. Sink issue #${sink_issue} is being closed by this run. This issue stays open because its pull request may still be open."
		if gh_retry gh api -X POST "repos/${sink_repo}/issues/${sink_fix_number}/comments" \
			-f body="${sink_fix_comment}" >/dev/null 2>&1; then
			sink_fix_log "outcome=commented sink=${sink_issue} fix=${sink_fix_number} failures=0"
		else
			sink_fix_log "outcome=failed sink=${sink_issue} fix=${sink_fix_number} failures=0 reason=comment_failed"
			sink_fix_warn "outcome=failed sink=${sink_issue} fix=${sink_fix_number} reason=comment_failed; the sink issue stays open so the next passing run retries"
			exit 0
		fi
	fi
	if ! gh_retry gh api -X PATCH "repos/${sink_repo}/issues/${sink_issue}" \
		-f state=closed -f state_reason=completed >/dev/null 2>&1; then
		sink_log "outcome=failed reason=close_failed issue=${sink_issue}"
		sink_warn "outcome=failed reason=close_failed issue=${sink_issue}"
		exit 0
	fi
	sink_comment="Scheduled validation of the default branch passed again: ${SINK_RUN_URL:-this run}. Closing."
	if gh_retry gh api -X POST "repos/${sink_repo}/issues/${sink_issue}/comments" \
		-f body="${sink_comment}" >/dev/null 2>&1; then
		sink_log "outcome=closed issue=${sink_issue}"
	else
		sink_log "outcome=closed issue=${sink_issue} comment=failed"
		sink_warn "outcome=closed issue=${sink_issue} comment=failed"
	fi
	exit 0
fi

# Consecutive failing runs including this one, capped at six digits.
if [ -n "${sink_issue}" ]; then
	sink_failure_count=$((10#${sink_prior_failures} + 1))
	if [ "${sink_failure_count}" -gt 999999 ]; then
		sink_failure_count=999999
	fi
else
	sink_failure_count=1
fi

sink_branch="${SINK_DEFAULT_BRANCH:-}"
if ! [[ "${sink_branch}" =~ ^[A-Za-z0-9._/-]+$ ]]; then
	sink_branch="the default branch"
fi

# Red run: compose the body. Test names, summaries and failure text come from
# the consumer's checkout, so they are neutralised: no HTML comment opener (no
# forged marker), no backticks, no table-breaking pipes or newlines in cells.
sink_body_ok=true
if ! SINK_MARKER="${SINK_MARKER}" SINK_STATUS_TEXT="${sink_status}" SINK_BODY_MAX_BYTES="${SINK_BODY_MAX_BYTES}" \
	SINK_FAILURES_MARKER_PREFIX="${SINK_FAILURES_MARKER_PREFIX}" SINK_FAILURE_COUNT="${sink_failure_count}" \
	python3 -I - > "${sink_work}/body.md" 2>/dev/null <<'PY'
import json
import os
import stat


def clean(text, limit):
	text = str(text or "")
	text = text.replace("<!--", "&lt;!--").replace("`", "'")
	return text[:limit]


def cell(text, limit=200):
	text = clean(text, limit)
	text = " ".join(text.split())
	return text.replace("|", "\\|") or "-"


env = os.environ
failing = []
path = env.get("SINK_RESULT_FILE", "")
try:
	if path:
		info = os.lstat(path)
		if stat.S_ISREG(info.st_mode) and info.st_size <= 5 * 1024 * 1024:
			with open(path, encoding="utf-8", errors="replace") as handle:
				data = json.load(handle)
			for failure in (data.get("failures") or [])[:20]:
				if isinstance(failure, dict):
					failing.append(cell(failure.get("test"), 200))
except (OSError, ValueError, AttributeError, TypeError):
	failing = []

count = int(env["SINK_FAILURE_COUNT"])
run_url = env.get("SINK_RUN_URL", "")
lines = [
	env["SINK_MARKER"],
	"%s%d -->" % (env["SINK_FAILURES_MARKER_PREFIX"], count),
	"## Scheduled validation is failing",
	"",
	"The weekly scheduled validation of the default branch did not pass. "
	"This issue is updated in place on every failing scheduled run and closes "
	"when a later scheduled run passes.",
	"",
	"| Key | Value |",
	"|-----|-------|",
	"| Run | %s |" % cell(run_url, 300),
	"| Status | %s |" % cell(env.get("SINK_STATUS_TEXT")),
	"| Raw status | %s |" % cell(env.get("SINK_RAW_STATUS")),
	"| Default branch | %s |" % cell(env.get("SINK_DEFAULT_BRANCH")),
	"| Commit | %s |" % cell(env.get("SINK_HEAD_SHA")),
	"| Summary | %s |" % cell(env.get("SINK_SUMMARY"), 500),
	"| Consecutive failing runs | %d |" % count,
	"",
	"### Failing tests",
	"",
]
if failing:
	lines.extend("- %s" % name for name in failing)
else:
	lines.append("- (none recorded)")
lines.extend([
	"",
	"### Failure summary",
	"",
	clean(env.get("SINK_FAILURE_SUMMARY"), 2000) or "(none)",
	"",
	"### What to do",
	"",
	"Fix the failure on the default branch, or commit or fix `.ai/validate.yml` "
	"(a scheduled run never calls a model to generate or repair it). "
	"Post `/revalidate` on a tracking issue or dispatch AI Validate by hand for a "
	"run with diagnosis and repair.",
	"",
])
body = "\n".join(lines)
limit = int(env.get("SINK_BODY_MAX_BYTES", "60000"))
encoded = body.encode("utf-8")
if len(encoded) > limit:
	body = encoded[:limit].decode("utf-8", errors="ignore") + "\n\n(truncated)\n"
print(body)
PY
then
	sink_log "outcome=failed reason=body_failed"
	sink_warn "outcome=failed reason=body_failed"
	sink_body_ok=false
fi

# Sink issue number the fix issue refers to; empty when no sink issue exists.
sink_target="${sink_issue}"
if [ "${sink_body_ok}" = true ]; then
	sink_body="$(cat "${sink_work}/body.md")"
	if [ -n "${sink_issue}" ]; then
		if gh_retry gh api -X PATCH "repos/${sink_repo}/issues/${sink_issue}" \
			-f body="${sink_body}" >/dev/null 2>&1; then
			sink_log "outcome=updated issue=${sink_issue} status=${sink_status}"
		else
			sink_log "outcome=failed reason=update_failed issue=${sink_issue}"
			sink_warn "outcome=failed reason=update_failed issue=${sink_issue}"
		fi
	else
		sink_title="Scheduled validation failing on ${sink_branch}"
		ensure_label_exists "${SINK_LABEL}" "${sink_repo}" >/dev/null 2>&1 || true
		if sink_number="$(gh_retry gh api -X POST "repos/${sink_repo}/issues" \
			-f title="${sink_title}" -f body="${sink_body}" -f "labels[]=${SINK_LABEL}" \
			--jq .number 2>/dev/null)" && [[ "${sink_number}" =~ ^[0-9]+$ ]]; then
			sink_log "outcome=opened issue=${sink_number} status=${sink_status}"
			sink_target="${sink_number}"
			tg_send_msg "Scheduled validation of ${sink_repo} (${sink_branch}) is failing (status ${sink_status}). Issue #${sink_number}: ${SINK_RUN_URL:-}" "WARNING" >/dev/null 2>&1 || true
		else
			sink_log "outcome=failed reason=create_failed"
			sink_warn "outcome=failed reason=create_failed"
		fi
	fi
fi

# Writes the redacted app log tail to ${sink_work}/fix_log.txt and prints its
# state: ok, missing (no log recorded) or unavailable (redaction helper
# missing or failed; nothing unredacted is ever kept).
sink_fix_prepare_log()
{
	local fix_redactor="${SINK_SCRIPT_DIR}/workflow_failure_heal.py"
	: > "${sink_work}/fix_log_raw.txt"
	: > "${sink_work}/fix_log_source.txt"
	rm -f "${sink_work}/fix_log.txt"
	python3 -I - "${sink_work}/fix_log_raw.txt" "${sink_work}/fix_log_source.txt" > /dev/null 2>&1 <<'PY' || true
import json
import os
import stat
import sys

path = os.environ.get("SINK_RESULT_FILE", "")
tail = ""
source = ""
try:
	if path:
		info = os.lstat(path)
		if stat.S_ISREG(info.st_mode) and info.st_size <= 5 * 1024 * 1024:
			with open(path, encoding="utf-8", errors="replace") as handle:
				data = json.load(handle)
			candidate = data.get("app_log_tail")
			if isinstance(candidate, str) and candidate.strip():
				tail = candidate
				source = "app"
			else:
				for failure in data.get("failures") or []:
					if isinstance(failure, dict) and isinstance(failure.get("log_tail"), str) and failure["log_tail"].strip():
						tail = failure["log_tail"]
						source = "failure"
						break
except (OSError, ValueError, AttributeError, TypeError):
	tail = ""
lines = tail.splitlines()[-200:]
with open(sys.argv[1], "w", encoding="utf-8") as handle:
	handle.write("\n".join(lines) + ("\n" if lines else ""))
# Which log the tail came from, so the body heading names it correctly:
# app_log_tail is the app container log; failures[].log_tail is the failing
# test's (or compose) log.
with open(sys.argv[2], "w", encoding="utf-8") as handle:
	handle.write(source if lines else "")
PY
	if [ ! -s "${sink_work}/fix_log_raw.txt" ]; then
		echo missing
		return 0
	fi
	if [ -f "${fix_redactor}" ] && [ ! -L "${fix_redactor}" ] \
		&& python3 -I -B "${fix_redactor}" redact-stream --secret-env "${SINK_FIX_REDACT_ENV}" \
			< "${sink_work}/fix_log_raw.txt" > "${sink_work}/fix_log.txt" 2>/dev/null; then
		rm -f "${sink_work}/fix_log_raw.txt"
		echo ok
		return 0
	fi
	rm -f "${sink_work}/fix_log_raw.txt" "${sink_work}/fix_log.txt"
	echo unavailable
}

# Red run: hand a persistent failure to the pipeline (issue #10740).
sink_fix_issue_red()
{
	local fix_sink_label="${sink_target:-0}"
	local fix_existing=""
	local fix_log_state=""
	local fix_body=""
	local fix_number=""

	if [ "${sink_fix_enabled}" != true ]; then
		sink_fix_log "outcome=disabled sink=${fix_sink_label} fix=0 failures=${sink_failure_count}"
		return 0
	fi
	if [ "${sink_failure_count}" -lt "${sink_fix_threshold}" ]; then
		sink_fix_log "outcome=below_threshold sink=${fix_sink_label} fix=0 failures=${sink_failure_count}"
		return 0
	fi
	if [ -z "${sink_target}" ]; then
		sink_fix_log "outcome=failed sink=0 fix=0 failures=${sink_failure_count} reason=sink_unavailable"
		sink_fix_warn "outcome=failed sink=0 failures=${sink_failure_count} reason=sink_unavailable"
		return 0
	fi
	if ! fix_existing="$(sink_find_fix_issue "${sink_target}")"; then
		sink_fix_log "outcome=failed sink=${sink_target} fix=0 failures=${sink_failure_count} reason=list_failed"
		sink_fix_warn "outcome=failed sink=${sink_target} failures=${sink_failure_count} reason=list_failed; no fix issue is opened so a read failure cannot duplicate it"
		return 0
	fi
	if [ -n "${fix_existing}" ]; then
		sink_fix_log "outcome=exists sink=${sink_target} fix=${fix_existing} failures=${sink_failure_count}"
		return 0
	fi

	fix_log_state="$(sink_fix_prepare_log)"
	if ! SINK_FIX_MARKER_LINE="${SINK_FIX_MARKER_PREFIX}${sink_target} -->" SINK_FIX_SINK="${sink_target}" \
		SINK_STATUS_TEXT="${sink_status}" SINK_FAILURE_COUNT="${sink_failure_count}" \
		SINK_BODY_MAX_BYTES="${SINK_BODY_MAX_BYTES}" SINK_FIX_LOG_STATE="${fix_log_state}" \
		SINK_FIX_LOG_FILE="${sink_work}/fix_log.txt" \
		SINK_FIX_LOG_SOURCE="$(cat "${sink_work}/fix_log_source.txt" 2>/dev/null || true)" \
		python3 -I - > "${sink_work}/fix_body.md" 2>/dev/null <<'PY'
import json
import os
import re
import stat


def clean(text, limit):
	text = str(text or "")
	text = text.replace("<!--", "&lt;!--").replace("`", "'")
	return text[:limit]


def cell(text, limit=200):
	text = clean(text, limit)
	text = " ".join(text.split())
	return text.replace("|", "\\|") or "-"


env = os.environ
failing = []
path = env.get("SINK_RESULT_FILE", "")
try:
	if path:
		info = os.lstat(path)
		if stat.S_ISREG(info.st_mode) and info.st_size <= 5 * 1024 * 1024:
			with open(path, encoding="utf-8", errors="replace") as handle:
				data = json.load(handle)
			for failure in (data.get("failures") or [])[:20]:
				if isinstance(failure, dict):
					failing.append(cell(failure.get("test"), 200))
except (OSError, ValueError, AttributeError, TypeError):
	failing = []

log_state = env.get("SINK_FIX_LOG_STATE", "")
log_text = ""
if log_state == "ok":
	try:
		with open(env["SINK_FIX_LOG_FILE"], encoding="utf-8", errors="replace") as handle:
			log_text = handle.read()
	except OSError:
		log_state = "unavailable"
	log_text = log_text.replace("<!--", "&lt;!--")
	raw = log_text.encode("utf-8")
	if len(raw) > 24000:
		log_text = raw[-24000:].decode("utf-8", errors="ignore")

if env.get("SINK_FIX_LOG_SOURCE", "") == "failure":
	log_heading = "### Failure log (last lines, redacted)"
else:
	log_heading = "### App container log (last 200 lines, redacted)"

count = int(env["SINK_FAILURE_COUNT"])
sink = int(env["SINK_FIX_SINK"])
run_url = env.get("SINK_RUN_URL", "")


def build(log):
	lines = [
		env["SINK_FIX_MARKER_LINE"],
		"## Fix failing scheduled validation",
		"",
		"Refs #%d" % sink,
		"",
		"Scheduled validation of the default branch failed on %d consecutive "
		"scheduled runs. Fix the code or `.ai/validate.yml` so it passes." % count,
		"",
		"| Key | Value |",
		"|-----|-------|",
		"| Run | %s |" % cell(run_url, 300),
		"| Status | %s |" % cell(env.get("SINK_STATUS_TEXT")),
		"| Raw status | %s |" % cell(env.get("SINK_RAW_STATUS")),
		"| Default branch | %s |" % cell(env.get("SINK_DEFAULT_BRANCH")),
		"| Commit | %s |" % cell(env.get("SINK_HEAD_SHA")),
		"| Summary | %s |" % cell(env.get("SINK_SUMMARY"), 500),
		"| Consecutive failing runs | %d |" % count,
		"",
		"### Failing tests",
		"",
	]
	if failing:
		lines.extend("- %s" % name for name in failing)
	else:
		lines.append("- (none recorded)")
	lines.extend([
		"",
		"### Failure summary",
		"",
		# One line: this body is written by the trusted GH_PAT login and
		# enters the pipeline, so multi-line failure text must not be able to
		# form an unfenced files_touched: block (files_touched_scope_guard.py).
		# The fixed "Summary: " prefix keeps it from opening a ~~~ fence.
		"Summary: " + (" ".join(clean(env.get("SINK_FAILURE_SUMMARY"), 2000).split()) or "(none)"),
		"",
		log_heading,
		"",
	])
	if log_state == "ok" and log:
		longest = max((len(run) for run in re.findall(r"`+", log)), default=0)
		fence = "`" * max(3, longest + 1)
		lines.extend([fence, log.rstrip("\n"), fence])
	elif log_state == "ok" or log_state == "missing":
		lines.append("(no app container log was recorded)")
	else:
		lines.append("(log tail unavailable: redaction helper missing or failed)")
	lines.append("")
	return "\n".join(lines)


limit = int(env.get("SINK_BODY_MAX_BYTES", "60000"))
body = build(log_text)
while len(body.encode("utf-8")) > limit and log_text:
	over = len(body.encode("utf-8")) - limit + 16
	raw = log_text.encode("utf-8")
	log_text = raw[over:].decode("utf-8", errors="ignore") if over < len(raw) else ""
	body = build(log_text)
encoded = body.encode("utf-8")
if len(encoded) > limit:
	body = encoded[:limit].decode("utf-8", errors="ignore") + "\n\n(truncated)\n"
print(body)
PY
	then
		sink_fix_log "outcome=failed sink=${sink_target} fix=0 failures=${sink_failure_count} reason=body_failed"
		sink_fix_warn "outcome=failed sink=${sink_target} failures=${sink_failure_count} reason=body_failed"
		return 0
	fi
	fix_body="$(cat "${sink_work}/fix_body.md")"
	ensure_label_exists "${SINK_FIX_LABEL}" "${sink_repo}" >/dev/null 2>&1 || true
	if fix_number="$(gh_retry gh api -X POST "repos/${sink_repo}/issues" \
		-f title="Fix failing scheduled validation on ${sink_branch}" -f body="${fix_body}" \
		-f "labels[]=${SINK_FIX_LABEL}" --jq .number 2>/dev/null)" && [[ "${fix_number}" =~ ^[0-9]+$ ]]; then
		sink_fix_log "outcome=opened sink=${sink_target} fix=${fix_number} failures=${sink_failure_count}"
	else
		sink_fix_log "outcome=failed sink=${sink_target} fix=0 failures=${sink_failure_count} reason=create_failed"
		sink_fix_warn "outcome=failed sink=${sink_target} failures=${sink_failure_count} reason=create_failed"
	fi
	return 0
}

sink_fix_issue_red
exit 0
