#!/usr/bin/env bash
# runner-boot.sh: cloud-init user data for one single-use `do-runner` droplet.
#
# docs/plans/digitalocean-runners-for-consumer-pipelines-plan.md, Phase 2
# (goals G3 and G4). The runner scaler (tools/runner_scaler) creates one droplet
# per queued `do-runner` job from the stock ubuntu-26-04-x64 image and passes
# this script as user data, with the JIT_CONFIG placeholder replaced by a single-use
# just-in-time runner configuration for that droplet. The script:
#   1. installs the tools the consumer pipeline workflows call (package list
#      below), with 3 attempts and backoff per step;
#   2. runs a self-check; on any failure it writes the reason to the serial
#      console and powers the droplet off WITHOUT registering a runner, so no
#      job ever runs on a broken machine and the scaler counts a boot failure;
#   3. runs exactly one job as the unprivileged `runner` user and powers off.
# Before it powers off (step 2 failing, or the runner process exiting in step 3)
# it posts the reason, the exit code and the tail of the relevant log to the
# scaler's POST /boot-report, so a boot failure is explained even though the
# scaler destroys the droplet. The report URL and its per-droplet token are
# filled in by the scaler; when either is empty, no report is sent.
#
# Prebuilt image: with JIT_CONFIG set to the literal BAKE, the script installs
# everything, pre-warms the Codex CLI and the review sandbox base image, writes
# BAKE_MARKER and powers off without registering a runner; a snapshot of that
# droplet becomes RUNNER_SCALER_IMAGE. A droplet booted from a snapshot whose
# marker matches bake_fingerprint skips the install steps (boot drops from
# about 4 minutes to about 1); a stale or missing marker falls back to the full
# install, so an old snapshot is only slower, never broken.
#
# The droplet holds no DigitalOcean or GitHub App credential: the JIT config
# registers one runner for one job and expires. The scaler destroys the
# droplet when the job completes or the droplet is off.
#
# Package inventory (plan step 2.1): command names called by the 17 reusable
# workflows that read PIPELINE_RUNS_ON and by the scripts/*.sh they run, minus
# what their own setup steps install (actions/setup-python, actions/setup-node)
# and what the Ubuntu server image ships. Repeat it with a word-boundary grep of
# candidate tool names over those files when a workflow starts calling a new
# tool, then add the package here and the command to SELF_CHECK_COMMANDS.

set -euo pipefail

RUNNER_VERSION="2.339.0"
RUNNER_SHA256="f0838d46be1acab720e7d01fdb60ff7b3b5b6c763c3de9d045aadfcbbb4a1599"
RUNNER_USER="runner"
# Commands drop to the runner user with runuser, never sudo: a droplet created
# without an SSH key has root's password expired, so sudo's PAM account check
# for root fails ("Authentication token manipulation error"; 2026-12-16 canary).
RUNNER_HOME="/home/${RUNNER_USER}"
RUNNER_DIR="${RUNNER_HOME}/actions-runner"
MIN_FREE_DISK_GB=10
APT_PACKAGES=(
	build-essential ca-certificates curl file gawk git gnupg jq
	nodejs npm python3 python3-pip python3-venv ripgrep rsync shellcheck tree unzip
	uuid-runtime xz-utils zip
)
# Docker from Docker's own apt repository, as on GitHub-hosted runners, not
# Ubuntu's docker.io: the validation harness sandbox adds
# docker-ce-rootless-extras, which only works beside docker-ce (2026-12-18:
# rootless_dockerd_start_timeout on droplets).
DOCKER_PACKAGES=(
	containerd.io docker-buildx-plugin docker-ce docker-ce-cli docker-ce-rootless-extras
	docker-compose-plugin slirp4netns uidmap
)
DOCKER_APT_KEY_FINGERPRINT="9DC858229FC7DD38854AE2D88D81803C0EBFCD88"
SELF_CHECK_COMMANDS=(docker gh git jq shellcheck rg gawk node npm python3 curl make unzip zip)
JIT_CONFIG="__RUNNER_JIT_CONFIG__"
BOOT_REPORT_URL="__BOOT_REPORT_URL__"
BOOT_REPORT_TOKEN="__BOOT_REPORT_TOKEN__"
# Droplet profile (issue #11421): the scaler writes `ci` for a droplet that
# serves coding-workflows' own final CI (label do-runner-ci-<run id>) and
# `consumer` otherwise. Any value other than `ci` (also the unreplaced
# placeholder a bake or fingerprint render leaves) means consumer. The rebake
# verify render writes `ci` (issue #11568), so a snapshot that cannot serve CI
# is never promoted.
RUNNER_PROFILE="__RUNNER_PROFILE__"
# CI parity with GitHub's hosted ubuntu-26.04 runner, checked only under the
# ci profile (ci_parity_check). Hosted ubuntu-26.04 ships Python 3.14 as
# /usr/bin/python3 (#9200), 16 GB of memory on its 4 vCPU size and a soft
# open-file limit of 65536; the floors are those values (the memory floors are
# sized for the CI droplet instead, below). Runtime checks only: they change no bake content, so they
# are not part of bake_fingerprint (a fingerprint change would make every
# droplet re-install until the next re-bake).
CI_PARITY_PYTHON_SERIES="3.14"
CI_PARITY_MIN_NOFILE=65536
# Where ci_parity_check writes the runner user's open-file floor (tests point it
# at a temporary path).
CI_PARITY_NOFILE_LIMITS_FILE="/etc/security/limits.d/90-runner-nofile.conf"
# Memory floors sized for the s-4vcpu-8gb CI droplet (owner decision
# 2026-12-20): coding-workflows' CI jobs measured on droplets peaked at
# 3.6 GB (p95 2.0 GB), so 8 GB keeps over 2x headroom. A 16 GB size passes too.
CI_PARITY_MIN_MEM_MB=7500
# The routed ci.yml jobs run actions/setup-node with node-version "22", which
# takes the newest 22.x in the tool cache before it downloads (BAKE_NODE_SERIES).
CI_PARITY_NODE_SERIES="22"
# Memory free for the job at boot (MemAvailable), sized for the s-4vcpu-8gb CI
# droplet like CI_PARITY_MIN_MEM_MB (measured CI jobs peak at 3.6 GB); the floor
# leaves headroom for the droplet's Docker daemon and page cache. No per-run hosted baseline is recorded yet:
# CI_RUN_TIMING's rollout comparison (R6) is where a drift shows up.
CI_PARITY_MIN_AVAIL_MB=6000
# Issue #11568: only rebake_render.py's verify tail sets this to 1. The memory
# floors measure the droplet size, not the image, and the verify droplet runs
# on the bake size; every droplet the scaler boots keeps this 0 and checks them.
CI_PARITY_SKIP_MEMORY=0
# The ci-4gb profile (a `do-runner-ci-<run id>-4gb` job on an s-2vcpu-4gb
# droplet): the CI jobs routed there measured 1.0-2.0 GB at peak (owner
# decision 2026-12-21), so these floors only catch a droplet of the wrong size.
CI_SMALL_PARITY_MIN_MEM_MB=3500
CI_SMALL_PARITY_MIN_AVAIL_MB=2500
RUN_LOG="/var/log/runner-run.log"
BAKE_MARKER="/etc/runner-boot-baked"
# The tool cache GitHub-hosted runners use. actions/python-versions builds link
# libpython with RUNPATH=/opt/hostedtoolcache/...; installed anywhere else,
# python3 loads only while setup-python's LD_LIBRARY_PATH is set, and every
# `env -i ... python3` launch (the judge sandbox's relay broker and others)
# exits 127 (2026-12-16: every isolated Claude judge failed as
# all_accounts_failed; coding-workflows#11377).
TOOL_CACHE_DIR="/opt/hostedtoolcache"
# Pre-warmed in the prebuilt image: every Codex CLI version the routed workflows
# default to (vars.CODEX_VERSION || 'v...'), installed the way
# .github/actions/install-codex does so npm's cache holds them (the last one
# stays installed), and the review sandbox's base image
# (scripts/review_sandbox/Dockerfile). A job asking for another version still
# installs it as before.
BAKE_CODEX_VERSIONS=(0.114.0 0.171.0)
BAKE_DOCKER_IMAGES=(node:22.16.0-bookworm-slim)
# Python series the routed workflows ask actions/setup-python for. Baked into
# TOOL_CACHE_DIR from actions/python-versions the way setup-python installs
# them, so jobs skip the download and self_check can prove the tool-cache
# Python runs under `env -i` before a snapshot ships.
BAKE_PYTHON_SERIES=(3.12)
PYTHON_VERSIONS_MANIFEST="https://raw.githubusercontent.com/actions/python-versions/main/versions-manifest.json"
# Node majors the routed ci.yml jobs ask actions/setup-node for (issue #11421).
# Baked into TOOL_CACHE_DIR/node/<version>/x64 plus its x64.complete marker,
# the tool-cache layout setup-node finds before it downloads. The three
# tests-sandbox-python image families (clarify, review, codex) are built on
# BAKE_DOCKER_IMAGES' node:22.16.0-bookworm-slim, so their base layers are
# baked already; the family images themselves are content-addressed GHCR
# tags that change with their Dockerfiles, so they stay a per-job pull.
BAKE_NODE_SERIES=(22)
NODE_DIST_INDEX="https://nodejs.org/dist/index.json"
# Consumer repositories cloned into the runner's work directory, where
# actions/checkout finds an existing clone and fetches only what changed
# (2026-12-16: the poller's full-history checkout of tele-funtoken, ~940 MB,
# took ~550 s on droplets vs ~306 s on GitHub-hosted runners). rebake.sh sets
# these in bake mode and copies each repository in as a git bundle over SSH,
# with a key only the bake droplet trusts and that is removed before the
# snapshot: no GitHub credential reaches the droplet or the image.
BAKE_REPOS=()
BAKE_SSH_KEY=""
BAKE_REPO_INBOX="/root/bake-repos"
BAKE_REPOS_TIMEOUT_SECONDS=2700
WORK_DIR="${RUNNER_DIR}/_work"

console()
{
	# /dev/console is the serial port on DigitalOcean droplets; the Recovery
	# Console in the control panel shows tty1, so write to both.
	printf 'RUNNER_BOOT %s\n' "$*" | tee -a /dev/console /dev/tty1 >&2 || true
}

boot_report()
{
	# boot_report <result> <reason> <exit_code> <log file>: best effort, never fails the script.
	local result="$1" reason="$2" exit_code="$3" log_file="$4"
	[ -n "${BOOT_REPORT_URL}" ] && [ -n "${BOOT_REPORT_TOKEN}" ] || return 0
	command -v python3 > /dev/null 2>&1 || return 0
	python3 - "${result}" "${reason}" "${exit_code}" "${log_file}" << 'PY' | curl -fsS --max-time 10 --retry 2 --retry-connrefused --proto '=https' -o /dev/null \
		-H "Content-Type: application/json" -H "X-Boot-Droplet: $(hostname)" -H "X-Boot-Token: ${BOOT_REPORT_TOKEN}" \
		--data-binary @- "${BOOT_REPORT_URL}" > /dev/null 2>&1 || console "outcome=boot_report_failed"
import json, sys
result, reason, exit_code, log_file = sys.argv[1:5]
try:
	with open(log_file, "rb") as handle:
		handle.seek(0, 2)
		handle.seek(max(0, handle.tell() - 4000))
		diag = handle.read().decode("utf-8", "replace")
except OSError:
	diag = ""
report = {"result": result, "reason": reason, "exit_code": int(exit_code) if exit_code.lstrip("-").isdigit() else None, "diag": diag}
# Escaped control bytes can grow the tail sixfold; stay under the scaler's 16 KiB limit.
while len(json.dumps(report)) > 12000 and report["diag"]:
	report["diag"] = report["diag"][500:]
print(json.dumps(report))
PY
	return 0
}

fail_boot()
{
	console "outcome=boot_failed reason=$1"
	boot_report boot_failed "$1" "" /var/log/cloud-init-output.log
	sync || true
	shutdown -h now || poweroff -f
	exit 1
}

retry()
{
	local attempt
	for attempt in 1 2 3; do
		if "$@"; then
			return 0
		fi
		console "outcome=retry step=$1 attempt=${attempt}/3"
		sleep $((attempt * 10))
	done
	return 1
}

hold_background_updates()
{
	# Issue #11969: the image is baked before 06:00 UTC, so apt-daily-upgrade.timer
	# (OnCalendar 6:00, Persistent) catches up on a droplet's first boot. After a
	# library upgrade needrestart restarts the services that use it, including
	# cloud-init-main.service (its ignore list has only the older cloud-init unit
	# names), which kills cloud-init before it reaches this script: the droplet
	# never registers and reports nothing. The runner itself runs under that unit
	# too, so list-only mode also keeps a job's own apt-get install from ending
	# the job. Security updates go in at bake time (install_security_updates).
	install -d -m 0755 /etc/needrestart/conf.d || return 1
	# shellcheck disable=SC2016  # a Perl variable, not a shell one
	printf '$nrconf{restart} = '"'l'"';\n' > /etc/needrestart/conf.d/99-runner.conf || return 1
	printf 'APT::Periodic::Enable "0";\n' > /etc/apt/apt.conf.d/99-runner-no-periodic || return 1
	# --now only on the timers: stopping a running upgrade could break dpkg.
	systemctl mask --now apt-daily.timer apt-daily-upgrade.timer > /dev/null 2>&1 || return 1
	systemctl mask apt-daily.service apt-daily-upgrade.service > /dev/null 2>&1
}

install_security_updates()
{
	# A run the timer started before hold_background_updates masked it still holds
	# the unattended-upgrades lock, and unattended-upgrade exits at once when it
	# cannot take it. The oneshot unit is "activating" while it runs, which
	# `systemctl is-active` reports as inactive, so read ActiveState instead.
	timeout 600 sh -c 'while case "$(systemctl show -p ActiveState --value apt-daily-upgrade.service 2> /dev/null)" in activating|active|deactivating|reloading) true ;; *) false ;; esac; do sleep 5; done' || true
	# Only Ubuntu's security and release pockets (its default allowed origins).
	# -v puts a failure's cause in cloud-init-output.log, which rebake streams.
	unattended-upgrade -v
}

install_packages()
{
	export DEBIAN_FRONTEND=noninteractive
	# First boot: cloud-init or unattended-upgrades may hold the dpkg lock for a while.
	apt-get -o DPkg::Lock::Timeout=300 update -q && apt-get -o DPkg::Lock::Timeout=300 install -y -q --no-install-recommends "${APT_PACKAGES[@]}"
}

install_gh()
{
	# GitHub's own apt repository, as on GitHub-hosted runners (the distro
	# package lags behind the release the workflows are written against).
	install -d -m 0755 /etc/apt/keyrings || return 1
	curl -fsSL --retry 3 https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /etc/apt/keyrings/githubcli-archive-keyring.gpg || return 1
	chmod 0644 /etc/apt/keyrings/githubcli-archive-keyring.gpg || return 1
	printf 'deb [arch=%s signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main\n' "$(dpkg --print-architecture)" > /etc/apt/sources.list.d/github-cli.list || return 1
	apt-get -o DPkg::Lock::Timeout=300 update -q && apt-get -o DPkg::Lock::Timeout=300 install -y -q --no-install-recommends gh
}

install_docker()
{
	# Docker's apt repository; the key is checked against the pinned fingerprint
	# (the same one scripts/validation_harness_sandbox.sh pins).
	local key_tmp="/tmp/docker-apt.gpg" fingerprint codename
	install -d -m 0755 /etc/apt/keyrings || return 1
	curl -fsSL --retry 3 https://download.docker.com/linux/ubuntu/gpg -o "${key_tmp}" || return 1
	fingerprint="$(gpg --show-keys --with-colons "${key_tmp}" 2> /dev/null | awk -F: '$1 == "fpr" { print $10; exit }')"
	if [ "${fingerprint}" != "${DOCKER_APT_KEY_FINGERPRINT}" ]; then
		console "outcome=retry step=install_docker reason=key_fingerprint_mismatch"
		return 1
	fi
	gpg --dearmor --yes -o /etc/apt/keyrings/docker.gpg "${key_tmp}" || return 1
	chmod 0644 /etc/apt/keyrings/docker.gpg || return 1
	codename="$(. /etc/os-release && printf '%s' "${VERSION_CODENAME}")"
	printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu %s stable\n' "$(dpkg --print-architecture)" "${codename}" > /etc/apt/sources.list.d/docker.list || return 1
	apt-get -o DPkg::Lock::Timeout=300 update -q && apt-get -o DPkg::Lock::Timeout=300 install -y -q --no-install-recommends "${DOCKER_PACKAGES[@]}"
}

install_runner()
{
	local tarball="/tmp/actions-runner-${RUNNER_VERSION}.tar.gz"
	curl -fsSL --retry 3 -o "${tarball}" "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-x64-${RUNNER_VERSION}.tar.gz" || return 1
	if ! printf '%s  %s\n' "${RUNNER_SHA256}" "${tarball}" | sha256sum -c --status -; then
		rm -f "${tarball}"
		console "outcome=retry step=install_runner reason=sha256_mismatch"
		return 1
	fi
	install -d -o "${RUNNER_USER}" -g "${RUNNER_USER}" "${RUNNER_DIR}" || return 1
	tar -xzf "${tarball}" -C "${RUNNER_DIR}" || return 1
	rm -f "${tarball}"
	chown -R "${RUNNER_USER}:${RUNNER_USER}" "${RUNNER_DIR}" || return 1
	# installdependencies.sh runs plain apt-get, which fails at once while
	# cloud-init or unattended-upgrades holds the dpkg lock (2026-12-18:
	# runner_install_failed "Could not get lock /var/lib/dpkg/lock-frontend").
	# A system-wide timeout makes it, and job apt-get calls, wait instead.
	printf 'DPkg::Lock::Timeout "300";\n' > /etc/apt/apt.conf.d/90-runner-lock-timeout || return 1
	"${RUNNER_DIR}/bin/installdependencies.sh" > /dev/null || return 1
}

create_runner_user()
{
	# Like GitHub-hosted runners: an unprivileged user with passwordless sudo
	# (workflows apt-get install) and access to the Docker daemon.
	id -u "${RUNNER_USER}" > /dev/null 2>&1 || useradd --create-home --shell /bin/bash "${RUNNER_USER}" || return 1
	usermod -aG docker "${RUNNER_USER}" || return 1
	printf '%s ALL=(ALL) NOPASSWD:ALL\n' "${RUNNER_USER}" > "/etc/sudoers.d/90-${RUNNER_USER}" || return 1
	chmod 0440 "/etc/sudoers.d/90-${RUNNER_USER}" || return 1
	# Jobs run `npm install -g` (the Codex CLI) without sudo, as GitHub-hosted
	# runners allow; npm's global prefix here is /usr/local (2026-12-16: EACCES
	# on /usr/local/lib/node_modules failed every model job).
	mkdir -p /usr/local/lib/node_modules /usr/local/bin /usr/local/share/man || return 1
	chown -R "${RUNNER_USER}:${RUNNER_USER}" /usr/local/lib/node_modules /usr/local/bin /usr/local/share/man || return 1
	install -d -o "${RUNNER_USER}" -g "${RUNNER_USER}" "${TOOL_CACHE_DIR}" || return 1
	# Here, not in configure_runner_env: the bake and its verify run
	# self_check without configure_runner_env (2026-12-18 rebakes failed
	# tool_cache_parent_unwritable). review_autofix's free-disk-space step runs `sudo rm -rf
	# "$AGENT_TOOLSDIRECTORY"`; on GitHub-hosted runners the job can then
	# recreate it, so let the runner user recreate it here too (setup-node
	# failed EACCES on mkdir /opt/hostedtoolcache, so no Claude CLI). The sticky
	# bit keeps the runner from removing anything else in the parent.
	chgrp "${RUNNER_USER}" "${TOOL_CACHE_DIR%/*}" && chmod 1775 "${TOOL_CACHE_DIR%/*}" || return 1
}

configure_runner_env()
{
	# Runs on every boot (a baked snapshot skips install_runner): the runner
	# reads ${RUNNER_DIR}/.env at start, and setup-python/setup-node install
	# into AGENT_TOOLSDIRECTORY / RUNNER_TOOL_CACHE.
	local env_file="${RUNNER_DIR}/.env" kept=""
	[ -f "${env_file}" ] && kept="$(grep -v -E '^(AGENT_TOOLSDIRECTORY|RUNNER_TOOL_CACHE)=' "${env_file}" || true)"
	{
		[ -n "${kept}" ] && printf '%s\n' "${kept}"
		printf 'AGENT_TOOLSDIRECTORY=%s\nRUNNER_TOOL_CACHE=%s\n' "${TOOL_CACHE_DIR}" "${TOOL_CACHE_DIR}"
	} > "${env_file}.tmp" || return 1
	chown "${RUNNER_USER}:${RUNNER_USER}" "${env_file}.tmp" && mv -f "${env_file}.tmp" "${env_file}"
}

configure_git_transport()
{
	# GitHub sometimes cancels the HTTP/2 stream of a long git download ("RPC
	# failed; curl 92 HTTP/2 stream 3 was not closed cleanly: CANCEL"), and
	# actions/checkout does not retry the blobs a partial clone fetches during
	# `git checkout`: 3 review jobs on droplets failed there from 2026-12-20 to
	# 2026-12-26. HTTP/1.1 has no streams to cancel and took as long in a test.
	# Set at boot, not at bake, so it needs no new image; a failure here only
	# leaves git's default, so it never stops a boot.
	git config --system http.version HTTP/1.1 || console "outcome=git_transport_default"
	# git has no timeout of its own: stalled fetches held a security audit
	# (2026-12-26) and a final CI job (2026-12-27) for their full 60 min. git
	# aborts after 900 s in a row below 1000 bytes/s, then actions/checkout
	# retries; a fetch that keeps up 1000 bytes/s runs as long as it needs. While
	# GitHub's side is stuck it still sends a 5-byte keepalive about every 5 s,
	# 1 byte/s, so a limit of 1 never fires: keep it well above that. Keep 900 s
	# above the longest silent gap (server-side packing) of a normal fetch; a
	# whole-history fetch takes about 10 min in all. On droplets watch_git_stalls
	# ends a fetch earlier when its helper passes under 100 kB on to git (under
	# about 200 B/s) in 8 idle passes (8 to 9 min); a slower trickle below
	# 1000 bytes/s still runs until this 900 s limit.
	{ git config --system http.lowSpeedLimit 1000 && git config --system http.lowSpeedTime 900; } || console "outcome=git_stall_timeout_default"
}

add_swap()
{
	# Images come without swap, so a job that needs more memory than the droplet
	# has gets a process killed at once: on 2026-12-28 that hit about 1 in 5
	# review jobs on 8 GB CI droplets, each time an AI reviewer. Swap lets
	# such a peak pass. Only on droplets of about 8 GB: a 4 GB one must keep
	# reporting its OOM kills, which move that job to 8 GB, and 16 GB has not
	# run out. Set at boot, so it needs no new image; a failure leaves the
	# droplet without swap and never stops a boot.
	# add_swap [<meminfo> <swap file>] (the arguments are for the tests)
	local meminfo="${1:-/proc/meminfo}" file="${2:-/swapfile}" total swap
	total="$(awk '/^MemTotal:/ { print int($2 / 1024) }' "${meminfo}")" || return 1
	swap="$(awk '/^SwapTotal:/ { print int($2 / 1024) }' "${meminfo}")" || return 1
	[ "${total:-0}" -ge 6000 ] && [ "${total}" -le 12000 ] && [ "${swap:-0}" -eq 0 ] || return 0
	# chmod too: umask only sets the mode of a newly created file, not a leftover one.
	if (umask 077 && fallocate -l 8G "${file}") && chmod 600 "${file}" && mkswap "${file}" > /dev/null && swapon "${file}"; then
		# Swap only under real memory pressure, not to grow the page cache.
		sysctl -q -w vm.swappiness=10 || true
		console "outcome=swap_added size_mb=8192"
		return 0
	fi
	rm -f "${file}"
	return 1
}

stalled_git_fetches()
{
	# stalled_git_fetches <proc dir> <state file> <samples>: one pass of the stall
	# watch. Prints the pid of each git HTTP helper that serves a fetch, clone,
	# pull or ls-remote and has been there for <samples> passes in a row while all
	# git processes of the runner user together used under 1 s of CPU and the
	# helper moved under 100 kB through its pipes (/proc/<pid>/io rchar + wchar),
	# both counted from the first idle pass. curl's socket recv() adds to neither
	# counter, but the helper writes every byte it downloads into git's pipe
	# (wchar). A download or the index-pack after it uses CPU all the time, and a
	# slow download that keeps up http.lowSpeedLimit moves far more than that; the
	# helper of a `git push` waits idle while a pre-push hook runs, so it is never
	# listed. A listed helper starts its count again, so it is reported once.
	# With [ss output file] [quick samples], a helper is also listed after that
	# many idle passes in which its sockets received no byte at all, while it has
	# passed under 100 kB on to git since it started. A server that is packing
	# sends a keepalive every few seconds, so only a dead connection matches.
	# A helper that ss lists with no socket (another network namespace, or no
	# connection yet) gets no quick check: only the <samples> limit applies.
	python3 - "$1" "$2" "$3" "$(id -u "${RUNNER_USER}")" "${4:-}" "${5:-0}" << 'PY'
import json, os, re, sys
proc, state_file, samples, uid = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
# Bytes received per pid from `ss -tnpi`; None (no quick check) without its header.
received, quick = None, int(sys.argv[6])
try:
	with open(sys.argv[5], encoding="utf-8", errors="replace") as handle:
		lines = handle.read().splitlines()
except OSError:
	lines = []
if quick > 0 and lines and lines[0].startswith("State"):
	received, owners = {}, []
	for line in lines[1:]:
		if line[:1].isspace():
			match = re.search(r"\bbytes_received:(\d+)", line)
			for owner in owners if match else []:
				received[owner] = received.get(owner, 0) + int(match.group(1))
		else:
			owners = [int(pid) for pid in re.findall(r"\bpid=(\d+)", line)]
			# A listed socket counts as 0 bytes until its info line says more
			# (ss leaves out bytes_received while it is 0).
			for owner in owners:
				received.setdefault(owner, 0)
procs = {}
for entry in os.listdir(proc):
	if not entry.isdigit():
		continue
	try:
		if os.stat(f"{proc}/{entry}").st_uid != uid:
			continue
		with open(f"{proc}/{entry}/stat", encoding="utf-8", errors="replace") as handle:
			head, _, tail = handle.read().rpartition(")")
		with open(f"{proc}/{entry}/cmdline", encoding="utf-8", errors="replace") as handle:
			args = handle.read().split("\0")
	except OSError:
		continue
	fields = tail.split()
	procs[int(entry)] = {"comm": head.partition("(")[2], "ppid": int(fields[1]), "cpu": int(fields[11]) + int(fields[12]), "start": fields[19], "args": args}
cpu = sum(p["cpu"] for p in procs.values() if p["comm"].startswith("git"))
try:
	with open(state_file, encoding="utf-8") as handle:
		state = json.load(handle)
except (OSError, ValueError):
	state = {}
new = {}
for pid, p in procs.items():
	if not p["comm"].startswith("git-remote-http"):
		continue
	# git-remote-https <- git remote-https <- git [-c ...] fetch ...
	parent, reads = p["ppid"], False
	for _ in range(2):
		reads = reads or any(arg in ("fetch", "clone", "pull", "ls-remote") for arg in procs.get(parent, {}).get("args", []))
		parent = procs.get(parent, {}).get("ppid", 0)
	if not reads:
		continue
	key = f"{pid}:{p['start']}"
	old = state.get(key)
	# The state keeps the "rchar" key; its value is rchar + wchar.
	rchar, wchar = 0, None
	try:
		with open(f"{proc}/{pid}/io", encoding="utf-8", errors="replace") as handle:
			counters = {line.split()[0]: int(line.split()[1]) for line in handle if line.startswith(("rchar:", "wchar:"))}
		rchar, wchar = sum(counters.values()), counters.get("wchar:")
	except (OSError, ValueError, IndexError):
		pass
	# Exited git processes take their CPU out of the sum, so any drop resets too.
	idle = old["idle"] + 1 if old and 0 <= cpu - old["cpu"] < 100 and 0 <= rchar - old.get("rchar", rchar) < 100000 else 0
	got = None if received is None else received.get(pid)
	silent = old.get("silent", 0) + 1 if idle and got is not None and got == old.get("got") and wchar is not None and wchar < 100000 else 0
	new[key] = {"cpu": old["cpu"] if idle else cpu, "rchar": old.get("rchar", rchar) if idle else rchar, "idle": idle, "got": got, "silent": silent}
	if idle >= samples or (quick > 0 and silent >= quick):
		print(pid)
		# Count again from here: a helper that outlives SIGTERM is not reported every pass.
		# The quick count restarts below 0, so a silent survivor waits <samples>
		# passes for its next listing too, not <quick>.
		new[key] = {"cpu": cpu, "rchar": rchar, "idle": 0, "got": got, "silent": min(0, quick - samples)}
with open(f"{state_file}.tmp", "w", encoding="utf-8") as handle:
	json.dump(new, handle)
os.replace(f"{state_file}.tmp", state_file)
PY
}

watch_git_stalls()
{
	# Two fetches hung for a full 60 min (2026-12-27 and 2026-12-28), the second one
	# with http.lowSpeedTime at 900 s. Why is not known: in tests that limit ended a
	# silent server, and curl ended a stalled TLS handshake after 300 s. End the
	# helper after 8 idle minutes whatever the cause, so git fails and
	# actions/checkout retries, and report what it was waiting on. A normal whole-history fetch downloads in
	# about 40 s and then keeps the CPU busy. On
	# 2026-12-29 a history fetch that normally takes 1 min hung until its step's
	# 15 min limit: 16 passes and the 900 s http.lowSpeedTime both came too late
	# for its retry. 8 passes leave time for one.
	# A download that receives nothing at all ends after 2 idle passes (2 to 3
	# min): a checkout step allows 5 min, a normal one takes under 20 s, and on
	# 2026-12-28 one that never got a byte used up all 5.
	# Mask tokens before the cut, as the process sampler in main does: a remote
	# URL or http.extraHeader in git's arguments can carry the job's token, and
	# the report reaches the scaler's logs.
	# A pass that fails (no python3, an unwritable state file) logs once and the
	# watch goes on: it is a backstop and never ends the job.
	local pid pids watch_failed=0
	while sleep 60; do
		# A failed or hung capture leaves no ss data (only the 8-pass limit) and
		# never ends the watch, which still runs under errexit.
		{ timeout 20 ss -tnpi > /tmp/git-stall.ss || : > /tmp/git-stall.ss; } 2> /dev/null || true
		if ! pids="$(stalled_git_fetches /proc /tmp/git-stall.json 8 /tmp/git-stall.ss 2 2> /dev/null)"; then
			[ "${watch_failed}" = 1 ] || console "outcome=git_stall_watch_failed"
			watch_failed=1
		fi
		for pid in ${pids}; do
			{
				echo "pid=${pid} wchan=$(cat "/proc/${pid}/wchan" 2> /dev/null) low_speed=$(git config --system http.lowSpeedLimit 2> /dev/null)/$(git config --system http.lowSpeedTime 2> /dev/null)"
				ss -tnoi 2> /dev/null -p | grep -A 1 "pid=${pid}," | cut -c1-600
				ps -u "${RUNNER_USER}" -o pid,ppid,etimes,time,stat,args | grep '[g]it' | sed -E 's#://[^/@ ]*@#://<redacted>@#g; s/[A-Za-z0-9+\/=_-]{32,}/<redacted>/g' | cut -c1-120 | head -n 8
			} > /tmp/git-stall.log 2>&1 || true
			kill -TERM "${pid}" 2> /dev/null || true
			console "outcome=git_stall_ended pid=${pid}"
			boot_report runner_exited git_stall "" /tmp/git-stall.log
		done
	done
}

wait_for_docker()
{
	# The runner user reaches the daemon (group membership) without pulling an
	# image, so a Docker Hub rate limit cannot fail every boot at once.
	local attempt
	for attempt in $(seq 1 12); do
		systemctl is-active --quiet docker || systemctl start docker > /dev/null 2>&1 || true
		if runuser -u "${RUNNER_USER}" -- docker info > /dev/null 2> /tmp/docker-info.err; then
			[ "${attempt}" -eq 1 ] || console "outcome=docker_ready attempt=${attempt}"
			return 0
		fi
		sleep 5
	done
	# Into the cloud-init log, which the boot report carries.
	console "outcome=docker_info_failed error=$(tail -c 300 /tmp/docker-info.err 2> /dev/null | tr '\n' ' ')"
	return 1
}

bake_fingerprint()
{
	# Changes whenever what the install steps put on the machine changes.
	printf '%s|%s|%s|%s|%s|%s|%s\n' "${RUNNER_VERSION}" "${APT_PACKAGES[*]} ${DOCKER_PACKAGES[*]}" "${BAKE_CODEX_VERSIONS[*]}" "${BAKE_DOCKER_IMAGES[*]}" "${BAKE_PYTHON_SERIES[*]}" "${TOOL_CACHE_DIR}" "${BAKE_NODE_SERIES[*]}" | sha256sum | cut -c1-16
}

is_baked()
{
	[ -f "${BAKE_MARKER}" ] && [ "$(cat "${BAKE_MARKER}" 2> /dev/null)" = "$(bake_fingerprint)" ] && [ -x "${RUNNER_DIR}/run.sh" ]
}

prewarm_python()
{
	# prewarm_python <series>: the newest stable build for this Ubuntu release,
	# installed with the package's own setup.sh as the runner user.
	# The tarball's setup.sh is not executable (setup-python runs it with bash).
	local series="$1" os_version version url dir
	os_version="$(. /etc/os-release && printf '%s' "${VERSION_ID}")"
	read -r version url < <(curl -fsSL --retry 3 "${PYTHON_VERSIONS_MANIFEST}" | python3 -c '
import json, sys
series, os_version = sys.argv[1], sys.argv[2]
for entry in json.load(sys.stdin):
	if entry.get("stable") and entry["version"].startswith(series + "."):
		for item in entry["files"]:
			if item["platform"] == "linux" and item["arch"] == "x64" and item.get("platform_version") == os_version:
				print(entry["version"], item["download_url"])
				sys.exit(0)
sys.exit(1)
' "${series}" "${os_version}") || return 1
	[ -n "${url}" ] || return 1
	dir="$(mktemp -d)"
	curl -fsSL --retry 3 "${url}" | tar -xz -C "${dir}" || { rm -rf "${dir}"; return 1; }
	chown -R "${RUNNER_USER}:${RUNNER_USER}" "${dir}" || return 1
	runuser -u "${RUNNER_USER}" -- env AGENT_TOOLSDIRECTORY="${TOOL_CACHE_DIR}" RUNNER_TOOL_CACHE="${TOOL_CACHE_DIR}" \
		bash -c 'cd "$1" && bash ./setup.sh' prewarm-python "${dir}" > /dev/null || { rm -rf "${dir}"; return 1; }
	rm -rf "${dir}"
	console "outcome=prewarmed python=${version}"
}

prewarm_node()
{
	# prewarm_node <major>: the newest release of that major from nodejs.org,
	# unpacked into the tool-cache layout actions/setup-node looks up first.
	local major="$1" version dest
	version="$(curl -fsSL --retry 3 "${NODE_DIST_INDEX}" | python3 -c '
import json, sys
prefix = "v" + sys.argv[1] + "."
for entry in json.load(sys.stdin):
	if str(entry.get("version", "")).startswith(prefix):
		print(entry["version"][1:])
		sys.exit(0)
sys.exit(1)
' "${major}")" || return 1
	[[ "${version}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 1
	dest="${TOOL_CACHE_DIR}/node/${version}/x64"
	rm -rf "${dest}" "${dest}.complete" && mkdir -p "${dest}" || return 1
	curl -fsSL --retry 3 "https://nodejs.org/dist/v${version}/node-v${version}-linux-x64.tar.xz" \
		| tar -xJ --strip-components=1 -C "${dest}" || { rm -rf "${dest}"; return 1; }
	touch "${dest}.complete" && chown -R "${RUNNER_USER}:${RUNNER_USER}" "${TOOL_CACHE_DIR}/node" || return 1
	console "outcome=prewarmed node=${version}"
}

check_toolcache_python()
{
	# Every tool-cache Python must start with an empty environment, as the
	# judge sandbox's relay broker and other `env -i ... python3` launches do
	# (coding-workflows#11377: a build that needs LD_LIBRARY_PATH failed every
	# isolated Claude judge while every job stayed green).
	local bin version
	for bin in "${TOOL_CACHE_DIR}"/Python/*/x64/bin/python3; do
		[ -x "${bin}" ] || continue
		version="$(basename "$(dirname "$(dirname "$(dirname "${bin}")")")")"
		runuser -u "${RUNNER_USER}" -- env -i PATH="${bin%/python3}:/usr/bin:/bin" python3 -c 'import ssl, sqlite3, venv' > /dev/null 2>&1 \
			|| fail_boot "toolcache_python_broken_${version}"
	done
}

prewarm()
{
	local image version
	for version in "${BAKE_CODEX_VERSIONS[@]}"; do
		runuser -u "${RUNNER_USER}" -- npm install -g "@openai/codex@${version}" "@openai/codex-linux-x64@npm:@openai/codex@${version}-linux-x64" --no-audit --no-fund > /dev/null || return 1
	done
	for image in "${BAKE_DOCKER_IMAGES[@]}"; do
		docker pull -q "${image}" > /dev/null || return 1
	done
	local series
	for series in "${BAKE_PYTHON_SERIES[@]}"; do
		prewarm_python "${series}" || return 1
	done
	for series in "${BAKE_NODE_SERIES[@]}"; do
		prewarm_node "${series}" || return 1
	done
}

open_repo_inbox()
{
	[ "${#BAKE_REPOS[@]}" -gt 0 ] || return 0
	[[ "${BAKE_SSH_KEY}" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+$ ]] || fail_boot preload_bad_key
	install -d -m 700 /root/.ssh "${BAKE_REPO_INBOX}"
	printf '%s\n' "${BAKE_SSH_KEY}" > /root/.ssh/authorized_keys
	chmod 600 /root/.ssh/authorized_keys
	# Created without an account SSH key, the droplet has root's password
	# expired, and sshd's PAM account check refuses even a key login.
	chage -d "$(date +%F)" root
	console "outcome=awaiting_repos count=${#BAKE_REPOS[@]}"
}

close_repo_inbox()
{
	rm -f /root/.ssh/authorized_keys
	chage -d 0 root || true
	rm -rf "${BAKE_REPO_INBOX}"
}

preload_repos()
{
	[ "${#BAKE_REPOS[@]}" -gt 0 ] || return 0
	local deadline=$((SECONDS + BAKE_REPOS_TIMEOUT_SECONDS)) repo name dir bundle
	until [ -f "${BAKE_REPO_INBOX}/.done" ]; do
		[ "${SECONDS}" -lt "${deadline}" ] || { close_repo_inbox; fail_boot preload_timeout; }
		sleep 10
	done
	install -d -o "${RUNNER_USER}" -g "${RUNNER_USER}" "${WORK_DIR}"
	for repo in "${BAKE_REPOS[@]}"; do
		name="${repo#*/}"
		# The path the runner gives the job's workspace; actions/checkout reuses
		# a clone there whose origin URL is exactly https://github.com/<owner>/<repo>.
		dir="${WORK_DIR}/${name}/${name}"
		bundle="${WORK_DIR}/${name}/.preload.bundle"
		install -d -o "${RUNNER_USER}" -g "${RUNNER_USER}" "${WORK_DIR}/${name}"
		mv "${BAKE_REPO_INBOX}/${name}.bundle" "${bundle}" 2> /dev/null || { close_repo_inbox; fail_boot "preload_missing_${name}"; }
		chown "${RUNNER_USER}:${RUNNER_USER}" "${bundle}"
		rm -rf "${dir}"
		runuser -u "${RUNNER_USER}" -- git clone --quiet "${bundle}" "${dir}" \
			&& runuser -u "${RUNNER_USER}" -- git -C "${dir}" remote set-url origin "https://github.com/${repo}" \
			|| { close_repo_inbox; fail_boot "preload_clone_failed_${name}"; }
		rm -f "${bundle}"
		console "outcome=preloaded repo=${repo} head=$(runuser -u "${RUNNER_USER}" -- git -C "${dir}" rev-parse --short HEAD)"
	done
	close_repo_inbox
}

bake()
{
	# The key goes in first, so rebake.sh can send the repositories while the
	# rest of the bake runs.
	open_repo_inbox
	# prewarm pulls images, so the daemon must answer first.
	wait_for_docker || fail_boot docker_unreachable
	# Droplets no longer update themselves at boot (hold_background_updates), so
	# an image without the day's security updates must not be promoted.
	retry install_security_updates || fail_boot security_updates_failed
	retry prewarm || fail_boot prewarm_failed
	preload_repos
	self_check
	apt-get clean || true
	bake_fingerprint > "${BAKE_MARKER}"
	# Clones get their own machine id and run their user data again.
	cloud-init clean --logs --machine-id > /dev/null 2>&1 || cloud-init clean --logs > /dev/null 2>&1 || true
	console "outcome=baked fingerprint=$(bake_fingerprint)"
	sync || true
	shutdown -h now || poweroff -f
	exit 0
}

ci_parity_check()
{
	# Issue #11421: a ci-profile droplet must match the hosted image the routed
	# ci.yml jobs were written for. A mismatch fails the boot as a CI boot
	# failure (issue #11568): the scaler reroutes the run to GitHub-hosted
	# runners and, after RUNNER_SCALER_CI_BOOT_FAILURE_LIMIT in a row, pauses CI
	# admission; it never feeds the consumer circuit breaker. The rebake verify
	# runs the image checks here, with the memory floors skipped
	# (CI_PARITY_SKIP_MEMORY).
	local series nofile mem_mb avail_mb node_bin node_version
	series="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2> /dev/null || true)"
	[ "${series}" = "${CI_PARITY_PYTHON_SERIES}" ] || fail_boot ci_parity_python
	docker info > /dev/null 2>&1 || fail_boot ci_parity_docker
	node --version > /dev/null 2>&1 || fail_boot ci_parity_node
	# The Node actions/setup-node would pick from the tool cache (baked).
	# `|| true`: no match must reach fail_boot below, not end the script (set -e).
	node_bin="$(ls -d "${TOOL_CACHE_DIR}/node/${CI_PARITY_NODE_SERIES}."*/x64/bin/node 2> /dev/null | sort -V | tail -n 1 || true)"
	node_version=""
	if [ -n "${node_bin}" ] && [ -f "${node_bin%/bin/node}.complete" ]; then
		node_version="$("${node_bin}" --version 2> /dev/null || true)"
	fi
	[[ "${node_version}" == "v${CI_PARITY_NODE_SERIES}."* ]] || fail_boot ci_parity_node_toolcache
	locale -a 2> /dev/null | grep -qiE '^(c\.utf-?8|en_us\.utf-?8)$' || fail_boot ci_parity_locale
	# The runner process inherits this shell's limits through runuser.
	# runuser opens a PAM session whose pam_limits can reset the limit, so the
	# floor goes in limits.d too (hosted runners give 65536), and root raises
	# its own hard limit first (cloud-init starts with a low soft and hard one).
	printf '%s soft nofile %s\n%s hard nofile %s\n' "${RUNNER_USER}" "${CI_PARITY_MIN_NOFILE}" "${RUNNER_USER}" "${CI_PARITY_MIN_NOFILE}" \
		2> /dev/null > "${CI_PARITY_NOFILE_LIMITS_FILE}" || true
	[ "$(ulimit -n)" = "unlimited" ] || [ "$(ulimit -n)" -ge "${CI_PARITY_MIN_NOFILE}" ] 2> /dev/null \
		|| ulimit -HSn "${CI_PARITY_MIN_NOFILE}" 2> /dev/null || ulimit -n "${CI_PARITY_MIN_NOFILE}" 2> /dev/null || true
	nofile="$(runuser -u "${RUNNER_USER}" -- bash -c 'ulimit -n' 2> /dev/null || true)"
	[ "${nofile}" = "unlimited" ] || { [[ "${nofile}" =~ ^[0-9]+$ ]] && [ "${nofile}" -ge "${CI_PARITY_MIN_NOFILE}" ]; } || { console "outcome=ci_parity_nofile runner=${nofile:-none} root=$(ulimit -n) root_hard=$(ulimit -Hn)"; fail_boot ci_parity_nofile; }
	if [ "${CI_PARITY_SKIP_MEMORY:-0}" != "1" ]; then
		mem_mb="$(awk '/^MemTotal:/ { print int($2 / 1024) }' /proc/meminfo 2> /dev/null || true)"
		[[ "${mem_mb}" =~ ^[0-9]+$ ]] && [ "${mem_mb}" -ge "${CI_PARITY_MIN_MEM_MB}" ] || fail_boot ci_parity_memory
		avail_mb="$(awk '/^MemAvailable:/ { print int($2 / 1024) }' /proc/meminfo 2> /dev/null || true)"
		[[ "${avail_mb}" =~ ^[0-9]+$ ]] && [ "${avail_mb}" -ge "${CI_PARITY_MIN_AVAIL_MB}" ] || fail_boot ci_parity_memory_available
	else
		mem_mb=skipped
		avail_mb=skipped
	fi
	console "outcome=ci_parity_passed python=${series} node=${node_version} nofile=${nofile} mem_mb=${mem_mb} avail_mb=${avail_mb}"
}

self_check()
{
	local cmd free_gb
	for cmd in "${SELF_CHECK_COMMANDS[@]}"; do
		command -v "${cmd}" > /dev/null 2>&1 || fail_boot "missing_command_${cmd}"
	done
	# Allow for needrestart restarting dockerd after the dependency install.
	wait_for_docker || fail_boot docker_unreachable
	runuser -u "${RUNNER_USER}" -- test -w /usr/local/lib/node_modules || fail_boot npm_global_not_writable
	runuser -u "${RUNNER_USER}" -- test -w "${TOOL_CACHE_DIR}" || fail_boot tool_cache_unwritable
	runuser -u "${RUNNER_USER}" -- test -w "${TOOL_CACHE_DIR%/*}" || fail_boot tool_cache_parent_unwritable
	check_toolcache_python
	runuser -u "${RUNNER_USER}" -- python3 -m venv /tmp/runner-boot-venv || fail_boot python_venv_failed
	rm -rf /tmp/runner-boot-venv
	gh --version > /dev/null || fail_boot gh_failed
	# Validation pre-flight runs `docker compose config`; without the plugin
	# docker reads `-f` as its own flag (TFMS run 50102802108).
	docker compose version > /dev/null || fail_boot docker_compose_missing
	command -v dockerd-rootless.sh > /dev/null || fail_boot docker_rootless_missing
	free_gb="$(df --output=avail -BG / | tail -n 1 | tr -dc '0-9')"
	[ "${free_gb:-0}" -ge "${MIN_FREE_DISK_GB}" ] || fail_boot "low_disk_${free_gb:-0}g"
	[ "${JIT_CONFIG}" = "BAKE" ] || [[ "${JIT_CONFIG}" =~ ^[A-Za-z0-9+/=]{100,}$ ]] || fail_boot jit_config_invalid
	if [ "${RUNNER_PROFILE}" = "ci" ]; then
		ci_parity_check
	elif [ "${RUNNER_PROFILE}" = "ci-4gb" ]; then
		CI_PARITY_MIN_MEM_MB="${CI_SMALL_PARITY_MIN_MEM_MB}" CI_PARITY_MIN_AVAIL_MB="${CI_SMALL_PARITY_MIN_AVAIL_MB}" ci_parity_check
	fi
}

jit_repo()
{
	# owner/name of the repository this droplet's JIT runner serves, from the
	# gitHubUrl in the JIT config's .runner file; empty when it cannot be read.
	printf '%s' "${JIT_CONFIG}" | base64 -d 2> /dev/null | python3 -c '
import base64, json, re, sys
runner = json.loads(base64.b64decode(json.load(sys.stdin)[".runner"]).decode("utf-8-sig"))
match = re.fullmatch(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)/?", str(runner.get("gitHubUrl") or ""))
print(match.group(1) if match else "")
' 2> /dev/null || true
}

prune_preloaded_repos()
{
	# The image holds a clone of every consumer repository (preload_repos), but
	# this droplet runs one repository's job, as RUNNER_USER, which owns those
	# clones. Keep only that repository's clone, so a job cannot read another
	# consumer's source; when the repository is unknown, remove them all (the
	# job's checkout then fetches from scratch).
	[ -d "${WORK_DIR}" ] || return 0
	local repo name="" keep="" entry
	repo="$(jit_repo)"
	if [ -n "${repo}" ]; then
		name="${repo#*/}"
		# Read the file directly: git refuses a repository owned by another user.
		[ "$(git config --file "${WORK_DIR}/${name}/${name}/.git/config" --get remote.origin.url 2> /dev/null)" = "https://github.com/${repo}" ] && keep="${name}"
	fi
	for entry in "${WORK_DIR}"/* "${WORK_DIR}"/.[!.]*; do
		[ -e "${entry}" ] || continue
		[ -n "${keep}" ] && [ "${entry##*/}" = "${keep}" ] && continue
		rm -rf "${entry}" || return 1
	done
	console "outcome=preload_pruned repo=${repo:-unknown} kept=${keep:-none}"
}

job_resources_report()
{
	# One line of key=value usage for the job this droplet ran, from the 5 s
	# samples taken after run.sh printed "Running job: <name>" (a warm spare's
	# idle wait before it is left out).
	local start_line job_name start_epoch
	start_line="$(grep -m 1 -E 'Running job: ' "${RUN_LOG}" 2> /dev/null || true)"
	[ -n "${start_line}" ] || return 0
	job_name="$(printf '%s' "${start_line#*Running job: }" | tr -c 'A-Za-z0-9._/-' '_' | cut -c1-80)"
	start_epoch="$(date -d "$(printf '%s' "${start_line}" | sed -E 's/^([0-9-]+ [0-9:]+)Z?:.*/\1Z/')" +%s 2> /dev/null || echo 0)"
	# mawk on Ubuntu has no asort(): take the 95th percentile with sort.
	local job_samples p95
	job_samples="$(awk -v start="${start_epoch}" '$1 >= start' /tmp/runner-usage.log 2> /dev/null)"
	[ -n "${job_samples}" ] || return 0
	p95="$(printf '%s\n' "${job_samples}" | awk '{print $3}' | sort -n | awk '{v[NR] = $1} END {i = int(NR * 0.95); if (i < 1) i = 1; print v[i] + 0}')"
	# oom_kills counts system-wide OOM kills only: a container killed at its own
	# memory cgroup cap would hit that cap on a bigger droplet too. Kills logged
	# before the runner started (main's /tmp/runner-oom-base) are not the job's,
	# and neither are pages swapped out before it (main's /tmp/runner-swap-base).
	printf '%s\n' "${job_samples}" | awk -v job="${job_name}" -v cores="$(nproc)" -v p95="${p95}" \
		-v disk="$(df -BG --output=used / | tail -n 1 | tr -dc 0-9)" \
		-v total="$(awk '/^MemTotal:/ { print int($2 / 1024) }' /proc/meminfo 2> /dev/null || echo 0)" \
		-v cpu="$(sed -n 's/^model name[^:]*: *//p' /proc/cpuinfo 2> /dev/null | head -n 1 | tr -c 'A-Za-z0-9._\n-' '_' | cut -c1-40)" \
		-v ooms="$(dmesg 2> /dev/null | grep -i 'out of memory: kill' | grep -c -v -i 'memory cgroup out of memory' || true)" \
		-v oom_base="$(cat /tmp/runner-oom-base 2> /dev/null || echo 0)" \
		-v swapped="$(awk '$1 == "pswpout" { print $2 }' /proc/vmstat 2> /dev/null || echo 0)" \
		-v swap_base="$(cat /tmp/runner-swap-base 2> /dev/null || echo 0)" '
		{ n++; if (n == 1) { first = $1; mem0 = $2 } last = $1; if ($2 > peak) peak = $2; sum += $3; steal += $4 }
		END {
			ooms -= oom_base; if (ooms < 0) ooms = 0
			swapped = int((swapped - swap_base) * 4 / 1024); if (swapped < 0) swapped = 0  # 4 KiB pages
			if (cpu == "") cpu = "unknown"  # no "model name" line in /proc/cpuinfo
			printf "job=%s secs=%d samples=%d mem_start_mb=%d mem_peak_mb=%d cpu_avg_cores=%.2f cpu_p95_cores=%.2f nproc=%d disk_used_gb=%d mem_total_mb=%d oom_kills=%d steal_pct=%.1f swapped_out_mb=%d cpu=%s\n", job, last - first + 5, n, mem0, peak, sum / n / 1000 * cores, p95 / 1000 * cores, cores, disk, total, ooms, steal / n / 10, swapped, cpu
		}' > /tmp/runner-job-resources.log 2> /dev/null || return 0
	[ -s /tmp/runner-job-resources.log ] || return 0
	boot_report runner_exited job_resources 0 /tmp/runner-job-resources.log
}

main()
{
	console "outcome=started runner_version=${RUNNER_VERSION}"
	local baked=false
	if [ "${JIT_CONFIG}" != "BAKE" ] && is_baked; then
		baked=true
		console "outcome=baked_image fingerprint=$(bake_fingerprint)"
	fi
	if [ "${baked}" = false ]; then
		# First: the installs below trigger needrestart too.
		hold_background_updates || fail_boot background_updates_not_held
		retry install_packages || fail_boot apt_install_failed
		retry install_gh || fail_boot gh_install_failed
		retry install_docker || fail_boot docker_install_failed
	fi
	systemctl enable --now docker > /dev/null 2>&1 || fail_boot docker_start_failed
	create_runner_user || fail_boot runner_user_failed
	if [ "${baked}" = false ]; then
		retry install_runner || fail_boot runner_install_failed
	fi
	[ "${JIT_CONFIG}" = "BAKE" ] && bake
	configure_runner_env || fail_boot runner_env_failed
	grep -qx "RUNNER_TOOL_CACHE=${TOOL_CACHE_DIR}" "${RUNNER_DIR}/.env" || fail_boot runner_env_failed
	configure_git_transport
	# No stderr redirect: console() writes its copy for cloud-init-output.log to
	# stderr, and a failed fallocate/mkswap/swapon leaves its cause there too.
	add_swap || console "outcome=swap_missing"
	self_check
	console "outcome=self_check_passed"
	prune_preloaded_repos || fail_boot preload_prune_failed
	# One job, then exit: a JIT runner is ephemeral by construction.
	# Every 5 min, snapshot the top CPU users, then the runner user's processes,
	# youngest first (long tokens masked), so a job that hangs until its timeout
	# shows what it was stuck in: the job tail report keeps only the snapshot's
	# first 1200 bytes, which then hold the hung step's processes, not the
	# long-lived Runner.Listener and Runner.Worker rows. The mask runs
	# before the cut, so a token crossing column 160 is masked whole, and `|| true`
	# keeps a SIGPIPE from `head` (pipefail) from skipping the publish.
	( while sleep 300; do
		{ { date -u +%FT%TZ; ps -eo pid,pcpu,rss,args --sort=-pcpu | head -n 5 || true; ps -u "${RUNNER_USER}" -o pid,etimes,pcpu,rss,args --sort=etimes | head -n 18 || true; } \
			| sed -E 's/--jitconfig [^ ]+/--jitconfig <redacted>/; s/[A-Za-z0-9+\/=_-]{32,}/<redacted>/g' | cut -c1-160; } > /tmp/runner-ps.log.tmp 2>&1 \
			&& mv -f /tmp/runner-ps.log.tmp /tmp/runner-ps.log
	done ) > /dev/null 2>&1 &
	local ps_watch=$!
	# Every 5 s: epoch, memory in use (MemTotal - MemAvailable, MiB) and CPU busy
	# per mille of all cores, then the part of it the host took away (steal), for
	# the job_resources report (sizing droplets per job, telling a slow host).
	( prev_busy="" prev_total="" prev_steal=0
	while sleep 5; do
		read -r _ cu cn cs ci cw cq csq cst _ < /proc/stat
		busy=$((cu + cn + cs + cq + csq + cst)); total=$((busy + ci + cw))
		used=$(awk '/^MemTotal:/ {t = $2} /^MemAvailable:/ {a = $2} END {print int((t - a) / 1024)}' /proc/meminfo)
		if [ -n "${prev_total}" ] && [ "${total}" -gt "${prev_total}" ]; then
			echo "$(date +%s) ${used} $(((busy - prev_busy) * 1000 / (total - prev_total))) $(((cst - prev_steal) * 1000 / (total - prev_total)))"
		fi
		prev_busy=${busy} prev_total=${total} prev_steal=${cst}
		# Live-branch stopgap: review_autofix.yml's "Free disk space" step runs
		# `swapoff -a`. Turn add_swap's file on again. Drop once every consumer's
		# stable workflow keeps swap on self-hosted runners.
		if [ -f /swapfile ] && grep -q '^SwapTotal: *0 kB' /proc/meminfo; then swapon /swapfile || true; fi
	done >> /tmp/runner-usage.log ) 2> /dev/null &
	local usage_watch=$!
	watch_git_stalls > /dev/null 2>&1 &
	local git_watch=$!
	# System-wide OOM kills so far (bootstrap), left out of the job's oom_kills.
	dmesg 2> /dev/null | grep -i 'out of memory: kill' | grep -c -v -i 'memory cgroup out of memory' > /tmp/runner-oom-base 2> /dev/null || true
	# Pages swapped out so far (bootstrap), left out of the job's swapped_out_mb.
	{ awk '$1 == "pswpout" { print $2 }' /proc/vmstat; } > /tmp/runner-swap-base 2> /dev/null || true
	set +e
	runuser -u "${RUNNER_USER}" -- bash -c 'cd "$1" && exec ./run.sh --jitconfig "$2"' runner-boot "${RUNNER_DIR}" "${JIT_CONFIG}" > "${RUN_LOG}" 2>&1
	local rc=$?
	# Stop the samplers and the sleep each is in.
	pkill -P "${ps_watch}" 2> /dev/null
	pkill -P "${usage_watch}" 2> /dev/null
	pkill -P "${git_watch}" 2> /dev/null
	kill "${ps_watch}" "${usage_watch}" "${git_watch}" 2> /dev/null
	set -e
	console "outcome=runner_exited exit_code=${rc}"
	# The runner's own diagnostic log says why it stopped; fall back to its stdout.
	local diag_log
	diag_log="$(ls -t "${RUNNER_DIR}"/_diag/Runner_*.log 2> /dev/null | head -n 1 || true)"
	{ tail -n 40 "${RUN_LOG}" 2> /dev/null; [ -n "${diag_log}" ] && tail -n 60 "${diag_log}"; } > /tmp/runner-exit-diag.log 2>&1 || true
	boot_report runner_exited "runner_exit_${rc}" "${rc}" /tmp/runner-exit-diag.log
	job_resources_report || true
	# A job cancelled at its timeout never uploads its log (GitHub then serves
	# BlobNotFound), but its pages stay in _diag/pages: report their tail with the
	# kernel's OOM and hung-task lines and the memory and disk left, so the step
	# a job hung in can be read from the scaler log.
	local job_pages
	job_pages="$(ls -t "${RUNNER_DIR}"/_diag/pages/*.log 2> /dev/null | head -n 1 || true)"
	if [ -n "${job_pages}" ]; then
		# boot_report keeps the last 4000 bytes: the process snapshot goes first,
		# capped at 1200, so the kernel (5 x 201), memory, disk and page-tail
		# (8 x 201) lines always fit. The byte caps after each `cut` hold that
		# budget even where `cut -c` counts multi-byte characters, and keep the
		# newest bytes (`tail -c`), so the last lines the job printed survive.
		{
			cat /tmp/runner-ps.log 2> /dev/null | head -c 1200
			echo
			dmesg 2> /dev/null | grep -i -E 'out of memory|oom-kill|killed process|hung_task' | tail -n 5 | cut -c1-200 | tail -c 1005
			free -m | sed -n 2p
			df -h / | tail -n 1
			tail -n 8 "${job_pages}" | cut -c1-200 | tail -c 1608
		} > /tmp/runner-job-tail.log 2>&1 || true
		boot_report runner_exited job_log_unuploaded "${rc}" /tmp/runner-job-tail.log
	fi
	sync || true
	shutdown -h now || poweroff -f
}

main "$@"
