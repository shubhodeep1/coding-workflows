#!/usr/bin/env bash
# codex_isolated_exec.sh — run one Codex agent in a credential-free,
# network-isolated container.
#
# Every Codex agent that reads untrusted text (issue bodies, comments, PR
# diffs, CI and workflow logs) runs through this helper. The agent process
# never holds GH_TOKEN / GITHUB_TOKEN / GH_PAT, the OpenRouter key, the
# Telegram secrets, the host checkout's .git (whose config carries the
# GH_PAT remote URL and checkout extraheader), HOME, or the runner's
# file-command files. Model traffic leaves the container only through
# scripts/clarify_openrouter_broker.py: a host-side broker on a Unix socket
# holds the key and forwards one fixed path, for one model, to OpenRouter.
# This generalises scripts/clarify_isolated_run.sh (clarify) and
# scripts/review_untrusted_sandbox.sh (review editor).
#
# Usage:
#   codex_isolated_exec.sh prepare --workdir DIR [--deps]
#       Workspace mode only. Create a persistent sandbox root for a job that
#       runs several agent attempts on DIR, and print its path. With
#       --deps, install third-party dependencies from filtered manifests in
#       a credential-free, network-isolated container through the allowlisted
#       registry proxy. Source installation runs separately without network
#       access. Dependency output stays in the sandbox and is never copied back.
#   codex_isolated_exec.sh run --mode read-only|workspace [--root DIR]
#                              [--workdir DIR] [--include PATH]...
#                              [--codex-home DIR] [--reasoning LEVEL]
#                              [--web-search live|disabled] -- CODEX_ARGS...
#       Run `codex CODEX_ARGS...` in the container. stdin is the prompt,
#       stdout/stderr are Codex's own. The exit status is Codex's.
#       read-only: the agent sees a read-only copy of DIR's tracked files.
#       workspace: the agent edits a disposable copy of DIR; every changed
#                  regular file is copied back afterwards (also after a
#                  failed or interrupted attempt, as an edit made on the
#                  host would have survived), new symlinks and special files
#                  are refused (scripts/codex_isolated_workspace.py).
#       --workdir   defaults to $PWD; mounted at the same absolute path.
#       --include   a trusted runtime file/directory the prompt names,
#                   copied and mounted read-only at the same absolute path.
#       --codex-home a host directory kept across attempts as the agent's
#                   CODEX_HOME (codex_thread_reuse.sh session resume).
#       --reasoning / --web-search default to the values the step's own
#                   config.toml (written by write_codex_config.sh) holds.
#   codex_isolated_exec.sh run --engine claude --mode read-only|workspace
#                              --claude-token-file FILE --claude-models LIST
#                              --claude-cli-version X.Y.Z
#                              --claude-settings FILE --claude-guard-hook FILE
#                              --claude-instructions FILE [--claude-home DIR]
#                              [--hide-claude-md] [--claude-web-search]
#                              [--claude-web-fetch]
#                              [--workdir DIR]
#                              [--include PATH]... -- CLAUDE_ARGS...
#       The Claude engine (scripts/ai_engine.sh claude_run): runs
#       `claude CLAUDE_ARGS...` in the same container, with the pinned Claude
#       Code CLI added to the image. scripts/claude_anthropic_relay.py runs
#       as the host broker: it alone reads the account's OAuth token from
#       --claude-token-file (never mounted, never in the environment) and
#       forwards only the --claude-models to api.anthropic.com. The settings,
#       guard hook and instructions are copied to /support/settings.json,
#       /support/guard.py and /support/instructions.md, the paths
#       CLAUDE_ARGS name. --claude-home is kept across runs as the CLI's
#       ~/.claude (session resume). --hide-claude-md keeps the top-level
#       CLAUDE.md out of the copy and out of the write-back.
#       --claude-web-search starts the broker with --allow-web-search, so the
#       provider's web search tool (the CLI's WebSearch) passes the relay;
#       the container keeps --network none either way.
#       --claude-web-fetch (Refs #10805, P2) starts the web-broker of
#       dependency_registry_proxy.py through web_egress_launch.sh on
#       ${root}/socket/web.sock and mounts it; the container's bridge on
#       127.0.0.1:3129 is the CLI's HTTPS_PROXY, so WebFetch reaches only
#       allowlisted hosts. When the broker cannot start the run logs
#       `WEB_EGRESS outcome=skipped` and goes on without WebFetch (removed
#       from --tools and denied in the settings).
#       Exit 75: isolation unavailable (no Docker or python3, image build
#       failed); the caller falls back to codex (plan D1). Exit 73: the relay
#       did not start for this account. Otherwise the CLI's exit status.
#       CODEX_ISOLATED_IMAGE_BUILD_ATTEMPTS (default 1, capped at 5) retries
#       the sandbox image build only, waiting
#       CODEX_ISOLATED_IMAGE_BUILD_RETRY_SLEEP_SECS (default 15) times the
#       attempt number between tries; no other failure is retried.
#       CODEX_ISOLATED_GIT_BASE_REF (default empty) names a ref or commit in
#       the work directory's repository; the sandbox git then also has its
#       filtered tree as branch `isolated-base`, the parent of HEAD.
#       CODEX_ISOLATED_DOTFILE_SCOPE_FILE (default empty: no exception) names
#       a host file listing the run's files_touched scope, and
#       CODEX_PROJECT_DOTFILE_WRITE_ENABLED (default `true`) switches the
#       exception on (#10863): an exact in-scope `.npmrc` enters the workspace
#       copy and is written back only while its content passes the
#       deny-by-default check in codex_isolated_workspace.py. Both are read
#       on the host only and never passed into the container.
#       CODEX_ISOLATED_STATIC_CONTEXT_FILES (default empty; issue #8262) is a
#       newline-separated list of trusted host files, each named
#       agents_canonical.md or agents.rendered.md, copied for every run to
#       /support/static-context/<name> inside the read-only /support mount,
#       so an indexed static prompt can point the model at them. It is read on
#       the host only and never passed into the container; a symlink, a
#       non-regular file, another name or a repeated name fails the run.
#       SANDBOX_SOLC_VERSIONS (default empty: off) opts the image into
#       Solidity compilers: up to 5 comma- or space-separated versions, each
#       matching ^0\.[0-9]{1,2}\.[0-9]{1,3}$. Each is installed at image build
#       time from binaries.soliditylang.org, its sha256 checked against the
#       official linux-amd64/list.json (a failure logs the installer outcome,
#       warns solc_install_failed and builds the image once more without solc), as
#       /usr/local/bin/solc-<version> (/usr/local/bin/solc = the first one)
#       and in a Hardhat compilers-v2 cache that the container links into
#       $HOME/.cache at start. An invalid value, or a runner that is not
#       x86_64 (reason=unsupported_arch), warns and builds without solc.
#       Empty, invalid or skipped, the image context and build args are
#       unchanged, so the prebuilt image hashes are too. Read by run,
#       prepare, image and image-context.
#       Lockfile regeneration (issue #10862): a workspace `run` on a
#       persistent root that `prepare --deps` created runs a post-agent
#       lockfile phase before the write-back. For every Node project whose
#       package.json the agent changed and whose existing lockfile the
#       grant covers, only that package.json and lockfile (never .npmrc,
#       .yarnrc* or source) are staged into one
#       --network none container (an in-project `file:` folder of an npm
#       project, a plain relative path such as file:packages/x, at most 16,
#       contributes only its package.json; the hand-off points the
#       node_modules links at the work copy's folders, issue #12515) that
#       reaches the registry only through
#       dependency_registry_proxy.py and runs the package manager with
#       --ignore-scripts (npm install --package-lock-only, then npm ci;
#       pnpm --lockfile-only, then --frozen-lockfile; classic yarn install).
#       The pnpm and yarn calls start npx from an empty folder and name the
#       project with --dir / --cwd, so npm never reads the project's
#       package.json (its `overrides` stopped pnpm with EOVERRIDE, #12234).
#       The validated lockfile replaces the work copy's, and the refreshed
#       node_modules becomes a prep root that is never copied back.
#       CODEX_LOCKFILE_REGEN_ENABLED (default true; `false` turns the phase
#       off), CODEX_LOCKFILE_REGEN_GRANT_FILE (default empty: no project is
#       granted, so each is reported no_grant: skipped when its dependency
#       fields are unchanged, failed otherwise; one allowlist entry per line,
#       matched by files_touched_scope_guard.py --strict-allowlist) and
#       CODEX_LOCKFILE_REGEN_TIMEOUT_SECS (default 600, clamped to 60-900).
#       A granted project that could not be regenerated (resolver, frozen
#       install, project_limit, timeout, interrupt, or a project the plan
#       skips: workspaces, link:, portal:, ../, absolute, tarball and
#       Yarn/pnpm file: specs, Yarn Berry, path_unsupported, unless its
#       dependency fields are unchanged) is reported failed; an invalid
#       manifest stays skipped for syntax repair. An ungranted changed
#       project (no_grant, not_in_grant) whose dependency fields changed is
#       reported `outcome=failed reason=no_grant|not_in_grant ... lock=<path>`
#       (issue #12220), so the caller stops with BLOCKED instead of committing
#       a stale lockfile; a dependency-neutral change stays skipped. The
#       implement step takes the grant from the issue's files_touched block,
#       or, without one, from the trusted approved plan's exact lockfiles.
#       The exact lockfiles written
#       back are appended to ${root}/lockfile-regen-handed-back.txt and the
#       exact failed project paths to ${root}/lockfile-regen-failed-projects.txt
#       (the implement and repair steps empty both after reading).
#       One `CODEX_ISOLATION lockfile_regen project=<dir> outcome=<ok|failed|
#       skipped> reason=<token> refresh=<ok|failed|skipped|none>[ code=E...]`
#       line per project is appended to ${root}/lockfile-regen.log, never to
#       stderr (callers classify the agent's last stderr lines); raw resolver
#       output stays in ${root}/lockfile-regen-container.log.
#   codex_isolated_exec.sh cleanup --root DIR
#   codex_isolated_exec.sh image
#       Build (or pull) the codex sandbox image and print its reference, with
#       no other side effect. The pre-push affected-test gate
#       (scripts/implement_step_prepush_test_gate.sh) runs its tests in it.
#   codex_isolated_exec.sh image-context [--engine claude] --out DIR
#       Write the generated image build context (the Dockerfile only) into
#       the empty directory DIR, so .github/workflows/publish-sandbox-images.yml
#       prebuilds exactly what build_image builds.
#
# Support files are read from this script's own directory, never from the
# working directory: callers run the helper from a trusted copy that no
# agent can write (CLAUDE.md answer Q9 A).
#
# Fails closed: a missing Docker, image build, broker or snapshot failure
# exits 1 with `::error::CODEX_ISOLATION ...`; Codex never falls back to
# running on the host. There is no switch that turns isolation off.
#
# Stable log prefix: CODEX_ISOLATION.
#
# supports: CODEX_ISOLATED_STATIC_CONTEXT_FILES
# supports: CODEX_LOCKFILE_REGEN_ENABLED
# supports: CODEX_LOCKFILE_REGEN_GRANT_FILE
# supports: CODEX_LOCKFILE_REGEN_TIMEOUT_SECS

set -euo pipefail

support_dir="$(cd "$(dirname "$(realpath "${BASH_SOURCE[0]}")")" && pwd)"
action="${1:-}"
[ "$#" -gt 0 ] && shift

fail()
{
	echo "::error::CODEX_ISOLATION $*" >&2
	exit 1
}

case "${action}" in
	prepare|run|cleanup|image-context|image) ;;
	*) echo "usage: codex_isolated_exec.sh prepare|run|cleanup|image-context|image ..." >&2; exit 2 ;;
esac

mode=""
engine="codex"
root=""
workdir=""
codex_home=""
reasoning=""
web_search=""
want_deps="false"
claude_token_file=""
claude_models=""
claude_cli_version=""
claude_settings=""
claude_guard_hook=""
claude_instructions=""
claude_home=""
hide_claude_md="false"
claude_web_search="false"
claude_web_fetch="false"
web_egress_sourced="false"
image_context_out=""
includes=()
codex_args=()
while [ "$#" -gt 0 ]; do
	case "$1" in
		--mode) mode="${2:-}"; shift 2 ;;
		--root) root="${2:-}"; shift 2 ;;
		--workdir) workdir="${2:-}"; shift 2 ;;
		--include) includes+=("${2:-}"); shift 2 ;;
		--codex-home) codex_home="${2:-}"; shift 2 ;;
		--reasoning) reasoning="${2:-}"; shift 2 ;;
		--web-search) web_search="${2:-}"; shift 2 ;;
		--deps) want_deps="true"; shift ;;
		--engine) engine="${2:-}"; shift 2 ;;
		--claude-token-file) claude_token_file="${2:-}"; shift 2 ;;
		--claude-models) claude_models="${2:-}"; shift 2 ;;
		--claude-cli-version) claude_cli_version="${2:-}"; shift 2 ;;
		--claude-settings) claude_settings="${2:-}"; shift 2 ;;
		--claude-guard-hook) claude_guard_hook="${2:-}"; shift 2 ;;
		--claude-instructions) claude_instructions="${2:-}"; shift 2 ;;
		--claude-home) claude_home="${2:-}"; shift 2 ;;
		--hide-claude-md) hide_claude_md="true"; shift ;;
		--claude-web-search) claude_web_search="true"; shift ;;
		--claude-web-fetch) claude_web_fetch="true"; shift ;;
		--out) image_context_out="${2:-}"; shift 2 ;;
		--) shift; codex_args=("$@"); break ;;
		*) echo "::error::CODEX_ISOLATION unknown argument: $1" >&2; exit 2 ;;
	esac
done

case "${engine}" in codex|claude) ;; *) echo "::error::CODEX_ISOLATION --engine must be codex or claude" >&2; exit 2 ;; esac
[ "${engine}" = codex ] || [ "${action}" = run ] || [ "${action}" = image-context ] || { echo "::error::CODEX_ISOLATION --engine claude is only valid for run" >&2; exit 2; }
[ "${claude_web_fetch}" = false ] || [ "${engine}" = claude ] || { echo "::error::CODEX_ISOLATION --claude-web-fetch needs --engine claude" >&2; exit 2; }

# SANDBOX_SOLC_VERSIONS (default empty, opt-in): validated here, before any
# use. Only the normalised list (versions joined with `_`, characters [0-9._])
# ever reaches the image build; the raw value is never logged. An invalid
# value warns and the image is built exactly as without the variable.
sandbox_solc_versions_arg=""
sandbox_solc_resolve_versions()
{
	local sandbox_solc_raw="${SANDBOX_SOLC_VERSIONS:-}" sandbox_solc_token sandbox_solc_reason=""
	local -a sandbox_solc_tokens=() sandbox_solc_list=()
	sandbox_solc_raw="${sandbox_solc_raw//,/ }"
	sandbox_solc_raw="${sandbox_solc_raw//$'\n'/ }"
	read -r -a sandbox_solc_tokens <<< "${sandbox_solc_raw}" || true
	if [ "${#sandbox_solc_tokens[@]}" -eq 0 ]; then
		# Separator-only values (e.g. ",,,") are malformed, not unset.
		if [[ "${SANDBOX_SOLC_VERSIONS:-}" =~ [^[:space:]] ]]; then
			echo "::warning::CODEX_ISOLATION solc_versions_invalid reason=format; building the sandbox image without solc" >&2
		fi
		return 0
	fi
	for sandbox_solc_token in "${sandbox_solc_tokens[@]}"; do
		if ! [[ "${sandbox_solc_token}" =~ ^0\.[0-9]{1,2}\.[0-9]{1,3}$ ]]; then
			sandbox_solc_reason="format"
			break
		fi
		case " ${sandbox_solc_list[*]-} " in
			*" ${sandbox_solc_token} "*) ;;
			*) sandbox_solc_list+=("${sandbox_solc_token}") ;;
		esac
	done
	if [ -z "${sandbox_solc_reason}" ] && [ "${#sandbox_solc_list[@]}" -gt 5 ]; then
		sandbox_solc_reason="too_many"
	fi
	if [ -n "${sandbox_solc_reason}" ]; then
		echo "::warning::CODEX_ISOLATION solc_versions_invalid reason=${sandbox_solc_reason}; building the sandbox image without solc" >&2
		return 0
	fi
	# The official static binaries are linux-amd64 only; another runner
	# architecture builds without solc instead of failing every image build.
	if [ "$(uname -m 2>/dev/null)" != "x86_64" ]; then
		echo "::warning::CODEX_ISOLATION solc_versions_invalid reason=unsupported_arch; building the sandbox image without solc" >&2
		return 0
	fi
	sandbox_solc_versions_arg="$(IFS=_; printf '%s' "${sandbox_solc_list[*]}")"
	echo "CODEX_ISOLATION solc_versions count=${#sandbox_solc_list[@]}" >&2
}
case "${action}" in
	image-context|image|prepare|run) sandbox_solc_resolve_versions ;;
esac

# The image is built from a fixed, generated build context: no repository
# file, secret or workflow input reaches `docker build`.
write_image_context()
{
	local context="$1"
	cat > "${context}/Dockerfile" <<'DOCKERFILE' || return 1
# Fixed build context generated by scripts/codex_isolated_exec.sh.
FROM node:22.16.0-bookworm-slim
ARG CODEX_VERSION=v0.171.0
# jq: the pre-push gate runs the repo's shell-script tests in this image, and
# most scripts call jq (without it they fail on every tree).
# python3-yaml, python3-jsonschema: the gate runs the contract tests here;
# many test files import yaml (a few jsonschema) at module level, CI installs
# both (.github/workflows/ci.yml), and without them those files failed to
# collect on both trees and were reported as inherited (issue #10249).
# python3-jinja2: the family and template tests import
# scripts/render_validation_templates.py, which needs jinja2 and otherwise
# fails with "Missing dependency 'jinja2'"; CI pip-installs it (Refs #11632).
# GATE_IMAGE_JINJA2_ENABLED is the documented name of its off switch; the
# package is always installed and nothing reads that name.
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pip python3-venv python3-yaml python3-jsonschema python3-jinja2 git ca-certificates build-essential ripgrep gawk shellcheck jq \
    && rm -rf /var/lib/apt/lists/*
# ruff for the pre-push affected-test gate's static checks (issue #8190).
RUN python3 -m pip install --no-cache-dir --break-system-packages ruff==0.17.2
RUN npm install -g "@openai/codex@${CODEX_VERSION}" \
    "@openai/codex-linux-x64@npm:@openai/codex@${CODEX_VERSION#v}-linux-x64" \
    --no-audit --no-fund
DOCKERFILE
	if [ "${engine}" = claude ]; then
		# The Claude engine adds the pinned CLI; the codex image is unchanged.
		cat >> "${context}/Dockerfile" <<'DOCKERFILE' || return 1
ARG CLAUDE_CLI_VERSION
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CLI_VERSION}" --no-audit --no-fund
DOCKERFILE
	fi
	# Opt-in solc (SANDBOX_SOLC_VERSIONS): only then does the context get the
	# installer and the extra lines, so the default context stays unchanged.
	[ -n "${sandbox_solc_versions_arg}" ] || return 0
	cat > "${context}/solc_install.py" <<'PY' || return 1
"""Install checksum-verified solc binaries into the sandbox image.

Generated by scripts/codex_isolated_exec.sh when SANDBOX_SOLC_VERSIONS is set
and run once at image build time (the agent container has no network). Each
binary's sha256 comes from the official linux-amd64/list.json; a mismatch, an
unknown version or a malformed listing exits 1, which fails this build step;
codex_isolated_exec.sh then logs the outcome, warns solc_install_failed and
builds the image once more without solc.
Nothing is written before every requested version has been verified, and no
downloaded binary is executed here.
"""

import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
import urllib.parse
import urllib.request

LIST_URL = "https://binaries.soliditylang.org/linux-amd64/list.json"
BASE_URL = "https://binaries.soliditylang.org/linux-amd64/"
HARDHAT_DIR = "/opt/solc/hardhat-nodejs/compilers-v2/linux-amd64"
BIN_DIR = "/usr/local/bin"
LIST_LIMIT = 16 * 1024 * 1024
BINARY_LIMIT = 128 * 1024 * 1024
MAX_VERSIONS = 5
VERSION_RE = re.compile(r"0\.[0-9]{1,2}\.[0-9]{1,3}")
SHA256_RE = re.compile(r"0x[0-9a-f]{64}")
SOLC_INSTALL_USER_AGENT = "coding-workflows-solc-install/1"


class InstallError(Exception):
	def __init__(self, version, outcome):
		super().__init__(outcome)
		self.version = version
		self.outcome = outcome


def log(version, outcome):
	print(f"CODEX_ISOLATION solc_install version={version} outcome={outcome}", file=sys.stderr, flush=True)


def machine():
	return os.uname().machine


class AllowedHostRedirect(urllib.request.HTTPRedirectHandler):
	def redirect_request(self, req, fp, code, msg, headers, newurl):
		target = urllib.parse.urlsplit(newurl)
		if target.scheme != "https" or target.hostname != "binaries.soliditylang.org":
			raise ValueError("redirected off binaries.soliditylang.org")
		return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, limit):
	if not url.startswith("https://"):
		raise ValueError("https only")
	# Refuse an off-host redirect before following it; the check below stays.
	# binaries.soliditylang.org (Cloudflare) answers urllib's default
	# "Python-urllib/x.y" User-Agent with 403 error 1010, so send our own.
	request = urllib.request.Request(url, headers={"User-Agent": SOLC_INSTALL_USER_AGENT})
	with urllib.request.build_opener(AllowedHostRedirect).open(request, timeout=60) as response:
		final = urllib.parse.urlsplit(response.geturl())
		if final.scheme != "https" or final.hostname != "binaries.soliditylang.org":
			raise ValueError("redirected off binaries.soliditylang.org")
		data = response.read(limit + 1)
	if len(data) > limit:
		raise ValueError("response too large")
	return data


def parse_versions(arg):
	versions = arg.split("_") if arg else []
	if not versions or len(versions) > MAX_VERSIONS or len(set(versions)) != len(versions):
		raise ValueError("versions rejected")
	for version in versions:
		if not VERSION_RE.fullmatch(version):
			raise ValueError("versions rejected")
	return versions


def is_amd64_elf(data):
	return (len(data) >= 20 and data[:4] == b"\x7fELF" and data[4] == 2 and data[5] == 1
		and int.from_bytes(data[18:20], "little") == 0x3E)


def write_atomic(target, data, mode):
	handle, temp = tempfile.mkstemp(dir=os.path.dirname(target), prefix=".solc-")
	try:
		with os.fdopen(handle, "wb") as out:
			out.write(data)
		os.chmod(temp, mode)
		os.replace(temp, target)
	except BaseException:
		if os.path.lexists(temp):
			os.unlink(temp)
		raise


def link_atomic(source, target):
	temp = target + ".solc-link"
	if os.path.lexists(temp):
		os.unlink(temp)
	os.symlink(source, temp)
	os.replace(temp, target)


def install(versions, list_bytes, fetch_fn):
	try:
		listing = json.loads(list_bytes)
	except ValueError:
		raise InstallError("-", "list_invalid")
	releases = listing.get("releases") if isinstance(listing, dict) else None
	builds = listing.get("builds") if isinstance(listing, dict) else None
	if not isinstance(releases, dict) or not isinstance(builds, list):
		raise InstallError("-", "list_invalid")
	staged = []
	for version in versions:
		path = releases.get(version)
		if not isinstance(path, str):
			raise InstallError(version, "unknown_version")
		if not re.fullmatch(r"solc-linux-amd64-v" + re.escape(version) + r"\+commit\.[0-9a-f]{8}", path):
			raise InstallError(version, "path_rejected")
		entry = next((b for b in builds if isinstance(b, dict) and b.get("path") == path and b.get("version") == version), None)
		expected = entry.get("sha256") if entry else None
		if not isinstance(expected, str) or not SHA256_RE.fullmatch(expected):
			raise InstallError(version, "checksum_missing")
		data = fetch_fn(BASE_URL + path, BINARY_LIMIT)
		if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), expected[2:]):
			raise InstallError(version, "checksum_mismatch")
		if not is_amd64_elf(data):
			raise InstallError(version, "not_amd64_elf")
		staged.append((version, path, data))
	current = "-"
	try:
		os.makedirs(HARDHAT_DIR, mode=0o755, exist_ok=True)
		os.chmod(HARDHAT_DIR, 0o755)
		os.makedirs(BIN_DIR, mode=0o755, exist_ok=True)
		for version, path, data in staged:
			current = version
			write_atomic(os.path.join(HARDHAT_DIR, path), data, 0o755)
		current = "-"
		write_atomic(os.path.join(HARDHAT_DIR, "list.json"), list_bytes, 0o644)
		for index, (version, path, _data) in enumerate(staged):
			current = version
			binary = os.path.join(HARDHAT_DIR, path)
			link_atomic(binary, os.path.join(BIN_DIR, "solc-" + version))
			if index == 0:
				link_atomic(binary, os.path.join(BIN_DIR, "solc"))
	except OSError:
		# Name the version whose write or link failed ("-" for the shared steps).
		raise InstallError(current, "write_failed")
	for version, _path, _data in staged:
		log(version, "ok")


def main(argv):
	try:
		versions = parse_versions(argv[1] if len(argv) > 1 else "")
	except ValueError:
		log("-", "versions_rejected")
		return 1
	if machine() != "x86_64":
		print("CODEX_ISOLATION solc_install outcome=fail reason=unsupported_arch", file=sys.stderr, flush=True)
		return 1
	try:
		install(versions, fetch(LIST_URL, LIST_LIMIT), fetch)
	except InstallError as exc:
		log(exc.version, exc.outcome)
		return 1
	except (OSError, ValueError):
		log("-", "fetch_failed")
		return 1
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv))
PY
	cat >> "${context}/Dockerfile" <<'DOCKERFILE' || return 1
ARG SANDBOX_SOLC_VERSIONS
COPY solc_install.py /tmp/solc_install.py
RUN python3 /tmp/solc_install.py "${SANDBOX_SOLC_VERSIONS}" && rm -f /tmp/solc_install.py
DOCKERFILE
}

if [ "${action}" = image-context ]; then
	[ -n "${image_context_out}" ] && [ -d "${image_context_out}" ] && [ -z "$(ls -A -- "${image_context_out}")" ] || { echo "::error::CODEX_ISOLATION image-context needs an empty --out directory" >&2; exit 2; }
	write_image_context "${image_context_out}"
	exit 0
fi

# Hidden top-level paths are filtered by every codex_isolated_workspace.py call.
if [ "${hide_claude_md}" = true ]; then
	export CODEX_ISOLATED_HIDE="CLAUDE.md"
else
	unset CODEX_ISOLATED_HIDE
fi

# Isolation that cannot be set up: the Claude engine reports it as
# unavailable (exit 75; ai_engine.sh then runs codex, plan D1, CLAUDE.md
# answer Q20 A) and never runs on the host either; codex fails hard.
unavailable()
{
	if [ "${engine}" = claude ]; then
		echo "CODEX_ISOLATION unavailable engine=claude reason=$1" >&2
		exit 75
	fi
	fail "$2"
}

sandbox_parent="$(realpath -e -- "${RUNNER_TEMP:-${TMPDIR:-/tmp}}")"

# Paths are passed to `docker run --mount`, which splits on commas, and are
# mounted at the same absolute path inside the container.
valid_path()
{
	[[ "$1" =~ ^/[A-Za-z0-9._@+/-]+$ ]] && [[ "$1" != *,* ]] && [[ "$1" != *"/../"* ]] && [[ "$1" != *"/.." ]]
}

# GitHub App read-token folder (#12484, Refs #12405): scripts/gh_app_read_token.sh
# keeps the token in ${GH_APP_READ_TOKEN_DIR}/token (default folder
# ${RUNNER_TEMP:-/tmp}/gh-app-read). A path that is that folder, sits inside
# it, or contains it never becomes an include, static-context file or home
# mount. Nothing is checked while the folder does not exist; the path is
# never printed.
gh_app_read_dir_guard()
{
	local token_dir candidate
	token_dir="$(realpath -e -- "${GH_APP_READ_TOKEN_DIR:-${RUNNER_TEMP:-/tmp}/gh-app-read}" 2>/dev/null)" || return 0
	[ -n "${token_dir}" ] || return 0
	candidate="$(realpath -m -- "$1" 2>/dev/null)" || candidate="$1"
	case "${candidate%/}/" in "${token_dir%/}/"*) fail "path reaches the App read-token folder" ;; esac
	case "${token_dir%/}/" in "${candidate%/}/"*) fail "path reaches the App read-token folder" ;; esac
	return 0
}
[ -d "${sandbox_parent}" ] && valid_path "${sandbox_parent}" || fail "sandbox parent path rejected: ${sandbox_parent}"

# Only a root this helper created may be reused or removed: a direct child
# of the runner temp directory, named codex-isolated-*, holding the marker.
check_root()
{
	local candidate="$1"
	[ -n "${candidate}" ] || fail "sandbox root missing"
	[[ "$(basename -- "${candidate}")" == codex-isolated-* ]] \
		&& [ "$(dirname -- "$(realpath -e -- "${candidate}" 2>/dev/null || echo /invalid/x)")" = "${sandbox_parent}" ] \
		&& [ -f "${candidate}/.codex-isolated-root" ] && [ ! -L "${candidate}" ] \
		|| fail "sandbox root rejected: ${candidate}"
}

docker_env()
{
	env -i PATH="${PATH}" HOME="${HOME:-/tmp}" docker "$@"
}

remove_root_containers()
{
	local ids
	ids="$(docker_env ps -aq --filter "label=coding-workflows.codex-isolated.root=$1" 2>/dev/null || true)"
	# shellcheck disable=SC2086  # one container id per word
	[ -z "${ids}" ] || docker_env rm -f ${ids} >/dev/null 2>&1 || true
}

if [ "${action}" = cleanup ]; then
	check_root "${root}"
	remove_root_containers "${root}"
	rm -rf -- "${root}"
	echo "CODEX_ISOLATION cleanup root=${root}" >&2
	exit 0
fi

command -v docker >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1 || unavailable docker_missing "Docker and python3 are required; Codex is never run on the host"
if [ "${engine}" = claude ]; then
	required_support=(codex_isolated_workspace.py claude_anthropic_relay.py)
else
	required_support=(codex_isolated_workspace.py clarify_openrouter_broker.py write_codex_config.sh codex_model_catalog.json)
fi
for required in "${required_support[@]}"; do
	[ -f "${support_dir}/${required}" ] && [ ! -L "${support_dir}/${required}" ] || unavailable support_missing "support file missing next to the helper: ${required}"
done
# Resolve the interpreter once, as an absolute path: the broker starts with
# an empty environment, where a PATH-relative wrapper could not find it.
python_bin="$(python3 -c 'import sys; print(sys.executable)' 2>/dev/null)" || python_bin=""
[[ "${python_bin}" == /* ]] && [ -x "${python_bin}" ] || fail "could not resolve the python3 interpreter"
workspace_py()
{
	PYTHONDONTWRITEBYTECODE=1 "${python_bin}" "${support_dir}/codex_isolated_workspace.py" "$@"
}

workdir="$(realpath -e -- "${workdir:-${PWD}}" 2>/dev/null)" || fail "workdir does not exist"
[ -d "${workdir}" ] && valid_path "${workdir}" || fail "workdir path rejected: ${workdir}"
case "${workdir}" in
	/|/home/agent|/home/agent/*|/socket|/socket/*|/support|/support/*|/codex-deps|/codex-deps/*|/opt/codex-venv|/opt/codex-venv/*|/proc|/proc/*|/sys|/sys/*|/dev|/dev/*|/etc|/etc/*|/usr|/usr/*)
		fail "workdir collides with a container path: ${workdir}" ;;
esac

new_root()
{
	local created
	created="$(mktemp -d "${sandbox_parent}/codex-isolated-XXXXXXXX")"
	chmod 0700 "${created}"
	: > "${created}/.codex-isolated-root"
	mkdir -m 0700 "${created}/socket" "${created}/home"
	mkdir -m 0755 "${created}/work" "${created}/venv" "${created}/support" "${created}/include"
	printf '%s\n' "${created}"
}

# Pull the prebuilt image of this context, or build it locally
# (scripts/sandbox_image.sh); without the helper, build locally as before.
# CODEX_ISOLATED_IMAGE_BUILD_ATTEMPTS (default 1, at most 5) retries only
# this build; implement's two `prepare` calls set it inline (#7196). The
# sleep before attempt n+1 is CODEX_ISOLATED_IMAGE_BUILD_RETRY_SLEEP_SECS
# (default 15) times n. Every other isolation failure is never retried.
# build_image_once BUILD_ARGS...: one build attempt from a fresh generated
# context. Prints the image id and returns 0, or returns 1 after printing the
# tail of the build error output (and, when solc is opted in, the installer's
# `CODEX_ISOLATION solc_install ...` outcome lines extracted from all of it).
build_image_once()
{
	local context image
	context="$(mktemp -d)" || return 1
	# errexit is off in this `if`-tested call: never build a partial context.
	write_image_context "${context}" || { rm -rf -- "${context}"; return 1; }
	if [ -f "${support_dir}/sandbox_image.sh" ] && [ ! -L "${support_dir}/sandbox_image.sh" ]; then
		image="$(env -i PATH="${PATH}" HOME="${HOME:-/tmp}" SANDBOX_IMAGE_REGISTRY="${SANDBOX_IMAGE_REGISTRY:-}" SANDBOX_IMAGE_PULL_TIMEOUT_SECS="${SANDBOX_IMAGE_PULL_TIMEOUT_SECS:-}" \
			bash "${support_dir}/sandbox_image.sh" build --family "codex-isolated-${engine}" "$@" "${context}" 2>"${context}.err")" || image=""
		grep '^SANDBOX_IMAGE ' "${context}.err" >&2 || true
	else
		image="$(docker_env build -q "$@" "${context}" 2>"${context}.err")" || image=""
	fi
	if [[ "${image}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
		rm -rf -- "${context}" "${context}.err"
		printf '%s\n' "${image}"
		return 0
	fi
	if [ -n "${sandbox_solc_versions_arg}" ]; then
		# The installer's outcome is printed once, as the extracted copy below.
		tail -n 30 "${context}.err" | grep -v 'CODEX_ISOLATION solc_install' >&2 || true
	else
		tail -n 30 "${context}.err" >&2 || true
	fi
	if [ -n "${sandbox_solc_versions_arg}" ]; then
		# Build output is untrusted: only the strict installer token is copied
		# out (no BuildKit prefix, no leading `::`), once each, in order.
		grep -oE 'CODEX_ISOLATION solc_install( version=(0\.[0-9]{1,2}\.[0-9]{1,3}|-))? outcome=[a-z0-9_]+( reason=[a-z0-9_]+)?' "${context}.err" \
			| awk '!seen[$0]++' >&2 || true
	fi
	rm -rf -- "${context}" "${context}.err"
	return 1
}

build_image()
{
	local version="${CODEX_VERSION:-v0.171.0}" image
	local -a build_args=(--build-arg "CODEX_VERSION=${version}")
	local max_attempts="${CODEX_ISOLATED_IMAGE_BUILD_ATTEMPTS:-1}" sleep_secs="${CODEX_ISOLATED_IMAGE_BUILD_RETRY_SLEEP_SECS:-15}" attempt
	[[ "${version}" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "invalid CODEX_VERSION"
	if ! [[ "${max_attempts}" =~ ^[1-9][0-9]{0,2}$ ]]; then
		echo "::warning::CODEX_ISOLATION image_build invalid_attempts; using 1" >&2
		max_attempts=1
	fi
	[ "${max_attempts}" -le 5 ] || max_attempts=5
	[[ "${sleep_secs}" =~ ^[0-9]{1,4}$ ]] || sleep_secs=15
	if [ "${engine}" = claude ]; then
		build_args+=(--build-arg "CLAUDE_CLI_VERSION=${claude_cli_version}")
	fi
	if [ -n "${sandbox_solc_versions_arg}" ]; then
		build_args+=(--build-arg "SANDBOX_SOLC_VERSIONS=${sandbox_solc_versions_arg}")
	fi
	for ((attempt = 1; attempt <= max_attempts; attempt++)); do
		if image="$(build_image_once "${build_args[@]}")"; then
			[ "${max_attempts}" -eq 1 ] || echo "CODEX_ISOLATION image_build attempt=${attempt}/${max_attempts} outcome=ok" >&2
			printf '%s\n' "${image}"
			return 0
		fi
		if [ "${attempt}" -lt "${max_attempts}" ]; then
			echo "CODEX_ISOLATION image_build attempt=${attempt}/${max_attempts} outcome=retry" >&2
			command -p sleep "$((sleep_secs * attempt))"
		fi
	done
	[ "${max_attempts}" -eq 1 ] || echo "CODEX_ISOLATION image_build attempt=${max_attempts}/${max_attempts} outcome=fail" >&2
	# Opted-in solc (issue #10801): every attempt with the solc installer failed,
	# so build once more from the default context (byte-identical to the image
	# without SANDBOX_SOLC_VERSIONS, so the prebuilt image can be pulled) and
	# without the solc build arg. Fail only if that build fails too. Neither
	# the raw variable nor the joined list is logged. Clearing the variable is
	# local to the $(build_image) subshell of prepare/run; the `image` action
	# calls build_image directly and exits right after, so nothing reads it.
	if [ -n "${sandbox_solc_versions_arg}" ]; then
		echo "::warning::CODEX_ISOLATION solc_install_failed; building the sandbox image without solc" >&2
		sandbox_solc_versions_arg=""
		build_args=(--build-arg "CODEX_VERSION=${version}")
		if [ "${engine}" = claude ]; then
			build_args+=(--build-arg "CLAUDE_CLI_VERSION=${claude_cli_version}")
		fi
		if image="$(build_image_once "${build_args[@]}")"; then
			printf '%s\n' "${image}"
			return 0
		fi
	fi
	unavailable image_build_failed "sandbox image build failed"
}

cpu_limit()
{
	local want="$1" have
	have="$(nproc 2>/dev/null || echo 1)"
	[ "${have}" -lt "${want}" ] && want="${have}"
	printf '%s\n' "${want}"
}

if [ "${action}" = image ]; then
	build_image
	exit 0
fi

# Registry proxy broker shared by the prepare dependency phase and the
# post-agent lockfile phase (issue #10862). Holds no credential; the
# container reaches it only through ${root}/socket/registry.sock.
# deps_broker_start: 0 when the socket is up, 2 when the proxy support file
# is missing, 1 when the broker did not come up (already stopped).
deps_broker_pid=""
deps_broker_start()
{
	if [ ! -f "${support_dir}/dependency_registry_proxy.py" ] || [ -L "${support_dir}/dependency_registry_proxy.py" ]; then
		return 2
	fi
	install -m 0644 "${support_dir}/dependency_registry_proxy.py" "${root}/support/dependency_registry_proxy.py" || return 1
	env -i PATH="${PATH}" PYTHONDONTWRITEBYTECODE=1 "${python_bin}" "${root}/support/dependency_registry_proxy.py" broker "${root}/socket/registry.sock" "${DEPENDENCY_PROXY_ALLOWED_HOSTS:-}" &
	deps_broker_pid=$!
	for _ in $(seq 1 50); do
		[ -S "${root}/socket/registry.sock" ] && break
		kill -0 "${deps_broker_pid}" 2>/dev/null || break
		command -p sleep 0.1
	done
	if [ ! -S "${root}/socket/registry.sock" ]; then
		deps_broker_stop
		return 1
	fi
	return 0
}
deps_broker_stop()
{
	if [ -n "${deps_broker_pid}" ]; then
		kill "${deps_broker_pid}" 2>/dev/null || true
		wait "${deps_broker_pid}" 2>/dev/null || true
		deps_broker_pid=""
	fi
	rm -f -- "${root}/socket/registry.sock"
}

if [ "${action}" = prepare ]; then
	root="$(new_root)"
	stop_deps_broker()
	{
		deps_broker_stop
	}
	trap 'stop_deps_broker; remove_root_containers "${root}"; rm -rf -- "${root}"' EXIT
	workspace_py snapshot-workspace "${workdir}" "${root}/work" "${root}/manifest.json" || fail "workspace snapshot failed"
	proxy_state="skipped"
	if [ "${want_deps}" = true ]; then
		stage="${root}/deps-stage"
		mkdir -m 0755 "${stage}"
		if workspace_py stage-deps "${root}/work" "${stage}"; then
			# The install container can write the stage, so the hand-off reads
			# this host-side copy of the nested project list, taken first.
			if [ -f "${stage}/.codex-deps/nested.json" ] && [ ! -L "${stage}/.codex-deps/nested.json" ]; then
				cp -- "${stage}/.codex-deps/nested.json" "${root}/nested-deps.json"
			fi
			deps_broker_rc=0
			deps_broker_start || deps_broker_rc=$?
			case "${deps_broker_rc}" in
				0) proxy_state="on" ;;
				2) echo "::warning::CODEX_ISOLATION deps_skipped reason=proxy_support_missing" >&2 ;;
				*) echo "::warning::CODEX_ISOLATION deps_skipped reason=proxy_unavailable" >&2 ;;
			esac
		else
			echo "::warning::CODEX_ISOLATION dependency staging failed; the agent runs without preinstalled dependencies." >&2
		fi
		if [ "${proxy_state}" = on ]; then
			image="$(build_image)"
			# Only filtered manifests, the restricted proxy and the venv enter
			# this network-isolated container, never the source tree.
			timeout --signal=TERM --kill-after=10s 900s env -i PATH="${PATH}" HOME="${HOME:-/tmp}" docker run --rm --init \
				--name "codex-isolated-deps-$$" --label "coding-workflows.codex-isolated.root=${root}" \
				--user "$(id -u):$(id -g)" --network none --cap-drop ALL --security-opt no-new-privileges \
				--pids-limit 512 --memory 6g --cpus "$(cpu_limit 4)" \
				--mount "type=bind,src=${stage},dst=/codex-deps" \
				--mount "type=bind,src=${root}/venv,dst=/opt/codex-venv" \
				--mount "type=bind,src=${root}/socket,dst=/socket" \
				--mount "type=bind,src=${root}/support/dependency_registry_proxy.py,dst=/support/dependency_registry_proxy.py,readonly" \
				--env HTTPS_PROXY=http://127.0.0.1:3128 --env https_proxy=http://127.0.0.1:3128 \
				--env HTTP_PROXY=http://127.0.0.1:3128 --env http_proxy=http://127.0.0.1:3128 \
				--env npm_config_https_proxy=http://127.0.0.1:3128 --env npm_config_proxy=http://127.0.0.1:3128 \
				--env YARN_HTTPS_PROXY=http://127.0.0.1:3128 --env YARN_HTTP_PROXY=http://127.0.0.1:3128 \
				--env PIP_PROXY=http://127.0.0.1:3128 --env NO_PROXY= --env no_proxy= \
				--env HOME=/tmp/agent-home --env PYTHONDONTWRITEBYTECODE=1 --workdir /codex-deps "${image}" /bin/bash -c '
					set -u
					python3 /support/dependency_registry_proxy.py bridge /socket/registry.sock 3128 &
					bridge_pid=$!
					trap "kill ${bridge_pid} 2>/dev/null || true" EXIT
					python3 -c "import socket,time; [(time.sleep(.1) if s.connect_ex((\"127.0.0.1\",3128)) else exit(0)) for s in (socket.socket() for _ in range(50))]; exit(1)" \
						|| { echo "::warning::CODEX_ISOLATION dependency proxy bridge unavailable" >&2; exit 0; }
					install_failed=false
					python3 -m venv --system-site-packages /opt/codex-venv || exit 1
					export PATH=/opt/codex-venv/bin:$PATH
					# npx is npm and reads package.json in its working folder: npm
					# overrides there stopped pnpm/yarn with EOVERRIDE before they
					# started (issue #12234). Start npx from an empty folder and name
					# the project with --dir / --cwd; a failed mktemp fails the call.
					npx_cwd="$(mktemp -d /tmp/codex-npx-cwd.XXXXXX 2>/dev/null)" || { echo "dependency phase: npx working folder unavailable"; npx_cwd=""; }
					case "$(cat .codex-deps/node)" in
						present) echo "node_modules already present — skipping the npm install" ;;
						npm-ci) npm ci --ignore-scripts 2>&1 || install_failed=true ;;
						yarn) (cd "${npx_cwd:?}" && npx --yes yarn install --frozen-lockfile --ignore-scripts --cwd /codex-deps 2>&1) || install_failed=true ;;
						pnpm) (cd "${npx_cwd:?}" && npx --yes pnpm install --frozen-lockfile --ignore-scripts --dir /codex-deps 2>&1) || install_failed=true ;;
						npm-install) npm install --ignore-scripts 2>&1 || install_failed=true ;;
					esac
					case "$(cat .codex-deps/python)" in
						requirements) pip install -r .codex-deps/requirements.txt 2>&1 || install_failed=true ;;
						both) pip install -r .codex-deps/requirements.txt -r .codex-deps/build.txt -r .codex-deps/base.txt -r .codex-deps/dev.txt 2>&1 \
							|| { install_failed=true; pip install -r .codex-deps/requirements.txt -r .codex-deps/build.txt -r .codex-deps/base.txt 2>&1 || :; } ;;
						pyproject) pip install -r .codex-deps/build.txt -r .codex-deps/base.txt -r .codex-deps/dev.txt 2>&1 \
							|| { install_failed=true; pip install -r .codex-deps/build.txt -r .codex-deps/base.txt 2>&1 || :; } ;;
					esac
					if [ -f .codex-deps/want-pytest ] && ! python3 -c "import pytest" >/dev/null 2>&1; then
						pip install pytest 2>&1 || true
					fi
					# Subdirectory projects (stage-deps: package.json plus a lockfile
					# only), each installed in its own staged directory, after the root and Python
					# installs so they cannot use up the shared container budget first.
					for nested_dir in .codex-deps/nested/*/; do
						[ -f "${nested_dir}mode" ] || continue
						case "$(cat "${nested_dir}mode")" in
							npm-ci) (cd "${nested_dir}" && npm ci --ignore-scripts 2>&1) || install_failed=true ;;
							yarn) (cd "${npx_cwd:?}" && npx --yes yarn install --frozen-lockfile --ignore-scripts --cwd "/codex-deps/${nested_dir}" 2>&1) || install_failed=true ;;
							pnpm) (cd "${npx_cwd:?}" && npx --yes pnpm install --frozen-lockfile --ignore-scripts --dir "/codex-deps/${nested_dir}" 2>&1) || install_failed=true ;;
						esac
					done
					[ "${install_failed}" = false ] || echo "::warning::Some project dependencies could not be installed in the isolated dependency phase; the agent marks validations it cannot run as UNVERIFIED."
				' >&2 || echo "::warning::CODEX_ISOLATION dependency phase failed; the agent runs without preinstalled dependencies." >&2
			stop_deps_broker
			if [ -d "${stage}/node_modules" ] && [ ! -L "${stage}/node_modules" ] && [ ! -e "${root}/work/node_modules" ] && [ ! -L "${root}/work/node_modules" ]; then
				mv -- "${stage}/node_modules" "${root}/work/node_modules" || echo "::warning::CODEX_ISOLATION node_modules hand-off failed" >&2
			elif [ -e "${stage}/node_modules" ] || [ -L "${stage}/node_modules" ]; then
				echo "::warning::CODEX_ISOLATION node_modules hand-off skipped" >&2
			fi
			if [ -f "${root}/nested-deps.json" ]; then
				workspace_py handoff-nested-deps "${stage}" "${root}/work" "${root}/nested-deps.json" \
					|| echo "::warning::CODEX_ISOLATION nested node_modules hand-off failed" >&2
				rm -f -- "${root}/nested-deps.json"
			fi
			if [ -f "${stage}/.codex-deps/source-install" ]; then
				# Editable builds may write into the disposable copy. prep-finalize
				# restores snapshotted files and quarantines new build output before
				# the agent runs; nothing from this step is transferred to the host.
				timeout --signal=TERM --kill-after=10s 600s env -i PATH="${PATH}" HOME="${HOME:-/tmp}" docker run --rm --init \
					--name "codex-isolated-deps-offline-$$" --label "coding-workflows.codex-isolated.root=${root}" \
					--user "$(id -u):$(id -g)" --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
					--pids-limit 512 --memory 6g --cpus "$(cpu_limit 4)" --tmpfs /tmp:rw,nosuid,nodev,exec,size=2g \
					--mount "type=bind,src=${root}/work,dst=${workdir}" \
					--mount "type=bind,src=${root}/venv,dst=/opt/codex-venv" \
					--env HOME=/tmp/agent-home --env PYTHONDONTWRITEBYTECODE=1 --workdir "${workdir}" "${image}" /bin/bash -c '
						export PATH=/opt/codex-venv/bin:$PATH
						pip install --no-deps --no-build-isolation --no-index -e .
					' >&2 || echo "::warning::CODEX_ISOLATION offline source install failed; the agent marks validations it cannot run as UNVERIFIED." >&2
			fi
		fi
		rm -rf -- "${stage}"
		workspace_py prep-finalize "${workdir}" "${root}/work" "${root}/manifest.json" || fail "dependency phase output rejected"
		# Host-only marker outside work/: this root may run the post-agent
		# lockfile phase (issue #10862).
		: > "${root}/deps-prepared"
	fi
	trap - EXIT
	echo "CODEX_ISOLATION prepare root=${root} workdir=${workdir} deps=${want_deps} proxy=${proxy_state}" >&2
	printf '%s\n' "${root}"
	exit 0
fi

# ---- run ----
case "${mode}" in read-only|workspace) ;; *) fail "--mode must be read-only or workspace" ;; esac
[ "${#codex_args[@]}" -gt 0 ] || fail "${engine} arguments missing"
[ "${engine}" = claude ] || [ -n "${OPENROUTER_API_KEY:-}" ] || fail "OPENROUTER_API_KEY is required by the host-side broker"
model=""
for ((i = 0; i < ${#codex_args[@]}; i++)); do
	if [ "${codex_args[$i]}" = "--model" ] && [ $((i + 1)) -lt "${#codex_args[@]}" ]; then
		model="${codex_args[$((i + 1))]}"
	elif [[ "${codex_args[$i]}" == --model=* ]]; then
		model="${codex_args[$i]#--model=}"
	fi
done
[[ "${model}" =~ ^[a-zA-Z0-9/_.:-]+$ ]] || fail "${engine} arguments must name a valid --model"

# A regular, non-symlink file given by an absolute path; prints its real path.
trusted_file()
{
	local path="$1" label="$2"
	[[ "${path}" == /* ]] && [ -f "${path}" ] && [ ! -L "${path}" ] || fail "${label} must be an existing regular file: ${path}"
	realpath -e -- "${path}"
}
if [ "${engine}" = claude ]; then
	[[ "${claude_cli_version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "invalid --claude-cli-version"
	[[ "${claude_models}" =~ ^claude-[a-z0-9.-]+(,claude-[a-z0-9.-]+)*$ ]] || fail "invalid --claude-models"
	[[ ",${claude_models}," == *",${model},"* ]] || fail "--model must be one of --claude-models"
	# The token file is read only by the host relay: it is never mounted, and
	# its contents never reach an argument or the container environment.
	claude_token_file="$(trusted_file "${claude_token_file}" "--claude-token-file")"
	claude_settings="$(trusted_file "${claude_settings}" "--claude-settings")"
	claude_guard_hook="$(trusted_file "${claude_guard_hook}" "--claude-guard-hook")"
	claude_instructions="$(trusted_file "${claude_instructions}" "--claude-instructions")"
fi

# Reasoning effort and web search follow the step's own config.toml, so the
# isolated run behaves like the host run it replaces.
host_config="${CODEX_HOME:-${HOME:-/root}/.codex}/config.toml"
config_value()
{
	[ -f "${host_config}" ] || return 0
	sed -n "s/^$1 = \"\\([a-z-]*\\)\"\$/\\1/p" "${host_config}" | head -n 1
}
[ -n "${reasoning}" ] || reasoning="$(config_value model_reasoning_effort)"
[ -n "${reasoning}" ] || reasoning="${MODEL_REASONING_EFFORT:-medium}"
[ -n "${web_search}" ] || web_search="$(config_value web_search)"
[ -n "${web_search}" ] || web_search="live"
if [ "${engine}" = codex ]; then
	[[ "${reasoning}" =~ ^(xhigh|high|medium|low|none)$ ]] || fail "invalid reasoning level"
	[[ "${web_search}" =~ ^(live|disabled)$ ]] || fail "invalid web-search value"
fi

ephemeral="false"
if [ -n "${root}" ]; then
	[ "${mode}" = workspace ] || fail "--root is only valid in workspace mode"
	check_root "${root}"
	remove_root_containers "${root}"
else
	root="$(new_root)"
	ephemeral="true"
fi
container="codex-isolated-$$-${RANDOM}"
broker_pid=""
docker_pid=""
interrupted=""
lockfile_regen_container=""
lockfile_regen_active=""
finish()
{
	[ -z "${broker_pid}" ] || { kill "${broker_pid}" 2>/dev/null || true; wait "${broker_pid}" 2>/dev/null || true; }
	docker_env rm -f "${container}" >/dev/null 2>&1 || true
	if [ -n "${lockfile_regen_container}" ]; then
		docker_env rm -f "${lockfile_regen_container}" >/dev/null 2>&1 || true
	fi
	deps_broker_stop
	if [ "${web_egress_sourced}" = true ] && declare -F web_egress_collect >/dev/null; then
		web_egress_collect "${container}" || true
	fi
	rm -f "${root}/socket/provider.sock" "${root}/prompt"
	if [ "${ephemeral}" = true ]; then
		rm -rf -- "${root}"
	fi
}
trap finish EXIT
on_signal()
{
	interrupted="$1"
	if [ -n "${lockfile_regen_active}" ]; then
		# The lockfile phase stops its container and the write-back still runs.
		[ -z "${lockfile_regen_container}" ] || docker_env kill "${lockfile_regen_container}" >/dev/null 2>&1 || true
		return 0
	fi
	if [ -z "${docker_pid}" ]; then
		exit "${interrupted}"
	fi
	docker_env kill "${container}" >/dev/null 2>&1 || true
}
trap 'on_signal 130' INT
trap 'on_signal 143' TERM

cat > "${root}/prompt"
chmod 0600 "${root}/prompt"
[ -s "${root}/prompt" ] || fail "empty prompt"

if [ "${mode}" = workspace ]; then
	workspace_py snapshot-workspace "${workdir}" "${root}/work" "${root}/manifest.json" || fail "workspace snapshot failed"
else
	workspace_py snapshot-readonly "${workdir}" "${root}/work" || fail "read-only snapshot failed"
fi
# CODEX_ISOLATED_GIT_BASE_REF (default empty): a ref or commit in the host
# checkout, normally the default branch the caller fetched. seed-git adds its
# filtered tree as branch `isolated-base` (fun-token-multi-chain#639).
workspace_py seed-git "${workdir}" "${root}/work" "${CODEX_ISOLATED_GIT_BASE_REF:-}" || true

if [ "${engine}" = claude ]; then
	install -m 0644 "${support_dir}/claude_anthropic_relay.py" "${root}/support/claude_anthropic_relay.py"
	install -m 0644 "${claude_settings}" "${root}/support/settings.json"
	install -m 0644 "${claude_guard_hook}" "${root}/support/guard.py"
	install -m 0644 "${claude_instructions}" "${root}/support/instructions.md"
else
	install -m 0644 "${support_dir}/clarify_openrouter_broker.py" "${root}/support/clarify_openrouter_broker.py"
	install -m 0644 "${support_dir}/write_codex_config.sh" "${root}/support/write_codex_config.sh"
	install -m 0644 "${support_dir}/codex_model_catalog.json" "${root}/support/codex_model_catalog.json"
fi

# Trusted static-context files (issue #8262): copied under the read-only
# /support mount at a constant path, never into the work copy. A persistent
# root is reused across attempts, so an earlier copy is removed first.
rm -rf -- "${root}/support/static-context"
static_context_count=0
static_context_seen=" "
while IFS= read -r static_context_src; do
	[ -n "${static_context_src}" ] || continue
	[ ! -L "${static_context_src}" ] && [ -f "${static_context_src}" ] || fail "static context file rejected"
	static_context_src="$(realpath -e -- "${static_context_src}" 2>/dev/null)" || fail "static context file rejected"
	valid_path "${static_context_src}" || fail "static context file rejected"
	gh_app_read_dir_guard "${static_context_src}"
	static_context_name="$(basename -- "${static_context_src}")"
	case "${static_context_name}" in
		agents_canonical.md|agents.rendered.md) ;;
		*) fail "static context file rejected" ;;
	esac
	case "${static_context_seen}" in *" ${static_context_name} "*) fail "static context file rejected" ;; esac
	static_context_seen="${static_context_seen}${static_context_name} "
	workspace_py copy-include "${static_context_src}" "${root}/support/static-context/${static_context_name}" >/dev/null || fail "static context file rejected"
	static_context_count=$((static_context_count + 1))
done <<< "${CODEX_ISOLATED_STATIC_CONTEXT_FILES:-}"
[ "${static_context_count}" -eq 0 ] || echo "CODEX_ISOLATION static_context files=${static_context_count}" >&2

mounts=()
work_mount="type=bind,src=${root}/work,dst=${workdir}"
[ "${mode}" = read-only ] && work_mount="${work_mount},readonly"
mounts+=(--mount "${work_mount}")
mounts+=(--mount "type=bind,src=${root}/socket,dst=/socket,readonly")
mounts+=(--mount "type=bind,src=${root}/support,dst=/support,readonly")
if [ -d "${root}/venv/bin" ]; then
	mounts+=(--mount "type=bind,src=${root}/venv,dst=/opt/codex-venv,readonly")
fi
if [ -n "${codex_home}" ]; then
	mkdir -p "${codex_home}"
	chmod 0700 "${codex_home}"
	codex_home="$(realpath -e -- "${codex_home}")"
	valid_path "${codex_home}" || fail "codex home path rejected"
	gh_app_read_dir_guard "${codex_home}"
	case "${codex_home}" in "${workdir}"|"${workdir}"/*) fail "codex home must be outside the workdir" ;; esac
	mounts+=(--mount "type=bind,src=${codex_home},dst=/home/agent/.codex")
fi
if [ -n "${claude_home}" ]; then
	[ "${engine}" = claude ] || fail "--claude-home needs --engine claude"
	mkdir -p "${claude_home}"
	chmod 0700 "${claude_home}"
	claude_home="$(realpath -e -- "${claude_home}")"
	valid_path "${claude_home}" || fail "claude home path rejected"
	gh_app_read_dir_guard "${claude_home}"
	case "${claude_home}" in "${workdir}"|"${workdir}"/*) fail "claude home must be outside the workdir" ;; esac
	mounts+=(--mount "type=bind,src=${claude_home},dst=/home/agent/.claude")
fi
for include in "${includes[@]}"; do
	[ -n "${include}" ] || continue
	include="$(realpath -e -- "${include}" 2>/dev/null)" || fail "include does not exist"
	valid_path "${include}" || fail "include path rejected: ${include}"
	case "${include}" in
		"${workdir}")
			continue ;;
		"${workdir}"/*)
			# Inside the workdir: a workspace copy already holds it; a
			# read-only snapshot (tracked files only) gets it added.
			[ "${mode}" = read-only ] || continue
			# #12484: refuse with the guard's path-free message before
			# copy-include's refusal would print the folder path below.
			gh_app_read_dir_guard "${include}"
			workspace_py copy-include "${include}" "${root}/work/${include#"${workdir}"/}" || fail "include rejected: ${include}"
			continue ;;
	esac
	# Outside the workdir: mounted on its own, so it must not reach the App
	# read-token folder (#12484). Inside the workdir the snapshot skips it.
	gh_app_read_dir_guard "${include}"
	workspace_py copy-include "${include}" "${root}/include${include}" || fail "include rejected: ${include}"
	mounts+=(--mount "type=bind,src=${root}/include${include},dst=${include},readonly")
done

image="$(build_image)"
rm -f -- "${root}/socket/provider.sock"
if [ "${engine}" = claude ]; then
	relay_extra_args=()
	[ "${claude_web_search}" = true ] && relay_extra_args+=(--allow-web-search)
	env -i PATH="${PATH}" PYTHONDONTWRITEBYTECODE=1 \
		"${python_bin}" "${support_dir}/claude_anthropic_relay.py" broker "${root}/socket/provider.sock" "${claude_token_file}" "${claude_models}" ${relay_extra_args[@]+"${relay_extra_args[@]}"} &
else
	env -i PATH="${PATH}" OPENROUTER_API_KEY="${OPENROUTER_API_KEY}" CLARIFY_MODEL="${model}" PYTHONDONTWRITEBYTECODE=1 \
		"${python_bin}" "${support_dir}/clarify_openrouter_broker.py" broker "${root}/socket/provider.sock" &
fi
broker_pid=$!
relay_unavailable()
{
	if [ "${engine}" = claude ]; then
		echo "CODEX_ISOLATION relay_unavailable engine=claude" >&2
		exit 73
	fi
	fail "$1"
}
for _ in $(seq 1 50); do
	[ -S "${root}/socket/provider.sock" ] && break
	kill -0 "${broker_pid}" 2>/dev/null || relay_unavailable "model broker failed to start"
	command -p sleep 0.1
done
[ -S "${root}/socket/provider.sock" ] || relay_unavailable "model broker unavailable"

# Agent web fetch (Refs #10805, P2; --engine claude only). Any failure keeps
# the run as before this phase: WebFetch leaves --tools and the settings
# deny it (no CLAUDE_DISALLOWED_TOOLS mechanism exists here), and the copied
# instructions say web fetch is unavailable, since claude_run rendered the
# WebFetch note before this start was tried.
web_egress_drop_fetch()
{
	local web_egress_index web_egress_tools
	for ((web_egress_index = 0; web_egress_index < ${#codex_args[@]}; web_egress_index++)); do
		if [ "${codex_args[$web_egress_index]}" = "--tools" ] && [ $((web_egress_index + 1)) -lt "${#codex_args[@]}" ]; then
			web_egress_tools=",${codex_args[$((web_egress_index + 1))]},"
			web_egress_tools="${web_egress_tools//,WebFetch,/,}"
			web_egress_tools="${web_egress_tools#,}"
			codex_args[$((web_egress_index + 1))]="${web_egress_tools%,}"
		fi
	done
	PYTHONDONTWRITEBYTECODE=1 "${python_bin}" -I -c '
import json, sys
path = sys.argv[1]
with open(path, encoding="utf-8") as handle:
	settings = json.load(handle)
permissions = settings.setdefault("permissions", {})
permissions["allow"] = [rule for rule in permissions.get("allow", []) if rule != "WebFetch"]
deny = [rule for rule in permissions.get("deny", []) if isinstance(rule, str)]
if "WebFetch" not in deny:
	deny.append("WebFetch")
permissions["deny"] = deny
with open(path, "w", encoding="utf-8") as handle:
	json.dump(settings, handle, indent=2)
	handle.write("\n")
' "${root}/support/settings.json" || fail "web fetch removal failed"
	printf '\n\nWeb fetch is not available in this run after all: the `WebFetch` tool was removed because the web-broker did not start. Do not try to fetch pages.\n' \
		>> "${root}/support/instructions.md" || fail "web fetch removal failed"
}
web_egress_run_role="${WEB_EGRESS_ROLE:-unknown}"
[[ "${web_egress_run_role}" =~ ^[A-Z][A-Z0-9_]{0,63}$ ]] || web_egress_run_role="unknown"
if [ "${engine}" = claude ] && [ "${claude_web_fetch}" = true ]; then
	web_egress_started=false
	if [ ! -f "${support_dir}/web_egress_launch.sh" ] || [ -L "${support_dir}/web_egress_launch.sh" ]; then
		echo "WEB_EGRESS outcome=skipped reason=launcher_missing role=${web_egress_run_role}" >&2
	else
		# shellcheck source=web_egress_launch.sh
		source "${support_dir}/web_egress_launch.sh"
		web_egress_sourced=true
		if web_egress_start "${web_egress_run_role}" "${support_dir}" "${root}/web-egress" "${root}/socket/web.sock"; then
			web_egress_docker_args
			web_egress_started=true
		fi
	fi
	if [ "${web_egress_started}" != true ]; then
		claude_web_fetch=false
		web_egress_drop_fetch
	fi
fi

if [ "${mode}" = workspace ]; then
	limits=(--pids-limit 1024 --memory 6g --cpus "$(cpu_limit 4)" --tmpfs "/tmp:rw,nosuid,nodev,exec,size=2g")
else
	limits=(--pids-limit 256 --memory 2g --cpus "$(cpu_limit 2)" --tmpfs "/tmp:rw,nosuid,nodev,size=256m")
fi

if [ "${engine}" = claude ]; then
	echo "CODEX_ISOLATION run engine=claude mode=${mode} model=${model} workdir=${workdir} persistent_root=$([ "${ephemeral}" = true ] && echo false || echo true) session_store=$([ -n "${claude_home}" ] && echo true || echo false) hide_claude_md=${hide_claude_md} web_search=${claude_web_search}" >&2
	# The CLI talks to the in-container bridge with a placeholder token; the
	# host relay swaps in the account token and checks the model.
	engine_env=(
		--env HOME=/home/agent --env PYTHONDONTWRITEBYTECODE=1
		--env ANTHROPIC_BASE_URL=http://127.0.0.1:8765
		--env CLAUDE_CODE_OAUTH_TOKEN=isolated-placeholder
		--env CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 --env DISABLE_AUTOUPDATER=1
		--env "CLAUDE_ISOLATED_WORKDIR=${workdir}"
	)
	# The CLI refuses bypassPermissions as root unless it is told it runs in a
	# sandbox. The container runs as the runner's UID, which is root only on
	# runners that run as root; the container is the sandbox either way.
	[ "$(id -u)" -ne 0 ] || engine_env+=(--env IS_SANDBOX=1)
	# Web-broker socket and proxy mounts plus the proxy environment (empty
	# unless web fetch started above); no --network argument is added.
	if [ "${claude_web_fetch}" = true ]; then
		engine_env+=(${WEB_EGRESS_DOCKER_ARGS[@]+"${WEB_EGRESS_DOCKER_ARGS[@]}"})
	fi
	inner_name="claude-isolated"
	# shellcheck disable=SC2016  # expanded inside the container
	inner_script='
		set -euo pipefail
		# Spike S10: the CLI ignores the allow list of an untrusted workspace.
		printf "{\"projects\":{\"%s\":{\"hasTrustDialogAccepted\":true}}}\n" "${CLAUDE_ISOLATED_WORKDIR}" > "${HOME}/.claude.json"
		if [ -d /opt/codex-venv/bin ]; then
			export PATH="/opt/codex-venv/bin:${PATH}"
			printf "export PATH=/opt/codex-venv/bin:\${PATH}\n" > "${HOME}/.bash_profile"
		fi
		python3 /support/claude_anthropic_relay.py bridge /socket/provider.sock &
		bridge_pid=$!
		trap "kill ${bridge_pid} 2>/dev/null || true" EXIT
		python3 -c "import socket,time; [(time.sleep(.1) if s.connect_ex((\"127.0.0.1\",8765)) else exit(0)) for s in (socket.socket() for _ in range(50))]; exit(1)" \
			|| { echo "::error::CODEX_ISOLATION model bridge unavailable" >&2; exit 98; }
		# Agent web fetch (Refs #10805, P2): the web bridge is the HTTPS_PROXY
		# of the CLI.
		if [ -n "${WEB_EGRESS_BRIDGE_SOCKET:-}" ]; then
			python3 /web-egress/proxy.py bridge "${WEB_EGRESS_BRIDGE_SOCKET}" 3129 &
			web_egress_bridge_pid=$!
			trap "kill ${bridge_pid} ${web_egress_bridge_pid} 2>/dev/null || true" EXIT
			# A bridge that does not come up takes WebFetch out of --tools.
			if ! python3 -c "import socket,time; [(time.sleep(.1) if s.connect_ex((\"127.0.0.1\",3129)) else exit(0)) for s in (socket.socket() for _ in range(50))]; exit(1)"; then
				echo "WEB_EGRESS outcome=skipped reason=bridge_unavailable" >&2
				web_egress_next=""
				web_egress_args=()
				for web_egress_arg in "$@"; do
					if [ "${web_egress_next}" = tools ]; then
						web_egress_arg=",${web_egress_arg},"
						web_egress_arg="${web_egress_arg//,WebFetch,/,}"
						web_egress_arg="${web_egress_arg#,}"
						web_egress_arg="${web_egress_arg%,}"
					fi
					web_egress_next=""
					if [ "${web_egress_arg}" = "--tools" ]; then web_egress_next=tools; fi
					web_egress_args+=("${web_egress_arg}")
				done
				set -- "${web_egress_args[@]}"
			fi
		fi
		# Opt-in solc (SANDBOX_SOLC_VERSIONS): HOME is a fresh tmpfs, so link
		# the Hardhat compilers-v2 cache of the image into it (no-op without solc).
		if [ -d /opt/solc/hardhat-nodejs/compilers-v2/linux-amd64 ]; then
			{
				mkdir -p "${HOME}/.cache/hardhat-nodejs/compilers-v2/linux-amd64"
				cp /opt/solc/hardhat-nodejs/compilers-v2/linux-amd64/list.json "${HOME}/.cache/hardhat-nodejs/compilers-v2/linux-amd64/list.json"
				for solc_bin in /opt/solc/hardhat-nodejs/compilers-v2/linux-amd64/solc-linux-amd64-*; do
					[ -e "${solc_bin}" ] || continue
					ln -sf "${solc_bin}" "${HOME}/.cache/hardhat-nodejs/compilers-v2/linux-amd64/"
				done
			} 2>/dev/null || true
		fi
		claude "$@"
	'
else
	echo "CODEX_ISOLATION run mode=${mode} model=${model} reasoning=${reasoning} web_search=${web_search} workdir=${workdir} persistent_root=$([ "${ephemeral}" = true ] && echo false || echo true)" >&2
	engine_env=(
		--env HOME=/home/agent --env CODEX_HOME=/home/agent/.codex --env PYTHONDONTWRITEBYTECODE=1
		--env CODEX_ISOLATED_PROXY_KEY=isolated-placeholder
		--env "CODEX_ISOLATED_MODEL=${model}" --env "CODEX_ISOLATED_REASONING=${reasoning}"
		--env "CODEX_ISOLATED_WEB_SEARCH=${web_search}" --env "CODEX_ISOLATED_WORKDIR=${workdir}"
	)
	inner_name="codex-isolated"
	# shellcheck disable=SC2016  # expanded inside the container
	inner_script='
		set -euo pipefail
		mkdir -p "${CODEX_HOME}"
		bash /support/write_codex_config.sh --model "${CODEX_ISOLATED_MODEL}" --reasoning "${CODEX_ISOLATED_REASONING}" \
			--web-search "${CODEX_ISOLATED_WEB_SEARCH}" --catalog-path /support/codex_model_catalog.json \
			--project-path "${CODEX_ISOLATED_WORKDIR}" --config-path "${CODEX_HOME}/config.toml" --allow-elevation force
		sed -i -e "s#base_url = \"https://openrouter.ai/api/v1\"#base_url = \"http://127.0.0.1:8765/api/v1\"#" \
			-e "s/env_key = \"OPENROUTER_API_KEY\"/env_key = \"CODEX_ISOLATED_PROXY_KEY\"/" "${CODEX_HOME}/config.toml"
		grep -q "^base_url = \"http://127.0.0.1:8765/api/v1\"$" "${CODEX_HOME}/config.toml" || { echo "::error::CODEX_ISOLATION container config rewrite failed" >&2; exit 97; }
		if [ -d /opt/codex-venv/bin ]; then
			export PATH="/opt/codex-venv/bin:${PATH}"
			# Codex runs tool commands in a login shell, which resets PATH
			# from /etc/profile; HOME is a private tmpfs.
			printf "export PATH=/opt/codex-venv/bin:\${PATH}\n" > "${HOME}/.bash_profile"
		fi
		python3 /support/clarify_openrouter_broker.py bridge /socket/provider.sock &
		bridge_pid=$!
		trap "kill ${bridge_pid} 2>/dev/null || true" EXIT
		# Bridge start-up is bounded; model traffic stays on loopback.
		python3 -c "import socket,time; [(time.sleep(.1) if s.connect_ex((\"127.0.0.1\",8765)) else exit(0)) for s in (socket.socket() for _ in range(50))]; exit(1)" \
			|| { echo "::error::CODEX_ISOLATION model bridge unavailable" >&2; exit 98; }
		# Opt-in solc (SANDBOX_SOLC_VERSIONS): HOME is a fresh tmpfs, so link
		# the Hardhat compilers-v2 cache of the image into it (no-op without solc).
		if [ -d /opt/solc/hardhat-nodejs/compilers-v2/linux-amd64 ]; then
			{
				mkdir -p "${HOME}/.cache/hardhat-nodejs/compilers-v2/linux-amd64"
				cp /opt/solc/hardhat-nodejs/compilers-v2/linux-amd64/list.json "${HOME}/.cache/hardhat-nodejs/compilers-v2/linux-amd64/list.json"
				for solc_bin in /opt/solc/hardhat-nodejs/compilers-v2/linux-amd64/solc-linux-amd64-*; do
					[ -e "${solc_bin}" ] || continue
					ln -sf "${solc_bin}" "${HOME}/.cache/hardhat-nodejs/compilers-v2/linux-amd64/"
				done
			} 2>/dev/null || true
		fi
		codex "$@"
	'
fi
# No host checkout, .git, HOME, Docker socket, token or Git remote is
# mounted, and no runner environment variable is passed in.
# GH_APP_READ_TOKEN_DIR and every other GH_APP_READ_* setting stay out for
# the same `env -i` reason; the token folder is never a mount (#12484).
rc=0
env -i PATH="${PATH}" HOME="${HOME:-/tmp}" docker run --rm -i --init \
	--name "${container}" --label "coding-workflows.codex-isolated.root=${root}" \
	--user "$(id -u):$(id -g)" --network none --read-only --cap-drop ALL \
	--security-opt no-new-privileges "${limits[@]}" \
	--tmpfs /home/agent:rw,nosuid,nodev,size=512m,mode=1777 \
	"${mounts[@]}" \
	"${engine_env[@]}" \
	--workdir "${workdir}" "${image}" /bin/bash -c "${inner_script}" "${inner_name}" "${codex_args[@]}" < "${root}/prompt" &
docker_pid=$!
while :; do
	wait "${docker_pid}" && rc=0 || rc=$?
	# A trapped signal interrupts `wait`; keep waiting for the killed client.
	kill -0 "${docker_pid}" 2>/dev/null || break
done
docker_pid=""

# Post-agent lockfile regeneration (issue #10862). Runs only on a persistent
# workspace root prepared with --deps. After an interrupted agent turn only
# the plan and the report run (no grant check, staging or resolver).
# Fail-open: it never changes rc, and on any failure the work copy keeps the
# agent's files and the normal write-back runs. Nothing is written to stderr:
# status lines go to ${root}/lockfile-regen.log, detail to the container log.
lockfile_regen_phase()
{
	local regen_log="${root}/lockfile-regen.log" detail_log="${root}/lockfile-regen-container.log"
	local plan_file="${root}/lockfile-regen-plan.json" granted_file="${root}/lockfile-regen-granted.txt"
	local stage="${root}/lock-stage" candidates grant_file guard lock_path staged container_state="none"
	local timeout_secs="${CODEX_LOCKFILE_REGEN_TIMEOUT_SECS:-600}" regen_pid regen_rc=0 regen_report regen_started=0 regen_broker_rc=0
	# The hand-off appends the exact lockfiles it wrote back and the exact
	# failed project paths to ${root}/lockfile-regen-handed-back.txt and
	# ${root}/lockfile-regen-failed-projects.txt. They are not truncated here:
	# one syntax-repair turn can be a resumed run plus a second, fresh run on
	# this root, and the record of the first must survive the second. The
	# implement and repair steps empty both files when they read them.
	case "${CODEX_LOCKFILE_REGEN_ENABLED:-true}" in false|False|FALSE|0|no|off) return 0 ;; esac
	# An interrupted agent turn still runs the (local) plan: its manifest edit
	# is written back below, so every granted project it changed is reported
	# outcome=failed reason=interrupted and the caller can stop with BLOCKED.
	[ "${mode}" = workspace ] && [ "${ephemeral}" = false ] && [ -f "${root}/deps-prepared" ] || return 0
	# From here a signal only marks the run interrupted (on_signal), so the
	# agent's edits still reach the write-back.
	lockfile_regen_active="true"
	[[ "${timeout_secs}" =~ ^[0-9]{1,4}$ ]] || timeout_secs=600
	[ "${timeout_secs}" -ge 60 ] || timeout_secs=60
	[ "${timeout_secs}" -le 900 ] || timeout_secs=900
	rm -rf -- "${stage}" "${plan_file}" "${granted_file}"
	# ${workdir} is this run's snapshot source (unchanged until the transfer
	# below): the plan compares a skipped project's dependency fields with it.
	candidates="$(workspace_py lockfile-regen-plan "${root}/work" "${root}/manifest.json" "${plan_file}" "${workdir}" 2>>"${detail_log}")" || {
		echo "CODEX_ISOLATION lockfile_regen project=- outcome=failed reason=plan_failed refresh=none" >> "${regen_log}"
		lockfile_regen_active=""
		return 0
	}
	# No changed package.json: silent.
	[ -s "${plan_file}" ] && [ "$(cat "${plan_file}")" != "[]" ] || { rm -f -- "${plan_file}"; lockfile_regen_active=""; return 0; }
	grant_file="${CODEX_LOCKFILE_REGEN_GRANT_FILE:-}"
	guard="${support_dir}/files_touched_scope_guard.py"
	: > "${granted_file}"
	if [ -n "${interrupted}" ]; then
		# Interrupted agent turn: no grant checks, staging or resolver, so the
		# write-back starts inside the caller's kill grace window. The hand-off
		# reports every changed project with a lockfile as failed interrupted.
		container_state="interrupted"
	fi
	[ -n "${interrupted}" ] || while IFS= read -r lock_path; do
		# A signal during the grant checks: stop here and skip staging and
		# the resolver, so the write-back starts inside the kill grace window.
		[ -z "${interrupted}" ] || { container_state="interrupted"; break; }
		[ -n "${lock_path}" ] || continue
		if [ -z "${grant_file}" ] || [ -L "${grant_file}" ] || [ ! -f "${grant_file}" ] || ! grep -q '[^[:space:]]' "${grant_file}" 2>/dev/null \
			|| [ ! -f "${guard}" ] || [ -L "${guard}" ]; then
			printf 'no_grant %s\n' "${lock_path}" >> "${granted_file}"
			continue
		fi
		printf '%s\n' "${lock_path}" > "${root}/lockfile-regen-staged-path.txt"
		# --strict-allowlist: the guard otherwise auto-allows every lockfile.
		if env -i PATH="${PATH}" PYTHONDONTWRITEBYTECODE=1 "${python_bin}" -I -B "${guard}" --allowlist-file "${grant_file}" --strict-allowlist \
			--staged-file "${root}/lockfile-regen-staged-path.txt" >>"${detail_log}" 2>&1; then
			printf 'granted %s\n' "${lock_path}" >> "${granted_file}"
		else
			printf 'not_in_grant %s\n' "${lock_path}" >> "${granted_file}"
		fi
	done <<< "${candidates}"
	rm -f -- "${root}/lockfile-regen-staged-path.txt"
	# A signal during the last guard call: skip staging and the resolver too.
	[ -z "${interrupted}" ] || container_state="interrupted"
	[ "${container_state}" != none ] || mkdir -m 0755 "${stage}" || container_state="stage_failed"
	staged="0"
	if [ "${container_state}" = none ]; then
		staged="$(workspace_py lockfile-regen-stage "${root}/work" "${plan_file}" "${granted_file}" "${stage}" 2>>"${detail_log}")" || { staged="0"; container_state="stage_failed"; }
	fi
	[[ "${staged}" =~ ^[0-9]+$ ]] || { staged="0"; container_state="stage_failed"; }
	if [ "${staged}" -gt 0 ] && [ -n "${interrupted}" ]; then
		container_state="interrupted"
	elif [ "${staged}" -gt 0 ]; then
		# The agent turn is over: stop the credential-backed model broker and
		# remove provider.sock before any registry code runs, so the resolver
		# can never reach the model relay (only registry.sock is mounted too).
		if [ -n "${broker_pid}" ]; then
			kill "${broker_pid}" 2>/dev/null || true
			wait "${broker_pid}" 2>/dev/null || true
			broker_pid=""
		fi
		rm -f -- "${root}/socket/provider.sock"
		deps_broker_start 2>>"${detail_log}" || regen_broker_rc=$?
		if [ "${regen_broker_rc}" -eq 2 ]; then
			container_state="proxy_support_missing"
		elif [ "${regen_broker_rc}" -ne 0 ]; then
			container_state="proxy_unavailable"
		elif [ -n "${interrupted}" ]; then
			# A signal during broker startup: never launch the resolver.
			container_state="interrupted"
			deps_broker_stop
		else
			lockfile_regen_container="codex-isolated-lockfile-$$"
			regen_started="${SECONDS}"
			# Only the stage, the registry proxy socket and the proxy itself are
			# mounted: no work copy, venv, include, codex home, provider socket
			# or .npmrc.
			# shellcheck disable=SC2016  # expanded inside the container
			timeout --signal=TERM --kill-after=10s "${timeout_secs}s" env -i PATH="${PATH}" HOME="${HOME:-/tmp}" docker run --rm --init \
				--name "${lockfile_regen_container}" --label "coding-workflows.codex-isolated.root=${root}" \
				--user "$(id -u):$(id -g)" --network none --cap-drop ALL --security-opt no-new-privileges \
				--pids-limit 512 --memory 6g --cpus "$(cpu_limit 4)" \
				--mount "type=bind,src=${stage},dst=/codex-lock" \
				--mount "type=bind,src=${root}/socket/registry.sock,dst=/socket/registry.sock" \
				--mount "type=bind,src=${root}/support/dependency_registry_proxy.py,dst=/support/dependency_registry_proxy.py,readonly" \
				--env HTTPS_PROXY=http://127.0.0.1:3128 --env https_proxy=http://127.0.0.1:3128 \
				--env HTTP_PROXY=http://127.0.0.1:3128 --env http_proxy=http://127.0.0.1:3128 \
				--env npm_config_https_proxy=http://127.0.0.1:3128 --env npm_config_proxy=http://127.0.0.1:3128 \
				--env YARN_HTTPS_PROXY=http://127.0.0.1:3128 --env YARN_HTTP_PROXY=http://127.0.0.1:3128 \
				--env NO_PROXY= --env no_proxy= --env npm_config_ignore_scripts=true \
				--env HOME=/tmp/agent-home --env PYTHONDONTWRITEBYTECODE=1 --workdir /codex-lock "${image}" /bin/bash -c '
					set -u
					python3 /support/dependency_registry_proxy.py bridge /socket/registry.sock 3128 &
					bridge_pid=$!
					trap "kill ${bridge_pid} 2>/dev/null || true" EXIT
					python3 -c "import socket,time; [(time.sleep(.1) if s.connect_ex((\"127.0.0.1\",3128)) else exit(0)) for s in (socket.socket() for _ in range(50))]; exit(1)" \
						|| { echo "lockfile regen: proxy bridge unavailable"; exit 0; }
					# npx is npm and reads package.json in its working folder: npm
					# overrides there stopped pnpm with EOVERRIDE before it started
					# (issue #12234). The pnpm and yarn calls start npx from this
					# empty folder and name the project with --dir / --cwd; a failed
					# mktemp fails the project instead of running in the project.
					npx_cwd="$(mktemp -d /tmp/codex-npx-cwd.XXXXXX 2>/dev/null)" || { echo "lockfile regen: npx working folder unavailable"; npx_cwd=""; }
					for project_dir in /codex-lock/.codex-lock/*/; do
						[ -f "${project_dir}mode" ] || continue
						regen_status=resolved
						case "$(cat "${project_dir}mode")" in
							npm)
								(cd "${project_dir}" && npm install --package-lock-only --ignore-scripts --no-audit --no-fund) > "${project_dir}resolve.log" 2>&1 || regen_status=resolve_failed
								if [ "${regen_status}" = resolved ]; then
									(cd "${project_dir}" && npm ci --ignore-scripts --no-audit --no-fund) >> "${project_dir}resolve.log" 2>&1 || regen_status=refresh_failed
								fi ;;
							pnpm)
								# The pnpm version pinned by packageManager (host-validated in
								# pm-version) when the project pins one; the host also rejects
								# a changed lockfileVersion.
								pnpm_spec=pnpm
								[ ! -f "${project_dir}pm-version" ] || pnpm_spec="pnpm@$(cat "${project_dir}pm-version")"
								(cd "${npx_cwd:?}" && npx --yes "${pnpm_spec}" install --lockfile-only --ignore-scripts --dir "${project_dir}") > "${project_dir}resolve.log" 2>&1 || regen_status=resolve_failed
								if [ "${regen_status}" = resolved ]; then
									(cd "${npx_cwd:?}" && npx --yes "${pnpm_spec}" install --frozen-lockfile --ignore-scripts --dir "${project_dir}") >> "${project_dir}resolve.log" 2>&1 || regen_status=refresh_failed
								fi ;;
							yarn)
								(cd "${npx_cwd:?}" && npx --yes yarn install --ignore-scripts --non-interactive --cwd "${project_dir}") > "${project_dir}resolve.log" 2>&1 || regen_status=resolve_failed ;;
							*) regen_status=resolve_failed ;;
						esac
						# One error token for the report: an npm code, a pnpm
						# ERR_PNPM_* code, or a yarn classic HTTP status as E<status>.
						# The host keeps it only when it matches its own pattern.
						{
							grep -oE "npm (ERR!|error) code E[A-Z0-9]+" "${project_dir}resolve.log" 2>/dev/null | awk "{print \$NF}"
							grep -oE "ERR_PNPM_[A-Z0-9_]+" "${project_dir}resolve.log" 2>/dev/null
							grep -oE "Request failed [^0-9]{0,3}[0-9]{3}" "${project_dir}resolve.log" 2>/dev/null | grep -oE "[0-9]{3}$" | sed "s/^/E/"
						} | head -n 1 > "${project_dir}error-code" || true
						printf "%s\n" "${regen_status}" > "${project_dir}status"
						cat "${project_dir}resolve.log" 2>/dev/null || true
					done
				' < /dev/null >> "${detail_log}" 2>&1 &
			regen_pid=$!
			# Poll instead of a blocking wait: a signal that arrived before Docker
			# registered the container made on_signal's single kill miss it, so the
			# kill is re-issued while the run is interrupted.
			while kill -0 "${regen_pid}" 2>/dev/null; do
				[ -z "${interrupted}" ] || docker_env kill "${lockfile_regen_container}" >/dev/null 2>&1 || true
				command -p sleep 0.5
			done
			wait "${regen_pid}" && regen_rc=0 || regen_rc=$?
			docker_env rm -f "${lockfile_regen_container}" >/dev/null 2>&1 || true
			if [ -n "${interrupted}" ]; then
				container_state="interrupted"
			elif [ "${regen_rc}" -eq 124 ] || { [ "${regen_rc}" -eq 137 ] && [ $((SECONDS - regen_started)) -ge "${timeout_secs}" ]; }; then
				container_state="timeout"
			elif [ "${regen_rc}" -eq 137 ]; then
				# SIGKILL before the budget ran out (for example an OOM kill
				# under --memory 6g): not a time-budget problem.
				container_state="killed"
			else
				container_state="ran"
			fi
			deps_broker_stop
		fi
	fi
	regen_report="$(workspace_py lockfile-regen-handoff "${stage}" "${root}/work" "${plan_file}" "${root}/manifest.json" "${container_state}" "${granted_file}" 2>>"${detail_log}")" \
		|| regen_report="CODEX_ISOLATION lockfile_regen project=- outcome=failed reason=handoff_rejected refresh=none"
	[ -z "${regen_report}" ] || printf '%s\n' "${regen_report}" >> "${regen_log}"
	rm -rf -- "${stage}" "${plan_file}" "${granted_file}"
	lockfile_regen_active=""
	return 0
}

if [ "${mode}" = workspace ]; then
	lockfile_regen_phase || true
	# Copied back after a failed or interrupted attempt too: an edit made on
	# the host before isolation survived those cases, and implement's retry
	# logic reads the worktree delta.
	if ! workspace_py transfer "${workdir}" "${root}/work" "${root}/manifest.json"; then
		echo "::error::CODEX_ISOLATION workspace transfer rejected; no host file was changed." >&2
		[ "${rc}" -ne 0 ] || rc=1
	fi
fi
# Nothing is logged after Codex's own stderr on the normal path: callers
# classify the last lines of that stream (provider errors, BLOCKED verdicts).
if [ -n "${interrupted}" ]; then
	echo "CODEX_ISOLATION interrupted mode=${mode} signal_exit=${interrupted}" >&2
	exit "${interrupted}"
fi
exit "${rc}"
