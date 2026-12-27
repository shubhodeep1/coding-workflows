#!/usr/bin/env bash
# sync_consumer_wrapper_tests.sh - run a consumer repository's own wrapper
# tests before the wrapper sync turns on auto-merge (issue #12089).
#
# Called from the upstream sparse clone by two steps of the update-wrappers
# job in .github/workflows/update_workflows.yml:
#   "Commit and push updates" (commit_push)          -> run
#   "Report consumer wrapper test failures"          -> notify
#
# run --base <40-hex> --head <40-hex> --result-file <path>
#   Working directory: the consumer checkout. Lists the top-level
#   tests/test_*.py files at <head> that name (as a fixed string) the file
#   name of a workflow wrapper changed between <base> and <head>. Runs them
#   on <head> and, only when <head> fails, on <base>, inside a docker
#   container with no network, no capabilities, a read-only root, a non-root
#   user and only HOME/TMPDIR/PYTHONDONTWRITEBYTECODE in its environment.
#   Every docker CLI call runs under `env -i`, so no runner token or secret
#   reaches the CLI or the container. Only `git archive` exports of the two
#   commits are mounted, never the checkout (its .git/config carries the
#   persisted GH_PAT header). Writes exactly two lines to <path>:
#     wrapper_tests_outcome=<pass|new_failure|skipped>
#     wrapper_tests_failed=<space-separated newly failing test ids>
#   A test that already fails on <base> does not count. Every fault of the
#   check itself (no docker, no python3, image build failure, timeouts,
#   unusable results, internal errors) ends as outcome=skipped, so the check
#   never holds a sync because of its own faults.
#
# notify --pr <n> --head <40-hex> --failed "<ids>"
#   Env: GH_TOKEN, GITHUB_REPOSITORY, TG_BOT_SECRET, TG_ADMIN_CHAT_ID,
#   ALERT_MSG_LEVEL, ALERT_RELAY_URL. Posts one PR comment naming the newly
#   failing tests and sends one WARNING alert, both deduplicated per head by
#   the marker <!-- ai-sync-wrapper-tests:v1 head=<sha> --> in a comment
#   written by the token's own login (a third-party comment cannot suppress).
#
# Both subcommands always exit 0 and print one SYNC_CONSUMER_WRAPPER_TESTS
# line. Optional knobs, defaulted here (the workflow maps none of them):
#   SYNC_WRAPPER_TESTS_MAX_FILES (30)
#   SYNC_WRAPPER_TESTS_IMAGE_TIMEOUT_SECS (180)
#   SYNC_WRAPPER_TESTS_PYTEST_TIMEOUT_SECS (150)
#   SYNC_WRAPPER_TESTS_BASE_IMAGE (debian:stable-slim)
#   SYNC_WRAPPER_TESTS_DOCKER (docker)

set -uo pipefail

SWT_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
SWT_SHA_RE='^[0-9a-f]{40}$'
SWT_OP=""
SWT_DONE="false"
SWT_RESULT_FILE=""
SWT_WORK_DIR=""
SWT_IMAGE_TAG=""
SWT_DOCKER=""
SWT_CONTAINERS=()
SWT_DOCKER_ENV=(env -i "PATH=${PATH}" HOME=/nonexistent DOCKER_CONFIG=/nonexistent)
SWT_START="${SECONDS}"
SWT_WRAPPERS=0
SWT_FILES=0
SWT_TRUNCATED="false"
SWT_HEAD_FAILED=0
SWT_BASE_FAILED=0
SWT_NEW_FAILED=0
SWT_PYTEST_TIMEOUT=150

# JUnit reader for results written by untrusted test code. Refuses symlinks,
# FIFOs and other non-regular files (O_NOFOLLOW|O_NONBLOCK + fstat), files
# over 8 MiB, and any DOCTYPE/ENTITY declaration. Prints one sanitised
# `classname::name` id per failing or erroring testcase. A testcase whose
# only result is a collection <error> naming ModuleNotFoundError/ImportError
# (its file could not start) is printed as `!import:<id>` instead, so one file with a
# missing dependency never hides failures of the other selected files (`!`
# never survives the id sanitiser).
SWT_JUNIT_PY="$(cat <<'PY'
import os
import re
import stat
import sys
import xml.etree.ElementTree as ET

LIMIT = 8 * 1024 * 1024
flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
try:
	fd = os.open(sys.argv[1], flags)
except OSError:
	sys.exit(3)
with os.fdopen(fd, "rb") as handle:
	info = os.fstat(handle.fileno())
	if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
		sys.exit(3)
	data = handle.read(LIMIT + 1)
if len(data) > LIMIT:
	sys.exit(3)
upper = data.upper()
if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
	sys.exit(3)
try:
	root = ET.fromstring(data)
except Exception:
	sys.exit(3)
seen = set()
for case in root.iter("testcase"):
	if case.find("failure") is None and case.find("error") is None:
		continue
	missing = False
	for err in case.findall("error"):
		# Only a collection error (pytest junitxml message "collection
		# failure") means the file could not start; an ImportError raised in
		# setup/teardown ("failed on setup with ...") stays a real failure.
		if (err.get("message") or "") != "collection failure":
			continue
		text = err.text or ""
		if "ModuleNotFoundError" in text or "ImportError" in text:
			missing = True
	ident = "%s::%s" % (case.get("classname") or "", case.get("name") or "")
	ident = re.sub(r"[^A-Za-z0-9_.:/\[\]=,+-]", "", ident)[:200]
	if missing and case.find("failure") is None:
		ident = "!import:" + ident
	if ident and ident not in seen:
		seen.add(ident)
		sys.stdout.write(ident + "\n")
PY
)"

# swt_sanitize_ids RAW - keep [A-Za-z0-9_.:/[]=,+-] per id, 200 chars per
# id, at most 20 ids and 2000 chars in total; prints them space-joined.
swt_sanitize_ids()
{
	local raw="${1:-}" id out="" kept=0
	local -a swt_raw_ids=()
	raw="${raw//$'\n'/ }"
	raw="${raw//$'\t'/ }"
	raw="${raw//$'\r'/ }"
	read -r -a swt_raw_ids <<<"${raw}"
	for id in "${swt_raw_ids[@]}"; do
		id="$(printf '%s' "${id}" | LC_ALL=C sed 's/[^][A-Za-z0-9_.:/=,+-]//g' | cut -c1-200)"
		[ -n "${id}" ] || continue
		if [ $(( ${#out} + ${#id} + 1 )) -gt 2000 ]; then
			break
		fi
		out="${out:+${out} }${id}"
		kept=$((kept + 1))
		[ "${kept}" -lt 20 ] || break
	done
	printf '%s' "${out}"
}

swt_count_lines()
{
	if [ -z "${1:-}" ]; then
		printf '0'
	else
		printf '%s\n' "$1" | wc -l | tr -d '[:space:]'
	fi
}

# swt_int_knob NAME DEFAULT MIN MAX - a bounded integer env knob.
swt_int_knob()
{
	local value="${!1:-$2}"
	if [[ "${value}" =~ ^[0-9]{1,6}$ ]] && [ "$((10#${value}))" -ge "$3" ] && [ "$((10#${value}))" -le "$4" ]; then
		printf '%s' "$((10#${value}))"
	else
		printf '%s' "$2"
	fi
}

swt_docker()
{
	timeout --signal=TERM --kill-after=5s 30s "${SWT_DOCKER_ENV[@]}" "${SWT_DOCKER}" "$@"
}

swt_cleanup()
{
	local name
	if [ -n "${SWT_DOCKER}" ]; then
		for name in "${SWT_CONTAINERS[@]}"; do
			swt_docker rm -f "${name}" >/dev/null 2>&1 || true
		done
		if [ -n "${SWT_IMAGE_TAG}" ]; then
			swt_docker image rm -f "${SWT_IMAGE_TAG}" >/dev/null 2>&1 || true
		fi
	fi
	if [ -n "${SWT_WORK_DIR}" ] && [ -d "${SWT_WORK_DIR}" ]; then
		chmod -R u+rwX "${SWT_WORK_DIR}" >/dev/null 2>&1 || true
		rm -rf "${SWT_WORK_DIR}" >/dev/null 2>&1 || true
	fi
	SWT_CONTAINERS=()
	SWT_IMAGE_TAG=""
	SWT_WORK_DIR=""
}

swt_write_result()
{
	if [ -n "${SWT_RESULT_FILE}" ]; then
		printf 'wrapper_tests_outcome=%s\nwrapper_tests_failed=%s\n' "$1" "$2" > "${SWT_RESULT_FILE}" 2>/dev/null || true
	fi
}

swt_run_log()
{
	echo "SYNC_CONSUMER_WRAPPER_TESTS op=run outcome=$1 reason=$2 wrappers=${SWT_WRAPPERS} files=${SWT_FILES} truncated=${SWT_TRUNCATED} head_failed=${SWT_HEAD_FAILED} base_failed=${SWT_BASE_FAILED} new_failed=${SWT_NEW_FAILED} duration_s=$((SECONDS - SWT_START))"
}

# swt_run_finish OUTCOME REASON [FAILED_IDS] - write the result, log, exit 0
# (the EXIT trap removes containers, the image and the work directory).
swt_run_finish()
{
	swt_write_result "$1" "${3:-}"
	swt_run_log "$1" "$2"
	SWT_DONE="true"
	exit 0
}

swt_on_exit()
{
	trap - EXIT
	swt_cleanup
	if [ "${SWT_DONE}" != "true" ]; then
		case "${SWT_OP}" in
			run)
				swt_write_result skipped ""
				swt_run_log skipped internal_error
				;;
			notify)
				echo "SYNC_CONSUMER_WRAPPER_TESTS op=notify outcome=failed reason=internal_error"
				;;
		esac
	fi
	exit 0
}

# swt_pytest TREE OUTDIR NAME FILE... - one isolated pytest run; returns its rc.
swt_pytest()
{
	local tree="$1" outdir="$2" name="$3" rc fh_timeout
	shift 3
	fh_timeout=$((SWT_PYTEST_TIMEOUT - 30))
	[ "${fh_timeout}" -ge 10 ] || fh_timeout=10
	SWT_CONTAINERS+=("${name}")
	timeout --signal=TERM --kill-after=10s "${SWT_PYTEST_TIMEOUT}s" \
		"${SWT_DOCKER_ENV[@]}" "${SWT_DOCKER}" run --rm --pull=never --name "${name}" \
		--network none --read-only --cap-drop ALL --security-opt no-new-privileges \
		--pids-limit 256 --memory 2g --cpus 2 --ulimit fsize=67108864 \
		--user "$(id -u):$(id -g)" \
		--tmpfs /tmp:rw,exec,size=512m \
		-e HOME=/tmp/home -e TMPDIR=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
		--mount "type=bind,src=${tree},dst=/src,readonly" \
		--mount "type=bind,src=${outdir},dst=/out" \
		-w /src \
		--entrypoint /bin/sh \
		"${SWT_IMAGE_TAG}" \
		-c 'mkdir -p "${HOME}" && exec python3 -m pytest "$@"' swt-pytest \
		-q -p no:cacheprovider -o addopts= -o "faulthandler_timeout=${fh_timeout}" \
		--continue-on-collection-errors \
		--junitxml=/out/junit.xml "$@" \
		>/dev/null 2>&1
	rc=$?
	if [ "${rc}" -eq 124 ] || [ "${rc}" -eq 137 ]; then
		swt_docker kill "${name}" >/dev/null 2>&1 || true
	fi
	return "${rc}"
}

# swt_parse_junit FILE - failing ids on stdout; non-zero when unusable.
swt_parse_junit()
{
	timeout --signal=TERM --kill-after=5s 60s python3 -I -B -c "${SWT_JUNIT_PY}" "$1" 2>/dev/null
}

swt_run()
{
	SWT_OP="run"
	local base="" head="" result="" temp_root path
	while [ "$#" -gt 0 ]; do
		case "$1" in
			--base|--head|--result-file)
				if [ "$#" -lt 2 ]; then
					swt_run_finish skipped invalid_input
				fi
				case "$1" in
					--base) base="$2" ;;
					--head) head="$2" ;;
					--result-file) result="$2" ;;
				esac
				shift 2
				;;
			*)
				swt_run_finish skipped invalid_input
				;;
		esac
	done

	# The result file must sit under RUNNER_TEMP (or /tmp), with no `..`.
	temp_root="${RUNNER_TEMP:-/tmp}"
	temp_root="${temp_root%/}"
	[ -n "${temp_root}" ] || temp_root="/tmp"
	case "${result}" in
		"${temp_root}"/?*) ;;
		*) swt_run_finish skipped invalid_input ;;
	esac
	case "/${result}/" in
		*/../*|*/./*) swt_run_finish skipped invalid_input ;;
	esac
	if [ -L "${result}" ] || [ ! -d "$(dirname "${result}")" ]; then
		swt_run_finish skipped invalid_input
	fi
	SWT_RESULT_FILE="${result}"

	if ! [[ "${base}" =~ ${SWT_SHA_RE} ]] || ! [[ "${head}" =~ ${SWT_SHA_RE} ]]; then
		swt_run_finish skipped invalid_input
	fi
	if ! git cat-file -e "${base}^{commit}" 2>/dev/null || ! git cat-file -e "${head}^{commit}" 2>/dev/null; then
		swt_run_finish skipped commit_unavailable
	fi

	local max_files image_timeout
	max_files="$(swt_int_knob SYNC_WRAPPER_TESTS_MAX_FILES 30 1 200)"
	image_timeout="$(swt_int_knob SYNC_WRAPPER_TESTS_IMAGE_TIMEOUT_SECS 180 30 900)"
	SWT_PYTEST_TIMEOUT="$(swt_int_knob SYNC_WRAPPER_TESTS_PYTEST_TIMEOUT_SECS 150 30 900)"

	# 1. Wrappers this sync changed (deleted ones included).
	local diff_out
	if ! diff_out="$(git -c core.hooksPath=/dev/null diff --no-renames --name-only "${base}" "${head}" -- .github/workflows 2>/dev/null)"; then
		swt_run_finish skipped diff_failed
	fi
	local -a wrapper_names=()
	while IFS= read -r path; do
		[[ "${path}" =~ ^\.github/workflows/[A-Za-z0-9._-]+\.ya?ml$ ]] || continue
		wrapper_names+=("${path##*/}")
	done <<<"${diff_out}"
	SWT_WRAPPERS="${#wrapper_names[@]}"
	if [ "${SWT_WRAPPERS}" -eq 0 ]; then
		swt_run_finish skipped no_wrapper_changes
	fi

	# 2. Top-level tests/test_*.py files at head that name one of them.
	local tree_out
	if ! tree_out="$(git -c core.hooksPath=/dev/null ls-tree -r --name-only "${head}" -- tests 2>/dev/null)"; then
		swt_run_finish skipped ls_tree_failed
	fi
	local -a candidates=()
	while IFS= read -r path; do
		if [[ "${path}" =~ ^tests/test_[A-Za-z0-9_]+\.py$ ]]; then
			candidates+=("${path}")
		fi
	done <<<"${tree_out}"
	if [ "${#candidates[@]}" -eq 0 ]; then
		swt_run_finish skipped no_matching_tests
	fi
	local -a grep_args=()
	local wrapper_name
	for wrapper_name in "${wrapper_names[@]}"; do
		grep_args+=(-e "${wrapper_name}")
	done
	local grep_out grep_rc
	grep_out="$(git -c core.hooksPath=/dev/null grep -l -F "${grep_args[@]}" "${head}" -- "${candidates[@]}" 2>/dev/null)"
	grep_rc=$?
	case "${grep_rc}" in
		0) ;;
		1) swt_run_finish skipped no_matching_tests ;;
		*) swt_run_finish skipped grep_failed ;;
	esac
	local -a selected=()
	while IFS= read -r path; do
		path="${path#"${head}":}"
		if [[ "${path}" =~ ^tests/test_[A-Za-z0-9_]+\.py$ ]]; then
			selected+=("${path}")
		fi
	done < <(printf '%s\n' "${grep_out}" | LC_ALL=C sort -u)
	SWT_FILES="${#selected[@]}"
	if [ "${SWT_FILES}" -eq 0 ]; then
		swt_run_finish skipped no_matching_tests
	fi
	if [ "${SWT_FILES}" -gt "${max_files}" ]; then
		selected=("${selected[@]:0:${max_files}}")
		SWT_FILES="${max_files}"
		SWT_TRUNCATED="true"
	fi

	# 3. Can the tests start at all? No container is started before this.
	SWT_DOCKER="$(command -v -- "${SYNC_WRAPPER_TESTS_DOCKER:-docker}" 2>/dev/null)" || SWT_DOCKER=""
	if [ -z "${SWT_DOCKER}" ] || [ ! -x "${SWT_DOCKER}" ]; then
		SWT_DOCKER=""
		swt_run_finish skipped docker_unavailable
	fi
	if ! command -v python3 >/dev/null 2>&1; then
		swt_run_finish skipped python_unavailable
	fi
	if ! command -v timeout >/dev/null 2>&1 || ! command -v tar >/dev/null 2>&1; then
		swt_run_finish skipped tools_unavailable
	fi

	# 4. Export both trees; only these exports are mounted.
	local run_tag
	run_tag="$(printf '%s-%s-%s' "${GITHUB_RUN_ID:-0}" "${GITHUB_RUN_ATTEMPT:-0}" "$$" | LC_ALL=C tr -cd '0-9-')"
	SWT_WORK_DIR="$(mktemp -d "${temp_root}/sync-wrapper-tests-${run_tag}.XXXXXX" 2>/dev/null)" || SWT_WORK_DIR=""
	if [ -z "${SWT_WORK_DIR}" ] || [[ "${SWT_WORK_DIR}" == *,* ]]; then
		swt_run_finish skipped export_failed
	fi
	if ! mkdir -p "${SWT_WORK_DIR}/head" "${SWT_WORK_DIR}/base" "${SWT_WORK_DIR}/head-out" "${SWT_WORK_DIR}/base-out"; then
		swt_run_finish skipped export_failed
	fi
	if ! git -c core.hooksPath=/dev/null archive --format=tar "${head}" | tar --no-same-owner -x -C "${SWT_WORK_DIR}/head" 2>/dev/null; then
		swt_run_finish skipped export_failed
	fi
	if ! git -c core.hooksPath=/dev/null archive --format=tar "${base}" | tar --no-same-owner -x -C "${SWT_WORK_DIR}/base" 2>/dev/null; then
		swt_run_finish skipped export_failed
	fi

	# 5. Per-run test image from fixed upstream commands (no consumer code).
	local base_image build_rc
	base_image="${SYNC_WRAPPER_TESTS_BASE_IMAGE:-debian:stable-slim}"
	if ! [[ "${base_image}" =~ ^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,199}$ ]]; then
		swt_run_finish skipped invalid_base_image
	fi
	SWT_IMAGE_TAG="sync-wrapper-tests:${run_tag}"
	printf 'FROM %s\nRUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3 python3-pytest python3-yaml git ca-certificates && rm -rf /var/lib/apt/lists/*\n' "${base_image}" \
		| timeout --signal=TERM --kill-after=10s "${image_timeout}s" \
			"${SWT_DOCKER_ENV[@]}" "${SWT_DOCKER}" build --quiet --tag "${SWT_IMAGE_TAG}" - >/dev/null 2>&1
	build_rc=$?
	case "${build_rc}" in
		0) ;;
		124|137) swt_run_finish skipped image_timeout ;;
		*) swt_run_finish skipped image_unavailable ;;
	esac

	# 6. Head first; the base runs only when the head fails.
	local head_rc head_ids head_out head_imports
	swt_pytest "${SWT_WORK_DIR}/head" "${SWT_WORK_DIR}/head-out" "swt-${run_tag}-head" "${selected[@]}"
	head_rc=$?
	case "${head_rc}" in
		0) swt_run_finish pass ok ;;
		124|137) swt_run_finish skipped head_timeout ;;
		5) swt_run_finish skipped no_tests_collected ;;
		1|2) ;;
		*) swt_run_finish skipped head_run_unusable ;;
	esac
	if ! head_out="$(swt_parse_junit "${SWT_WORK_DIR}/head-out/junit.xml")"; then
		swt_run_finish skipped head_run_unusable
	fi
	# A file whose import the test image cannot satisfy could not start: its
	# ids are dropped, and only when nothing else failed is the run skipped.
	head_imports="$(sed -n 's/^!import://p' <<<"${head_out}")"
	head_ids="$(grep -v '^!' <<<"${head_out}")" || head_ids=""
	if [ -z "${head_ids}" ]; then
		if [ -n "${head_imports}" ]; then
			swt_run_finish skipped missing_dependency
		fi
		swt_run_finish skipped head_run_unusable
	fi
	SWT_HEAD_FAILED="$(swt_count_lines "${head_ids}")"

	# A selected file the base commit lacks has no base result to compare.
	local -a base_files=()
	for path in "${selected[@]}"; do
		if [ -f "${SWT_WORK_DIR}/base/${path}" ] && [ ! -L "${SWT_WORK_DIR}/base/${path}" ]; then
			base_files+=("${path}")
		fi
	done
	local base_ids="" base_rc base_out="" base_imports=""
	if [ "${#base_files[@]}" -gt 0 ]; then
		swt_pytest "${SWT_WORK_DIR}/base" "${SWT_WORK_DIR}/base-out" "swt-${run_tag}-base" "${base_files[@]}"
		base_rc=$?
		case "${base_rc}" in
			0|5) base_ids="" ;;
			1|2)
				if ! base_out="$(swt_parse_junit "${SWT_WORK_DIR}/base-out/junit.xml")"; then
					swt_run_finish skipped base_run_unusable
				fi
				base_imports="$(sed -n 's/^!import://p' <<<"${base_out}")"
				base_ids="$(grep -v '^!' <<<"${base_out}")" || base_ids=""
				if [ -z "${base_ids}" ] && [ -z "${base_imports}" ]; then
					swt_run_finish skipped base_run_unusable
				fi
				;;
			*) swt_run_finish skipped base_run_unusable ;;
		esac
	fi
	SWT_BASE_FAILED="$(swt_count_lines "${base_ids}")"

	# 7. Newly failing = failing on head and not failing on base.
	local new_ids
	if [ -z "${base_ids}" ]; then
		new_ids="${head_ids}"
	else
		new_ids="$(grep -vxF -f <(printf '%s\n' "${base_ids}") <<<"${head_ids}")" || new_ids=""
	fi
	# A file that could not import on the base already failed there: its
	# head ids (`<module>::...`, class-based `<module>.<Class>::...`, or the
	# exact test id) do not count.
	local base_import base_module
	while IFS= read -r base_import; do
		if [ -z "${base_import}" ] || [ -z "${new_ids}" ]; then
			continue
		fi
		base_module="${base_import#::}"
		new_ids="$(awk -v m="${base_module}" 'index($0, m "::") != 1 && index($0, m ".") != 1 && $0 != m' <<<"${new_ids}")" || new_ids=""
	done <<<"${base_imports}"
	SWT_NEW_FAILED="$(swt_count_lines "${new_ids}")"
	if [ "${SWT_NEW_FAILED}" -eq 0 ]; then
		swt_run_finish pass preexisting_failures
	fi
	swt_run_finish new_failure new_failures "$(swt_sanitize_ids "${new_ids}")"
}

swt_notify_finish()
{
	echo "SYNC_CONSUMER_WRAPPER_TESTS op=notify outcome=$1 pr=$2 head=$3 comment=$4 alert=$5"
	SWT_DONE="true"
	exit 0
}

swt_notify()
{
	SWT_OP="notify"
	local pr="" head="" failed=""
	while [ "$#" -gt 0 ]; do
		case "$1" in
			--pr|--head|--failed)
				if [ "$#" -lt 2 ]; then
					swt_notify_finish invalid_input invalid invalid none skipped
				fi
				case "$1" in
					--pr) pr="$2" ;;
					--head) head="$2" ;;
					--failed) failed="$2" ;;
				esac
				shift 2
				;;
			*)
				swt_notify_finish invalid_input invalid invalid none skipped
				;;
		esac
	done
	if ! [[ "${pr}" =~ ^[1-9][0-9]{0,9}$ ]] || ! [[ "${head}" =~ ${SWT_SHA_RE} ]] \
		|| ! [[ "${GITHUB_REPOSITORY:-}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
		swt_notify_finish invalid_input invalid invalid none skipped
	fi
	local repo="${GITHUB_REPOSITORY}" ids marker login="" authors="" comment="failed" alert="failed"
	ids="$(swt_sanitize_ids "${failed}")"
	[ -n "${ids}" ] || ids="(no test id reported)"
	marker="<!-- ai-sync-wrapper-tests:v1 head=${head} -->"

	# GitHub API budget (CLAUDE.md §14): 1 user read, 1 paginated comment
	# list of this PR, at most 1 comment POST; no loop. Audited: no earlier
	# step of update-wrappers reads PR comments or the token's identity, so
	# there is no existing call to extend. The dedup marker only counts in a
	# comment written by the token's own login; when that login is unknown
	# the comment list is not read and the report is posted (fail toward
	# reporting, never toward silence).
	login="$(gh api user --jq .login 2>/dev/null)" || login=""
	local login_re='^[][A-Za-z0-9_.-]{1,100}$'
	if [[ "${login}" =~ ${login_re} ]]; then
		authors="$(gh api --paginate "repos/${repo}/issues/${pr}/comments" \
			--jq ".[] | select((.body // \"\") | contains(\"${marker}\")) | .user.login" 2>/dev/null)" || authors=""
		if [ -n "${authors}" ] && grep -qxF -e "${login}" <<<"${authors}"; then
			swt_notify_finish already_reported "${pr}" "${head}" exists skipped
		fi
	fi

	local body
	body="$(printf '%s\n\n%s\n\n```text\n%s\n```\n\n%s\n\n%s\n' \
		"### Consumer wrapper tests newly fail" \
		"This sync changes workflow wrappers that tests in this repository name. These tests fail with this pull request's changes and did not fail on the default branch:" \
		"$(tr ' ' '\n' <<<"${ids}")" \
		"Auto-merge was not turned on for this pull request. Update the tests on the default branch, then rerun the workflow updater, or review and merge this pull request by hand." \
		"${marker}")"
	if gh api -X POST "repos/${repo}/issues/${pr}/comments" -f "body=${body}" >/dev/null 2>&1; then
		comment="posted"
	fi

	# One WARNING alert per head, sent when no marker existed (also when the
	# comment POST failed, so the hold is never silent).
	local first_ids msg msg_id="" helpers="${SWT_SCRIPT_DIR}/tg_helpers.sh"
	first_ids="$(tr ' ' '\n' <<<"${ids}" | head -n 5 | paste -sd ' ' -)"
	msg="${repo}: wrapper sync PR #${pr} (head ${head:0:12}) was left open; consumer tests that name a changed wrapper newly fail: ${first_ids}"
	set +u
	if [ -f "${helpers}" ] && [ ! -L "${helpers}" ]; then
		export SUPPORT_SCRIPTS_DIR="${SWT_SCRIPT_DIR}"
		# shellcheck source=tg_helpers.sh
		source "${helpers}" || true
	fi
	if ! declare -F tg_send_msg >/dev/null 2>&1 || ! declare -F tg_alert_configured >/dev/null 2>&1; then
		alert="failed"
	elif ! tg_alert_configured WARNING; then
		alert="telegram_unconfigured"
	else
		msg_id="$(tg_send_msg "${msg}" WARNING)" || msg_id=""
		if [ -n "${msg_id}" ]; then
			alert="sent"
		else
			# Alert-inbox routing returns no Telegram id, so this is not a failure.
			alert="unconfirmed"
		fi
	fi
	set -u
	if [ "${comment}" = "posted" ]; then
		swt_notify_finish reported "${pr}" "${head}" "${comment}" "${alert}"
	fi
	swt_notify_finish failed "${pr}" "${head}" "${comment}" "${alert}"
}

trap swt_on_exit EXIT
trap 'exit 0' TERM INT HUP

case "${1:-}" in
	run)
		shift
		swt_run "$@"
		;;
	notify)
		shift
		swt_notify "$@"
		;;
	*)
		echo "SYNC_CONSUMER_WRAPPER_TESTS op=unknown outcome=skipped reason=invalid_input"
		SWT_DONE="true"
		;;
esac
exit 0
