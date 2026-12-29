"""Configuration from the environment, with a default for every setting (CLAUDE.md §4).

Unset RUNNER_SCALER_REPOS means the scaler serves no repository: it answers
/healthz and verifies webhooks but makes no API call. Invalid values fall back
to the default and are logged (`outcome=config_invalid`), never fatal; missing
credentials or a missing RUNNER_SCALER_VPC_UUID while repositories are
configured are fatal (`config_error`), so a half-configured deployment fails
visibly instead of queueing jobs forever, and no runner droplet can land in the
region's default VPC next to the account's other droplets.

coding-workflows is never served through RUNNER_SCALER_REPOS (decision Q24 C
of the plan): the consumer `do-runner` label skips it. Owner decision Q152 A
(issue #11421) supersedes Q24 C for ci.yml's read-only test jobs only: with
RUNNER_SCALER_CI_REPO set (the one allowed value is coding-workflows) the
scaler also serves that repository's per-run `do-runner-ci-<run id>` labels,
after validating each run, within RUNNER_SCALER_CI_MAX_DROPLETS (capped by
RUNNER_SCALER_MAX_DROPLETS), on RUNNER_SCALER_CI_DROPLET_SIZE droplets, and
reroutes a run to GitHub-hosted runners when it cannot serve it within
RUNNER_SCALER_CI_QUEUE_FALLBACK_MINUTES. Empty (the default) changes nothing.
A CI droplet's boot failure never feeds the consumer circuit breaker (issue
#11568): it reroutes its run, and RUNNER_SCALER_CI_BOOT_FAILURE_LIMIT failures
in a row pause CI admission for RUNNER_SCALER_CI_BOOT_PAUSE_MINUTES.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping

from .log import LogFn, log as default_log

REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
SLUG_RE = re.compile(r"^[a-z0-9-]{1,63}$")
PUBLIC_URL_RE = re.compile(r"^https://[A-Za-z0-9.-]{1,253}(?::[0-9]{1,5})?$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
# A DigitalOcean account SSH key: its numeric id or its MD5 fingerprint.
SSH_KEY_RE = re.compile(r"^(?:[0-9]{1,12}|[0-9a-f]{2}(?::[0-9a-f]{2}){15})$")
EXCLUDED_REPOS = ("shubhodeep1/coding-workflows",)
# The only repository RUNNER_SCALER_CI_REPO may name (issue #11421).
CI_ALLOWED_REPOS = ("shubhodeep1/coding-workflows",)


@dataclass(frozen=True)
class Config:
	repos: tuple[str, ...] = ()
	label: str = "do-runner"
	droplet_size: str = "s-4vcpu-8gb"
	# Extra labels, each served on its own droplet size (RUNNER_SCALER_SIZE_LABELS,
	# `<label>=<size>,...`), so a light or heavy job can ask for a smaller or
	# bigger droplet with `runs-on: <label>`. Each label is `<label>-<suffix>`;
	# its jobs get droplets on demand only (the warm pool serves `label`).
	size_labels: tuple[tuple[str, str], ...] = ()
	region: str = "nyc3"
	image: str = "ubuntu-26-04-x64"
	vpc_uuid: str = ""
	# A second region for a droplet the first one refuses because the size is sold
	# out there. Used only with both set: the VPC is that region's own dedicated
	# one, and a snapshot image must have been copied there.
	fallback_region: str = ""
	fallback_vpc_uuid: str = ""
	# The scaler's own https origin (App Platform's ${APP_URL}); droplets post
	# boot reports to <public_url>/boot-report. Empty turns boot reports off.
	public_url: str = ""
	# Account SSH keys added to every droplet. DigitalOcean emails a root
	# password for each droplet created without one, and marks it expired.
	ssh_keys: tuple[str, ...] = ()
	max_droplets: int = 60
	# Per consumer repository; 0 means only max_droplets applies.
	max_droplets_per_repo: int = 0
	# Idle, booted droplets kept ready across all repositories, split by each
	# repository's share of do-runner jobs over warm_window_minutes; 0 is off.
	warm_pool: int = 0
	# When above warm_pool, the pool follows load between warm_pool (the floor)
	# and this ceiling: the do-runner jobs that arrive while a droplet boots,
	# from the arrival rate over warm_rate_window_minutes, times
	# warm_headroom_percent. 0 keeps the pool fixed at warm_pool.
	warm_pool_max: int = 0
	warm_rate_window_minutes: int = 10
	warm_boot_minutes: int = 2
	warm_headroom_percent: int = 150
	warm_window_minutes: int = 180
	# An idle warm droplet older than this is replaced, so the droplet a job
	# lands on still has room for the longest job before max_lifetime_minutes.
	warm_max_age_minutes: int = 60
	reconcile_seconds: int = 120
	full_scan_seconds: int = 600
	scan_max_runs: int = 20
	register_timeout_seconds: int = 900
	# Issue #11969: one TCP connect to an unregistered, unreported droplet's
	# public address before it is destroyed (reachable= on its boot line).
	# Off by default: the deployed `gh-runner-no-inbound` cloud firewall drops all
	# inbound traffic to tag `gh-runner`, so until an inbound TCP 22 rule for the
	# scaler's egress address exists every probe would time out as reachable=no
	# and carry no information (review of PR for #11969).
	boot_probe_enabled: bool = False
	boot_probe_timeout_seconds: int = 3
	# A droplet this process created that never registered is replaced after this
	# (capped at register_timeout_seconds). While DigitalOcean is short of capacity
	# boots slow down: on 2026-12-29 good ones took up to 465 s and 28 were destroyed
	# at the old limit of 480 s. While a replacement can be created and boots,
	# waiting costs no job time, because it starts at boot_spare_seconds; if creates
	# are refused, or the replacement never starts either (a broken image), the
	# reroute and boot-failure pause come up to 6 minutes later. Inherited droplets
	# keep the longer limit.
	boot_timeout_seconds: int = 840
	# Past this age a droplet that has not registered no longer counts as supply,
	# so its replacement starts early (99% of boots register within about 210 s).
	boot_spare_seconds: int = 240
	max_lifetime_minutes: int = 300
	queue_alert_minutes: int = 10
	breaker_consecutive: int = 3
	breaker_window_minutes: int = 15
	breaker_fail_ratio: float = 0.5
	breaker_min_boots: int = 4
	breaker_cooldown_minutes: int = 15
	alert_cooldown_minutes: int = 60
	# Self-hosted final CI of coding-workflows (issue #11421); empty ci_repo is off.
	ci_repo: str = ""
	ci_max_droplets: int = 90
	ci_droplet_size: str = "s-8vcpu-16gb"
	# The size of a CI job's `do-runner-ci-<run id>-4gb` droplet.
	ci_small_droplet_size: str = "s-2vcpu-4gb"
	ci_queue_fallback_minutes: int = 8
	# The CI repository's Actions variable the scaler keeps "true" while its
	# GitHub-hosted runners are backed up (internal workflows' overflow to
	# droplets); RUNNER_SCALER_CI_OVERFLOW_VARIABLE=off stops the writes.
	ci_overflow_variable: str = "CW_DO_OVERFLOW"
	# While the overflow is on, restart on droplets a final-CI run that is stuck
	# in the GitHub-hosted queue and has barely begun.
	ci_move_stuck_runs: bool = True
	# CI boot failures in a row that pause CI admission, and the pause (issue #11568).
	ci_boot_failure_limit: int = 2
	ci_boot_pause_minutes: int = 30
	# The CI repository variable listing ci.yml job ids moved off 4 GB after an
	# OOM kill on a 4 GB CI droplet ("off" disables).
	ci_8gb_jobs_variable: str = "CW_CI_8GB_JOBS"
	rerun_enabled: bool = True
	dry_run: bool = False
	port: int = 8080
	do_token: str = ""
	gh_app_id: str = ""
	gh_app_private_key: str = ""
	webhook_secret: str = ""
	tg_bot_secret: str = ""
	tg_chat_id: str = ""

	@property
	def active(self) -> bool:
		return bool(self.repos) or bool(self.ci_repo)

	@property
	def ci_cap(self) -> int:
		"""CI droplets allowed at once: RUNNER_SCALER_CI_MAX_DROPLETS within the fleet cap."""
		return min(self.ci_max_droplets, self.max_droplets) if self.ci_repo else 0

	def missing_credentials(self) -> list[str]:
		missing = []
		for name, value in (
			("RUNNER_SCALER_DO_TOKEN", self.do_token),
			("RUNNER_SCALER_GH_APP_ID", self.gh_app_id),
			("RUNNER_SCALER_GH_APP_PRIVATE_KEY", self.gh_app_private_key),
			("RUNNER_SCALER_WEBHOOK_SECRET", self.webhook_secret),
		):
			if not value:
				missing.append(name)
		return missing

	def missing_required(self) -> list[str]:
		"""Settings without which an active scaler must not start."""
		missing = self.missing_credentials()
		if not self.vpc_uuid:
			missing.append("RUNNER_SCALER_VPC_UUID")
		return missing


def repo_slug(repo: str) -> str:
	"""Droplet-name and tag-safe form of a repository name (`owner/Name.io` -> `name-io`)."""
	name = repo.split("/", 1)[-1].lower()
	slug = re.sub(r"[^a-z0-9-]+", "-", name).strip("-")
	return (slug or "repo")[:40].strip("-") or "repo"


def _int(env: Mapping[str, str], key: str, default: int, low: int, high: int, log: LogFn) -> int:
	raw = env.get(key, "").strip()
	if not raw:
		return default
	try:
		value = int(raw)
	except ValueError:
		value = low - 1
	if value < low or value > high:
		log("config_invalid", key=key, using=default)
		return default
	return value


def _float(env: Mapping[str, str], key: str, default: float, low: float, high: float, log: LogFn) -> float:
	raw = env.get(key, "").strip()
	if not raw:
		return default
	try:
		value = float(raw)
	except ValueError:
		value = low - 1
	if not (low <= value <= high):
		log("config_invalid", key=key, using=default)
		return default
	return value


def _bool(env: Mapping[str, str], key: str, default: bool, log: LogFn) -> bool:
	raw = env.get(key, "").strip().lower()
	if not raw:
		return default
	if raw in ("true", "1", "yes"):
		return True
	if raw in ("false", "0", "no"):
		return False
	log("config_invalid", key=key, using=str(default).lower())
	return default


def _str(env: Mapping[str, str], key: str, default: str, pattern: re.Pattern[str], log: LogFn) -> str:
	raw = env.get(key, "").strip()
	if not raw:
		return default
	if not pattern.match(raw):
		log("config_invalid", key=key, using=default)
		return default
	return raw


def _repos(env: Mapping[str, str], log: LogFn) -> tuple[str, ...]:
	raw = env.get("RUNNER_SCALER_REPOS", "")
	repos: list[str] = []
	slugs: dict[str, str] = {}
	for item in re.split(r"[\s,]+", raw.strip()):
		if not item:
			continue
		if not REPO_RE.match(item):
			log("config_invalid", key="RUNNER_SCALER_REPOS", entry=item, using="skipped")
			continue
		if item.lower() in EXCLUDED_REPOS:
			log("config_invalid", key="RUNNER_SCALER_REPOS", entry=item, reason="excluded_repo", using="skipped")
			continue
		slug = repo_slug(item)
		if slug in slugs and slugs[slug].lower() != item.lower():
			log("config_invalid", key="RUNNER_SCALER_REPOS", entry=item, reason="slug_collision", using="skipped")
			continue
		if item.lower() in (repo.lower() for repo in repos):
			continue
		slugs[slug] = item
		repos.append(item)
	return tuple(repos)


def _ci_repo(env: Mapping[str, str], log: LogFn) -> str:
	raw = env.get("RUNNER_SCALER_CI_REPO", "").strip()
	if not raw:
		return ""
	for allowed in CI_ALLOWED_REPOS:
		if raw.lower() == allowed.lower():
			return allowed
	log("config_invalid", key="RUNNER_SCALER_CI_REPO", entry=raw[:100], using="skipped")
	return ""


def _ssh_keys(env: Mapping[str, str], log: LogFn) -> tuple[str, ...]:
	keys: list[str] = []
	for item in re.split(r"[\s,]+", env.get("RUNNER_SCALER_SSH_KEYS", "").strip().lower()):
		if not item:
			continue
		if not SSH_KEY_RE.match(item):
			log("config_invalid", key="RUNNER_SCALER_SSH_KEYS", entry=item[:60], using="skipped")
			continue
		if item not in keys:
			keys.append(item)
	return tuple(keys)


MAX_SIZE_LABELS = 4


def _size_labels(env: Mapping[str, str], label: str, log: LogFn) -> tuple[tuple[str, str], ...]:
	pairs: list[tuple[str, str]] = []
	for item in re.split(r"[\s,]+", env.get("RUNNER_SCALER_SIZE_LABELS", "").strip()):
		if not item:
			continue
		extra, _, size = item.partition("=")
		if not (LABEL_RE.match(extra) and extra.startswith(f"{label}-") and not extra.startswith(f"{label}-ci-") and SLUG_RE.match(size)) or extra in (name for name, _ in pairs):
			log("config_invalid", key="RUNNER_SCALER_SIZE_LABELS", entry=item[:80], using="skipped")
			continue
		if len(pairs) >= MAX_SIZE_LABELS:
			log("config_invalid", key="RUNNER_SCALER_SIZE_LABELS", entry=item[:80], reason="too_many", using="skipped")
			continue
		pairs.append((extra, size))
	return tuple(pairs)


def from_env(env: Mapping[str, str], log: LogFn = default_log) -> Config:
	defaults = Config()
	label = _str(env, "RUNNER_SCALER_LABEL", defaults.label, LABEL_RE, log)
	config = Config(
		repos=_repos(env, log),
		label=label,
		size_labels=_size_labels(env, label, log),
		droplet_size=_str(env, "RUNNER_SCALER_DROPLET_SIZE", defaults.droplet_size, SLUG_RE, log),
		region=_str(env, "RUNNER_SCALER_REGION", defaults.region, SLUG_RE, log),
		image=_str(env, "RUNNER_SCALER_IMAGE", defaults.image, SLUG_RE, log),
		vpc_uuid=_str(env, "RUNNER_SCALER_VPC_UUID", defaults.vpc_uuid, UUID_RE, log),
		fallback_region=_str(env, "RUNNER_SCALER_FALLBACK_REGION", defaults.fallback_region, SLUG_RE, log),
		fallback_vpc_uuid=_str(env, "RUNNER_SCALER_FALLBACK_VPC_UUID", defaults.fallback_vpc_uuid, UUID_RE, log),
		public_url=_str({"RUNNER_SCALER_PUBLIC_URL": (env.get("RUNNER_SCALER_PUBLIC_URL", "").strip() or env.get("APP_URL", "").strip()).rstrip("/")}, "RUNNER_SCALER_PUBLIC_URL", defaults.public_url, PUBLIC_URL_RE, log),
		ssh_keys=_ssh_keys(env, log),
		max_droplets=_int(env, "RUNNER_SCALER_MAX_DROPLETS", defaults.max_droplets, 0, 500, log),
		max_droplets_per_repo=_int(env, "RUNNER_SCALER_MAX_DROPLETS_PER_REPO", defaults.max_droplets_per_repo, 0, 500, log),
		warm_pool=_int(env, "RUNNER_SCALER_WARM_POOL", defaults.warm_pool, 0, 100, log),
		warm_pool_max=_int(env, "RUNNER_SCALER_WARM_POOL_MAX", defaults.warm_pool_max, 0, 200, log),
		warm_rate_window_minutes=_int(env, "RUNNER_SCALER_WARM_RATE_WINDOW_MINUTES", defaults.warm_rate_window_minutes, 1, 120, log),
		warm_boot_minutes=_int(env, "RUNNER_SCALER_WARM_BOOT_MINUTES", defaults.warm_boot_minutes, 1, 30, log),
		warm_headroom_percent=_int(env, "RUNNER_SCALER_WARM_HEADROOM_PERCENT", defaults.warm_headroom_percent, 50, 1000, log),
		warm_window_minutes=_int(env, "RUNNER_SCALER_WARM_WINDOW_MINUTES", defaults.warm_window_minutes, 10, 1440, log),
		warm_max_age_minutes=_int(env, "RUNNER_SCALER_WARM_MAX_AGE_MINUTES", defaults.warm_max_age_minutes, 10, 1440, log),
		reconcile_seconds=_int(env, "RUNNER_SCALER_RECONCILE_SECONDS", defaults.reconcile_seconds, 30, 3600, log),
		full_scan_seconds=_int(env, "RUNNER_SCALER_FULL_SCAN_SECONDS", defaults.full_scan_seconds, 60, 86400, log),
		scan_max_runs=_int(env, "RUNNER_SCALER_SCAN_MAX_RUNS", defaults.scan_max_runs, 1, 100, log),
		register_timeout_seconds=_int(env, "RUNNER_SCALER_REGISTER_TIMEOUT_SECONDS", defaults.register_timeout_seconds, 120, 7200, log),
		boot_timeout_seconds=_int(env, "RUNNER_SCALER_BOOT_TIMEOUT_SECONDS", defaults.boot_timeout_seconds, 120, 7200, log),
		boot_spare_seconds=_int(env, "RUNNER_SCALER_BOOT_SPARE_SECONDS", defaults.boot_spare_seconds, 60, 7200, log),
		max_lifetime_minutes=_int(env, "RUNNER_SCALER_MAX_LIFETIME_MINUTES", defaults.max_lifetime_minutes, 30, 1440, log),
		queue_alert_minutes=_int(env, "RUNNER_SCALER_QUEUE_ALERT_MINUTES", defaults.queue_alert_minutes, 1, 1440, log),
		breaker_consecutive=_int(env, "RUNNER_SCALER_BREAKER_CONSECUTIVE", defaults.breaker_consecutive, 1, 100, log),
		breaker_window_minutes=_int(env, "RUNNER_SCALER_BREAKER_WINDOW_MINUTES", defaults.breaker_window_minutes, 1, 1440, log),
		breaker_fail_ratio=_float(env, "RUNNER_SCALER_BREAKER_FAIL_RATIO", defaults.breaker_fail_ratio, 0.0, 1.0, log),
		breaker_min_boots=_int(env, "RUNNER_SCALER_BREAKER_MIN_BOOTS", defaults.breaker_min_boots, 1, 1000, log),
		breaker_cooldown_minutes=_int(env, "RUNNER_SCALER_BREAKER_COOLDOWN_MINUTES", defaults.breaker_cooldown_minutes, 1, 1440, log),
		alert_cooldown_minutes=_int(env, "RUNNER_SCALER_ALERT_COOLDOWN_MINUTES", defaults.alert_cooldown_minutes, 1, 1440, log),
		ci_repo=_ci_repo(env, log),
		ci_max_droplets=_int(env, "RUNNER_SCALER_CI_MAX_DROPLETS", defaults.ci_max_droplets, 0, 500, log),
		ci_droplet_size=_str(env, "RUNNER_SCALER_CI_DROPLET_SIZE", defaults.ci_droplet_size, SLUG_RE, log),
		ci_small_droplet_size=_str(env, "RUNNER_SCALER_CI_SMALL_DROPLET_SIZE", defaults.ci_small_droplet_size, SLUG_RE, log),
		ci_8gb_jobs_variable=("" if env.get("RUNNER_SCALER_CI_8GB_JOBS_VARIABLE", "").strip().lower() == "off" else _str(env, "RUNNER_SCALER_CI_8GB_JOBS_VARIABLE", defaults.ci_8gb_jobs_variable, re.compile(r"^[A-Z][A-Z0-9_]{0,99}$"), log)),
		ci_overflow_variable=("" if env.get("RUNNER_SCALER_CI_OVERFLOW_VARIABLE", "").strip().lower() == "off" else _str(env, "RUNNER_SCALER_CI_OVERFLOW_VARIABLE", defaults.ci_overflow_variable, re.compile(r"^[A-Z][A-Z0-9_]{0,99}$"), log)),
		ci_queue_fallback_minutes=_int(env, "RUNNER_SCALER_CI_QUEUE_FALLBACK_MINUTES", defaults.ci_queue_fallback_minutes, 1, 120, log),
		ci_boot_failure_limit=_int(env, "RUNNER_SCALER_CI_BOOT_FAILURE_LIMIT", defaults.ci_boot_failure_limit, 1, 100, log),
		ci_boot_pause_minutes=_int(env, "RUNNER_SCALER_CI_BOOT_PAUSE_MINUTES", defaults.ci_boot_pause_minutes, 1, 1440, log),
		rerun_enabled=_bool(env, "RUNNER_SCALER_RERUN_ENABLED", defaults.rerun_enabled, log),
		boot_probe_enabled=_bool(env, "RUNNER_SCALER_BOOT_PROBE_ENABLED", defaults.boot_probe_enabled, log),
		boot_probe_timeout_seconds=_int(env, "RUNNER_SCALER_BOOT_PROBE_TIMEOUT_SECONDS", defaults.boot_probe_timeout_seconds, 1, 10, log),
		ci_move_stuck_runs=_bool(env, "RUNNER_SCALER_CI_MOVE_STUCK_RUNS", defaults.ci_move_stuck_runs, log),
		dry_run=_bool(env, "RUNNER_SCALER_DRY_RUN", defaults.dry_run, log),
		port=_int(env, "PORT", defaults.port, 1, 65535, log),
		do_token=env.get("RUNNER_SCALER_DO_TOKEN", "").strip(),
		gh_app_id=env.get("RUNNER_SCALER_GH_APP_ID", "").strip(),
		gh_app_private_key=env.get("RUNNER_SCALER_GH_APP_PRIVATE_KEY", "").replace("\\n", "\n").strip(),
		webhook_secret=env.get("RUNNER_SCALER_WEBHOOK_SECRET", "").strip(),
		tg_bot_secret=env.get("TG_BOT_SECRET", "").strip(),
		tg_chat_id=(env.get("TG_ADMIN_CHAT_ID", "") or env.get("TG_CHAT_ID", "")).strip(),
	)
	# A droplet is destroyed before it reaches this spare age, so no spare ever
	# starts (issue #11969). The value is kept; the log says the feature is inert.
	if config.boot_spare_seconds >= min(config.boot_timeout_seconds, config.register_timeout_seconds):
		log("config_invalid", key="RUNNER_SCALER_BOOT_SPARE_SECONDS", reason="not_below_boot_timeout", using=config.boot_spare_seconds)
	return config
