#!/usr/bin/env bash
# Agent web egress launch helper (Refs #10805, Phase 2 of
# docs/plans/agent-web-egress-self-learning-allowlist-plan.md). Sourced by the
# Claude launch paths (scripts/codex_isolated_exec.sh --engine claude,
# scripts/clarify_isolated_run.sh, scripts/review_untrusted_sandbox.sh); never
# executed. Every function returns a status and none calls `exit`, so the
# callers' `set -e` keeps working when they call them in `if` / `||` context.
#
#   web_egress_start <role> <support_dir> <state_dir> <socket_path>
#       Builds the web-broker config with <support_dir>/web_egress_config.py
#       from the lists under <support_dir>/../.github/ai/, then starts
#       `dependency_registry_proxy.py web-broker` on <socket_path> (beside the
#       model broker's socket). Returns 1 and logs
#       `WEB_EGRESS outcome=skipped reason=<token> role=<role>` when the proxy
#       lacks web-broker (proxy_unsupported), web_egress_config.py is missing
#       (config_missing), the lists are missing or invalid (lists_invalid) or
#       the broker does not come up (broker_failed). The caller then runs
#       without WebFetch, exactly as before this phase.
#   web_egress_docker_args
#       Fills WEB_EGRESS_DOCKER_ARGS (empty unless a broker is active): the
#       socket and proxy mounts plus the proxy environment. It emits no
#       --network argument: every caller keeps its own --network none, and the
#       container reaches the web only through the bridge it starts on
#       127.0.0.1:3129. NO_PROXY keeps loopback (the model bridge on 8765)
#       off the web proxy: ANTHROPIC_BASE_URL is that loopback bridge, so an
#       empty NO_PROXY would tunnel model calls to the web-broker.
#   web_egress_collect <container_name>
#       Idempotent, always 0: stops the broker, removes the socket and copies
#       the decision records, tagged with role, engine, repo, run id,
#       workflow, job and subject, to
#       ${RUNNER_TEMP}/web-egress/records-<container>.jsonl.
#
# No credential is ever read or passed here: the broker runs under `env -i`,
# and the config and records stay in <state_dir>, which is never mounted.
# Kill switch: WEB_EGRESS_FETCH_ENABLED=false (checked by ai_engine.sh
# web_egress_fetch_decide before this helper is used).

WEB_EGRESS_ACTIVE="false"
WEB_EGRESS_BROKER_PID=""
WEB_EGRESS_RECORDS=""
WEB_EGRESS_STATE_DIR=""
WEB_EGRESS_SOCKET=""
WEB_EGRESS_START_ROLE=""
WEB_EGRESS_DOCKER_ARGS=()
# Loopback port of the in-container bridge; the model bridge keeps 8765.
WEB_EGRESS_BRIDGE_PORT="3129"

web_egress_skip()
{
	echo "WEB_EGRESS outcome=skipped reason=$1 role=$2" >&2
}

web_egress_start()
{
	local role="${1:-unknown}" support_dir="${2:-}" state_dir="${3:-}" socket_path="${4:-}"
	local web_egress_proxy web_egress_config_py web_egress_support_root
	WEB_EGRESS_ACTIVE="false"
	WEB_EGRESS_BROKER_PID=""
	WEB_EGRESS_RECORDS=""
	WEB_EGRESS_STATE_DIR=""
	WEB_EGRESS_SOCKET=""
	WEB_EGRESS_DOCKER_ARGS=()
	[[ "${role}" =~ ^[A-Z][A-Z0-9_]{0,63}$ ]] || role="unknown"
	WEB_EGRESS_START_ROLE="${role}"
	if [ -z "${support_dir}" ] || [ -z "${state_dir}" ] || [ -z "${socket_path}" ] || [ ! -d "${support_dir}" ]; then
		web_egress_skip usage "${role}"
		return 1
	fi
	support_dir="$(cd "${support_dir}" && pwd)" || { web_egress_skip usage "${role}"; return 1; }
	web_egress_proxy="${support_dir}/dependency_registry_proxy.py"
	if [ ! -f "${web_egress_proxy}" ] || [ -L "${web_egress_proxy}" ] || ! grep -qF '"web-broker"' "${web_egress_proxy}"; then
		web_egress_skip proxy_unsupported "${role}"
		return 1
	fi
	web_egress_config_py="${support_dir}/web_egress_config.py"
	if [ ! -f "${web_egress_config_py}" ] || [ -L "${web_egress_config_py}" ]; then
		web_egress_skip config_missing "${role}"
		return 1
	fi
	if [ -L "${state_dir}" ]; then
		web_egress_skip broker_failed "${role}"
		return 1
	fi
	rm -rf -- "${state_dir}"
	if ! mkdir -m 0700 -- "${state_dir}" || ! install -m 0644 "${web_egress_proxy}" "${state_dir}/proxy.py"; then
		web_egress_skip broker_failed "${role}"
		return 1
	fi
	web_egress_support_root="$(dirname -- "${support_dir}")"
	if ! env -i PATH="${PATH}" PYTHONDONTWRITEBYTECODE=1 python3 -I -B "${web_egress_config_py}" build \
		--root "${web_egress_support_root}" --out "${state_dir}/config.json" >&2; then
		web_egress_skip lists_invalid "${role}"
		return 1
	fi
	# The broker refuses an existing socket path.
	rm -f -- "${socket_path}"
	env -i PATH="${PATH}" PYTHONDONTWRITEBYTECODE=1 \
		python3 -I -B "${state_dir}/proxy.py" web-broker "${socket_path}" "${state_dir}/config.json" "${state_dir}/records.jsonl" &
	WEB_EGRESS_BROKER_PID=$!
	local _web_egress_try
	for _web_egress_try in $(seq 1 50); do
		[ -S "${socket_path}" ] && break
		kill -0 "${WEB_EGRESS_BROKER_PID}" 2>/dev/null || break
		sleep 0.1
	done
	if [ ! -S "${socket_path}" ] || ! kill -0 "${WEB_EGRESS_BROKER_PID}" 2>/dev/null; then
		kill "${WEB_EGRESS_BROKER_PID}" 2>/dev/null || true
		wait "${WEB_EGRESS_BROKER_PID}" 2>/dev/null || true
		WEB_EGRESS_BROKER_PID=""
		rm -f -- "${socket_path}"
		web_egress_skip broker_failed "${role}"
		return 1
	fi
	WEB_EGRESS_ACTIVE="true"
	WEB_EGRESS_STATE_DIR="${state_dir}"
	WEB_EGRESS_SOCKET="${socket_path}"
	WEB_EGRESS_RECORDS="${state_dir}/records.jsonl"
	echo "WEB_EGRESS outcome=started role=${role}" >&2
	return 0
}

web_egress_docker_args()
{
	WEB_EGRESS_DOCKER_ARGS=()
	[ "${WEB_EGRESS_ACTIVE}" = "true" ] || return 0
	local web_egress_proxy_url="http://127.0.0.1:${WEB_EGRESS_BRIDGE_PORT}"
	# Read by the sourcing launcher; NO_PROXY is one comma-separated value.
	# shellcheck disable=SC2034,SC2054
	WEB_EGRESS_DOCKER_ARGS=(
		--mount "type=bind,src=${WEB_EGRESS_SOCKET},dst=/web-egress/web.sock"
		--mount "type=bind,src=${WEB_EGRESS_STATE_DIR}/proxy.py,dst=/web-egress/proxy.py,readonly"
		--env WEB_EGRESS_BRIDGE_SOCKET=/web-egress/web.sock
		--env "HTTPS_PROXY=${web_egress_proxy_url}" --env "https_proxy=${web_egress_proxy_url}"
		--env "HTTP_PROXY=${web_egress_proxy_url}" --env "http_proxy=${web_egress_proxy_url}"
		--env NO_PROXY=127.0.0.1,localhost --env no_proxy=127.0.0.1,localhost
	)
	return 0
}

web_egress_collect()
{
	local container="${1:-}" role
	if [ -n "${WEB_EGRESS_BROKER_PID}" ]; then
		kill "${WEB_EGRESS_BROKER_PID}" 2>/dev/null || true
		wait "${WEB_EGRESS_BROKER_PID}" 2>/dev/null || true
		WEB_EGRESS_BROKER_PID=""
	fi
	[ -z "${WEB_EGRESS_SOCKET}" ] || rm -f -- "${WEB_EGRESS_SOCKET}" 2>/dev/null || true
	WEB_EGRESS_SOCKET=""
	WEB_EGRESS_ACTIVE="false"
	if [ -z "${WEB_EGRESS_RECORDS}" ]; then
		return 0
	fi
	role="${WEB_EGRESS_ROLE:-${WEB_EGRESS_START_ROLE:-unknown}}"
	[[ "${role}" =~ ^[A-Z][A-Z0-9_]{0,63}$ ]] || role="unknown"
	local records="${WEB_EGRESS_RECORDS}" count
	WEB_EGRESS_RECORDS=""
	count="$(PYTHONDONTWRITEBYTECODE=1 python3 -I -c '
import json, os, re, sys
records, out_dir, container, role = sys.argv[1:5]
limit = 5 * 1024 * 1024
def env(name):
	return os.environ.get(name, "")[:200]
subject = ""
for name in ("WEB_EGRESS_SUBJECT", "ISSUE_NUMBER", "PR_NUMBER"):
	value = os.environ.get(name, "").strip()
	if re.fullmatch(r"[0-9]{1,10}", value):
		subject = value
		break
tags = {"role": role, "engine": "claude", "repo": env("GITHUB_REPOSITORY"), "run_id": env("GITHUB_RUN_ID"),
	"workflow": env("GITHUB_WORKFLOW"), "job": env("GITHUB_JOB"), "subject": subject}
lines = []
try:
	fd = os.open(records, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
except OSError:
	print(0)
	sys.exit(0)
with os.fdopen(fd, "rb") as handle:
	data = handle.read(limit + 1)[:limit]
for raw in data.splitlines():
	try:
		record = json.loads(raw.decode("utf-8"))
	except (ValueError, UnicodeDecodeError):
		continue
	if not isinstance(record, dict):
		continue
	record.update(tags)
	lines.append(json.dumps(record, sort_keys=True) + "\n")
name = re.sub(r"[^A-Za-z0-9._-]", "_", container)[:100] or "container"
os.makedirs(out_dir, mode=0o700, exist_ok=True)
if os.path.islink(out_dir) or not os.path.isdir(out_dir):
	raise SystemExit("records directory unusable")
out = os.open(os.path.join(out_dir, f"records-{name}.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
written = 0
written_lines = 0
with os.fdopen(out, "w", encoding="utf-8") as handle:
	for line in lines:
		if written + len(line.encode("utf-8")) > limit:
			break
		handle.write(line)
		written += len(line.encode("utf-8"))
		written_lines += 1
print(written_lines)
' "${records}" "${RUNNER_TEMP:-/tmp}/web-egress" "${container}" "${role}")" || {
		echo "::warning::WEB_EGRESS records could not be collected role=${role}" >&2
		return 0
	}
	echo "WEB_EGRESS outcome=collected records=${count:-0} role=${role}" >&2
	return 0
}
