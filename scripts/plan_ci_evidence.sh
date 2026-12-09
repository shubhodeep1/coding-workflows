#!/usr/bin/env bash
# plan_ci_evidence.sh — give the planner the failing CI evidence an issue names
# (issue #11001; incident shubhodeep1/fun-token-multi-chain#1069, where the plan
# blocked for a human because the audit finding keys were only in a job log).
#
# Called by the "Fetch planning CI evidence" step of .github/workflows/plan.yml,
# right before "Run Codex planning". It reads the issue body from
# ISSUE_META_FILE (already fetched; no API call), finds a same-repo run or job
# URL, or a `.github/workflows/<file>` plus branch mention, and writes a bounded,
# redacted, fenced file for the planner: run id, run URL, head SHA, failed jobs
# (at most 3), their failed steps and the last 200 lines of each log (64 KiB in
# total), the run's artifact names and sizes, and small JSON report artifacts
# (`*audit*` / `*report*`, at most 2, 256 KiB uncompressed in total).
# scripts/run_plan_codex.sh appends the file to the planner prompt.
#
# GitHub API budget (§14), only when the body names CI evidence:
#   GET repos/{repo}/actions/workflows/{file}/runs   at most 1 (workflow+branch path)
#   GET repos/{repo}/actions/runs/{id}/jobs          1
#   GET repos/{repo}/actions/jobs/{id}/logs          at most 3
#   GET repos/{repo}/actions/runs/{id}/artifacts     1
#   GET repos/{repo}/actions/artifacts/{id}/zip      at most 2
# Calls audited: plan.yml's existing calls read the issue, its comments and the
# heal evidence of heal issues; none reads Actions runs or jobs of an ordinary
# issue, so nothing could be merged into an existing call.
#
# Fail open: every path exits 0 and prints exactly one line
#   PLAN_CI_EVIDENCE issue=<n> outcome=attached|none|unavailable reason=<token> run_id=<id|-> jobs=<n>
# and only `attached` writes the file and exports PLAN_CI_EVIDENCE_FILE.
#
# Environment (defaults in brackets, §8):
#   PLAN_CI_EVIDENCE_ENABLED  [true]  `false` makes no calls (reason=disabled)
#   GITHUB_REPOSITORY, ISSUE_NUMBER, ISSUE_META_FILE  required inputs
#   RUNTIME_DIR               [/tmp]
#   PLAN_CI_EVIDENCE_FILE     [${RUNTIME_DIR}/plan_ci_evidence.md]
#   WORKFLOW_HEAL_PY          [${SUPPORT_SCRIPTS_DIR:-scripts}/workflow_failure_heal.py]
#   GH_TOKEN                  read by gh only; never echoed
set -uo pipefail

PLAN_CI_EVIDENCE_LOG_MAX_BYTES=65536
PLAN_CI_EVIDENCE_LOG_MAX_LINES=200
PLAN_CI_EVIDENCE_MAX_JOBS=3
PLAN_CI_EVIDENCE_ARTIFACT_MAX_BYTES=262144
PLAN_CI_EVIDENCE_ARTIFACT_MAX_DOWNLOADS=2
PLAN_CI_EVIDENCE_ARTIFACT_INLINE_MAX_BYTES=262144
PLAN_CI_EVIDENCE_ZIP_DOWNLOAD_MAX_BYTES=1048576
# Per-call limit for every API call: at most 8 calls run one after another
# (3 listings, 3 log GETs, 2 zip downloads), 8 x 30 = 240s, under the
# step's outer `timeout 270`, so a slow API never kills the helper.
PLAN_CI_EVIDENCE_CALL_TIMEOUT_SECONDS=30

plan_ci_issue="-"
[[ "${ISSUE_NUMBER:-}" =~ ^[1-9][0-9]*$ ]] && plan_ci_issue="${ISSUE_NUMBER}"
plan_ci_run_id="-"
plan_ci_jobs=0
plan_ci_scratch=""

plan_ci_finish()
{
	# $1 outcome, $2 reason
	echo "PLAN_CI_EVIDENCE issue=${plan_ci_issue} outcome=$1 reason=$2 run_id=${plan_ci_run_id} jobs=${plan_ci_jobs}"
	if [ -n "${plan_ci_scratch}" ]; then
		rm -rf -- "${plan_ci_scratch}"
	fi
	exit 0
}

plan_ci_enabled="$(printf '%s' "${PLAN_CI_EVIDENCE_ENABLED:-true}" | tr '[:upper:]' '[:lower:]')"
case "${plan_ci_enabled}" in
	false) plan_ci_finish none disabled ;;
	true|'') ;;
	*) echo "::warning::PLAN_CI_EVIDENCE_ENABLED has an invalid value; treating it as true." ;;
esac

plan_ci_repo="${GITHUB_REPOSITORY:-}"
[[ "${plan_ci_repo}" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || plan_ci_finish unavailable invalid_input
[ "${plan_ci_issue}" != "-" ] || plan_ci_finish unavailable invalid_input
plan_ci_meta="${ISSUE_META_FILE:-}"
if [ -z "${plan_ci_meta}" ] || [ ! -f "${plan_ci_meta}" ] || [ -L "${plan_ci_meta}" ]; then
	plan_ci_finish unavailable invalid_input
fi
plan_ci_heal_py="${WORKFLOW_HEAL_PY:-${SUPPORT_SCRIPTS_DIR:-scripts}/workflow_failure_heal.py}"
# The redactor lives in this helper: without it no log text may be written.
if [ ! -f "${plan_ci_heal_py}" ] || [ -L "${plan_ci_heal_py}" ]; then
	plan_ci_finish unavailable helper_absent
fi
plan_ci_out="${PLAN_CI_EVIDENCE_FILE:-${RUNTIME_DIR:-/tmp}/plan_ci_evidence.md}"
case "${plan_ci_out}" in
	*$'\n'*|*$'\r'*|'') plan_ci_finish unavailable invalid_input ;;
esac

# Heal issues already get the scope-verified heal evidence bundle (#10992 owns
# heal intake), so they get no second copy. Local command, no API call.
plan_ci_heal_route="$(PYTHONDONTWRITEBYTECODE=1 python3 -B "${plan_ci_heal_py}" heal-route --issue-json "${plan_ci_meta}" 2>/dev/null)" \
	|| plan_ci_finish unavailable parse_failed
[ "${plan_ci_heal_route}" != "true" ] || plan_ci_finish none heal_route

plan_ci_scratch="$(mktemp -d "${RUNNER_TEMP:-/tmp}/plan-ci-evidence.XXXXXXXX")" || plan_ci_finish unavailable parse_failed
trap 'rm -rf -- "${plan_ci_scratch}"' EXIT

# Parsing and assembly helpers (D2). The source is passed with -c so the body
# never reaches the shell; it is read from files only.
read -r -d '' plan_ci_py <<'PY'
import json
import re
import sys
import zipfile

MODE = sys.argv[1]
ARGS = sys.argv[2:]
CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
FAILED = ("failure", "timed_out")


def clean(value, limit=200):
	return CTRL_RE.sub(" ", str(value or ""))[:limit]


def load(path):
	with open(path, encoding="utf-8", errors="replace") as handle:
		return json.load(handle)


def valid_branch(name):
	if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}", name):
		return False
	return not (".." in name or "@{" in name or "//" in name or name.endswith((".lock", "/", ".")))


def parse(body_file, repo):
	body = open(body_file, encoding="utf-8", errors="replace").read()
	prefix = r"https://github\.com/" + re.escape(repo) + r"/actions/runs/([1-9][0-9]{0,19})"
	job = re.search(prefix + r"(?:/attempts/[1-9][0-9]{0,4})?/job/([1-9][0-9]{0,19})(?![0-9])", body, re.I)
	if job:
		return {"kind": "job_url", "run_id": job.group(1), "job_id": job.group(2)}
	run = re.search(prefix + r"(?![0-9])", body, re.I)
	if run:
		return {"kind": "run_url", "run_id": run.group(1)}
	workflow = None
	# An explicit `.github/workflows/<file>` path wins over a bare backticked
	# `<file>.yml`, so a non-workflow YAML (e.g. `docker-compose.yml`) named
	# earlier in the body cannot take the single runs listing.
	for workflow_pattern in (r"\.github/workflows/([A-Za-z0-9_.-]+\.ya?ml)(?![A-Za-z0-9_.-])", r"`([A-Za-z0-9_.-]+\.ya?ml)`"):
		for match in re.finditer(workflow_pattern, body):
			name = match.group(1)
			if ".." not in name and not name.startswith("."):
				workflow = name
				break
		if workflow:
			break
	branch = None
	branch_patterns = (
		r"\bbranch(?:es)?[ \t]*:?[ \t]*`([^`\n]{1,200})`",
		r"`([^`\n]{1,200})`[ \t]+branch\b",
		r"\bbranch[ \t]*:[ \t]*([A-Za-z0-9][A-Za-z0-9._/-]{0,199})",
		r"\bon[ \t]+(?:the[ \t]+)?branch[ \t]+([A-Za-z0-9][A-Za-z0-9._/-]{0,199})",
	)
	for pattern in branch_patterns:
		for match in re.finditer(pattern, body, re.I):
			candidate = match.group(1).strip().rstrip(".,;:")
			if valid_branch(candidate):
				branch = candidate
				break
		if branch:
			break
	if not workflow or not branch:
		return {"kind": "none"}
	names = []
	for match in re.finditer(r"`([^`\n]{1,200})`", body):
		value = match.group(1).strip()
		if value and value not in names:
			names.append(value)
	return {"kind": "workflow_branch", "workflow": workflow, "branch": branch, "names": names[:100]}


def pick_run(runs_file, branch):
	doc = load(runs_file)
	runs = doc.get("workflow_runs") if isinstance(doc, dict) else None
	if not isinstance(runs, list):
		raise ValueError("runs listing has no workflow_runs")
	failed = [r for r in runs if isinstance(r, dict) and isinstance(r.get("id"), int) and r["id"] > 0
		and r.get("conclusion") in FAILED and r.get("head_branch", branch) == branch]
	if not failed:
		return ""
	failed.sort(key=lambda r: (str(r.get("created_at") or ""), r["id"]), reverse=True)
	return str(failed[0]["id"])


def job_short(name):
	return name.rsplit(" / ", 1)[-1]


def pick_jobs(jobs_file, selected_file, kind, job_id, names_json, out_dir, repo, run_id, max_jobs, body_file=""):
	doc = load(jobs_file)
	jobs = doc.get("jobs") if isinstance(doc, dict) else None
	if not isinstance(jobs, list):
		raise ValueError("jobs listing has no jobs")
	selected = load(selected_file)
	failed = [j for j in selected if isinstance(j, dict) and j.get("conclusion") in FAILED and isinstance(j.get("id"), int) and j["id"] > 0]
	head_sha = ""
	for item in jobs:
		if isinstance(item, dict) and re.fullmatch(r"[0-9a-f]{40}", str(item.get("head_sha") or "")):
			head_sha = item["head_sha"]
			break
	status = "ok"
	if kind == "job_url":
		chosen = [j for j in failed if str(j["id"]) == job_id]
		if not chosen:
			status = "named_job_not_failed"
	elif kind == "workflow_branch":
		names = set(json.loads(names_json))
		body = ""
		if body_file:
			with open(body_file, encoding="utf-8", errors="replace") as handle:
				body = handle.read()
		# The workflow path / `<file>.yml` that parse() used names no check, so a
		# job named like the workflow stem must not match through it.
		body = re.sub(r"(?<![A-Za-z0-9_./-])[A-Za-z0-9_./-]*\.ya?ml(?![A-Za-z0-9_-])", " ", body, flags=re.I)
		def matches(item):
			name = str(item.get("name") or "")
			if name in names or job_short(name) in names:
				return True
			# A check named in plain text (no backticks) also counts, but only a
			# job name of at least 8 characters that appears verbatim in the
			# body as a whole token (not inside a path, branch or file name), so
			# short generic job names cannot match by accident.
			return any(len(candidate) >= 8 and re.search(
				r"(?<![A-Za-z0-9_./-])" + re.escape(candidate) + r"(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])", body)
				for candidate in {name, job_short(name)})
		chosen = [j for j in failed if matches(j)]
		if not chosen and any(isinstance(j, dict) and matches(j) for j in jobs):
			status = "named_job_not_failed"
		elif not chosen:
			# Conservative (issue #11001: no evidence found means outcome=none):
			# without a backticked check name matching a job of this run, attach
			# nothing rather than unrelated failed jobs.
			status = "no_check_name"
	else:
		chosen = failed
	chosen = chosen[:max_jobs] if status == "ok" else []
	if status == "ok" and not chosen:
		status = "no_failed_jobs"
	ids = []
	for item in chosen:
		ident = str(item["id"])
		steps = [clean(step.get("name")) for step in (item.get("steps") or [])
			if isinstance(step, dict) and step.get("conclusion") in FAILED]
		lines = [
			"",
			"Failed job: " + clean(item.get("name")),
			"Job URL: https://github.com/%s/actions/runs/%s/job/%s" % (repo, run_id, ident),
			"Conclusion: " + clean(item.get("conclusion"), 40),
			"Failed steps: " + ("; ".join(steps) if steps else "(none reported)"),
		]
		with open("%s/job_%s.hdr" % (out_dir, ident), "w", encoding="utf-8") as handle:
			handle.write("\n".join(lines) + "\n")
		ids.append(ident)
	return {"status": status, "head_sha": head_sha, "ids": ids}


def artifacts(artifacts_file, listing_out, max_size, max_downloads):
	doc = load(artifacts_file)
	items = doc.get("artifacts") if isinstance(doc, dict) else None
	if not isinstance(items, list):
		raise ValueError("artifacts listing has no artifacts")
	lines = []
	downloads = []
	for item in items:
		if not isinstance(item, dict):
			continue
		name = clean(item.get("name"))
		size = item.get("size_in_bytes")
		size = size if isinstance(size, int) and size >= 0 else -1
		# Expired artifacts are listed (marked) so the planner can tell an
		# expired report from one that never existed; they are never downloaded.
		expired = bool(item.get("expired"))
		lines.append("- %s (%s bytes%s)" % (name, size if size >= 0 else "unknown", ", expired" if expired else ""))
		if expired or not isinstance(item.get("id"), int) or item["id"] < 1:
			continue
		lowered = name.lower()
		if 0 <= size <= max_size and ("audit" in lowered or "report" in lowered) and len(downloads) < max_downloads:
			downloads.append(str(item["id"]))
	with open(listing_out, "w", encoding="utf-8") as handle:
		handle.write(("\n".join(lines) if lines else "(no artifacts)") + "\n")
	return downloads


def inline_zips(budget, pairs):
	remaining = budget
	# Uncompressed bytes read, charged whether or not a member is inlined, so
	# whitespace-heavy members cannot push the total read past the cap.
	read_remaining = budget
	out = []
	for pair in pairs:
		name, _, path = pair.partition("=")
		try:
			archive = zipfile.ZipFile(path)
		except (OSError, zipfile.BadZipFile):
			out.append("(artifact %s unreadable)" % clean(name))
			continue
		with archive:
			for info in archive.infolist():
				if info.is_dir() or not info.filename.lower().endswith(".json") or info.file_size > remaining or info.file_size > read_remaining:
					continue
				read_remaining -= info.file_size
				try:
					with archive.open(info) as member:
						raw = member.read(info.file_size + 1)
				except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError):
					continue
				if len(raw) > info.file_size:
					continue
				try:
					text = json.dumps(json.loads(raw.decode("utf-8", errors="replace")), separators=(",", ":"), ensure_ascii=False)
				except (ValueError, RecursionError):
					continue
				header = "--- artifact %s member %s ---" % (clean(name), clean(info.filename))
				size = len(text.encode("utf-8")) + len(header.encode("utf-8")) + 2
				if size > remaining:
					continue
				remaining -= size
				out.append(header)
				out.append(text)
	sys.stdout.write("\n".join(out) + ("\n" if out else ""))


if MODE == "parse":
	print(json.dumps(parse(ARGS[0], ARGS[1])))
elif MODE == "pick-run":
	print(pick_run(ARGS[0], ARGS[1]))
elif MODE == "pick-jobs":
	print(json.dumps(pick_jobs(*ARGS[:8], int(ARGS[8]), *ARGS[9:10])))
elif MODE == "artifacts":
	print("\n".join(artifacts(ARGS[0], ARGS[1], int(ARGS[2]), int(ARGS[3]))))
elif MODE == "inline-zips":
	inline_zips(int(ARGS[0]), ARGS[1:])
else:
	sys.exit(2)
PY

plan_ci_python()
{
	PYTHONDONTWRITEBYTECODE=1 python3 -I -B -c "${plan_ci_py}" "$@"
}

plan_ci_redact()
{
	PYTHONDONTWRITEBYTECODE=1 python3 -B "${plan_ci_heal_py}" redact-stream
}

jq -r '.body // ""' "${plan_ci_meta}" > "${plan_ci_scratch}/body" 2>/dev/null || plan_ci_finish unavailable parse_failed
plan_ci_parsed="$(plan_ci_python parse "${plan_ci_scratch}/body" "${plan_ci_repo}")" || plan_ci_finish unavailable parse_failed
plan_ci_kind="$(printf '%s' "${plan_ci_parsed}" | jq -r '.kind')" || plan_ci_finish unavailable parse_failed
case "${plan_ci_kind}" in
	job_url|run_url|workflow_branch) ;;
	*) plan_ci_finish none no_mention ;;
esac

plan_ci_job_id=""
if [ "${plan_ci_kind}" = "workflow_branch" ]; then
	plan_ci_workflow="$(printf '%s' "${plan_ci_parsed}" | jq -r '.workflow')"
	plan_ci_branch="$(printf '%s' "${plan_ci_parsed}" | jq -r '.branch')"
	[[ "${plan_ci_workflow}" =~ ^[A-Za-z0-9_.-]+\.ya?ml$ ]] || plan_ci_finish unavailable parse_failed
	[[ "${plan_ci_branch}" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] || plan_ci_finish unavailable parse_failed
	if ! timeout "${PLAN_CI_EVIDENCE_CALL_TIMEOUT_SECONDS}" gh api --method GET "repos/${plan_ci_repo}/actions/workflows/${plan_ci_workflow}/runs" \
		-f branch="${plan_ci_branch}" -f status=completed -F per_page=20 > "${plan_ci_scratch}/runs.json" 2>/dev/null; then
		plan_ci_finish unavailable runs_unavailable
	fi
	plan_ci_picked="$(plan_ci_python pick-run "${plan_ci_scratch}/runs.json" "${plan_ci_branch}")" || plan_ci_finish unavailable runs_unavailable
	[ -n "${plan_ci_picked}" ] || plan_ci_finish none no_failed_run
	plan_ci_run_id="${plan_ci_picked}"
else
	plan_ci_run_id="$(printf '%s' "${plan_ci_parsed}" | jq -r '.run_id')"
	plan_ci_job_id="$(printf '%s' "${plan_ci_parsed}" | jq -r '.job_id // ""')"
fi
if [[ ! "${plan_ci_run_id}" =~ ^[1-9][0-9]*$ ]] || { [ -n "${plan_ci_job_id}" ] && [[ ! "${plan_ci_job_id}" =~ ^[1-9][0-9]*$ ]]; }; then
	plan_ci_run_id="-"
	plan_ci_finish unavailable parse_failed
fi

# A job URL may point at an earlier attempt of a re-run run; the default
# `filter=latest` lists only the newest attempt's jobs, so that path asks for
# the jobs of every attempt (still one listing).
plan_ci_jobs_filter=latest
[ "${plan_ci_kind}" != "job_url" ] || plan_ci_jobs_filter=all
if ! timeout "${PLAN_CI_EVIDENCE_CALL_TIMEOUT_SECONDS}" gh api --method GET "repos/${plan_ci_repo}/actions/runs/${plan_ci_run_id}/jobs" -F per_page=100 -f filter="${plan_ci_jobs_filter}" > "${plan_ci_scratch}/jobs.json" 2>/dev/null; then
	plan_ci_finish unavailable jobs_unavailable
fi
PYTHONDONTWRITEBYTECODE=1 python3 -B "${plan_ci_heal_py}" select-evidence-jobs --jobs-json "${plan_ci_scratch}/jobs.json" \
	--kind issue --limit 100 > "${plan_ci_scratch}/selected.json" 2>/dev/null || plan_ci_finish unavailable jobs_unavailable
plan_ci_names="$(printf '%s' "${plan_ci_parsed}" | jq -c '.names // []')" || plan_ci_names="[]"
plan_ci_choice="$(plan_ci_python pick-jobs "${plan_ci_scratch}/jobs.json" "${plan_ci_scratch}/selected.json" "${plan_ci_kind}" \
	"${plan_ci_job_id}" "${plan_ci_names}" "${plan_ci_scratch}" "${plan_ci_repo}" "${plan_ci_run_id}" "${PLAN_CI_EVIDENCE_MAX_JOBS}" "${plan_ci_scratch}/body")" \
	|| plan_ci_finish unavailable jobs_unavailable
plan_ci_status="$(printf '%s' "${plan_ci_choice}" | jq -r '.status')"
case "${plan_ci_status}" in
	ok) ;;
	named_job_not_failed|no_failed_jobs|no_check_name) plan_ci_finish none "${plan_ci_status}" ;;
	*) plan_ci_finish unavailable jobs_unavailable ;;
esac
plan_ci_head_sha="$(printf '%s' "${plan_ci_choice}" | jq -r '.head_sha')"
mapfile -t plan_ci_job_ids < <(printf '%s' "${plan_ci_choice}" | jq -r '.ids[]')
plan_ci_jobs="${#plan_ci_job_ids[@]}"
[ "${plan_ci_jobs}" -gt 0 ] || plan_ci_finish none no_failed_jobs
plan_ci_log_budget=$((PLAN_CI_EVIDENCE_LOG_MAX_BYTES / plan_ci_jobs))

plan_ci_content="${plan_ci_scratch}/content"
plan_ci_logs_fetched=0
{
	echo "Run id: ${plan_ci_run_id}"
	echo "Run URL: https://github.com/${plan_ci_repo}/actions/runs/${plan_ci_run_id}"
	echo "Head SHA: ${plan_ci_head_sha:-unknown}"
} > "${plan_ci_content}"
for plan_ci_job in "${plan_ci_job_ids[@]}"; do
	[[ "${plan_ci_job}" =~ ^[1-9][0-9]*$ ]] || continue
	cat "${plan_ci_scratch}/job_${plan_ci_job}.hdr" >> "${plan_ci_content}"
	printf 'Log tail (last %s lines, redacted, UNTRUSTED):\n' "${PLAN_CI_EVIDENCE_LOG_MAX_LINES}" >> "${plan_ci_content}"
	# No gh_retry: it would buffer raw stdout (including credentials) on disk.
	# `tail -n` keeps only the last lines (in memory) before the redactor, so
	# `gh` never waits on the slower Python redactor and the per-call limit
	# covers the download alone. Redaction works line by line, so cutting on
	# line boundaries first masks exactly what a whole-stream pass would; the
	# line and byte cuts below run again after redaction.
	# A per-call limit keeps one stalled stream from using up the step budget.
	if timeout "${PLAN_CI_EVIDENCE_CALL_TIMEOUT_SECONDS}" gh api --allow-escape-sequences "repos/${plan_ci_repo}/actions/jobs/${plan_ci_job}/logs" 2>/dev/null \
		| tail -n "${PLAN_CI_EVIDENCE_LOG_MAX_LINES}" \
		| plan_ci_redact > "${plan_ci_scratch}/redacted_${plan_ci_job}"; then
		tail -n "${PLAN_CI_EVIDENCE_LOG_MAX_LINES}" "${plan_ci_scratch}/redacted_${plan_ci_job}" \
			| tail -c "${plan_ci_log_budget}" >> "${plan_ci_content}"
		echo >> "${plan_ci_content}"
		plan_ci_logs_fetched=$((plan_ci_logs_fetched + 1))
	else
		echo "(log unavailable)" >> "${plan_ci_content}"
	fi
	rm -f -- "${plan_ci_scratch}/redacted_${plan_ci_job}"
done
# Every log GET failed: the file would hold no log lines while the planner is
# told not to ask for them. Report the API failure instead (fail open).
[ "${plan_ci_logs_fetched}" -gt 0 ] || plan_ci_finish unavailable logs_unavailable

printf '\nRun artifacts (name and size):\n' >> "${plan_ci_content}"
if timeout "${PLAN_CI_EVIDENCE_CALL_TIMEOUT_SECONDS}" gh api --method GET "repos/${plan_ci_repo}/actions/runs/${plan_ci_run_id}/artifacts" -F per_page=100 > "${plan_ci_scratch}/artifacts.json" 2>/dev/null \
	&& plan_ci_downloads="$(plan_ci_python artifacts "${plan_ci_scratch}/artifacts.json" "${plan_ci_scratch}/artifact_list" \
		"${PLAN_CI_EVIDENCE_ARTIFACT_MAX_BYTES}" "${PLAN_CI_EVIDENCE_ARTIFACT_MAX_DOWNLOADS}")"; then
	plan_ci_redact < "${plan_ci_scratch}/artifact_list" >> "${plan_ci_content}" || echo "(artifacts unavailable)" >> "${plan_ci_content}"
	plan_ci_zip_args=()
	plan_ci_download_count=0
	while IFS= read -r plan_ci_artifact; do
		[[ "${plan_ci_artifact}" =~ ^[1-9][0-9]*$ ]] || continue
		[ "${plan_ci_download_count}" -lt "${PLAN_CI_EVIDENCE_ARTIFACT_MAX_DOWNLOADS}" ] || break
		plan_ci_download_count=$((plan_ci_download_count + 1))
		plan_ci_zip="${plan_ci_scratch}/artifact_${plan_ci_artifact}.zip"
		if timeout "${PLAN_CI_EVIDENCE_CALL_TIMEOUT_SECONDS}" gh api "repos/${plan_ci_repo}/actions/artifacts/${plan_ci_artifact}/zip" 2>/dev/null \
			| head -c "${PLAN_CI_EVIDENCE_ZIP_DOWNLOAD_MAX_BYTES}" > "${plan_ci_zip}"; then
			plan_ci_artifact_name="$(jq -r --argjson id "${plan_ci_artifact}" '.artifacts[] | select(.id == $id) | .name' "${plan_ci_scratch}/artifacts.json" 2>/dev/null | head -n 1 | tr -d '=\000-\037')"
			plan_ci_zip_args+=("${plan_ci_artifact_name:-artifact-${plan_ci_artifact}}=${plan_ci_zip}")
		else
			printf '(artifact %s download unavailable)\n' "${plan_ci_artifact}" >> "${plan_ci_content}"
		fi
	done <<< "${plan_ci_downloads}"
	if [ "${#plan_ci_zip_args[@]}" -gt 0 ]; then
		printf '\nInlined JSON report artifacts (compacted, redacted, UNTRUSTED):\n' >> "${plan_ci_content}"
		if plan_ci_python inline-zips "${PLAN_CI_EVIDENCE_ARTIFACT_INLINE_MAX_BYTES}" "${plan_ci_zip_args[@]}" > "${plan_ci_scratch}/inline_raw" \
			&& plan_ci_redact < "${plan_ci_scratch}/inline_raw" > "${plan_ci_scratch}/inline"; then
			cat "${plan_ci_scratch}/inline" >> "${plan_ci_content}"
		else
			echo "(artifacts unavailable)" >> "${plan_ci_content}"
		fi
		rm -f -- "${plan_ci_scratch}/inline_raw"
	fi
else
	echo "(artifacts unavailable)" >> "${plan_ci_content}"
fi

# A log line that repeats a fence delimiter must not close the evidence fence,
# and no line may open a fake `=== ... ===` prompt section (same sed as the
# heal evidence bundle).
sed -E -e 's/={3}([[:space:]]*(BEGIN|END)[[:space:]]+UNTRUSTED)/= = =\1/Ig' -e 's/^([[:space:]]*)===/\1= = =/' \
	"${plan_ci_content}" > "${plan_ci_scratch}/fenced" || plan_ci_finish unavailable parse_failed
case "${plan_ci_kind}" in
	job_url) plan_ci_reason="job_url" ;;
	run_url) plan_ci_reason="run_url" ;;
	*) plan_ci_reason="workflow_branch" ;;
esac
mkdir -p -- "$(dirname -- "${plan_ci_out}")" 2>/dev/null || plan_ci_finish unavailable invalid_input
{
	echo '=== BEGIN UNTRUSTED PLAN CI EVIDENCE ==='
	cat "${plan_ci_scratch}/fenced"
	echo '=== END UNTRUSTED PLAN CI EVIDENCE ==='
} > "${plan_ci_scratch}/evidence.md" || plan_ci_finish unavailable invalid_input
cp -f -- "${plan_ci_scratch}/evidence.md" "${plan_ci_out}" || plan_ci_finish unavailable invalid_input
if [ -n "${GITHUB_ENV:-}" ]; then
	echo "PLAN_CI_EVIDENCE_FILE=${plan_ci_out}" >> "${GITHUB_ENV}"
fi
plan_ci_finish attached "${plan_ci_reason}"
