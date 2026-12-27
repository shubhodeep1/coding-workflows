#!/usr/bin/env bash
# setup_required_operator_step.sh - record a model's `SETUP REQUIRED:` items
# as the `setup-<issue>` entry of the `ai:operator-step` tracker issue
# (issue #10696, Phase 5b of
# docs/plans/issue-pr-audit-act-and-operator-steps-plan.md).
#
# Plan, implement and clarify-respond tell the model that a credential,
# token, account or external resource the code needs only at run time is
# not a `BLOCKED:` reason: the model names it and lists it in a final
# `SETUP REQUIRED:` block. This helper turns that block into operator steps
# so a person provisions the item later instead of the run stopping.
#
# Usage:
#   setup_required_operator_step.sh --repo OWNER/REPO --issue N \
#     --output-file PATH [--support-dir DIR]
#
#   --output-file  the model output (CODEX_OUTPUT_FILE)
#   --support-dir  directory holding operator_step_issue.py
#                  [default: this script's own directory]
#
# Environment (defaults in brackets):
#   SETUP_OPERATOR_STEP_ENABLED  [true] only `false` (any case) turns the
#                                tracker writes off.
#   RUNNER_TEMP                  [/tmp] scratch directory for the steps file.
#
# Block grammar: the LAST `SETUP REQUIRED:` heading outside closed code
# fences (SECTION_RE from scripts/auto_decisions.py), then the bullets
# (BULLET_RE from the same file) directly under it. Blank lines between the
# heading and the bullets, or between bullets (a loose list), are skipped;
# the first other non-blank line ends the block, so bullets of a later
# `## ...` section are never captured.
#
# GitHub API budget (CLAUDE.md section 14): no block -> 0 calls; with a
# block -> one `operator_step_issue.py upsert`, whose own calls are bounded
# (one `gh api user`, one tracker listing, one comment listing, at most one
# comment post). The upsert runs without the comment-signing env, so the
# entry is authored by the GH_PAT login that upsert dedupes on.
#
# Fail-open: the tracker entry is advisory. This helper never exits
# non-zero; every failure is a `::warning::` plus `outcome=failed`.
#
# Log line (exactly one per run, stdout):
#   SETUP_OPERATOR_STEP issue=<n> steps=<k> outcome=written|unchanged|none|disabled|failed [reason=<token>]
# `unchanged` is reserved: upsert's result does not say whether it posted.

set -uo pipefail

setup_op_script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
setup_op_repo=""
setup_op_issue=""
setup_op_output_file=""
setup_op_support_dir="${setup_op_script_dir}"
setup_op_steps_file=""
setup_op_result_file=""

setup_op_log()
{
	# $1 issue token, $2 steps, $3 outcome, $4 optional reason
	local setup_op_line="SETUP_OPERATOR_STEP issue=$1 steps=$2 outcome=$3"
	if [ -n "${4:-}" ]; then
		setup_op_line+=" reason=$4"
	fi
	echo "${setup_op_line}"
}

setup_op_cleanup()
{
	[ -n "${setup_op_steps_file}" ] && rm -f -- "${setup_op_steps_file}"
	[ -n "${setup_op_result_file}" ] && rm -f -- "${setup_op_result_file}"
	return 0
}
trap setup_op_cleanup EXIT

setup_op_main()
{
	local setup_op_args_ok="true"
	while [ "$#" -gt 0 ]; do
		case "$1" in
			--repo|--issue|--output-file|--support-dir)
				if [ "$#" -lt 2 ]; then
					setup_op_args_ok="false"
					break
				fi
				case "$1" in
					--repo) setup_op_repo="$2" ;;
					--issue) setup_op_issue="$2" ;;
					--output-file) setup_op_output_file="$2" ;;
					--support-dir) setup_op_support_dir="$2" ;;
				esac
				shift 2
				;;
			*)
				setup_op_args_ok="false"
				break
				;;
		esac
	done

	local setup_op_issue_token="invalid"
	if [[ "${setup_op_issue}" =~ ^[1-9][0-9]{0,9}$ ]]; then
		setup_op_issue_token="${setup_op_issue}"
	fi

	local setup_op_enabled
	setup_op_enabled="$(printf '%s' "${SETUP_OPERATOR_STEP_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
	if [ "${setup_op_enabled}" = "false" ]; then
		setup_op_log "${setup_op_issue_token}" 0 disabled
		return 0
	fi

	if [ "${setup_op_args_ok}" != "true" ] || [ "${setup_op_issue_token}" = "invalid" ] \
		|| [[ ! "${setup_op_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		echo "::warning::SETUP_OPERATOR_STEP invalid arguments; no operator step recorded."
		setup_op_log "${setup_op_issue_token}" 0 failed invalid_args
		return 0
	fi

	if [ -z "${setup_op_output_file}" ] || [ ! -f "${setup_op_output_file}" ] || [ ! -r "${setup_op_output_file}" ]; then
		setup_op_log "${setup_op_issue_token}" 0 none no_output
		return 0
	fi

	local setup_op_tmp_root="${RUNNER_TEMP:-/tmp}"
	if ! setup_op_steps_file="$(mktemp "${setup_op_tmp_root}/setup-operator-steps-XXXXXX")"; then
		setup_op_steps_file=""
		echo "::warning::SETUP_OPERATOR_STEP cannot create a scratch file under ${setup_op_tmp_root}."
		setup_op_log "${setup_op_issue_token}" 0 failed mktemp_failed
		return 0
	fi

	local setup_op_count
	if ! setup_op_count="$(python3 -I -B - "${setup_op_output_file}" "${setup_op_steps_file}" <<'PY'
import json
import re
import sys

# Copies of scripts/auto_decisions.py SECTION_RE / BULLET_RE (a test keeps
# them equal); auto_decisions.py is not staged for the plan phase.
SECTION_RE = re.compile(r"^\s*(?:#{1,6}\s*)?(?:\*\*)?([A-Z][A-Z -]*[A-Z])(?:\*\*)?\s*(?:\([^)]*\))?\s*:\s*(?:\*\*)?\s*$")
BULLET_RE = re.compile(r"^\s*[-*]\s+(.+?)\s*$")
FENCE_RE = re.compile(r"(^|\n)([ \t]*(```|~~~)[^\n]*\n.*?\n[ \t]*\3[ \t]*(?=\n|$))", re.S)
NAME_RE = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
MENTION_RE = re.compile(r"@(?=[A-Za-z0-9])")
ISSUE_REF_RE = re.compile(r"#(\d)")
MAX_STEPS = 20
MAX_LINE = 1000
TITLE_FALLBACK = 80
# Issue #12221: a bullet that is only a placeholder (e.g. `- None.`) is no
# operator step. Exact match after trailing punctuation is stripped, so a
# real step such as "None of the sandboxes exist yet" is kept.
PLACEHOLDER_ITEMS = frozenset({"none", "n/a", "na", "nothing", "no setup", "no setup required", "not applicable", "-"})

with open(sys.argv[1], encoding="utf-8", errors="replace") as handle:
	text = handle.read().replace("\r\n", "\n").replace("\r", "\n")
text = FENCE_RE.sub(lambda match: match.group(1), text)
lines = text.split("\n")

heading = -1
for index, line in enumerate(lines):
	match = SECTION_RE.match(line)
	if match and match.group(1) == "SETUP REQUIRED":
		heading = index

raw_items = []
if heading >= 0:
	for line in lines[heading + 1:]:
		bullet = BULLET_RE.match(line)
		if bullet:
			raw_items.append(bullet.group(1))
			continue
		if not line.strip():
			continue
		break


def clean(value):
	value = value.replace("<!--", "").replace("-->", "").replace("**", "")
	value = CONTROL_RE.sub(" ", value)
	value = " ".join(value.split())
	value = value.lstrip("/ ")
	value = MENTION_RE.sub("@\u2060", value)
	value = ISSUE_REF_RE.sub("#\u2060\\1", value)
	return value[:MAX_LINE].strip()


def is_placeholder(value):
	# The bare `-` bullet matches its set entry before the trim; a trailing
	# dash after a word (`None -`) is stripped like other punctuation; a
	# bullet of only punctuation (`--`, `...`) strips to empty and is skipped.
	folded = value.casefold()
	stripped = folded.rstrip(".,;:!?- \t")
	return folded in PLACEHOLDER_ITEMS or not stripped or stripped in PLACEHOLDER_ITEMS


steps = []
seen = set()
for raw in raw_items:
	line = clean(raw)
	if not line or line in seen or is_placeholder(line):
		continue
	seen.add(line)
	name = NAME_RE.search(line)
	step = {"title": name.group(0) if name else line[:TITLE_FALLBACK].strip(), "instructions": line}
	if name:
		step["dormant_until"] = name.group(0)
	steps.append(step)
	if len(steps) >= MAX_STEPS:
		break

with open(sys.argv[2], "w", encoding="utf-8") as handle:
	json.dump(steps, handle, ensure_ascii=False, indent=2, sort_keys=True)
	handle.write("\n")
# Second field: 1 when a SETUP REQUIRED: heading was found (diagnostics only).
print(len(steps), int(heading >= 0))
PY
	)"; then
		echo "::warning::SETUP_OPERATOR_STEP cannot parse the model output."
		setup_op_log "${setup_op_issue_token}" 0 failed parse_failed
		return 0
	fi
	local setup_op_heading_found="0"
	if [[ "${setup_op_count}" =~ ^([0-9]+)\ ([01])$ ]]; then
		setup_op_count="${BASH_REMATCH[1]}"
		setup_op_heading_found="${BASH_REMATCH[2]}"
	fi
	if [[ ! "${setup_op_count}" =~ ^[0-9]+$ ]]; then
		echo "::warning::SETUP_OPERATOR_STEP parser returned no step count."
		setup_op_log "${setup_op_issue_token}" 0 failed parse_failed
		return 0
	fi
	if [ "${setup_op_count}" -eq 0 ]; then
		# A heading with no usable bullet (none BULLET_RE accepts, or every
		# accepted bullet cleaned to empty, e.g. `- ** **`, or every bullet is
		# a placeholder such as `- None.`) stays outcome=none
		# but names the cause in the log.
		if [ "${setup_op_heading_found}" = "1" ]; then
			setup_op_log "${setup_op_issue_token}" 0 none block_without_bullets
			return 0
		fi
		setup_op_log "${setup_op_issue_token}" 0 none
		return 0
	fi

	local setup_op_helper="${setup_op_support_dir}/operator_step_issue.py"
	if [ -L "${setup_op_helper}" ] || [ ! -f "${setup_op_helper}" ]; then
		echo "::warning::SETUP_OPERATOR_STEP operator_step_issue.py is not in ${setup_op_support_dir}; ${setup_op_count} setup item(s) not recorded."
		setup_op_log "${setup_op_issue_token}" "${setup_op_count}" failed helper_missing
		return 0
	fi

	if ! setup_op_result_file="$(mktemp "${setup_op_tmp_root}/setup-operator-result-XXXXXX")"; then
		setup_op_result_file=""
		echo "::warning::SETUP_OPERATOR_STEP cannot create a scratch file under ${setup_op_tmp_root}."
		setup_op_log "${setup_op_issue_token}" "${setup_op_count}" failed mktemp_failed
		return 0
	fi

	# The upsert still runs: it succeeds without the contract when a tracker
	# is already open; this only names the likely cause of a create failure.
	if [ ! -f "${setup_op_support_dir}/../.github/ai/label_contract.v1.json" ]; then
		echo "::warning::SETUP_OPERATOR_STEP label contract is not staged next to ${setup_op_support_dir}; creating a new tracker will fail."
	fi

	# 240 s keeps the log line inside the workflow step's 5-minute limit.
	local setup_op_rc=0
	env -u AI_COMMENT_SIGNING_SECRET -u AI_COMMENT_JOB_TOKEN \
		timeout 240 python3 -I -B "${setup_op_helper}" upsert \
		--repo "${setup_op_repo}" \
		--key "setup-${setup_op_issue}" \
		--source "Setup for #${setup_op_issue}" \
		--steps-file "${setup_op_steps_file}" > "${setup_op_result_file}" || setup_op_rc=$?
	if [ "${setup_op_rc}" -eq 0 ]; then
		setup_op_log "${setup_op_issue_token}" "${setup_op_count}" written
		return 0
	fi
	local setup_op_error
	setup_op_error="$(grep -m 1 '[^[:space:]]' "${setup_op_result_file}" 2>/dev/null | tr -d '\000-\037\177' | cut -c1-200 || true)"
	echo "::warning::SETUP_OPERATOR_STEP upsert failed (rc=${setup_op_rc}): ${setup_op_error:-no output}"
	setup_op_log "${setup_op_issue_token}" "${setup_op_count}" failed "upsert_rc_${setup_op_rc}"
	return 0
}

setup_op_main "$@" || true
exit 0
