#!/usr/bin/env python3
"""Daily agent web egress allowlist review (Refs #10805, Phase 5; issue #11083).

Plan: docs/plans/agent-web-egress-self-learning-allowlist-plan.md, "Daily
review (Phase 5)". Runs only as steps of the `collect-logs` job in
.github/workflows/workflow-log-analysis.yml (06:00 UTC schedule, or a
workflow_dispatch with web_egress_review=true|dry_run). Standard library only.

Subcommands (one workflow step each, so each step holds only its own secrets):
  review    GH_TOKEN (GH_PAT). Reads the last 7 days of `web-egress-*`
            artifacts of this repository and the consumer repositories,
            counts refused demand, applies the gates (denylist, public suffix
            list, Tranco rank, RDAP domain age), adds at most
            WEB_EGRESS_AUTO_MAX_PER_DAY hosts to the probation list, refreshes
            and expires probation entries, and writes the report.
  deliver   GH_TOKEN / REPORT_PUSH_TOKEN (GH_PAT), DEFAULT_BRANCH. Commits the
            report (analysis/web-egress-review-<day>.md) and the probation
            file on auto/web-egress-review-<run_id>-<attempt> and opens the PR
            through scripts/workflow_log_analysis_deliver_report.sh with
            WLA_DELIVER_CONFIG_FILES set (the default branch takes no direct
            push since #8963).
  telegram  TG_BOT_SECRET / TG_ADMIN_CHAT_ID / ALERT_MSG_LEVEL. Sends the
            alert file, when one exists, through tg_helpers.sh.

Every handled outcome exits 0, so the daily job keeps its result.

Trust: artifact contents, Tranco, PSL and RDAP responses are untrusted. Hosts
are revalidated with web_egress_config.web_egress_valid_host, evidence strings
must match WEB_EGRESS_EVIDENCE_TOKEN_RE, artifacts and zip members are size
capped and read in memory only, fork-run artifacts are skipped, and run and
repository counts come from the GitHub artifact listing rather than from the
record tags. Artifact reads go through `gh api` so the token never follows the
blob-storage redirect; urllib is used only for the public lookups, without
credentials. Any lookup failure rejects the host (fail closed).

Log lines (stable prefixes):
  WEB_EGRESS_REVIEW host=<h|invalid> outcome=added|rejected|expired|refreshed|qualified reason=<r>
  WEB_EGRESS_REVIEW repo=<r> outcome=skipped reason=<t>
  WEB_EGRESS_REVIEW outcome=done|no_records|no_change|dry_run|disabled|circuit_open|invalid_output|pr_opened|push_refused|skipped|collecting ...
  WEB_EGRESS_REVIEW outcome=push_retry attempt=<n>/3 class=network|server_error wait=<s>
  WEB_EGRESS_REVIEW outcome=push_retry_stopped reason=deadline attempt=<n>/3
  WEB_EGRESS_REVIEW_TG outcome=sent|skipped reason=<r>
"""

import argparse
import datetime
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
if SCRIPT_DIR not in sys.path:
	sys.path.insert(0, SCRIPT_DIR)
import web_egress_config as wec  # noqa: E402

PREFIX = "WEB_EGRESS_REVIEW"
TG_PREFIX = "WEB_EGRESS_REVIEW_TG"
GATE_VERSION = "p5-1"
ARTIFACT_PREFIX = "web-egress-"
LOOKBACK_DAYS = 7
REFRESH_AFTER_DAYS = 7
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
MAX_MEMBER_BYTES = 5 * 1024 * 1024
MAX_MEMBERS = 64
MAX_LIST_PAGES = 30
MEMBER_RE = re.compile(r"^records-[A-Za-z0-9._-]+\.jsonl$")
REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
RUN_ID_RE = re.compile(r"^[0-9]{1,20}$")
SUBJECT_RE = re.compile(r"^[0-9]{1,10}$")
PR_URL_RE = re.compile(r"^https://github\.com/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/pull/[0-9]+$")
TRANCO_URL = "https://tranco-list.eu/top-1m.csv.zip"
PSL_URL = "https://publicsuffix.org/list/public_suffix_list.dat"
RDAP_URL = "https://rdap.org/domain/{domain}"
TRANCO_MAX_BYTES = 32 * 1024 * 1024
PSL_MAX_BYTES = 4 * 1024 * 1024
RDAP_MAX_BYTES = 1024 * 1024
HTTP_TIMEOUT = 30
GH_TIMEOUT = 120
USER_AGENT = "coding-workflows-web-egress-review/1 (+https://github.com/shubhodeep1/coding-workflows)"
PROBATION_REL = wec.WEB_EGRESS_PROBATION_PATH
DELIVER_BRANCH_PREFIX = "auto/web-egress-review"
DELIVER_DOC_PATTERN = r"^analysis/web-egress-review-[0-9]{4}-[0-9]{2}-[0-9]{2}(-[0-9]+)?\.md$"
TG_MAX_CHARS = 3500
# The review's own report artifact (web-egress-review-report) is not demand.
REVIEW_ARTIFACT_PREFIX = "web-egress-review-"
# Helper refusals raised before any PR exists: the pushed run branch is then
# deleted (best effort) so refused runs leave no orphan branch behind.
DELIVER_PRE_PR_REASONS = frozenset({
	"earlier_config_pr_open", "pr_list_failed", "unexpected_paths", "report_file_missing",
	"report_file_invalid", "delivery_config_invalid", "pr_body_lint_failed",
	"fetch_failed", "worktree_failed", "report_branch_invalid", "run_context_invalid",
	"token_missing", "section_base_invalid", "push_rejected_by_ruleset",
	# The helper's rename push (section 6b) fails before `gh pr create`. The
	# review's own push_failed returns before this set is consulted.
	"push_failed",
})
# The deliver step has `timeout-minutes: 10` (600 s). The worktree, commit,
# push and helper share one 420 s deadline, and each cleanup call (branch
# delete, worktree remove, prune) is capped at 30 s, so a hang ends in
# `push_refused` plus an alert before GitHub kills the step.
DELIVER_BUDGET_SECONDS = 420
DELIVER_CLEANUP_TIMEOUT = 30
# Branch push retry (#12108): a connection error in the push output (the
# checkout is a partial clone, so the push may also fetch missing objects over
# a second connection) is retried up to 3 attempts in total, waiting 5 s and
# then 15 s. A retry starts only while its wait plus the reserve still fits
# before the deliver deadline. Refusals (rulesets, protected branch, 401, 403)
# are checked first and never retried. The branch name belongs to one run and
# attempt, so a push the server already took is a no-op on the next try.
# Patterns follow scripts/review_autofix_step_push_pending_commits.sh.
DELIVER_PUSH_MAX_ATTEMPTS = 3
DELIVER_PUSH_RETRY_DELAYS = (5, 15)
DELIVER_PUSH_RETRY_RESERVE_SECONDS = 60
DELIVER_PUSH_REFUSED_RE = re.compile(
	r"GH013|GH006|protected branch|repository rule|push declined|Authentication failed|Permission to .* denied|\b40[13]\b",
	re.I,
)
DELIVER_PUSH_SERVER_ERROR_RE = re.compile(r"returned error: 5[0-9][0-9]|HTTP/?[0-9.]* 5[0-9][0-9]|Internal Server Error", re.I)
DELIVER_PUSH_TRANSIENT_RE = re.compile(
	r"GnuTLS|TLS connection|handshake failed|unexpected disconnect|early EOF|Could not resolve host|RPC failed|"
	r"Connection reset|Connection timed out|Operation timed out|Failed to connect|could not fetch .* from promisor remote|"
	r"returned error: 5[0-9][0-9]|HTTP/?[0-9.]* 5[0-9][0-9]|Internal Server Error",
	re.I,
)


class LookupFailed(Exception):
	pass


def log(text: str) -> None:
	print(f"{PREFIX} {text}", flush=True)


def _env_int(name: str, default: int, low: int, high: int) -> int:
	raw = os.environ.get(name, "").strip()
	if re.fullmatch(r"[0-9]{1,9}", raw):
		value = int(raw)
		if low <= value <= high:
			return value
	return default


def _env_true(name: str, default: bool) -> bool:
	raw = os.environ.get(name, "").strip().lower()
	if not raw:
		return default
	return raw not in ("false", "0", "no", "off")


def _now() -> datetime.datetime:
	return datetime.datetime.now(datetime.timezone.utc)


def _workdir() -> str:
	return os.environ.get("WEB_EGRESS_REVIEW_WORKDIR") or os.path.join(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir(), "web-egress-review")


def _output(key: str, value: str) -> None:
	path = os.environ.get("GITHUB_OUTPUT", "")
	if path:
		with open(path, "a", encoding="utf-8") as handle:
			handle.write(f"{key}={value}\n")


def _redact(text: str) -> str:
	return re.sub(r"(https?://)[^/@\s]+@", r"\1***@", text)


def _write_text(path: str, text: str) -> None:
	with open(path, "w", encoding="utf-8") as handle:
		handle.write(text)


def _append_alert(workdir: str, text: str) -> None:
	with open(os.path.join(workdir, "alert.txt"), "a", encoding="utf-8") as handle:
		handle.write(text.rstrip("\n") + "\n")


def _parse_ts(value: object) -> "datetime.datetime | None":
	if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+(Z|[+-][0-9]{2}:[0-9]{2})", value):
		return None
	try:
		parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		return None
	if parsed.tzinfo is None:
		return None
	return parsed.astimezone(datetime.timezone.utc)


# --- network seams (tests replace these) ------------------------------------

def gh_api(path: str, limit: int) -> bytes:
	"""`gh api <path>` stdout, at most `limit` bytes. Raises on any failure."""
	proc = subprocess.run(["gh", "api", path], capture_output=True, timeout=GH_TIMEOUT, check=False)
	if proc.returncode != 0:
		raise RuntimeError("gh_failed")
	if len(proc.stdout) > limit:
		raise RuntimeError("too_large")
	return proc.stdout


def http_get(url: str, limit: int) -> bytes:
	"""Public, unauthenticated GET with a timeout and a size cap."""
	if not url.startswith("https://"):
		raise LookupFailed("scheme")
	request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
	try:
		with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:  # noqa: S310 (https only)
			data = response.read(limit + 1)
	except Exception as error:  # network, TLS, HTTP status: all fail closed
		raise LookupFailed(type(error).__name__) from None
	if len(data) > limit:
		raise LookupFailed("too_large")
	return data


# --- collect ------------------------------------------------------------------

def review_repos(root: str, counters: "dict | None" = None) -> list:
	"""This repository plus the consumers. An unreadable or invalid registry
	increments counters["incomplete_reads"]: consumer usage is then unknown."""
	repos = []
	own = os.environ.get("GITHUB_REPOSITORY", "")
	if REPO_RE.fullmatch(own):
		repos.append(own)
	try:
		with open(os.path.join(root, ".github", "ai", "consumer_repos.json"), encoding="utf-8") as handle:
			consumers = json.load(handle)
	except (OSError, ValueError):
		consumers = None
	if not isinstance(consumers, list) and counters is not None:
		counters["incomplete_reads"] += 1
		log("outcome=collecting reason=consumer_registry_unreadable")
	if isinstance(consumers, list):
		for repo in consumers:
			if not isinstance(repo, str) or not REPO_RE.fullmatch(repo) or ".." in repo:
				# A consumer that cannot be read is usage of unknown extent:
				# hold expiry (incomplete_reads), as for an unreadable registry.
				if counters is not None:
					counters["incomplete_reads"] += 1
					log("outcome=collecting reason=consumer_entry_invalid")
				continue
			if repo not in repos:
				repos.append(repo)
	return repos


def list_artifacts(repo: str, now: datetime.datetime, counters: "dict | None" = None) -> list:
	"""Unexpired same-repository web-egress artifacts of the last 7 days, newest first.

	A skipped over-size artifact or a page-capped listing increments
	counters["incomplete_reads"] (usage evidence that was not read)."""
	cutoff = now - datetime.timedelta(days=LOOKBACK_DAYS)
	found = []
	for page in range(1, MAX_LIST_PAGES + 1):
		data = json.loads(gh_api(f"repos/{repo}/actions/artifacts?per_page=100&page={page}", 16 * 1024 * 1024).decode("utf-8"))
		artifacts = data.get("artifacts") if isinstance(data, dict) else None
		if not isinstance(artifacts, list) or not artifacts:
			break
		older = False
		for artifact in artifacts:
			if not isinstance(artifact, dict):
				continue
			created = _parse_ts(artifact.get("created_at"))
			if created is None:
				continue
			if created < cutoff:
				older = True
				break
			name = artifact.get("name")
			run = artifact.get("workflow_run")
			if not isinstance(name, str) or not name.startswith(ARTIFACT_PREFIX) or artifact.get("expired") is not False:
				continue
			if name.startswith(REVIEW_ARTIFACT_PREFIX):
				continue
			if not isinstance(run, dict):
				continue
			repo_id = run.get("repository_id")
			head_id = run.get("head_repository_id")
			# Fork-PR runs could forge demand records: same-repository runs only.
			if type(repo_id) is not int or repo_id != head_id:
				continue
			artifact_id = artifact.get("id")
			run_id = run.get("id")
			size = artifact.get("size_in_bytes")
			if type(artifact_id) is not int or type(run_id) is not int or type(size) is not int:
				continue
			if size > MAX_ARTIFACT_BYTES:
				log(f"repo={repo} outcome=skipped reason=artifact_too_large artifact={artifact_id}")
				if counters is not None:
					counters["incomplete_reads"] += 1
				continue
			found.append({"repo": repo, "id": artifact_id, "run_id": str(run_id), "created": created})
		if older or len(artifacts) < 100:
			break
	else:
		# Page cap reached before the 7-day cutoff: older demand is not read.
		log(f"repo={repo} outcome=skipped reason=listing_truncated pages={MAX_LIST_PAGES}")
		if counters is not None:
			counters["incomplete_reads"] += 1
	return found


def parse_record(line: bytes) -> "tuple[str, dict | None]":
	"""("ok", record) | ("malformed", None) | ("invalid_host", None)."""
	try:
		record = json.loads(line.decode("utf-8"))
	except (UnicodeDecodeError, ValueError, RecursionError):
		return "malformed", None
	if not isinstance(record, dict):
		return "malformed", None
	for key in ("host", "tier", "outcome", "reason", "ts"):
		if not isinstance(record.get(key), str):
			return "malformed", None
	subject = record.get("subject", "")
	if not isinstance(subject, str):
		return "malformed", None
	if not wec.web_egress_valid_host(record["host"]):
		return "invalid_host", None
	stamp = _parse_ts(record["ts"])
	if stamp is None:
		return "malformed", None
	return "ok", {
		"host": record["host"],
		"tier": record["tier"],
		"outcome": record["outcome"],
		"reason": record["reason"],
		"day": stamp.date().isoformat(),
		"subject": subject if SUBJECT_RE.fullmatch(subject) else "",
	}


def parse_artifact_zip(blob: bytes, counters: dict) -> list:
	"""Records of every records-*.jsonl member; nothing is extracted to disk."""
	records = []
	try:
		archive = zipfile.ZipFile(io.BytesIO(blob))
		infos = archive.infolist()
		if len(infos) > MAX_MEMBERS:
			counters["skipped_members"] += len(infos)
			# Usage records were dropped unread: hold expiry (incomplete_reads).
			counters["incomplete_reads"] += 1
			return []
		for info in infos:
			if not MEMBER_RE.fullmatch(info.filename):
				# Not a record file: no usage evidence is lost.
				counters["skipped_members"] += 1
				continue
			if info.file_size > MAX_MEMBER_BYTES:
				counters["skipped_members"] += 1
				counters["incomplete_reads"] += 1
				continue
			with archive.open(info) as handle:
				data = handle.read(MAX_MEMBER_BYTES + 1)
			if len(data) > MAX_MEMBER_BYTES:
				counters["skipped_members"] += 1
				counters["incomplete_reads"] += 1
				continue
			for line in data.splitlines():
				if not line.strip():
					continue
				status, record = parse_record(line)
				if status == "ok":
					records.append(record)
				else:
					counters[status] += 1
	except Exception:  # bad zip, encryption, unsupported compression: skip the artifact
		counters["bad_artifacts"] += 1
		return []
	return records


def collect_records(root: str, now: datetime.datetime, counters: dict) -> list:
	max_artifacts = _env_int("WEB_EGRESS_REVIEW_MAX_ARTIFACTS", 300, 1, 5000)
	candidates = []
	for repo in review_repos(root, counters):
		try:
			candidates.extend(list_artifacts(repo, now, counters))
		except Exception:
			counters["skipped_repos"] += 1
			log(f"repo={repo} outcome=skipped reason=artifact_list_failed")
	candidates.sort(key=lambda item: item["created"], reverse=True)
	if len(candidates) > max_artifacts:
		log(f"outcome=collecting truncated=true artifacts={len(candidates)} max={max_artifacts}")
		candidates = candidates[:max_artifacts]
		counters["incomplete_reads"] += 1
	records = []
	window_start = (now - datetime.timedelta(days=LOOKBACK_DAYS)).date().isoformat()
	today = now.date().isoformat()
	for artifact in candidates:
		try:
			blob = gh_api(f"repos/{artifact['repo']}/actions/artifacts/{artifact['id']}/zip", MAX_ARTIFACT_BYTES)
		except Exception:
			counters["bad_artifacts"] += 1
			log(f"repo={artifact['repo']} outcome=skipped reason=artifact_download_failed artifact={artifact['id']}")
			continue
		counters["artifacts"] += 1
		for record in parse_artifact_zip(blob, counters):
			if not window_start <= record["day"] <= today:
				counters["malformed"] += 1
				continue
			# Run and repository identity come from the artifact listing, not
			# from the record tags.
			record["repo"] = artifact["repo"]
			record["run_id"] = artifact["run_id"]
			records.append(record)
	counters["records"] = len(records)
	return records


# --- demand and gates ---------------------------------------------------------

def compute_demand(records: list, listed: set) -> dict:
	demand = {}
	for record in records:
		if record["outcome"] != "refused" or record["reason"] != "host_not_allowed" or record["host"] in listed:
			continue
		entry = demand.setdefault(record["host"], {"runs": set(), "repos": set(), "subjects": set(), "days": set()})
		entry["runs"].add((record["repo"], record["run_id"]))
		entry["repos"].add(record["repo"])
		if record["subject"]:
			entry["subjects"].add((record["repo"], record["subject"]))
		entry["days"].add(record["day"])
	return demand


def parse_psl(text: str) -> dict:
	rules, wildcards, exceptions = set(), set(), set()
	for raw in text.splitlines():
		line = raw.strip()
		if not line or line.startswith("//"):
			continue
		rule = line.split()[0].lower()
		if rule.startswith("!"):
			exceptions.add(rule[1:])
		elif rule.startswith("*."):
			wildcards.add(rule[2:])
		else:
			rules.add(rule)
	if not rules:
		raise LookupFailed("psl_empty")
	return {"rules": rules, "wildcards": wildcards, "exceptions": exceptions}


def registrable_domain(host: str, psl: dict) -> "str | None":
	"""The registrable domain (public suffix plus one label), or None."""
	labels = host.split(".")
	count = len(labels)
	suffix_len = 1
	for index in range(count):
		if ".".join(labels[index:]) in psl["exceptions"]:
			suffix_len = count - index - 1
			break
	else:
		for index in range(count):
			candidate = ".".join(labels[index:])
			if candidate in psl["rules"]:
				suffix_len = count - index
				break
			if index + 1 < count and ".".join(labels[index + 1:]) in psl["wildcards"]:
				suffix_len = count - index
				break
	if suffix_len >= count:
		return None
	return ".".join(labels[-(suffix_len + 1):])


class Lookups:
	"""Lazy, cached public lookups. Every failure raises LookupFailed."""

	def __init__(self, max_rank: int) -> None:
		self.max_rank = max_rank
		self._psl = None
		self._tranco = None
		self._failed = set()

	def psl(self) -> dict:
		if "psl" in self._failed:
			raise LookupFailed("psl")
		if self._psl is None:
			try:
				self._psl = parse_psl(http_get(PSL_URL, PSL_MAX_BYTES).decode("utf-8"))
			except (LookupFailed, UnicodeDecodeError):
				self._failed.add("psl")
				raise LookupFailed("psl") from None
		return self._psl

	def tranco(self) -> dict:
		if "tranco" in self._failed:
			raise LookupFailed("tranco")
		if self._tranco is None:
			try:
				self._tranco = self._load_tranco(http_get(TRANCO_URL, TRANCO_MAX_BYTES))
			except Exception:
				self._failed.add("tranco")
				raise LookupFailed("tranco") from None
		return self._tranco

	def _load_tranco(self, blob: bytes) -> dict:
		ranks = {}
		with zipfile.ZipFile(io.BytesIO(blob)) as archive:
			names = [info for info in archive.infolist() if info.filename.endswith(".csv")]
			if len(names) != 1:
				raise LookupFailed("tranco_shape")
			with archive.open(names[0]) as raw:
				text = io.TextIOWrapper(raw, encoding="utf-8", errors="strict")
				for line in text:
					rank_text, _, domain = line.strip().partition(",")
					if not rank_text.isdigit():
						raise LookupFailed("tranco_line")
					rank = int(rank_text)
					if rank > self.max_rank:
						break
					domain = domain.strip().lower()
					if domain and domain not in ranks:
						ranks[domain] = rank
		if not ranks:
			raise LookupFailed("tranco_empty")
		return ranks

	def registered_at(self, domain: str) -> datetime.date:
		try:
			data = json.loads(http_get(RDAP_URL.format(domain=domain), RDAP_MAX_BYTES).decode("utf-8"))
		except (LookupFailed, UnicodeDecodeError, ValueError, RecursionError):
			raise LookupFailed("rdap") from None
		events = data.get("events") if isinstance(data, dict) else None
		if not isinstance(events, list):
			raise LookupFailed("rdap_events")
		for event in events:
			if isinstance(event, dict) and event.get("eventAction") == "registration":
				stamp = _parse_ts(event.get("eventDate"))
				if stamp is not None:
					return stamp.date()
		raise LookupFailed("rdap_registration")


def gate_host(host: str, deny: dict, lookups: Lookups, today: datetime.date, min_age_days: int) -> dict:
	"""Gates in order: denylist, denylist parent, PSL, Tranco, RDAP. Returns a decision dict."""
	if wec.web_egress_host_denied(host, deny):
		return {"ok": False, "reason": "denylist"}
	# A parent of a denylist entry (afraid.org for freedns.afraid.org) is
	# refused before any lookup (Refs #11279).
	if wec.web_egress_host_is_denylist_parent(host, deny):
		return {"ok": False, "reason": "denylist_parent"}
	try:
		domain = registrable_domain(host, lookups.psl())
		if domain is None:
			return {"ok": False, "reason": "no_registrable"}
		ranks = lookups.tranco()
		found = [ranks[name] for name in (host, domain) if name in ranks]
		if not found:
			return {"ok": False, "reason": "tranco_rank", "domain": domain}
		rank = min(found)
		registered = lookups.registered_at(domain)
	except LookupFailed:
		return {"ok": False, "reason": "lookup_failed"}
	if (today - registered).days < min_age_days:
		return {"ok": False, "reason": "domain_age", "domain": domain, "tranco_rank": rank, "registered_at": registered.isoformat()}
	return {"ok": True, "reason": "gates_passed", "domain": domain, "tranco_rank": rank, "registered_at": registered.isoformat()}


# --- probation update -----------------------------------------------------------

def build_evidence(host: str, stats: dict, decision: dict) -> dict:
	server = os.environ.get("GITHUB_SERVER_URL") or "https://github.com"
	run_urls = []
	for repo, run_id in sorted(stats["runs"]):
		url = f"{server}/{repo}/actions/runs/{run_id}"
		if wec.web_egress_valid_token(url) and len(run_urls) < 10:
			run_urls.append(url)
	repos = [repo for repo in sorted(stats["repos"]) if wec.web_egress_valid_token(repo)][:20]
	subjects = [f"{repo}#{subject}" for repo, subject in sorted(stats["subjects"])]
	subjects = [item for item in subjects if wec.web_egress_valid_token(item)][:20]
	evidence = {
		"runs": min(len(stats["runs"]), 10_000_000),
		"days": min(len(stats["days"]), 10_000_000),
		"run_urls": run_urls,
		"repos": repos,
		"subjects": subjects,
		"gate_version": GATE_VERSION,
	}
	if type(decision.get("tranco_rank")) is int and 1 <= decision["tranco_rank"] <= 1_000_000:
		evidence["tranco_rank"] = decision["tranco_rank"]
	if wec.web_egress_valid_date(decision.get("registered_at")):
		evidence["registered_at"] = decision["registered_at"]
	return evidence


def update_probation(probation: dict, records: list, additions: list, today: datetime.date, expiry_days: int, expire: bool = True) -> dict:
	"""Refresh, expire and append. Legacy string entries are never touched.

	expire=False keeps entries past expiry: used when usage evidence is
	incomplete (skipped_repos, bad_artifacts, incomplete_reads or malformed > 0), so
	absence of use is not confirmed.
	"""
	legacy = set(probation["legacy_hosts"])
	seen = {}
	for record in records:
		if record["tier"] == "probation" and record["outcome"] == "allowed":
			if record["day"] > seen.get(record["host"], ""):
				seen[record["host"]] = record["day"]
	items, refreshed, expired = [], [], []
	for entry in probation["entries"]:
		host = entry["host"]
		if host in legacy:
			items.append(host)
			continue
		entry = dict(entry)
		stored = entry.get("last_seen_at") or entry.get("added_at")
		last_seen = seen.get(host)
		if last_seen and (not stored or (datetime.date.fromisoformat(last_seen) - datetime.date.fromisoformat(stored)).days > REFRESH_AFTER_DAYS):
			entry["last_seen_at"] = last_seen
			stored = last_seen
			refreshed.append(host)
		if expire and stored and (today - datetime.date.fromisoformat(stored)).days > expiry_days:
			expired.append(host)
			continue
		items.append(entry)
	day = today.isoformat()
	for host, evidence in additions:
		items.append({"host": host, "added_at": day, "last_seen_at": day, "evidence": evidence})
	return {"items": items, "refreshed": refreshed, "expired": expired}


def _probation_text(items: list) -> str:
	return json.dumps({"version": 1, "hosts": items}, indent=2) + "\n"


def _revalidate(text: str, deny: dict) -> bool:
	with tempfile.TemporaryDirectory() as tmp:
		path = os.path.join(tmp, os.path.basename(PROBATION_REL))
		_write_text(path, text)
		try:
			loaded = wec.load_web_egress_list(path, "probation")
		except wec.WebEgressConfigError:
			return False
	return not any(wec.web_egress_host_denied(host, deny) or wec.web_egress_host_is_denylist_parent(host, deny)
		for host in loaded["hosts"])


# --- report ---------------------------------------------------------------------

def render_report(day: str, mode: str, counters: dict, decisions: list, update: dict, outcome: str) -> str:
	lines = [
		f"# Web egress allowlist review {day}",
		"",
		f"- Outcome: `{outcome}`",
		f"- Mode: `{mode}`",
		f"- Gate version: `{GATE_VERSION}`",
		f"- Artifacts read: {counters['artifacts']}; records: {counters['records']}; malformed lines: {counters['malformed']}; "
		f"invalid hosts: {counters['invalid_host']}; skipped members: {counters['skipped_members']}; "
		f"unreadable artifacts: {counters['bad_artifacts']}; skipped repositories: {counters['skipped_repos']}; "
		f"incomplete reads: {counters.get('incomplete_reads', 0)}",
		"",
		"## Demand decisions",
		"",
	]
	if decisions:
		lines += ["| Host | Decision | Reason | Runs | Repos | Subjects | Days | Tranco rank | Registered |", "|---|---|---|---|---|---|---|---|---|"]
		for item in decisions:
			lines.append(
				f"| `{item['host']}` | {item['decision']} | {item['reason']} | {item['runs']} | {item['repos']} | {item['subjects']} | "
				f"{item['days']} | {item.get('tranco_rank', '-')} | {item.get('registered_at', '-')} |"
			)
	else:
		lines.append("No refused demand for hosts outside the lists.")
	lines += ["", "## Probation upkeep", ""]
	lines.append("- Refreshed: " + (", ".join(f"`{h}`" for h in update.get("refreshed", [])) or "none"))
	lines.append("- Expired: " + (", ".join(f"`{h}`" for h in update.get("expired", [])) or "none"))
	added = [item for item in decisions if item["decision"] == "added"]
	for item in added:
		evidence = item.get("evidence", {})
		lines += ["", f"### Evidence for `{item['host']}`", ""]
		for url in evidence.get("run_urls", []):
			lines.append(f"- Run: {url}")
		for subject in evidence.get("subjects", []):
			lines.append(f"- Subject: `{subject}`")
	return "\n".join(lines) + "\n"


# --- subcommands ---------------------------------------------------------------

def cmd_review(root: str, workdir: str) -> int:
	os.makedirs(workdir, exist_ok=True)
	for name in ("probation.json", "alert.txt", "report.md", "decisions.json"):
		try:
			os.unlink(os.path.join(workdir, name))
		except FileNotFoundError:
			pass
	now = _now()
	today = now.date()
	day = today.isoformat()
	_output("day", day)
	# Fail closed like the stage switch watch: only unset/empty or "true" is on.
	enabled = os.environ.get("WEB_EGRESS_AUTO_ALLOWLIST_ENABLED", "").strip().lower() in ("", "true")
	dry_run = _env_true("WEB_EGRESS_REVIEW_DRY_RUN", False)
	mode = "dry_run" if dry_run else ("disabled" if not enabled else "apply")
	thresholds = {
		"runs": _env_int("WEB_EGRESS_AUTO_MIN_RUNS", 2, 1, 100000),
		"repos": _env_int("WEB_EGRESS_AUTO_MIN_REPOS", 1, 1, 1000),
		"subjects": _env_int("WEB_EGRESS_AUTO_MIN_SUBJECTS", 1, 0, 100000),
		"days": _env_int("WEB_EGRESS_AUTO_MIN_DAYS", 1, 1, LOOKBACK_DAYS + 1),
	}
	max_per_day = _env_int("WEB_EGRESS_AUTO_MAX_PER_DAY", 3, 0, 100)
	max_rank = _env_int("WEB_EGRESS_TRANCO_MAX_RANK", 100000, 1, 1_000_000)
	min_age = _env_int("WEB_EGRESS_MIN_DOMAIN_AGE_DAYS", 365, 0, 36500)
	expiry_days = _env_int("WEB_EGRESS_PROBATION_EXPIRY_DAYS", 90, 1, 3650)
	try:
		allowlist = wec.load_web_egress_list(os.path.join(root, wec.WEB_EGRESS_ALLOWLIST_PATH), "allowlist")
		probation = wec.load_web_egress_list(os.path.join(root, PROBATION_REL), "probation")
		denylist = wec.load_web_egress_list(os.path.join(root, wec.WEB_EGRESS_DENYLIST_PATH), "denylist")
	except wec.WebEgressConfigError as error:
		log(f"outcome=skipped reason=lists_invalid file={re.sub(r'[^A-Za-z0-9._-]', '_', error.file)} token={error.token}")
		_output("changed", "false")
		_output("alert", "false")
		return 0
	deny = {"suffixes": denylist["suffixes"], "hosts": denylist["hosts"]}
	listed = set(allowlist["hosts"]) | set(probation["hosts"]) | set(wec.WEB_EGRESS_PINNED_HOSTS)
	counters = {key: 0 for key in ("artifacts", "records", "malformed", "invalid_host", "skipped_members", "bad_artifacts", "skipped_repos", "incomplete_reads")}
	records = collect_records(root, now, counters)
	if counters["invalid_host"]:
		log(f"host=invalid outcome=rejected reason=host_invalid count={counters['invalid_host']}")
	# Expiry is a removal: it needs complete usage evidence, so a failed
	# listing, an unread artifact (download, zip, size or count cap), a
	# page-capped listing, an unreadable consumer registry or entry, or a
	# discarded malformed record line (it may have been a probation use)
	# never counts as "not used".
	expire = (counters["skipped_repos"] == 0 and counters["bad_artifacts"] == 0 and counters["incomplete_reads"] == 0
		and counters["malformed"] == 0)
	if not expire:
		log(f"outcome=collecting reason=expiry_held skipped_repos={counters['skipped_repos']} "
			f"bad_artifacts={counters['bad_artifacts']} incomplete_reads={counters['incomplete_reads']} "
			f"malformed={counters['malformed']}")
	# An empty window still runs the expiry pass when an entry is due to expire.
	if not records and not (enabled and update_probation(probation, [], [], today, expiry_days, expire)["expired"]):
		log(f"outcome=no_records artifacts={counters['artifacts']} skipped_repos={counters['skipped_repos']}")
		_write_text(os.path.join(workdir, "report.md"), render_report(day, mode, counters, [], {}, "no_records"))
		_output("report_path", os.path.join(workdir, "report.md"))
		_output("changed", "false")
		_output("alert", "false")
		return 0
	demand = compute_demand(records, listed)
	lookups = Lookups(max_rank)
	decisions, qualified = [], []
	for host in sorted(demand):
		stats = demand[host]
		counts = {key: len(stats[key]) for key in ("runs", "repos", "subjects", "days")}
		item = {"host": host, **counts}
		short = next((key for key in ("runs", "repos", "subjects", "days") if counts[key] < thresholds[key]), None)
		if short:
			item.update(decision="rejected", reason=f"below_min_{short}")
		else:
			result = gate_host(host, deny, lookups, today, min_age)
			for key in ("tranco_rank", "registered_at"):
				if key in result:
					item[key] = result[key]
			if result["ok"]:
				item.update(decision="qualified", reason="gates_passed", evidence=build_evidence(host, stats, result))
				qualified.append(item)
			else:
				item.update(decision="rejected", reason=result["reason"])
		decisions.append(item)
	update = {"items": None, "refreshed": [], "expired": []}
	outcome = "done"
	alert_lines = []
	if not enabled:
		outcome = "disabled"
	elif len(qualified) > max_per_day:
		outcome = "circuit_open"
		for item in qualified:
			item.update(decision="held", reason="circuit_open")
		alert_lines.append(f"Web egress review {day}: circuit open, {len(qualified)} hosts qualified (max {max_per_day}); none added: "
			+ ", ".join(item["host"] for item in qualified))
	if enabled:
		additions = []
		if outcome != "circuit_open":
			for item in qualified:
				item.update(decision="added", reason="gates_passed")
				additions.append((item["host"], item["evidence"]))
		update = update_probation(probation, records, additions, today, expiry_days, expire)
	for item in decisions:
		log(f"host={item['host']} outcome={item['decision']} reason={item['reason']} runs={item['runs']} repos={item['repos']} "
			f"subjects={item['subjects']} days={item['days']} mode={mode}")
	for host in update["refreshed"]:
		log(f"host={host} outcome=refreshed reason=seen mode={mode}")
	for host in update["expired"]:
		log(f"host={host} outcome=expired reason=not_seen_{expiry_days}d mode={mode}")
	changed = False
	added_hosts = [item["host"] for item in decisions if item["decision"] == "added"]
	if enabled and update["items"] is not None:
		text = _probation_text(update["items"])
		with open(os.path.join(root, PROBATION_REL), encoding="utf-8") as handle:
			current = handle.read()
		if text != current and json.loads(text) != json.loads(current):
			if not _revalidate(text, deny):
				outcome = "invalid_output"
				alert_lines.append(f"Web egress review {day}: the new probation list failed validation; nothing delivered.")
			elif not dry_run:
				_write_text(os.path.join(workdir, "probation.json"), text)
				changed = True
		if changed and (added_hosts or update["expired"]):
			summary = f"Web egress review {day}: probation +{len(added_hosts)} -{len(update['expired'])}."
			if added_hosts:
				summary += " Added: " + ", ".join(added_hosts) + "."
			if update["expired"]:
				summary += " Expired: " + ", ".join(update["expired"]) + "."
			alert_lines.append(summary)
	if dry_run:
		outcome = "dry_run" if outcome in ("done", "circuit_open") else outcome
		alert_lines = []
	elif outcome == "done" and not changed:
		outcome = "no_change"
	report = render_report(day, mode, counters, decisions, update, outcome)
	_write_text(os.path.join(workdir, "report.md"), report)
	_write_text(os.path.join(workdir, "decisions.json"), json.dumps({
		"day": day, "added": added_hosts if changed else [], "expired": update["expired"] if changed else [],
		"refreshed": update["refreshed"] if changed else [], "outcome": outcome,
	}, indent=2) + "\n")
	if alert_lines:
		for line in alert_lines:
			_append_alert(workdir, line)
	log(f"outcome={outcome} mode={mode} records={counters['records']} candidates={len(demand)} qualified={len(qualified)} "
		f"added={len(added_hosts) if changed else 0} expired={len(update['expired']) if changed else 0} changed={'true' if changed else 'false'}")
	_output("report_path", os.path.join(workdir, "report.md"))
	_output("changed", "true" if changed else "false")
	_output("alert", "true" if alert_lines else "false")
	return 0


def _git(args: list, cwd: str, env: "dict | None" = None, timeout: float = 300) -> subprocess.CompletedProcess:
	return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False)


def _deliver_push_retry_class(output: str) -> str:
	"""The retry class of a failed push: "network", "server_error" or "" (no retry).

	The output is untrusted remote text; only fixed tokens come back."""
	if DELIVER_PUSH_REFUSED_RE.search(output):
		return ""
	if DELIVER_PUSH_SERVER_ERROR_RE.search(output):
		return "server_error"
	if DELIVER_PUSH_TRANSIENT_RE.search(output):
		return "network"
	return ""


def _refuse(workdir: str, reason: str, day: str) -> int:
	log(f"outcome=push_refused reason={reason}")
	_append_alert(workdir, f"Web egress review {day}: delivery refused (reason={reason}); the probation change was not opened as a pull request.")
	_output("alert", "true")
	return 0


def cmd_deliver(root: str, workdir: str) -> int:
	probation_path = os.path.join(workdir, "probation.json")
	report_path = os.path.join(workdir, "report.md")
	day = _now().date().isoformat()
	summary = {}
	try:
		with open(os.path.join(workdir, "decisions.json"), encoding="utf-8") as handle:
			summary = json.load(handle)
	except (OSError, ValueError):
		summary = {}
	if isinstance(summary, dict) and wec.web_egress_valid_date(summary.get("day")):
		day = summary["day"]
	if not os.path.isfile(probation_path) or not os.path.isfile(report_path):
		log("outcome=skipped reason=nothing_to_deliver")
		return 0
	if not os.environ.get("REPORT_PUSH_TOKEN") or not os.environ.get("GH_TOKEN"):
		return _refuse(workdir, "token_missing", day)
	run_id = os.environ.get("GITHUB_RUN_ID", "")
	attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "") or "1"
	if not RUN_ID_RE.fullmatch(run_id) or not RUN_ID_RE.fullmatch(attempt):
		return _refuse(workdir, "run_context_invalid", day)
	branch = f"{DELIVER_BRANCH_PREFIX}-{run_id}-{attempt}"
	report_rel = f"analysis/web-egress-review-{day}.md"
	suffix = 2
	while os.path.exists(os.path.join(root, report_rel)):
		report_rel = f"analysis/web-egress-review-{day}-{suffix}.md"
		suffix += 1
	added = [h for h in summary.get("added", []) if wec.web_egress_valid_host(h)] if isinstance(summary, dict) else []
	expired = [h for h in summary.get("expired", []) if wec.web_egress_valid_host(h)] if isinstance(summary, dict) else []
	work = tempfile.mkdtemp(prefix="web-egress-review-deliver.", dir=os.environ.get("RUNNER_TEMP") or None)
	worktree = os.path.join(work, "wt")
	deadline = time.monotonic() + DELIVER_BUDGET_SECONDS

	def time_left() -> float:
		return max(1.0, deadline - time.monotonic())

	def delete_run_branch(env: dict) -> None:
		# Best effort: a refused run leaves no orphan branch behind.
		try:
			_git(["push", "origin", "--delete", f"refs/heads/{branch}"], worktree, env, DELIVER_CLEANUP_TIMEOUT)
		except subprocess.TimeoutExpired:
			pass

	try:
		proc = _git(["worktree", "add", "--detach", worktree, "HEAD"], root, None, time_left())
		if proc.returncode != 0:
			sys.stderr.write(_redact(proc.stdout + proc.stderr))
			return _refuse(workdir, "worktree_failed", day)
		os.makedirs(os.path.join(worktree, "analysis"), exist_ok=True)
		shutil.copyfile(report_path, os.path.join(worktree, report_rel))
		shutil.copyfile(probation_path, os.path.join(worktree, PROBATION_REL))
		body = [f"Added: {', '.join(added) or 'none'}", f"Expired: {', '.join(expired) or 'none'}", "", f"Report-file: {report_rel}"]
		for args in (
			["add", "--", report_rel, PROBATION_REL],
			["-c", "user.name=github-actions[bot]", "-c", "user.email=github-actions[bot]@users.noreply.github.com",
				"commit", "-q", "-m", f"chore(web-egress): probation +{len(added)} -{len(expired)}", "-m", "\n".join(body)],
		):
			proc = _git(args, worktree, None, time_left())
			if proc.returncode != 0:
				sys.stderr.write(_redact(proc.stdout + proc.stderr))
				return _refuse(workdir, "commit_failed", day)
		push_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_CONFIG_")}
		# One-shot credential helper (token never on argv). The empty
		# extraheader value resets a github.token header the checkout may
		# have persisted (read-only token), which git would send otherwise.
		push_env.update({
			"GIT_CONFIG_COUNT": "2",
			"GIT_CONFIG_KEY_0": "credential.helper",
			"GIT_CONFIG_VALUE_0": '!f() { printf "username=x-access-token\\npassword=%s\\n" "${REPORT_PUSH_TOKEN}"; }; f',
			"GIT_CONFIG_KEY_1": "http.https://github.com/.extraheader",
			"GIT_CONFIG_VALUE_1": "",
		})
		for push_attempt in range(1, DELIVER_PUSH_MAX_ATTEMPTS + 1):
			push_timeout = time_left()
			if push_attempt > 1:
				# A retried push keeps half the reserve for the delivery helper;
				# one that runs past it takes the push_timeout path below, which
				# deletes the run branch (#12108).
				push_timeout = max(1.0, push_timeout - DELIVER_PUSH_RETRY_RESERVE_SECONDS / 2)
			try:
				proc = _git(["push", "origin", f"HEAD:refs/heads/{branch}"], worktree, push_env, push_timeout)
			except subprocess.TimeoutExpired:
				# The remote may have taken the ref after the client gave up.
				delete_run_branch(push_env)
				return _refuse(workdir, "push_timeout", day)
			if proc.returncode == 0:
				break
			push_output = _redact(proc.stdout + proc.stderr)
			sys.stderr.write(push_output)
			retry_class = _deliver_push_retry_class(push_output)
			give_up = not retry_class or push_attempt >= DELIVER_PUSH_MAX_ATTEMPTS
			if not give_up:
				delay = DELIVER_PUSH_RETRY_DELAYS[min(push_attempt - 1, len(DELIVER_PUSH_RETRY_DELAYS) - 1)]
				if deadline - time.monotonic() < delay + DELIVER_PUSH_RETRY_RESERVE_SECONDS:
					log(f"outcome=push_retry_stopped reason=deadline attempt={push_attempt}/{DELIVER_PUSH_MAX_ATTEMPTS}")
					give_up = True
				else:
					log(f"outcome=push_retry attempt={push_attempt}/{DELIVER_PUSH_MAX_ATTEMPTS} class={retry_class} wait={delay}")
					time.sleep(delay)
					continue
			if retry_class:
				# The server may have taken the ref before the connection dropped.
				delete_run_branch(push_env)
			return _refuse(workdir, "push_failed", day)
		helper_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_CONFIG_")}
		helper_env.update({
			"REPORT_BRANCH": branch,
			"REPORT_FILE": report_rel,
			"PURGED_DOCS": "",
			"WLA_DELIVER_BRANCH_PREFIX": DELIVER_BRANCH_PREFIX,
			"WLA_DELIVER_DOC_PATTERN": DELIVER_DOC_PATTERN,
			"WLA_DELIVER_CONFIG_FILES": PROBATION_REL,
			"WLA_DELIVER_EXTRA_FILES": "",
			"WLA_DELIVER_SECTIONS_ONLY": "false",
			"AUDIT_STATUS": "",
			"API_REDUNDANCY_STATUS": "",
		})
		helper = os.environ.get("WEB_EGRESS_REVIEW_DELIVER_HELPER") or os.path.join(SCRIPT_DIR, "workflow_log_analysis_deliver_report.sh")
		try:
			proc = subprocess.run(["bash", helper], cwd=root, env=helper_env, capture_output=True, text=True, timeout=time_left(), check=False)
		except subprocess.TimeoutExpired:
			return _refuse(workdir, "helper_timeout", day)
		output = _redact(proc.stdout + proc.stderr)
		sys.stdout.write(output)
		if proc.returncode != 0:
			match = re.findall(r"outcome=failed reason=([a-z_]+)", output)
			reason = match[-1] if match else "helper_failed"
			if reason in DELIVER_PRE_PR_REASONS:
				delete_run_branch(push_env)
			return _refuse(workdir, reason, day)
		numbers = re.findall(r"^WORKFLOW_LOG_ANALYSIS_REPORT_DELIVERY outcome=pr_opened .* pr=([0-9]+) ", output, re.M)
		pr_number = numbers[-1] if numbers else ""
		repo = os.environ.get("GITHUB_REPOSITORY", "")
		if pr_number and REPO_RE.fullmatch(repo):
			_output("pr_url", f"{os.environ.get('GITHUB_SERVER_URL') or 'https://github.com'}/{repo}/pull/{pr_number}")
		log(f"outcome=pr_opened pr={pr_number or 'unknown'} branch={branch} file={report_rel}")
		_output("alert", "false")
		return 0
	except subprocess.TimeoutExpired:
		# worktree add or commit ran past the deliver deadline.
		return _refuse(workdir, "git_timeout", day)
	finally:
		for cleanup in (["worktree", "remove", "--force", worktree], ["worktree", "prune"]):
			try:
				_git(cleanup, root, None, DELIVER_CLEANUP_TIMEOUT)
			except subprocess.TimeoutExpired:
				pass
		shutil.rmtree(work, ignore_errors=True)


def cmd_telegram(workdir: str) -> int:
	path = os.path.join(workdir, "alert.txt")
	try:
		with open(path, encoding="utf-8") as handle:
			text = handle.read().strip()
	except OSError:
		text = ""
	if not text:
		print(f"{TG_PREFIX} outcome=skipped reason=no_alert", flush=True)
		return 0
	if os.environ.get("ALERT_MSG_LEVEL", "").strip().upper() == "SILENT":
		print(f"{TG_PREFIX} outcome=skipped reason=silent", flush=True)
		return 0
	if not os.environ.get("TG_BOT_SECRET") or not (os.environ.get("TG_ADMIN_CHAT_ID") or os.environ.get("TG_CHAT_ID")):
		print(f"{TG_PREFIX} outcome=skipped reason=not_configured", flush=True)
		return 0
	pr_url = os.environ.get("WEB_EGRESS_REVIEW_PR_URL", "").strip()
	if PR_URL_RE.fullmatch(pr_url):
		text += f"\nPull request: {pr_url}"
	run_id = os.environ.get("GITHUB_RUN_ID", "")
	repo = os.environ.get("GITHUB_REPOSITORY", "")
	if RUN_ID_RE.fullmatch(run_id) and REPO_RE.fullmatch(repo):
		text += f"\nRun: {os.environ.get('GITHUB_SERVER_URL') or 'https://github.com'}/{repo}/actions/runs/{run_id}"
	text = text[:TG_MAX_CHARS]
	helpers = os.path.join(SCRIPT_DIR, "tg_helpers.sh")
	try:
		proc = subprocess.run(["bash", "-c", 'source "$1"; tg_send_report_msg "$2"', "bash", helpers, text],
			capture_output=True, text=True, timeout=90, check=False)
	except (OSError, subprocess.TimeoutExpired):
		print(f"{TG_PREFIX} outcome=skipped reason=send_failed", flush=True)
		return 0
	if proc.returncode == 0 and proc.stdout.strip():
		print(f"{TG_PREFIX} outcome=sent", flush=True)
	else:
		print(f"{TG_PREFIX} outcome=skipped reason=send_failed", flush=True)
	return 0


def main(argv: "list[str] | None" = None) -> int:
	parser = argparse.ArgumentParser(description="Daily agent web egress allowlist review.")
	parser.add_argument("command", choices=("review", "deliver", "telegram"))
	parser.add_argument("--root", default=REPO_ROOT)
	parser.add_argument("--workdir", default="")
	args = parser.parse_args(argv)
	workdir = args.workdir or _workdir()
	if args.command == "review":
		return cmd_review(args.root, workdir)
	if args.command == "deliver":
		return cmd_deliver(args.root, workdir)
	return cmd_telegram(workdir)


if __name__ == "__main__":
	sys.exit(main())
