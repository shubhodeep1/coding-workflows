#!/usr/bin/env python3
"""Reconcile arithmetic, cap, idempotency, cleanup and restart of the runner scaler.

docs/plans/digitalocean-runners-for-consumer-pipelines-plan.md, Phase 2 (goals
G3, G4 and G7).
"""

from __future__ import annotations

import pytest

from runner_scaler_fakes import JIT, OTHER_REPO, REPO, VPC, Harness, job_event, listing_fields
from runner_scaler.api import ApiError, RateLimited
from runner_scaler.breaker import CLOSED
import runner_scaler.reconcile as reconcile_module
from runner_scaler.reconcile import (
	BOOT_PROBE_MAX_PER_PASS,
	BOOT_REPORT_TOKEN_PLACEHOLDER,
	BOOT_REPORT_URL_PLACEHOLDER,
	JIT_PLACEHOLDER,
	MIN_HEALTH_WINDOW_SECONDS,
	PENDING_RERUN_MAX_SECONDS,
	PENDING_RERUN_RETRY_SECONDS,
	PENDING_RERUNS_PER_PASS,
	STALE_CHECK_RETRY_SECONDS,
	Scaler,
	_droplet_public_ipv4,
	boot_report_token,
	render_user_data,
	validate_user_data_template,
)


def test_one_droplet_per_queued_job_with_name_tags_and_user_data() -> None:
	h = Harness()
	assert h.queue(1) == "queued"
	assert h.queue(2) == "queued"
	summary = h.scaler.reconcile()
	assert summary["created"] == 2
	assert h.do.names() == ["do-runner-digital-pa-00000001", "do-runner-digital-pa-00000002"]
	droplet = h.do.by_name("do-runner-digital-pa-00000001")
	assert droplet["tags"] == ["gh-runner", "gh-runner-repo-digital-pa"]
	create = next(call for call in h.do.calls if call[0] == "create")
	assert create[2:5] == ("nyc3", "s-4vcpu-8gb", "ubuntu-26-04-x64")
	assert create[6] == VPC  # the dedicated runner VPC, never the default one
	user_data = h.do.user_data["do-runner-digital-pa-00000001"]
	assert JIT in user_data and JIT_PLACEHOLDER not in user_data
	# No public URL configured: boot reports are off and both placeholders are emptied.
	assert BOOT_REPORT_URL_PLACEHOLDER not in user_data and BOOT_REPORT_TOKEN_PLACEHOLDER not in user_data
	assert 'BOOT_REPORT_URL=""' in user_data and 'BOOT_REPORT_TOKEN=""' in user_data
	assert [call for call in h.github.calls if call[0] == "jit"][0] == ("jit", REPO, "do-runner-digital-pa-00000001", "do-runner")


def test_configured_ssh_keys_go_on_every_droplet() -> None:
	h = Harness(ssh_keys=("123",))
	h.queue(1)
	h.scaler.reconcile()
	assert h.do.ssh_keys[h.do.names()[0]] == ("123",)


def test_duplicate_and_replayed_events_never_over_create() -> None:
	h = Harness()
	for _ in range(3):
		h.queue(1)
	h.scaler.reconcile()
	h.queue(1)  # replayed delivery after the droplet exists
	h.scaler.reconcile()
	h.scaler.reconcile()
	assert len(h.do.droplets) == 1


def test_booting_and_idle_droplets_count_as_supply_busy_ones_do_not() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	h.github.register(REPO, name, busy=True)
	h.scaler.handle_event("workflow_job", job_event("in_progress", 1, runner_name=name))
	h.queue(2)
	h.scaler.reconcile()
	assert len(h.do.droplets) == 2  # the busy runner is not supply for job 2
	second = [n for n in h.do.names() if n != name][0]
	h.github.register(REPO, second)  # online and idle: job 2 is about to be assigned to it
	h.scaler.reconcile()
	assert len(h.do.droplets) == 2  # job 2 is covered by the idle runner


def test_cap_limits_creates_and_alerts_once_per_pass() -> None:
	h = Harness(max_droplets=2)
	for job_id in range(1, 6):
		h.queue(job_id)
	summary = h.scaler.reconcile()
	assert summary["created"] == 2 and len(h.do.droplets) == 2
	assert h.alerter.keys().count("cap_reached") == 1
	assert h.outcomes("skipped")[-1]["reason"] == "cap_reached"


def test_per_repo_cap_limits_each_repo_and_leaves_others_free() -> None:
	h = Harness(max_droplets=10, max_droplets_per_repo=2)
	for job_id in range(1, 5):
		h.queue(job_id)
	for job_id in range(11, 13):
		h.queue(job_id, repo=OTHER_REPO)
	summary = h.scaler.reconcile()
	assert summary["created"] == 4
	assert sum(1 for n in h.do.names() if "digital-pa" in n) == 2
	assert sum(1 for n in h.do.names() if "bitsafe" in n) == 2
	assert h.alerter.keys().count(f"repo_cap_reached:{REPO}") == 1
	assert "cap_reached" not in h.alerter.keys()
	assert not any(k.startswith("queued_without_supply") for k in h.alerter.keys())
	# The next pass counts the live droplets: still none over the per-repo cap.
	h.scaler.reconcile()
	assert sum(1 for n in h.do.names() if "digital-pa" in n) == 2


def test_per_repo_cap_zero_means_only_the_overall_cap() -> None:
	h = Harness(max_droplets=3)
	for job_id in range(1, 6):
		h.queue(job_id)
	assert h.scaler.reconcile()["created"] == 3


def test_other_labels_repos_and_events_are_ignored() -> None:
	h = Harness()
	assert h.queue(1, labels=["ubuntu-latest"]) == "ignored_label"
	assert h.queue(2, labels=["do-runner", "x"]) == "ignored_label"
	assert h.queue(3, repo="someone/else") == "ignored_repo"
	assert h.scaler.handle_event("push", {}) == "ignored_event"
	assert h.scaler.handle_event("ping", {}) == "ping"
	h.scaler.reconcile()
	assert not h.do.droplets


def test_completed_job_destroys_its_droplet() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	h.github.register(REPO, name, busy=True)
	h.scaler.handle_event("workflow_job", job_event("in_progress", 1, runner_name=name))
	h.scaler.handle_event("workflow_job", job_event("completed", 1, runner_name=name, conclusion="success"))
	summary = h.scaler.reconcile()
	assert summary["destroyed"] == 1 and not h.do.droplets
	assert h.outcomes("destroyed")[-1]["reason"] == "job_completed"


def test_powered_off_droplet_after_its_job_is_destroyed_without_a_boot_failure() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	h.github.register(REPO, name, busy=True)
	h.scaler.handle_event("workflow_job", job_event("in_progress", 1, runner_name=name))
	h.scaler.reconcile()  # registered: boot success recorded
	h.do.by_name(name)["status"] = "off"  # job done, completed webhook missed
	h.scaler.reconcile()
	assert not h.do.droplets
	assert h.outcomes("destroyed")[-1]["reason"] == "job_done_powered_off"
	assert [line["result"] for line in h.outcomes("boot")] == ["ok"]


def test_failed_self_check_powers_off_and_counts_a_boot_failure() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	h.do.by_name(h.do.names()[0])["status"] = "off"
	h.scaler.reconcile()
	assert h.outcomes("boot")[0]["reason"] == "boot_failed"
	assert h.outcomes("destroyed")[0]["reason"] == "boot_failed"
	# The job is still queued, so a replacement droplet is created in the same pass.
	assert len(h.do.droplets) == 1


def test_unregistered_droplet_is_destroyed_after_the_register_timeout() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	h.clock.advance(h.config.register_timeout_seconds + 1)
	h.scaler.reconcile()
	assert h.outcomes("destroyed")[0]["reason"] == "register_timeout"
	assert h.outcomes("boot")[0]["result"] == "failed"


def test_own_droplet_that_never_registers_is_replaced_after_the_shorter_boot_timeout() -> None:
	h = Harness(boot_spare_seconds=900, full_scan_seconds=86400)
	h.queue(1)
	h.scaler.reconcile()
	first = h.do.names()[0]
	h.clock.advance(h.config.boot_timeout_seconds - 1)
	h.scaler.reconcile()
	assert h.do.names() == [first]
	h.clock.advance(2)
	h.scaler.reconcile()
	assert h.config.boot_timeout_seconds < h.config.register_timeout_seconds
	assert h.outcomes("destroyed")[0]["reason"] == "register_timeout"
	# The job is still queued, so a replacement droplet is created in the same pass.
	assert len(h.do.names()) == 1 and h.do.names() != [first]


def test_a_slow_boot_gets_one_replacement_beside_it_before_the_boot_timeout() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	first = h.do.names()[0]
	h.clock.advance(h.config.boot_spare_seconds - 1)
	h.scaler.reconcile()
	assert h.do.names() == [first]
	h.clock.advance(2)
	h.scaler.reconcile()
	assert first in h.do.names() and len(h.do.names()) == 2
	# The replacement is booting supply: no third droplet on the next pass.
	h.scaler.reconcile()
	assert len(h.do.names()) == 2
	assert not h.outcomes("destroyed")


def test_inherited_droplet_keeps_the_longer_register_timeout() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	h.clock.advance(h.config.boot_timeout_seconds + 1)
	_restarted(h).reconcile()
	assert name in h.do.names()


def test_max_lifetime_destroys_even_unknown_droplets() -> None:
	h = Harness()
	h.do.droplets[1] = {"id": 1, "name": "do-runner-gone-repo-1", "status": "active", "created_at": "2020-01-01T00:00:00Z", "tags": ["gh-runner", "gh-runner-repo-gone-repo"]}
	h.scaler.reconcile()
	assert not h.do.droplets
	assert h.outcomes("destroyed")[0]["reason"] == "max_lifetime"


def test_idle_runner_without_demand_is_destroyed_after_the_idle_window() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	h.github.register(REPO, name)
	# The job was picked up elsewhere (cancelled); the runner idles with no demand.
	h.scaler.handle_event("workflow_job", job_event("completed", 1, conclusion="cancelled"))
	h.scaler.reconcile()
	assert h.do.names() == [name]
	h.clock.advance(h.config.register_timeout_seconds + 1)
	h.scaler.reconcile()
	assert not h.do.droplets
	assert h.outcomes("destroyed")[-1]["reason"] == "idle"


def test_restart_rebuilds_from_tags_and_runners_without_duplicates() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	restarted = Scaler(config=h.config, github=h.github, do=h.do, breaker=h.breaker, alerter=h.alerter, user_data_template=h.scaler.user_data_template, clock=h.clock, log=h._log, new_suffix=h._suffix)
	# The full scan finds the same queued job; the booting droplet covers it.
	h.github.runs[(REPO, "queued")] = [{"id": 10}]
	h.github.jobs[10] = [{"id": 1, "status": "queued", "labels": ["do-runner"], "created_at": "2026-11-18T00:00:00Z"}]
	restarted.reconcile()
	assert h.do.names() == [name]


def test_full_scan_recovers_a_missed_queued_webhook_and_drops_stale_jobs() -> None:
	h = Harness()
	h.github.runs[(REPO, "in_progress")] = [{"id": 20}]
	h.github.jobs[20] = [
		{"id": 7, "status": "queued", "labels": ["do-runner"], "created_at": "2026-11-18T00:00:00Z"},
		{"id": 8, "status": "in_progress", "labels": ["do-runner"]},
		{"id": 9, "status": "queued", "labels": ["ubuntu-latest"]},
	]
	h.scaler.reconcile()
	assert len(h.do.droplets) == 1
	# A webhook-only job that the next complete scan no longer sees is dropped.
	h.queue(99)
	h.clock.advance(h.config.full_scan_seconds)
	h.github.jobs[20] = []
	h.scaler.reconcile()
	assert h.scaler.queued[REPO] == {}


def test_partial_scan_only_adds_jobs() -> None:
	h = Harness()
	h.queue(5)
	h.github.fail["runs"] = ApiError(502, "bad gateway")
	h.scaler.reconcile()
	assert 5 in h.scaler.queued[REPO]
	assert h.outcomes("scan_incomplete")


def test_do_list_failure_keeps_completions_and_alerts() -> None:
	h = Harness()
	h.do.fail["list"] = ApiError(503, "unavailable")
	h.scaler.handle_event("workflow_job", job_event("completed", 1, runner_name="do-runner-digital-pa-00000009", conclusion="success"))
	for _ in range(3):
		h.scaler.reconcile()
	assert "do_api_error" in h.alerter.keys()
	assert h.scaler.completions  # retried next pass
	assert h.scaler.healthy()


def test_runner_list_failure_skips_creates_for_that_repo_only() -> None:
	h = Harness()
	h.queue(1)
	h.queue(2, repo=OTHER_REPO)
	h.github.fail["runners"] = ApiError(500, "boom")
	h.scaler.reconcile()
	assert not h.do.droplets
	assert {line["reason"] for line in h.outcomes("skipped")} == {"runners_list_failed", "runners_unknown"}


def test_droplet_create_failure_releases_the_jit_runner() -> None:
	h = Harness()
	h.queue(1)
	h.do.fail["create"] = ApiError(422, "limit")
	h.scaler.reconcile()
	assert any(call[0] == "delete_runner" for call in h.github.calls)
	assert "do_api_error" in h.alerter.keys()
	# The provider's own message is the only record of why it refused.
	assert [line["detail"] for line in h.outcomes("create_failed")] == ["limit"]
	assert "(HTTP 422: limit)" in dict(h.alerter.alerts)["do_api_error"]


def test_orphan_offline_runners_are_deleted_within_budget() -> None:
	h = Harness()
	for n in range(15):
		h.github.register(REPO, f"do-runner-digital-pa-orphan{n:02d}", status="offline")
	h.github.register(REPO, "someone-elses-runner", status="offline")
	h.scaler.reconcile()
	deletes = [call for call in h.github.calls if call[0] == "delete_runner"]
	assert len(deletes) == 10
	assert "someone-elses-runner" in h.github.runners[REPO]


def test_queued_without_supply_alert_when_creation_is_blocked() -> None:
	h = Harness(max_droplets=0)
	h.clock.advance(h.config.queue_alert_minutes * 60 + 1)
	h.queue(1)  # created at T0, so it has waited past the alert threshold
	h.scaler.reconcile()
	assert f"queued_without_supply:{REPO}" in h.alerter.keys()


def test_dry_run_calls_no_write_endpoint() -> None:
	h = Harness(dry_run=True)
	h.queue(1)
	h.github.register(REPO, "do-runner-digital-pa-orphan", status="offline")
	h.scaler.reconcile()
	assert not any(call[0] in ("create", "delete") for call in h.do.calls)
	assert not any(call[0] in ("jit", "delete_runner", "rerun") for call in h.github.calls)
	assert {line["action"] for line in h.outcomes("dry_run")} == {"create", "delete_runner"}


def test_inactive_scaler_makes_no_api_call() -> None:
	h = Harness(repos=())
	h.scaler.reconcile()
	assert not h.do.calls and not h.github.calls and h.scaler.healthy()


def test_unhealthy_when_no_pass_completes() -> None:
	h = Harness()
	h.clock.advance(3 * h.config.reconcile_seconds + 1)
	assert h.scaler.healthy()  # a slow full-scan pass gets at least MIN_HEALTH_WINDOW_SECONDS
	h.clock.advance(MIN_HEALTH_WINDOW_SECONDS)
	assert not h.scaler.healthy()
	h.scaler.reconcile()
	assert h.scaler.healthy()


def test_user_data_rendering_rejects_bad_input() -> None:
	template = "#!/usr/bin/env bash\nJIT=\"__RUNNER_JIT_CONFIG__\"\n"
	assert JIT in render_user_data(template, JIT)
	with pytest.raises(ValueError):
		render_user_data(template, "not base64; rm -rf /")
	with pytest.raises(ValueError):
		validate_user_data_template("#!/bin/sh\necho no placeholder\n")
	with pytest.raises(ValueError):
		validate_user_data_template("#!/bin/sh\n__RUNNER_JIT_CONFIG__ __RUNNER_JIT_CONFIG__\n")
	with pytest.raises(ValueError):
		validate_user_data_template("#!/bin/sh\n__RUNNER_JIT_CONFIG__\n")  # no boot report placeholders
	with pytest.raises(ValueError):
		render_user_data(template, JIT, report_url="http://example.com/boot-report", report_token="a" * 64)
	with pytest.raises(ValueError):
		render_user_data(template, JIT, report_url="https://example.com/boot-report", report_token="not-hex")


# --- regressions from the code review ---------------------------------------


def test_offline_jit_runner_is_booting_supply_across_passes() -> None:
	"""GitHub lists a JIT runner as offline from generation: that is booting, not registered."""
	h = Harness()
	h.queue(1)
	for _ in range(5):
		h.scaler.reconcile()
		h.clock.advance(30)
	assert len(h.do.droplets) == 1
	name = h.do.names()[0]
	assert h.github.runners[REPO][name]["status"] == "offline"
	assert not h.outcomes("boot")  # no verdict while booting


def test_never_connected_droplet_times_out_as_a_boot_failure() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	h.clock.advance(h.config.register_timeout_seconds + 1)
	h.scaler.reconcile()
	# Issue #11969: image, droplet_status and the network check are appended; a
	# listing with no public address skips the check.
	assert h.outcomes("boot")[0] == {"result": "failed", "reason": "register_timeout", "droplet": "do-runner-digital-pa-00000001", "reported": "none", "image": "ubuntu-26-04-x64", "droplet_status": "new", "reachable": "skipped", "probe_skip": "no_address"}
	assert h.probe_calls == []


def _timed_out_droplets(h: Harness, count: int = 1, **listing) -> list[str]:
	"""Queue `count` jobs, give their droplets listing fields, and run past the register timeout."""
	for job in range(1, count + 1):
		h.queue(job)
	h.scaler.reconcile()
	names = h.do.names()
	for name in names:
		listing_fields(h.do.by_name(name), **listing)
	h.clock.advance(h.config.register_timeout_seconds + 1)
	h.scaler.reconcile()
	return names


def test_register_timeout_boot_line_carries_droplet_status_image_and_reachability() -> None:
	h = Harness()
	[name] = _timed_out_droplets(h, image={"id": 123, "slug": None})
	boot = h.outcomes("boot")[0]
	assert boot == {"result": "failed", "reason": "register_timeout", "droplet": name, "reported": "none", "image": "123", "droplet_status": "active", "reachable": "refused"}
	assert list(boot)[:4] == ["result", "reason", "droplet", "reported"]  # existing fields keep their order
	assert h.probe_calls == [("159.203.10.20", 22, 3.0)]
	assert h.outcomes("destroyed")[0]["reason"] == "register_timeout"
	# The image slug is used when the listing has no numeric id.
	h2 = Harness()
	_timed_out_droplets(h2, image={"slug": "runner-bake-1"})
	assert h2.outcomes("boot")[0]["image"] == "runner-bake-1"


def test_registered_boot_line_carries_image() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	listing_fields(h.do.by_name(name), image={"id": 456})
	h.github.register(REPO, name)
	h.scaler.reconcile()
	assert h.outcomes("boot")[0] == {"result": "ok", "reason": "registered", "droplet": name, "image": "456"}
	# Falls back to RUNNER_SCALER_IMAGE when the listing names no image.
	h2 = Harness(image="custom-image")
	h2.queue(1)
	h2.scaler.reconcile()
	h2.github.register(REPO, h2.do.names()[0])
	h2.scaler.reconcile()
	boot = h2.outcomes("boot")[0]
	assert boot["image"] == "custom-image" and "reachable" not in boot and "droplet_status" not in boot
	assert h.probe_calls == [] and h2.probe_calls == []


def test_boot_probe_runs_only_on_unreported_register_timeout() -> None:
	# A powered-off self-check failure: no probe.
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	listing_fields(h.do.by_name(h.do.names()[0]), status="off")
	h.scaler.reconcile()
	assert h.outcomes("boot")[0]["reason"] == "boot_failed" and "reachable" not in h.outcomes("boot")[0]
	assert h.probe_calls == []
	# A register_timeout whose droplet did send a report: no probe.
	h = Harness(public_url=PUBLIC_URL)
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	listing_fields(h.do.by_name(name))
	assert h.scaler.handle_boot_report(name, boot_report_token("s", name), {"result": "boot_failed", "reason": "docker_unreachable", "exit_code": None}) == (202, "recorded")
	h.clock.advance(h.config.register_timeout_seconds + 1)
	h.scaler.reconcile()
	boot = h.outcomes("boot")[0]
	assert boot["reported"] == "boot_failed:docker_unreachable" and boot["reachable"] == "skipped" and boot["probe_skip"] == "reported"
	assert h.probe_calls == []
	# A droplet inherited from before a restart gets no boot verdict and no probe.
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	listing_fields(h.do.by_name(h.do.names()[0]))
	restarted = _restarted(h)
	h.clock.advance(h.config.register_timeout_seconds + 1)
	restarted.reconcile()
	assert h.outcomes("boot") == [] and h.probe_calls == []
	# The probe runs once per droplet, and at most BOOT_PROBE_MAX_PER_PASS times per pass.
	h = Harness()
	names = _timed_out_droplets(h, count=BOOT_PROBE_MAX_PER_PASS + 1)
	assert len(h.probe_calls) == BOOT_PROBE_MAX_PER_PASS
	skips = [line.get("probe_skip") for line in h.outcomes("boot")]
	assert skips.count("pass_cap") == 1 and len(skips) == len(names)
	h.scaler.reconcile()
	assert len(h.probe_calls) == BOOT_PROBE_MAX_PER_PASS


@pytest.mark.parametrize("result, logged", [(TimeoutError("slow"), "error"), (RuntimeError("boom"), "error"), ("no", "no"), ("unreachable", "unreachable"), ("weird token", "error")])
def test_boot_probe_failure_still_destroys_the_droplet(result, logged) -> None:
	h = Harness()
	h.probe_result = result
	[name] = _timed_out_droplets(h)
	assert h.outcomes("boot")[0]["reachable"] == logged
	assert "probe_skip" not in h.outcomes("boot")[0]
	assert h.outcomes("destroyed")[0]["reason"] == "register_timeout"
	assert name not in h.do.names()


def test_boot_probe_disabled_logs_skipped() -> None:
	h = Harness(boot_probe_enabled=False)
	_timed_out_droplets(h)
	boot = h.outcomes("boot")[0]
	assert boot["reachable"] == "skipped" and boot["probe_skip"] == "disabled"
	assert h.probe_calls == []
	assert h.outcomes("destroyed")[0]["reason"] == "register_timeout"


@pytest.mark.parametrize("ip", ["10.0.0.9", "127.0.0.1", "169.254.169.254", "203.0.113.7", "not-an-ip", "999.1.1.1"])
def test_boot_probe_refuses_non_public_address(ip) -> None:
	h = Harness()
	_timed_out_droplets(h, ip=ip)
	boot = h.outcomes("boot")[0]
	assert boot["reachable"] == "skipped" and boot["probe_skip"] == "no_address"
	assert h.probe_calls == []
	# A droplet with only a private network entry, or no networks at all.
	assert _droplet_public_ipv4({"networks": {"v4": [{"ip_address": "10.1.2.3", "type": "private"}]}}) == ""
	assert _droplet_public_ipv4({}) == "" and _droplet_public_ipv4({"networks": "bad"}) == ""
	# An unusable first public entry does not hide a usable later one.
	assert _droplet_public_ipv4({"networks": {"v4": [{"ip_address": "not-an-ip", "type": "public"}, {"ip_address": "10.0.0.1", "type": "public"}, {"ip_address": "159.203.10.21", "type": "public"}]}}) == "159.203.10.21"


def test_boot_probe_config_defaults_and_env() -> None:
	from runner_scaler.config import from_env

	# Off by default: the deployed gh-runner-no-inbound firewall drops the probe.
	defaults = from_env({})
	assert defaults.boot_probe_enabled is False and defaults.boot_probe_timeout_seconds == 3
	config = from_env({"RUNNER_SCALER_BOOT_PROBE_ENABLED": "true", "RUNNER_SCALER_BOOT_PROBE_TIMEOUT_SECONDS": "7"})
	assert config.boot_probe_enabled is True and config.boot_probe_timeout_seconds == 7
	lines: list = []
	config = from_env({"RUNNER_SCALER_BOOT_PROBE_TIMEOUT_SECONDS": "60", "RUNNER_SCALER_BOOT_PROBE_ENABLED": "maybe"}, log=lambda outcome, **fields: lines.append((outcome, fields)))
	assert config.boot_probe_timeout_seconds == 3 and config.boot_probe_enabled is False
	assert ("config_invalid", {"key": "RUNNER_SCALER_BOOT_PROBE_TIMEOUT_SECONDS", "using": 3}) in lines
	assert ("config_invalid", {"key": "RUNNER_SCALER_BOOT_PROBE_ENABLED", "using": "false"}) in lines


def test_tcp_probe_maps_connect_results_to_tokens(monkeypatch) -> None:
	import errno
	import socket

	from runner_scaler import reconcile

	class Connection:
		closed = False

		def close(self) -> None:
			Connection.closed = True

	calls: list = []

	def connect(outcome):
		def fake(address, timeout=None):
			calls.append((address, timeout))
			if isinstance(outcome, BaseException):
				raise outcome
			return outcome
		return fake

	monkeypatch.setattr(socket, "create_connection", connect(Connection()))
	assert reconcile.tcp_probe("159.203.10.20", 22, 3.0) == "yes" and Connection.closed
	assert calls == [(("159.203.10.20", 22), 3.0)]
	for outcome, token in ((ConnectionRefusedError(), "refused"), (socket.timeout(), "no"), (TimeoutError(), "no"), (OSError(errno.EHOSTUNREACH, "x"), "unreachable"), (OSError(errno.ENETUNREACH, "x"), "unreachable"), (OSError(errno.EACCES, "x"), "error")):
		monkeypatch.setattr(socket, "create_connection", connect(outcome))
		assert reconcile.tcp_probe("159.203.10.20", 22, 3.0) == token


def test_powered_off_with_runner_gone_is_no_boot_failure() -> None:
	"""Missed webhooks: the job ran, GitHub removed the ephemeral runner, the droplet is off."""
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	del h.github.runners[REPO][name]
	h.do.by_name(name)["status"] = "off"
	h.scaler.handle_event("workflow_job", job_event("completed", 1, conclusion="success"))  # runner_name missing
	h.scaler.reconcile()
	assert h.outcomes("destroyed")[0]["reason"] == "powered_off"
	assert not h.outcomes("boot")


def test_full_scan_does_not_re_add_a_job_that_started_meanwhile() -> None:
	h = Harness()
	h.github.runs[(REPO, "queued")] = [{"id": 10}]
	h.github.jobs[10] = [{"id": 1, "status": "queued", "labels": ["do-runner"]}]
	h.scaler.handle_event("workflow_job", job_event("in_progress", 1, runner_name="do-runner-digital-pa-elsewhere"))
	h.scaler.reconcile()
	assert h.scaler.queued[REPO] == {}
	assert not h.do.droplets


def test_created_droplet_missing_from_a_lagging_list_is_supply_and_keeps_its_runner() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	hidden = h.do.droplets.pop(h.do.by_name(name)["id"])  # the tag listing lags the create
	h.scaler.reconcile()
	assert not h.do.droplets  # nothing extra created
	assert name in h.github.runners[REPO]  # its offline JIT runner is not an orphan
	h.do.droplets[hidden["id"]] = hidden
	h.scaler.reconcile()
	assert h.do.names() == [name]


def test_lost_runner_rerun_waits_for_the_run_to_complete() -> None:
	h = Harness()
	attempts = {"n": 0}

	def rerun_job(repo: str, job_id: int) -> None:
		attempts["n"] += 1
		h.github.calls.append(("rerun", repo, job_id))
		if attempts["n"] < 3:
			raise ApiError(403, "This workflow run is not completed")

	h.github.rerun_job = rerun_job
	h.github.annotations[1] = [{"message": "The runner has received a shutdown signal."}]
	h.scaler.handle_event("workflow_job", job_event("completed", 1, runner_name="do-runner-digital-pa-00000009", conclusion="failure"))
	for _ in range(4):
		h.scaler.reconcile()
		h.scaler.reconcile()  # within the retry spacing: no extra re-run call
		h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	assert attempts["n"] == 3  # deferred twice, accepted once, never again
	assert len(h.outcomes("rerun_deferred")) == 1 and len(h.outcomes("rerun")) == 1
	assert len([call for call in h.github.calls if call[0] == "annotations"]) == 1


def test_lost_runner_rerun_gives_up_after_the_window() -> None:
	h = Harness()

	def rerun_job(repo: str, job_id: int) -> None:
		raise ApiError(403, "This workflow run is not completed")

	h.github.rerun_job = rerun_job
	h.github.annotations[1] = [{"message": "The runner has received a shutdown signal."}]
	h.scaler.handle_event("workflow_job", job_event("completed", 1, runner_name="do-runner-digital-pa-00000009", conclusion="failure"))
	h.scaler.reconcile()
	h.clock.advance(PENDING_RERUN_MAX_SECONDS + 1)
	h.scaler.reconcile()
	assert h.outcomes("rerun_skipped")[-1]["reason"] == "rerun_window_expired"
	assert f"rerun_given_up:{REPO}" in h.alerter.keys()
	assert not h.scaler.pending_reruns


def test_failed_delete_still_counts_against_the_cap_and_alerts() -> None:
	h = Harness(max_droplets=1)
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	h.do.by_name(name)["status"] = "off"
	original = h.do.delete_droplet

	def failing_delete(droplet_id: int) -> None:
		raise ApiError(500, "boom")

	h.do.delete_droplet = failing_delete
	h.queue(2)
	h.scaler.reconcile()
	assert h.do.names() == [name]  # no new droplet: the undeleted one fills the cap
	assert "destroy_failed" in h.alerter.keys()
	h.do.delete_droplet = original
	h.scaler.reconcile()
	assert name not in h.do.names()


def test_full_page_scan_is_partial_and_keeps_older_jobs() -> None:
	h = Harness(scan_max_runs=2)
	h.queue(5)
	h.clock.advance(120)  # past the webhook grace window
	h.github.runs[(REPO, "queued")] = [{"id": 10}, {"id": 11}]
	h.scaler.reconcile()
	assert 5 in h.scaler.queued[REPO]  # job 5 sits in a run behind the full page
	assert any(line.get("reason") == "page_full" for line in h.outcomes("scan_incomplete"))


def test_create_without_response_keeps_the_runner_and_never_double_creates() -> None:
	h = Harness()
	h.queue(1)
	h.do.fail["create"] = ApiError(0, "TimeoutError")
	h.scaler.reconcile()
	h.scaler.reconcile()
	assert len([call for call in h.do.calls if call[0] == "create"]) == 1
	assert not any(call[0] == "delete_runner" for call in h.github.calls)
	assert h.outcomes("create_failed")[0]["reason"] == "droplet_create_ambiguous"
	h.clock.advance(h.config.register_timeout_seconds + 1)
	h.scaler.reconcile()
	assert h.outcomes("create_lost")
	assert any(call[0] == "delete_runner" for call in h.github.calls)  # its runner became an orphan


def test_ambiguous_create_holds_its_cap_slot_for_the_rest_of_the_pass() -> None:
	h = Harness(max_droplets=1)
	h.queue(1)
	h.queue(2, repo=OTHER_REPO)
	h.do.fail["create"] = ApiError(0, "TimeoutError")
	h.scaler.reconcile()
	# The timed-out create may exist: the other repository must not reuse its slot.
	assert len([call for call in h.do.calls if call[0] == "create"]) == 1


def test_ambiguous_create_is_booting_supply_for_the_queue_alert() -> None:
	h = Harness()
	h.clock.advance(h.config.queue_alert_minutes * 60 + 1)
	h.queue(1)  # created at T0, so it has waited past the alert threshold
	h.do.fail["create"] = ApiError(0, "TimeoutError")
	h.scaler.reconcile()
	# The timed-out create may be booting: no queued_without_supply page for it.
	assert f"queued_without_supply:{REPO}" not in h.alerter.keys()


def test_ambiguous_create_covering_the_only_job_is_not_a_cap_alert() -> None:
	h = Harness(max_droplets=1)
	h.queue(1)
	h.do.fail["create"] = ApiError(0, "TimeoutError")
	h.scaler.reconcile()
	# The timed-out create holds the only slot but covers the only job.
	assert "cap_reached" not in h.alerter.keys()
	assert not any(line.get("reason") == "cap_reached" for line in h.outcomes("skipped"))


def test_waiting_job_is_not_demand_until_it_is_queued_again() -> None:
	h = Harness()
	h.scaler.handle_event("workflow_job", job_event("waiting", 1))
	h.scaler.reconcile()
	assert not h.do.droplets
	h.queue(1)  # the environment protection rule cleared
	h.scaler.reconcile()
	assert len(h.do.droplets) == 1


# --- boot reports (why a droplet powered off) --------------------------------

PUBLIC_URL = "https://runner-scaler.example.app"


def _failed_boot_with_report(h: Harness, report: dict | None) -> str:
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	if report is not None:
		assert h.scaler.handle_boot_report(name, boot_report_token("s", name), report) == (202, "recorded")
	h.do.by_name(name)["status"] = "off"
	h.scaler.reconcile()
	return name


def test_user_data_carries_the_report_url_and_a_per_droplet_token() -> None:
	h = Harness(public_url=PUBLIC_URL)
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	user_data = h.do.user_data[name]
	assert f'BOOT_REPORT_URL="{PUBLIC_URL}/boot-report"' in user_data
	assert f'BOOT_REPORT_TOKEN="{boot_report_token("s", name)}"' in user_data
	assert "s" != boot_report_token("s", name) and boot_report_token("s", name) != boot_report_token("s", name + "x")


def test_boot_report_explains_the_boot_failure_and_the_breaker_alert() -> None:
	h = Harness(public_url=PUBLIC_URL, breaker_consecutive=1)
	name = _failed_boot_with_report(h, {"result": "runner_exited", "reason": "runner_exit_1", "exit_code": 1, "diag": "line one\nAn error occurred: runner version is too old"})
	report = h.outcomes("boot_report")[0]
	assert report["droplet"] == name and report["result"] == "runner_exited" and report["exit_code"] == 1
	boot = h.outcomes("boot")[0]
	assert boot == {"result": "failed", "reason": "boot_failed", "droplet": name, "reported": "runner_exited:runner_exit_1", "exit_code": 1, "image": "ubuntu-26-04-x64", "droplet_status": "off"}
	alert = dict(h.alerter.alerts)["breaker_open"]
	assert "runner_exited runner_exit_1 exit_code=1" in alert and "runner version is too old" in alert
	assert name not in h.scaler.boot_reports  # consumed by the verdict


def test_boot_failure_without_a_report_says_so() -> None:
	h = Harness(public_url=PUBLIC_URL, breaker_consecutive=1)
	_failed_boot_with_report(h, None)
	assert h.outcomes("boot")[0]["reported"] == "none"
	assert "no boot report" in dict(h.alerter.alerts)["breaker_open"]


def test_boot_report_rejects_a_wrong_token_or_droplet_and_bad_payloads() -> None:
	h = Harness(public_url=PUBLIC_URL)
	name = "do-runner-digital-pa-00000001"
	good = {"result": "boot_failed", "reason": "apt_install_failed", "diag": "E: unable to fetch"}
	assert h.scaler.handle_boot_report(name, boot_report_token("other", name), good)[0] == 401
	assert h.scaler.handle_boot_report(name, boot_report_token("s", "do-runner-digital-pa-00000002"), good)[0] == 401
	assert h.scaler.handle_boot_report("someone-else", boot_report_token("s", "someone-else"), good)[0] == 401
	assert h.scaler.handle_boot_report("DO-RUNNER-X", boot_report_token("s", "DO-RUNNER-X"), good)[0] == 401
	assert h.scaler.handle_boot_report(name, boot_report_token("s", name), {"result": "rm -rf"})[0] == 400
	assert h.scaler.handle_boot_report(name, boot_report_token("s", name), ["not", "a", "dict"])[0] == 400
	assert h.scaler.handle_boot_report(name, boot_report_token("s", name), {**good, "reason": "x; rm -rf /", "exit_code": True}) == (202, "recorded")
	assert h.scaler.boot_reports[name]["reason"] == "unknown" and h.scaler.boot_reports[name]["exit_code"] is None
	assert {fields["reason"] for fields in h.outcomes("boot_report_rejected")} == {"bad_token", "bad_droplet", "bad_payload"}
	no_secret = Harness(public_url=PUBLIC_URL, webhook_secret="")
	assert no_secret.scaler.handle_boot_report(name, boot_report_token("", name), good)[0] == 401
	assert no_secret.outcomes("boot_report_rejected")[0]["reason"] == "no_secret"


def test_boot_reports_are_bounded() -> None:
	h = Harness(public_url=PUBLIC_URL)
	for index in range(250):
		name = f"do-runner-digital-pa-{index:08x}"
		h.scaler.handle_boot_report(name, boot_report_token("s", name), {"result": "runner_exited", "reason": "runner_exit_0", "exit_code": 0})
	assert len(h.scaler.boot_reports) == 200


def _restarted(h: Harness) -> Scaler:
	return Scaler(config=h.config, github=h.github, do=h.do, breaker=h.breaker, alerter=h.alerter, user_data_template=h.scaler.user_data_template, clock=h.clock, log=h._log, new_suffix=h._suffix)


def test_restart_destroys_a_finished_droplet_as_runner_gone_not_register_timeout() -> None:
	# 2026-12-16: each scaler deploy destroyed one droplet as register_timeout;
	# it had run its job, but the new process had no memory of that.
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	h.clock.advance(h.config.register_timeout_seconds + 1)
	# The job ran and finished; GitHub removed the ephemeral runner; the droplet
	# has not powered off yet when the restarted scaler takes its first pass.
	del h.github.runners[REPO][name]
	restarted = _restarted(h)
	restarted.reconcile()
	assert not h.do.droplets
	assert [o["reason"] for o in h.outcomes("destroyed")] == ["runner_gone"]
	assert h.outcomes("boot") == []
	assert h.breaker.state == CLOSED


def test_restart_still_times_out_an_inherited_droplet_whose_runner_never_came_online() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	h.clock.advance(h.config.register_timeout_seconds + 1)
	restarted = _restarted(h)
	restarted.reconcile()
	assert [o["reason"] for o in h.outcomes("destroyed")] == ["register_timeout"]


def test_same_process_droplet_without_its_runner_is_still_a_boot_failure() -> None:
	# This process saw the whole life: a runner gone without ever running means
	# the registration expired before the droplet connected.
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	del h.github.runners[REPO][name]
	h.clock.advance(h.config.register_timeout_seconds + 1)
	h.scaler.reconcile()
	assert h.outcomes("destroyed")[0]["reason"] == "register_timeout"
	assert h.outcomes("boot")[0]["result"] == "failed"


def test_queued_without_supply_skips_a_job_github_says_already_ran() -> None:
	# 2026-12-16 13:46: a scaler deploy's old instance got the job's in_progress
	# webhook; the new one's startup scan still read it queued, and idle droplets
	# could not pick up a job that had already run: a false page.
	h = Harness(max_droplets=0)
	h.clock.advance(h.config.queue_alert_minutes * 60 + 1)
	h.queue(1)
	h.github.job_status[1] = "completed"
	h.scaler.reconcile()
	assert f"queued_without_supply:{REPO}" not in h.alerter.keys()
	assert not h.scaler.queued[REPO]
	assert h.outcomes("stale_dropped")[0]["job"] == 1


def test_queued_without_supply_still_pages_when_the_job_lookup_fails() -> None:
	h = Harness(max_droplets=0)
	h.clock.advance(h.config.queue_alert_minutes * 60 + 1)
	h.queue(1)
	h.github.fail["job"] = ApiError(502, "bad gateway")
	h.scaler.reconcile()
	assert f"queued_without_supply:{REPO}" in h.alerter.keys()


def test_queued_without_supply_checks_only_overdue_jobs() -> None:
	h = Harness(max_droplets=0)
	h.queue(1)
	h.scaler.reconcile()
	assert not [c for c in h.github.calls if c[0] == "job"]


def test_a_single_failed_droplet_list_does_not_page() -> None:
	# 2026-12-16 14:01: one HTTP 0 (connection error) paged; the next pass worked.
	h = Harness()
	h.do.fail["list"] = ApiError(0, "timed out")
	h.scaler.reconcile()
	h.scaler.reconcile()
	del h.do.fail["list"]
	h.scaler.reconcile()
	h.do.fail["list"] = ApiError(0, "timed out")
	h.scaler.reconcile()
	h.scaler.reconcile()
	# Never three in a row: the success reset the count.
	assert "do_api_error" not in h.alerter.keys()
	h.scaler.reconcile()
	assert "do_api_error" in h.alerter.keys()


def test_queued_without_supply_rereads_a_job_once_per_window_and_still_pages() -> None:
	# Each pass (~15 s) re-reading every overdue job would spend the App's hourly
	# budget during exactly the outage this page reports.
	h = Harness(max_droplets=0)
	h.clock.advance(h.config.queue_alert_minutes * 60 + 1)
	h.queue(1)
	h.scaler.reconcile()
	h.clock.advance(15)
	h.scaler.reconcile()
	assert len([c for c in h.github.calls if c[0] == "job"]) == 1
	assert f"queued_without_supply:{REPO}" in h.alerter.keys()
	h.clock.advance(STALE_CHECK_RETRY_SECONDS)
	h.scaler.reconcile()
	assert len([c for c in h.github.calls if c[0] == "job"]) == 2


def test_queued_without_supply_stops_job_lookups_when_rate_limited() -> None:
	h = Harness(max_droplets=0)
	h.clock.advance(h.config.queue_alert_minutes * 60 + 1)
	h.queue(1)
	h.queue(2)
	h.github.fail["job"] = RateLimited(403, "rate limit")
	h.scaler.reconcile()
	assert len([c for c in h.github.calls if c[0] == "job"]) == 1
	assert f"queued_without_supply:{REPO}" in h.alerter.keys()


# --- Self-hosted final CI of coding-workflows (issue #11421) -------------------

CI_REPO = "shubhodeep1/coding-workflows"
CI_RUN = 900
CI_SHA = "a" * 40


def _ci_event(action: str, job_id: int, run_id: int = CI_RUN, *, label_run: int | None = None, runner_name: str = "", created: float | None = None) -> dict:
	from runner_scaler_fakes import T0, iso

	return {
		"action": action,
		"repository": {"full_name": CI_REPO},
		"workflow_job": {
			"id": job_id,
			"run_id": run_id,
			"run_attempt": 1,
			"labels": [f"do-runner-ci-{label_run if label_run is not None else run_id}"],
			"runner_name": runner_name,
			"status": "completed" if action == "completed" else action,
			"conclusion": "success" if action == "completed" else None,
			"created_at": iso(created if created is not None else T0),
		},
	}


def _ci_harness(run_overrides: dict | None = None, pull_overrides: dict | None = None, **config: object) -> Harness:
	h = Harness(ci_repo=CI_REPO, **config)
	h.github.run_docs[CI_RUN] = {
		"id": CI_RUN, "path": ".github/workflows/ci.yml", "event": "workflow_dispatch", "run_attempt": 1,
		"head_repository": {"full_name": CI_REPO}, "display_title": "CI [pr:42]", "head_branch": "ai/issue-7",
		# What the deferred re-run reads after a reroute (the run's cancel completed).
		"head_sha": CI_SHA, "status": "completed", "conclusion": "cancelled",
		**(run_overrides or {}),
	}
	h.github.pulls[42] = {"state": "open", "head": {"ref": "ai/issue-7", "sha": CI_SHA, "repo": {"full_name": CI_REPO}}, **(pull_overrides or {})}
	return h


def _ci_queue(h: Harness, *job_ids: int) -> None:
	for job_id in job_ids:
		assert h.scaler.handle_event("workflow_job", _ci_event("queued", job_id)) == "queued"


def _calls(h: Harness, kind: str) -> list[tuple]:
	return [call for call in h.github.calls if call[0] == kind]


def test_ci_run_gets_its_own_label_size_profile_and_tags() -> None:
	h = _ci_harness()
	_ci_queue(h, 1, 2)
	summary = h.scaler.reconcile()
	assert summary["created"] == 2
	assert h.do.names() == ["do-runner-ci-900-00000001", "do-runner-ci-900-00000002"]
	droplet = h.do.by_name("do-runner-ci-900-00000001")
	assert droplet["tags"] == ["gh-runner", "gh-runner-repo-coding-workflows"]
	create = next(call for call in h.do.calls if call[0] == "create")
	assert create[3] == "s-8vcpu-16gb"
	assert create[6] == VPC
	assert _calls(h, "jit")[0] == ("jit", CI_REPO, "do-runner-ci-900-00000001", "do-runner-ci-900")
	assert 'RUNNER_PROFILE="ci"' in h.do.user_data["do-runner-ci-900-00000001"]
	assert h.outcomes("ci_admitted") == [{"run": CI_RUN, "pr": 42, "queued_jobs": 2}]
	h.scaler.reconcile()
	# Validation is cached for the run's life: one run read and one PR read.
	assert len(_calls(h, "get_run")) == 1 and len(_calls(h, "get_pull")) == 1
	assert len(h.do.names()) == 2  # booting supply covers the queued jobs


def test_consumer_droplets_keep_the_consumer_profile() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	assert 'RUNNER_PROFILE="consumer"' in h.do.user_data["do-runner-digital-pa-00000001"]


def test_ci_label_is_ignored_while_ci_repo_is_empty() -> None:
	h = Harness()
	assert h.scaler.handle_event("workflow_job", _ci_event("queued", 1)) == "ignored_repo"
	h.scaler.reconcile()
	assert h.do.names() == [] and not _calls(h, "get_run") and not _calls(h, "cancel_run")
	assert ("runners", CI_REPO) not in h.github.calls


def test_ci_label_naming_another_run_is_rejected_at_the_webhook() -> None:
	h = _ci_harness()
	assert h.scaler.handle_event("workflow_job", _ci_event("queued", 1, run_id=901, label_run=CI_RUN)) == "ignored_label"
	assert h.outcomes("skipped") == [{"reason": "ci_job_rejected", "run": 901, "detail": "label_run_mismatch"}]
	h.scaler.reconcile()
	assert h.do.names() == []


@pytest.mark.parametrize(
	("run_overrides", "pull_overrides", "detail"),
	[
		({}, {"head": {"ref": "ai/issue-7", "repo": {"full_name": "someone/fork"}}}, "fork_head"),
		({}, {"head": {"ref": "ai/issue-7", "repo": None}}, "fork_head"),
		({}, {"state": "closed"}, "pr_not_open"),
		({}, {"head": {"ref": "other", "repo": {"full_name": CI_REPO}}}, "head_ref_mismatch"),
		({"path": ".github/workflows/runner-image-rebake.yml"}, {}, "wrong_path"),
		({"event": "push"}, {}, "wrong_event"),
		({"event": "schedule"}, {}, "wrong_event"),
		({"event": "pull_request"}, {}, "wrong_event"),
		({"run_attempt": 2}, {}, "rerun_attempt"),
		({"head_repository": {"full_name": "someone/fork"}}, {}, "head_repository"),
		({"display_title": "CI"}, {}, "not_final_ci"),
		({"id": 901}, {}, "run_id_mismatch"),
	],
)
def test_ci_run_validation_rejects_without_a_droplet(run_overrides: dict, pull_overrides: dict, detail: str) -> None:
	h = _ci_harness(run_overrides, pull_overrides)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	h.clock.advance(3600)
	h.scaler.reconcile()
	assert h.do.names() == []
	assert {"reason": "ci_job_rejected", "run": CI_RUN, "detail": detail} in h.outcomes("skipped")
	assert len(_calls(h, "get_run")) == 1  # the verdict is cached
	assert not _calls(h, "cancel_run")  # a rejected run is left to the hosted backstop


def test_ci_admission_reroutes_while_the_breaker_is_open() -> None:
	from runner_scaler.breaker import OPEN

	h = _ci_harness()
	h.breaker.state = OPEN
	h.breaker.opened_at = h.clock()
	_ci_queue(h, 1, 2)
	h.scaler.reconcile()
	assert h.do.names() == []
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "breaker_open", "queued_jobs": 2}]
	assert _calls(h, "cancel_run") == [("cancel_run", CI_REPO, CI_RUN)]


def _ci_failed_boot(h: Harness, run_id: int, suffix: str) -> None:
	"""A failed boot of a CI droplet this process created (only those reach the CI boot gate)."""
	name = f"do-runner-ci-{run_id}-{suffix}"
	h.scaler.created[name] = (h.clock(), CI_REPO)
	h.scaler._boot_outcome(name, False, "boot_failed")
	h.scaler.created.pop(name, None)  # destroyed with its verdict


QUICK_RUN = {"path": ".github/workflows/ci_pr_quick.yml", "event": "pull_request", "display_title": "Fix the thing", "pull_requests": [{"number": 42}]}
REVIEW_RUN = {"path": ".github/workflows/internal-review.yml", "event": "workflow_dispatch", "display_title": "Internal: AI Review & Autofix [pr:42]"}


@pytest.mark.parametrize("run_overrides", [QUICK_RUN, REVIEW_RUN, {**REVIEW_RUN, "event": "pull_request", "display_title": "Fix the thing", "pull_requests": [{"number": 42}]}])
def test_quick_and_review_runs_of_a_same_repository_pr_are_admitted(run_overrides: dict) -> None:
	h = _ci_harness(run_overrides)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.do.names() == ["do-runner-ci-900-00000001"]
	assert h.outcomes("ci_admitted") == [{"run": CI_RUN, "pr": 42, "queued_jobs": 1}]


@pytest.mark.parametrize(("run_overrides", "pull_overrides", "detail"), [
	({**QUICK_RUN, "pull_requests": []}, None, "no_pull"),  # a fork PR's run lists no pull request
	(QUICK_RUN, {"head": {"ref": "ai/issue-7", "sha": CI_SHA, "repo": {"full_name": "someone/coding-workflows"}}}, "fork_head"),
	({**QUICK_RUN, "event": "workflow_dispatch"}, None, "wrong_event"),
	({**REVIEW_RUN, "display_title": "Internal: AI Review & Autofix"}, None, "no_pull"),
	({**QUICK_RUN, "path": "elsewhere/other.yml"}, None, "wrong_path"),
])
def test_quick_and_review_runs_are_validated_like_final_ci(run_overrides: dict, pull_overrides: dict | None, detail: str) -> None:
	h = _ci_harness(run_overrides, pull_overrides)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.do.names() == []
	assert {"reason": "ci_job_rejected", "run": CI_RUN, "detail": detail} in h.outcomes("skipped")


def test_a_review_dispatch_for_a_fork_pr_is_rerouted_not_left_queued() -> None:
	h = _ci_harness(REVIEW_RUN, {"head": {"ref": "ai/issue-7", "sha": CI_SHA, "repo": {"full_name": "someone/coding-workflows"}}})
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.do.names() == []
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "rejected", "queued_jobs": 1}]


# What a real review dispatch carries: the default branch's head, not the PR's.
REVIEW_DISPATCH_ON_MAIN = {**REVIEW_RUN, "head_branch": "main", "head_sha": "f" * 40}


def test_a_review_dispatch_from_the_default_branch_is_admitted() -> None:
	h = _ci_harness(REVIEW_DISPATCH_ON_MAIN)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.do.names() == ["do-runner-ci-900-00000001"]
	assert h.outcomes("ci_admitted") == [{"run": CI_RUN, "pr": 42, "queued_jobs": 1}]


@pytest.mark.parametrize("pull_overrides", [
	{"head": {"ref": "ai/issue-7", "sha": CI_SHA, "repo": {"full_name": "someone/coding-workflows"}}},
	{"state": "closed"},
])
def test_a_rejected_review_dispatch_is_cancelled_then_rerun_on_hosted_runners(pull_overrides: dict) -> None:
	h = _ci_harness(REVIEW_DISPATCH_ON_MAIN, pull_overrides)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "rejected", "queued_jobs": 1}]
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	h.scaler.reconcile()
	assert _calls(h, "rerun_failed_jobs") == [("rerun_failed_jobs", CI_REPO, CI_RUN)]


def test_after_a_ci_boot_pause_only_one_trial_run_is_admitted() -> None:
	from runner_scaler import reconcile as rc

	h = _ci_harness()
	other = dict(h.github.run_docs[CI_RUN], id=CI_RUN + 1, display_title="CI [pr:42] [delta]")
	h.github.run_docs[CI_RUN + 1] = other
	for n in range(rc.CI_BOOT_FAILURE_LIMIT):
		_ci_failed_boot(h, CI_RUN, f"dead{n:04d}")
	h.scaler.ci_runs.clear()
	h.clock.advance(rc.CI_BOOT_PAUSE_SECONDS + 1)
	_ci_queue(h, 1)
	assert h.scaler.handle_event("workflow_job", _ci_event("queued", 2, CI_RUN + 1)) == "queued"
	h.scaler.reconcile()
	assert [fields["run"] for fields in h.outcomes("ci_admitted")] == [CI_RUN]
	assert {"run": CI_RUN + 1, "reason": "ci_boot_failing", "queued_jobs": 1} in h.outcomes("ci_rerouted")


def test_a_failed_trial_re_arms_the_pause_with_a_new_alert() -> None:
	from runner_scaler import reconcile as rc

	h = _ci_harness()
	for n in range(rc.CI_BOOT_FAILURE_LIMIT):
		_ci_failed_boot(h, CI_RUN, f"dead{n:04d}")
	assert len(h.outcomes("ci_boot_paused")) == 1
	h.clock.advance(rc.CI_BOOT_PAUSE_SECONDS + 1)
	_ci_failed_boot(h, CI_RUN, "beef0001")
	assert len(h.outcomes("ci_boot_paused")) == 2


def test_a_ci_boot_failure_does_not_reroute_a_run_already_running_on_droplets() -> None:
	h = _ci_harness()
	h.scaler.ci_runs[CI_RUN] = {"first_seen": 0.0, "boot_seconds": [60.0], "reserve_used": 1}
	_ci_failed_boot(h, CI_RUN, "dead0001")
	assert not h.outcomes("ci_rerouted")
	# The failed droplet ran no job: its reservation slot is given back, never below 0.
	assert h.scaler.ci_runs[CI_RUN]["reserve_used"] == 0
	_ci_failed_boot(h, CI_RUN, "dead0002")
	assert h.scaler.ci_runs[CI_RUN]["reserve_used"] == 0


def test_ci_overflow_keeps_the_last_reading_when_a_scan_read_fails() -> None:
	from runner_scaler_fakes import T0, iso

	h = _ci_harness()
	h.github.fail["runs"] = ApiError(502, "bad gateway")
	h.scaler.reconcile()
	assert h.scaler.ci_overflow_status()["age_seconds"] == -1
	# A successful scan records a reading; a later failed scan keeps it, older.
	del h.github.fail["runs"]
	h.github.runs[(CI_REPO, "in_progress")] = [{"id": 7, "path": ".github/workflows/ci.yml", "run_attempt": 2, "event": "workflow_dispatch"}]
	h.github.jobs[7] = [{"id": 70, "name": "lint", "status": "queued", "labels": ["ubuntu-26.04"], "created_at": iso(T0 - 1200)}]
	h.clock.advance(h.config.full_scan_seconds)
	h.scaler.reconcile()
	first = h.scaler.ci_overflow_status()
	assert first["age_seconds"] == 0 and first["hosted_oldest_queued_seconds"] == 1200 + h.config.full_scan_seconds
	h.github.fail["runs"] = ApiError(502, "bad gateway")
	h.clock.advance(h.config.full_scan_seconds)
	h.scaler.reconcile()
	kept = h.scaler.ci_overflow_status()
	assert kept["age_seconds"] == h.config.full_scan_seconds
	assert kept["hosted_oldest_queued_seconds"] == first["hosted_oldest_queued_seconds"] + h.config.full_scan_seconds


def test_an_admitted_run_creates_no_replacement_during_a_ci_boot_pause_then_times_out() -> None:
	from runner_scaler import reconcile as rc

	h = _ci_harness()
	_ci_queue(h, 1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	# Another droplet of the run booted earlier, so boot failures do not reroute it.
	h.scaler.ci_runs[CI_RUN]["boot_seconds"] = [60.0]
	_ci_failed_boot(h, CI_RUN, "dead0001")
	h.do.by_name(name)["status"] = "off"
	h.scaler.reconcile()
	assert h.scaler.ci_boot_failures == rc.CI_BOOT_FAILURE_LIMIT and h.outcomes("ci_boot_paused")
	assert h.do.names() == [] and not h.outcomes("ci_rerouted")
	held = [fields for fields in h.outcomes("skipped") if fields.get("reason") == "ci_boot_paused"]
	assert held == [{"reason": "ci_boot_paused", "repo": CI_REPO, "run": CI_RUN, "wanted": 1}]
	h.clock.advance(h.config.ci_queue_fallback_minutes * 60 + 1)
	h.scaler.reconcile()
	assert h.do.names() == []
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "queue_timeout", "queued_jobs": 1}]
	# The hold is logged once per run and pause, not on every pass.
	assert len([fields for fields in h.outcomes("skipped") if fields.get("reason") == "ci_boot_paused"]) == 1


def test_a_droplet_inherited_from_before_a_restart_keeps_its_run_from_a_boot_failure_reroute() -> None:
	h = _ci_harness()
	_ci_queue(h, 1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	h.github.register(CI_REPO, name, busy=True)
	# A restart: the droplet is no longer tracked, and the run state is gone.
	h.scaler.created.pop(name)
	h.scaler.ci_runs.clear()
	h.scaler.reconcile()
	assert h.scaler.ci_runs[CI_RUN].get("booted")
	_ci_failed_boot(h, CI_RUN, "dead0001")
	assert not h.outcomes("ci_rerouted")


def test_a_rejected_final_ci_run_is_still_only_logged() -> None:
	h = _ci_harness(pull_overrides={"head": {"ref": "ai/issue-7", "sha": CI_SHA, "repo": {"full_name": "someone/coding-workflows"}}})
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert not h.outcomes("ci_rerouted")


def test_a_quick_run_reserves_one_droplet_not_a_final_ci_wave() -> None:
	# A CI cap of 2 has no room for a final CI's 44-droplet reservation, but
	# fits a quick run's single job.
	h = _ci_harness(QUICK_RUN, ci_max_droplets=2)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_admitted") and h.do.names() == ["do-runner-ci-900-00000001"]


def test_ci_admission_reroutes_when_the_ci_cap_has_no_room() -> None:
	h = _ci_harness(ci_max_droplets=1)
	_ci_queue(h, 1, 2)
	h.scaler.reconcile()
	assert h.do.names() == []
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "ci_cap", "queued_jobs": 2}]


@pytest.fixture
def _no_short_cap_hold(monkeypatch) -> None:
	"""For tests of the cap decision itself: a capped run is rerouted at once."""
	monkeypatch.setattr("runner_scaler.reconcile.CI_CAP_HOLD_MIN_SECONDS", -1)


def _cap_hold_harness(**config: object) -> Harness:
	"""CI_RUN holds the whole CI cap; run 901 of another PR asks for room."""
	# No later full scan: the fake GitHub lists no runs, so it would empty the queue.
	h = _ci_harness(max_droplets=100, ci_max_droplets=60, full_scan_seconds=86400, **config)
	_ci_queue(h, *range(1, 41))
	h.scaler.reconcile()
	assert len(h.do.names()) == 40
	h.github.pulls[43] = h.github.pulls[42]
	h.github.pulls[44] = h.github.pulls[42]
	for run_id, pr in ((901, 43), (902, 44)):
		h.github.run_docs[run_id] = {**h.github.run_docs[CI_RUN], "id": run_id, "display_title": f"CI [pr:{pr}]"}
	return h


def _queue_full_run(h: Harness, run_id: int, job_id: int) -> None:
	assert h.scaler.handle_event("workflow_job", _ci_event("queued", job_id, run_id, created=h.clock())) == "queued"


def test_a_finished_run_gives_its_unused_cap_room_to_a_waiting_run() -> None:
	h = _ci_harness(max_droplets=100, ci_max_droplets=60, full_scan_seconds=86400)
	h.github.run_docs[CI_RUN]["status"] = "in_progress"
	_ci_queue(h, 1, 2)
	h.scaler.reconcile()
	h.scaler.ci_overflow_on = True
	h.github.pulls[43] = h.github.pulls[42]
	h.github.run_docs[901] = {**h.github.run_docs[CI_RUN], "id": 901, "display_title": "CI [pr:43]"}
	for number, name in enumerate(h.do.names(), start=1):
		h.github.register(CI_REPO, name, busy=False)
		h.scaler.handle_event("workflow_job", _ci_event("completed", number, runner_name=name))
	_queue_full_run(h, 901, 101)
	h.scaler.reconcile()
	# Still running: its later wave keeps the room.
	assert [line["run"] for line in h.outcomes("ci_cap_held")] == [901]
	assert h.outcomes("ci_reserve_released") == []
	h.github.run_docs[CI_RUN] = {**h.github.run_docs[CI_RUN], "status": "completed"}
	reads = len(_calls(h, "get_run"))
	h.clock.advance(30)
	h.scaler.reconcile()
	assert len(_calls(h, "get_run")) == reads  # at most one read a minute
	h.clock.advance(31)
	h.scaler.reconcile()
	assert [line["run"] for line in h.outcomes("ci_reserve_released")] == [CI_RUN]
	h.scaler.reconcile()
	assert 901 in [line["run"] for line in h.outcomes("ci_admitted")]
	assert h.outcomes("ci_rerouted") == []


def test_a_capped_final_run_waits_for_droplets_while_the_overflow_is_on() -> None:
	h = _cap_hold_harness()
	h.scaler.ci_overflow_on = True
	_queue_full_run(h, 901, 101)
	h.scaler.reconcile()
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == [] and _calls(h, "cancel_run") == []
	assert [line["run"] for line in h.outcomes("ci_cap_held")] == [901]
	assert not [name for name in h.do.names() if "-901-" in name]
	# The first run ends: the waiting one gets its droplet.
	for job_id in range(1, 41):
		h.scaler.handle_event("workflow_job", _ci_event("completed", job_id))
	h.do.droplets.clear()
	h.clock.advance(1200)
	h.scaler.reconcile()
	h.scaler.reconcile()
	assert h.outcomes("ci_admitted")[-1]["run"] == 901 and h.outcomes("ci_rerouted") == []
	assert [name for name in h.do.names() if "-901-" in name]


def test_a_capped_final_run_goes_to_hosted_runners_after_the_longest_wait() -> None:
	h = _cap_hold_harness()
	h.scaler.ci_overflow_on = True
	_queue_full_run(h, 901, 101)
	h.scaler.reconcile()
	for name in h.do.names():
		h.github.register(CI_REPO, name, busy=True)
	# The release gate skips once a job has been queued for 30 minutes.
	h.clock.advance(1100)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == []
	h.clock.advance(200)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": 901, "reason": "ci_cap", "queued_jobs": 1}]


def test_only_the_first_capped_run_goes_to_idle_hosted_runners() -> None:
	h = _cap_hold_harness()
	_queue_full_run(h, 901, 101)
	h.scaler.reconcile()
	for name in h.do.names():
		h.github.register(CI_REPO, name, busy=True)
	# Room on the droplets often comes within minutes, so it waits 10 min first.
	h.clock.advance(590)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == []
	h.clock.advance(20)
	h.scaler.reconcile()
	assert [line["run"] for line in h.outcomes("ci_rerouted")] == [901]
	# Past the short wait as well: the reroute of 901 alone keeps it waiting.
	assert h.scaler.handle_event("workflow_job", _ci_event("queued", 102, 902, created=h.clock() - 700)) == "queued"
	h.scaler.reconcile()
	assert [line["run"] for line in h.outcomes("ci_rerouted")] == [901]
	assert [line["run"] for line in h.outcomes("ci_cap_held")] == [901, 902]


def test_ci_admission_reroutes_when_the_droplet_list_fails() -> None:
	h = _ci_harness()
	h.do.fail["list"] = ApiError(500, "boom")
	_ci_queue(h, 1)
	# One failed list is a blip: the run keeps its place until the third in a row.
	h.scaler.reconcile()
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == []
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "do_api_error", "queued_jobs": 1}]


def test_ci_queue_timeout_reroutes_once_and_never_pages_queued_without_supply() -> None:
	h = _ci_harness()
	h.do.fail["create"] = ApiError(422, "no capacity")
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_admitted") and not h.outcomes("ci_rerouted")
	h.clock.advance(9 * 60)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "queue_timeout", "queued_jobs": 1}]
	h.clock.advance(9 * 60)
	h.scaler.handle_event("workflow_job", _ci_event("queued", 3))
	h.scaler.reconcile()
	assert len(h.outcomes("ci_rerouted")) == 1
	assert not any(key.startswith("queued_without_supply") for key in h.alerter.keys())


def test_ci_reroute_retries_the_failed_jobs_rerun_then_gives_up_with_an_alert() -> None:
	h = _ci_harness(ci_max_droplets=0)
	h.github.fail["rerun_failed_jobs"] = ApiError(403, "run not completed")
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted")
	assert not _calls(h, "rerun_failed_jobs")  # the run completes only after its hosted jobs
	for _ in range(7):
		h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
		h.scaler.reconcile()
	assert len(h.outcomes("rerun_deferred")) == 1
	assert h.outcomes("ci_reroute_given_up")
	assert f"rerun_given_up:{CI_REPO}" in h.alerter.keys()
	tries = len(_calls(h, "rerun_failed_jobs"))
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	h.scaler.reconcile()
	assert len(_calls(h, "rerun_failed_jobs")) == tries


def test_ci_reroute_rerun_succeeds_once_the_run_completed() -> None:
	h = _ci_harness(ci_max_droplets=0)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	# A cancelled run reads as failed until its re-run starts, so not 5 minutes.
	h.clock.advance(30)
	summary = h.scaler.reconcile()
	assert summary["reruns"] == 1
	assert _calls(h, "rerun_failed_jobs") == [("rerun_failed_jobs", CI_REPO, CI_RUN)]
	assert {"reason": "ci_rerouted", "repo": CI_REPO, "run": CI_RUN} in h.outcomes("rerun")


def test_ci_reroute_refused_rerun_is_retried_after_the_longer_interval() -> None:
	from runner_scaler.reconcile import CI_REROUTE_FAILED_RETRY_SECONDS

	h = _ci_harness(ci_max_droplets=0)
	h.github.fail["rerun_failed_jobs"] = ApiError(403, "refused")
	_ci_queue(h, 1)
	h.scaler.reconcile()
	h.clock.advance(30)
	h.scaler.reconcile()
	assert len(_calls(h, "rerun_failed_jobs")) == 1
	# A refused try costs up to 3 calls, so it is not repeated 30 s later.
	h.clock.advance(30)
	h.scaler.reconcile()
	assert len(_calls(h, "rerun_failed_jobs")) == 1
	del h.github.fail["rerun_failed_jobs"]
	h.clock.advance(CI_REROUTE_FAILED_RETRY_SECONDS - 30)
	assert h.scaler.reconcile()["reruns"] == 1


def test_ci_reroute_rerun_is_sent_while_the_droplet_list_fails() -> None:
	h = _ci_harness()
	h.do.fail["list"] = ApiError(500, "boom")
	_ci_queue(h, 1)
	for _ in range(3):
		h.scaler.reconcile()
	assert h.outcomes("ci_rerouted")
	h.clock.advance(30)
	summary = h.scaler.reconcile()
	assert summary["reruns"] == 1
	assert _calls(h, "rerun_failed_jobs") == [("rerun_failed_jobs", CI_REPO, CI_RUN)]


def test_ci_reroutes_past_the_per_pass_limit_get_their_turn() -> None:
	h = Harness(ci_repo=CI_REPO)
	runs = list(range(1001, 1001 + PENDING_RERUNS_PER_PASS + 1))
	for run_id in runs:
		h.github.run_docs[run_id] = {"id": run_id, "run_attempt": 1, "status": "in_progress"}
		h.scaler.pending_ci_reroutes[(CI_REPO, run_id)] = h.clock()
		h.scaler.ci_reroute_last_try[(CI_REPO, run_id)] = h.clock()
	h.clock.advance(30)
	h.scaler.reconcile()
	assert [call[2] for call in _calls(h, "get_run")] == runs[:PENDING_RERUNS_PER_PASS]
	h.clock.advance(30)
	h.scaler.reconcile()
	assert _calls(h, "get_run")[PENDING_RERUNS_PER_PASS] == ("get_run", CI_REPO, runs[-1])


def test_ci_run_summary_is_logged_once_after_the_last_droplet() -> None:
	from runner_scaler.reconcile import CI_RUN_SUMMARY_QUIET_SECONDS

	h = _ci_harness()
	_ci_queue(h, 1)
	h.scaler.reconcile()
	name = "do-runner-ci-900-00000001"
	h.clock.advance(100)
	h.github.register(CI_REPO, name)
	h.scaler.handle_event("workflow_job", _ci_event("in_progress", 1, runner_name=name))
	h.scaler.reconcile()
	h.clock.advance(600)
	h.scaler.handle_event("workflow_job", _ci_event("completed", 1, runner_name=name))
	h.scaler.reconcile()
	assert h.do.names() == []
	assert h.outcomes("ci_run_summary") == []
	h.clock.advance(CI_RUN_SUMMARY_QUIET_SECONDS)
	h.scaler.reconcile()
	h.clock.advance(60)
	h.scaler.reconcile()
	assert h.outcomes("ci_run_summary") == [{"run": CI_RUN, "droplets": 1, "droplet_seconds": 700, "boot_p50_s": 100, "rerouted": 0}]


def test_ci_full_scan_serves_only_labelled_runs_of_allowed_events() -> None:
	from runner_scaler_fakes import T0, iso

	h = _ci_harness()
	h.github.runs[(CI_REPO, "queued")] = [
		{"id": CI_RUN, "path": ".github/workflows/ci.yml", "run_attempt": 1, "event": "workflow_dispatch"},
		{"id": 5, "path": ".github/workflows/other.yml", "run_attempt": 1, "event": "workflow_dispatch"},
		{"id": 6, "path": ".github/workflows/ci.yml", "run_attempt": 1, "event": "push"},
	]
	h.github.jobs[CI_RUN] = [{"id": 1, "status": "queued", "labels": ["do-runner-ci-900"], "created_at": iso(T0)}, {"id": 2, "status": "queued", "labels": ["do-runner-ci-901"], "created_at": iso(T0)}]
	h.scaler.reconcile()
	assert ("runs", CI_REPO, "queued", "ci.yml") in h.github.calls
	assert ("jobs", CI_REPO, 5) in h.github.calls  # an internal run: read for the backlog and its labels
	# A push run is read for the hosted backlog only; its labels are never served.
	assert h.do.names() == ["do-runner-ci-900-00000001"]


def test_ci_overflow_reports_the_oldest_queued_hosted_job() -> None:
	from runner_scaler_fakes import T0, iso

	h = _ci_harness()
	assert h.scaler.ci_overflow_status()["age_seconds"] == -1
	h.github.runs[(CI_REPO, "in_progress")] = [{"id": 7, "path": ".github/workflows/ci.yml", "run_attempt": 2, "event": "workflow_dispatch"}]
	h.github.jobs[7] = [
		{"id": 69, "name": "tests-system-python (31)", "status": "queued", "labels": ["ubuntu-26.04"], "created_at": iso(T0 - 9000)},
		{"id": 70, "name": "tests-promote-stall-and-review", "status": "queued", "labels": ["ubuntu-26.04"], "created_at": iso(T0 - 1200)},
		{"id": 71, "status": "queued", "labels": ["ubuntu-26.04"], "created_at": iso(T0 - 60)},
		{"id": 72, "status": "in_progress", "labels": ["ubuntu-26.04"], "created_at": iso(T0 - 5000)},
		{"id": 73, "status": "queued", "labels": ["do-runner-ci-7"], "created_at": iso(T0 - 9000)},
	]
	# Shard 31 is held by its matrix's own max-parallel of 8, not by a missing runner.
	h.github.jobs[7] += [{"id": 80 + i, "name": f"tests-system-python ({i})", "status": "in_progress", "labels": ["ubuntu-26.04"], "created_at": iso(T0 - 9000), "started_at": iso(T0 - 5000)} for i in range(8)]
	h.scaler.reconcile()
	status = h.scaler.ci_overflow_status()
	assert status["hosted_oldest_queued_seconds"] == 1200 and status["age_seconds"] == 0 and status["complete"] == 1
	assert h.outcomes("ci_hosted_backlog")[-1]["oldest_queued_seconds"] == 1200


def test_ci_overflow_endpoint_serves_the_status_as_json() -> None:
	import json
	import threading

	from runner_scaler.server import App

	app = App(secret="s", handle_event=lambda e, p: "", healthy=lambda: True, wake=threading.Event(), ci_overflow=lambda: {"hosted_oldest_queued_seconds": 5, "age_seconds": 1, "ci_repo": CI_REPO})
	status, body = app.ci_overflow()
	assert status == 200 and json.loads(body)["hosted_oldest_queued_seconds"] == 5
	assert App(secret="s", handle_event=lambda e, p: "", healthy=lambda: True, wake=threading.Event()).ci_overflow()[0] == 404


def test_ci_repo_accepts_only_coding_workflows() -> None:
	from runner_scaler.config import from_env

	lines: list[tuple] = []
	config = from_env({"RUNNER_SCALER_CI_REPO": "someone/other"}, log=lambda outcome, **fields: lines.append((outcome, fields)))
	assert config.ci_repo == "" and not config.active
	assert ("config_invalid", {"key": "RUNNER_SCALER_CI_REPO", "entry": "someone/other", "using": "skipped"}) in lines
	config = from_env({"RUNNER_SCALER_CI_REPO": CI_REPO, "RUNNER_SCALER_MAX_DROPLETS": "50"})
	assert config.ci_repo == CI_REPO and config.active
	assert (config.ci_max_droplets, config.ci_cap, config.ci_droplet_size, config.ci_queue_fallback_minutes) == (90, 50, "s-8vcpu-16gb", 8)
	# The consumer exclusion is unchanged: coding-workflows is never a do-runner consumer.
	assert from_env({"RUNNER_SCALER_REPOS": CI_REPO}).repos == ()


def _ci_rerouted_harness(**config: object) -> Harness:
	h = _ci_harness(ci_max_droplets=0, **config)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted")
	return h


@pytest.mark.parametrize(
	("run_overrides", "pull_overrides", "reason"),
	[
		({}, {"head": {"ref": "ai/issue-7", "sha": "b" * 40, "repo": {"full_name": CI_REPO}}}, "superseded_head"),
		({}, {"state": "closed"}, "pr_not_open"),
		({"run_attempt": 2, "status": "in_progress", "conclusion": None}, {}, "already_rerun"),
		({"conclusion": "failure"}, {}, "not_cancelled"),
	],
)
def test_ci_deferred_rerun_rechecks_the_run_and_its_pr(run_overrides: dict, pull_overrides: dict, reason: str) -> None:
	"""A rerouted run's attempt 2 would cancel the current head's final CI (cancel-in-progress group)."""
	h = _ci_rerouted_harness()
	h.github.run_docs[CI_RUN].update(run_overrides)
	h.github.pulls[42].update(pull_overrides)
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	h.scaler.reconcile()
	assert not _calls(h, "rerun_failed_jobs")
	assert {"repo": CI_REPO, "run": CI_RUN, "reason": reason} in h.outcomes("ci_reroute_skipped")
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS * 7)
	h.scaler.reconcile()
	assert not h.outcomes("ci_reroute_given_up") and not h.alerter.keys()


def test_ci_failed_cancel_is_retried_before_the_rerun() -> None:
	h = _ci_harness(ci_max_droplets=0, run_overrides={"status": "in_progress", "conclusion": None})
	h.github.fail["cancel_run"] = ApiError(500, "boom")
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert len(_calls(h, "cancel_run")) == 1
	del h.github.fail["cancel_run"]
	h.scaler.reconcile()  # the cancel is retried on the next pass, not after a retry interval
	assert len(_calls(h, "cancel_run")) == 2 and not _calls(h, "rerun_failed_jobs")
	h.github.run_docs[CI_RUN].update({"status": "completed", "conclusion": "cancelled"})
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	h.scaler.reconcile()
	assert len(_calls(h, "cancel_run")) == 2
	assert _calls(h, "rerun_failed_jobs") == [("rerun_failed_jobs", CI_REPO, CI_RUN)]


@pytest.mark.usefixtures("_no_short_cap_hold")
def test_ci_admission_reserves_room_for_an_admitted_runs_later_waves() -> None:
	"""Two runs need 2 x CI_RUN_RESERVED_JOBS: with a CI cap of 60 the second run is rerouted at admission."""
	from runner_scaler_fakes import T0

	h = _ci_harness()
	h.github.run_docs[901] = {**h.github.run_docs[CI_RUN], "id": 901, "display_title": "CI [pr:43]", "head_branch": "ai/issue-8"}
	h.github.pulls[43] = {"state": "open", "head": {"ref": "ai/issue-8", "sha": CI_SHA, "repo": {"full_name": CI_REPO}}}
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_admitted") == [{"run": CI_RUN, "pr": 42, "queued_jobs": 1}]
	assert h.scaler.handle_event("workflow_job", _ci_event("queued", 2, run_id=901, created=T0)) == "queued"
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": 901, "reason": "ci_cap", "queued_jobs": 1}]


@pytest.mark.parametrize("newer, admitted", [(901, True), (899, False)])
@pytest.mark.usefixtures("_no_short_cap_hold")
def test_a_replaced_final_ci_run_holds_no_room_against_its_replacement(newer: int, admitted: bool) -> None:
	"""A newer final CI run of the same PR cancels the old one, so only the old run's live droplets count.

	An older run id is no replacement and still waits behind the reservation.
	"""
	from runner_scaler_fakes import T0

	h = _ci_harness()
	h.github.run_docs[newer] = {**h.github.run_docs[CI_RUN], "id": newer}
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.scaler.handle_event("workflow_job", _ci_event("queued", 2, run_id=newer, created=T0)) == "queued"
	h.scaler.reconcile()
	assert (newer in [entry["run"] for entry in h.outcomes("ci_admitted")]) is admitted
	assert h.outcomes("ci_rerouted") == ([] if admitted else [{"run": newer, "reason": "ci_cap", "queued_jobs": 1}])


def test_a_replaced_final_ci_run_holds_no_room_against_another_pr() -> None:
	"""PR 42's run 900 is replaced by 902; only 902 holds room when PR 43 asks, so all fit a cap of 100."""
	from runner_scaler_fakes import T0

	h = _ci_harness(max_droplets=100, ci_max_droplets=100)
	h.github.run_docs[902] = {**h.github.run_docs[CI_RUN], "id": 902}
	h.github.run_docs[903] = {**h.github.run_docs[CI_RUN], "id": 903, "display_title": "CI [pr:43]", "head_branch": "ai/issue-8"}
	h.github.pulls[43] = {"state": "open", "head": {"ref": "ai/issue-8", "sha": CI_SHA, "repo": {"full_name": CI_REPO}}}
	_ci_queue(h, 1)
	h.scaler.reconcile()
	for job, run in ((2, 902), (3, 903)):
		assert h.scaler.handle_event("workflow_job", _ci_event("queued", job, run_id=run, created=T0)) == "queued"
		h.scaler.reconcile()
	assert not h.outcomes("ci_rerouted")
	assert [entry["run"] for entry in h.outcomes("ci_admitted")] == [CI_RUN, 902, 903]


@pytest.mark.parametrize("newer, newer_pr, reruns", [(901, 42, 0), (901, 43, 1), (899, 42, 1)])
def test_a_rerouted_run_is_not_re_run_once_a_newer_run_of_its_pr_exists(newer: int, newer_pr: int, reruns: int) -> None:
	"""The re-run would join the PR's concurrency group and cancel the newer run on the same head."""
	h = _ci_rerouted_harness()
	h.scaler.ci_runs[newer] = {"kind": "final", "pr": newer_pr, "first_seen": h.clock(), "last_activity": h.clock()}
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	h.scaler.reconcile()
	assert len(h.outcomes("rerun")) == reruns
	assert [entry["reason"] for entry in h.outcomes("ci_reroute_skipped")] == ([] if reruns else ["superseded_run"])


def test_a_rerouted_run_without_a_stored_pr_is_not_re_run_once_a_newer_run_of_its_pr_exists() -> None:
	"""A validation_unavailable reroute stores no kind or pr; its PR comes from the run title."""
	h = _ci_rerouted_harness()
	h.scaler.ci_runs[CI_RUN].pop("kind", None)
	h.scaler.ci_runs[CI_RUN].pop("pr", None)
	h.scaler.ci_runs[901] = {"kind": "final", "pr": 42, "first_seen": h.clock(), "last_activity": h.clock()}
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	h.scaler.reconcile()
	assert not h.outcomes("rerun")
	assert [entry["reason"] for entry in h.outcomes("ci_reroute_skipped")] == ["superseded_run"]


def test_ci_reservation_shrinks_as_a_run_uses_its_droplets() -> None:
	"""A run whose droplets were all created holds no room for later waves, so the next run is admitted."""
	from runner_scaler import reconcile
	from runner_scaler_fakes import T0

	h = _ci_harness()
	h.github.run_docs[901] = {**h.github.run_docs[CI_RUN], "id": 901, "display_title": "CI [pr:43]", "head_branch": "ai/issue-8"}
	h.github.pulls[43] = {"state": "open", "head": {"ref": "ai/issue-8", "sha": CI_SHA, "repo": {"full_name": CI_REPO}}}
	_ci_queue(h, 1)
	h.scaler.reconcile()
	h.scaler.ci_runs[CI_RUN]["reserve_used"] = reconcile.CI_RUN_RESERVED_JOBS  # one is still live
	assert h.scaler.handle_event("workflow_job", _ci_event("queued", 2, run_id=901, created=T0)) == "queued"
	h.scaler.reconcile()
	assert not h.outcomes("ci_rerouted")
	assert [entry["run"] for entry in h.outcomes("ci_admitted")] == [CI_RUN, 901]


def test_ci_online_idle_runner_counts_as_supply() -> None:
	h = _ci_harness()
	_ci_queue(h, 1)
	h.scaler.reconcile()
	name = "do-runner-ci-900-00000001"
	h.github.register(CI_REPO, name)  # online, not busy: the job's in_progress event is still in flight
	h.clock.advance(9 * 60)
	h.scaler.reconcile()
	assert h.do.names() == [name]
	assert not h.outcomes("ci_rerouted")


def test_ci_ambiguous_create_still_counts_for_the_run_summary() -> None:
	h = _ci_harness()
	h.do.fail["create"] = ApiError(0, "connection reset")  # DigitalOcean may have accepted it
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.scaler.ci_runs[CI_RUN]["droplets"] == 1
	assert "do-runner-ci-900-00000001" in h.scaler.created


# --- CI boot isolation (issue #11568) --------------------------------------


def _ci_add_run(h: Harness, run_id: int, job_id: int) -> None:
	h.github.run_docs[run_id] = {**h.github.run_docs[CI_RUN], "id": run_id}
	assert h.scaler.handle_event("workflow_job", _ci_event("queued", job_id, run_id, created=h.clock())) == "queued"


def test_ci_boot_failures_reroute_the_run_and_never_open_the_shared_breaker() -> None:
	h = _ci_harness(breaker_consecutive=1)
	_ci_queue(h, 1, 2)
	h.scaler.reconcile()
	ci_names = h.do.names()
	assert len(ci_names) == 2
	h.do.by_name(ci_names[0])["status"] = "off"  # failed self-check
	h.queue(5)  # a consumer job queued meanwhile
	h.scaler.reconcile()
	assert h.outcomes("boot")[0]["result"] == "failed"
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "boot_failed", "queued_jobs": 2}]
	assert _calls(h, "cancel_run") == [("cancel_run", CI_REPO, CI_RUN)]
	assert h.breaker.state == CLOSED and "breaker_open" not in h.alerter.keys()
	# Consumers still get droplets; the rerouted run gets no replacement.
	assert any(name.startswith("do-runner-digital-pa-") for name in h.do.names())
	assert [name for name in h.do.names() if name.startswith("do-runner-ci-")] == ci_names[1:]
	assert "ci_boot_paused" not in h.alerter.keys()  # one failure is below the limit


def test_repeated_ci_boot_failures_pause_ci_admission_then_allow_a_trial() -> None:
	# A fleet cap above the CI cap, so two admitted runs fit (CI_RUN_RESERVED_JOBS).
	h = _ci_harness(max_droplets=120)
	_ci_queue(h, 1, 2)
	h.scaler.reconcile()
	for name in h.do.names():
		h.do.by_name(name)["status"] = "off"
	h.scaler.reconcile()
	assert h.alerter.keys().count("ci_boot_paused") == 1
	assert h.outcomes("ci_boot_paused") == [{"failures": 2, "pause_minutes": 30, "reason": "none"}]
	assert "Consumer droplets are unaffected" in dict(h.alerter.alerts)["ci_boot_paused"]
	assert h.breaker.state == CLOSED
	# A new run during the pause is rerouted at admission, with no droplet.
	h.clock.advance(60)
	_ci_add_run(h, 901, 11)
	h.scaler.reconcile()
	assert {"run": 901, "reason": "ci_boot_failing", "queued_jobs": 1} in h.outcomes("ci_rerouted")
	assert h.do.names() == []
	# After the pause one run is admitted as the trial; a concurrent one is rerouted.
	h.clock.advance(30 * 60)
	_ci_add_run(h, 902, 21)
	_ci_add_run(h, 903, 31)
	h.scaler.reconcile()
	assert h.outcomes("ci_boot_trial") == [{"run": 902, "failures": 2}]
	assert {"run": 903, "reason": "ci_boot_failing", "queued_jobs": 1} in h.outcomes("ci_rerouted")
	trial = h.do.names()
	assert len(trial) == 1 and trial[0].startswith("do-runner-ci-902-")
	assert h.alerter.keys().count("ci_boot_paused") == 1
	# The trial droplet registers: the gate resets and CI admission resumes.
	h.github.register(CI_REPO, trial[0])
	h.scaler.reconcile()
	assert h.outcomes("ci_boot_resumed") == [{"run": 902, "failures": 2}]
	assert h.scaler.ci_boot_failures == 0
	_ci_add_run(h, 904, 41)
	h.scaler.reconcile()
	assert any(line["run"] == 904 for line in h.outcomes("ci_admitted"))
	assert not any(line["run"] == 904 for line in h.outcomes("ci_rerouted"))


def test_ci_parity_boot_report_reroutes_the_run_without_replacement_droplets() -> None:
	h = _ci_harness(breaker_consecutive=1)
	_ci_queue(h, 1, 2)
	h.scaler.reconcile()
	first = h.do.names()[0]
	report = {"result": "boot_failed", "reason": "ci_parity_node_toolcache"}
	assert h.scaler.handle_boot_report(first, boot_report_token("s", first), report) == (202, "recorded")
	_ci_queue(h, 3, 4)  # the run's next wave
	before = h.do.names()
	summary = h.scaler.reconcile()
	assert summary["created"] == 0 and h.do.names() == before
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "ci_parity_failed", "queued_jobs": 4}]
	assert h.breaker.state == CLOSED
	assert first in h.scaler.boot_reports  # left for the boot verdict
	# The droplet powers off: the verdict takes the report and still stays out of the breaker.
	h.do.by_name(first)["status"] = "off"
	h.scaler.reconcile()
	assert h.outcomes("boot")[-1]["reported"] == "boot_failed:ci_parity_node_toolcache"
	assert first not in h.scaler.boot_reports
	assert len(h.outcomes("ci_rerouted")) == 1 and h.breaker.state == CLOSED
	assert not [name for name in h.do.names() if name not in before]


def test_a_trial_rerouted_by_a_parity_report_blocks_a_second_trial_until_its_failure_is_counted() -> None:
	h = _ci_harness(max_droplets=120)
	_ci_queue(h, 1, 2)
	h.scaler.reconcile()
	for name in h.do.names():
		h.do.by_name(name)["status"] = "off"
	h.scaler.reconcile()
	h.clock.advance(31 * 60)
	_ci_add_run(h, 902, 21)
	h.scaler.reconcile()
	assert h.outcomes("ci_boot_trial") == [{"run": 902, "failures": 2}]
	trial = h.do.names()
	assert len(trial) == 1
	report = {"result": "boot_failed", "reason": "ci_parity_node_toolcache"}
	assert h.scaler.handle_boot_report(trial[0], boot_report_token("s", trial[0]), report) == (202, "recorded")
	_ci_add_run(h, 905, 51)
	h.scaler.reconcile()
	assert {"run": 902, "reason": "ci_parity_failed", "queued_jobs": 1} in h.outcomes("ci_rerouted")
	assert {"run": 905, "reason": "ci_boot_failing", "queued_jobs": 1} in h.outcomes("ci_rerouted")
	assert h.outcomes("ci_boot_trial") == [{"run": 902, "failures": 2}]
	assert h.do.names() == trial
	# The trial powers off: its failure is counted and the pause re-arms.
	h.do.by_name(trial[0])["status"] = "off"
	h.scaler.reconcile()
	assert h.scaler.ci_boot_failures == 3 and h.scaler.ci_boot_paused_until > h.clock()


def test_ci_parity_report_from_an_inherited_droplet_reroutes_an_admitted_run() -> None:
	# Issue #11568 review: after a restart the droplet maps to its run through
	# its repository tag, once the new process has admitted that run.
	h = _ci_harness(breaker_consecutive=1)
	_ci_queue(h, 1, 2)
	h.scaler.reconcile()
	first = h.do.names()[0]
	restarted = _restarted(h)
	for job_id in (1, 2):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id)) == "queued"
	restarted.reconcile()
	assert any(line["run"] == CI_RUN for line in h.outcomes("ci_admitted")) and not h.outcomes("ci_rerouted")
	report = {"result": "boot_failed", "reason": "ci_parity_node_toolcache"}
	assert restarted.handle_boot_report(first, boot_report_token("s", first), report) == (202, "recorded")
	for job_id in (3, 4):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id)) == "queued"
	before = h.do.names()
	assert restarted.reconcile()["created"] == 0 and h.do.names() == before
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "ci_parity_failed", "queued_jobs": 4}]
	# An inherited droplet's boot is never counted: no gate failure, breaker closed.
	assert restarted.ci_boot_failures == 0 and h.breaker.state == CLOSED


def test_ci_parity_report_stored_before_the_first_post_restart_admission_creates_no_droplet() -> None:
	# Issue #11568 review: the report lands before the restarted process admits
	# the run; the pass that admits it must reroute it before any create.
	h = _ci_harness(breaker_consecutive=1)
	_ci_queue(h, 1, 2)
	h.scaler.reconcile()
	first = h.do.names()[0]
	restarted = _restarted(h)
	report = {"result": "boot_failed", "reason": "ci_parity_node_toolcache"}
	assert restarted.handle_boot_report(first, boot_report_token("s", first), report) == (202, "recorded")
	for job_id in (1, 2, 3, 4):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id)) == "queued"
	before = h.do.names()
	assert restarted.reconcile()["created"] == 0 and h.do.names() == before
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "ci_parity_failed", "queued_jobs": 4}]
	assert restarted.ci_boot_failures == 0 and h.breaker.state == CLOSED


@pytest.mark.usefixtures("_no_short_cap_hold")
def test_a_restart_keeps_the_place_of_a_run_that_already_has_droplets() -> None:
	# 2026-12-27, run 52175419105: after a restart the run's own booting droplets
	# were counted against its admission, and it was rerouted for ci_cap.
	h = _ci_harness(max_droplets=100, ci_max_droplets=60)
	_ci_queue(h, *range(1, 41))
	h.scaler.reconcile()
	before = h.do.names()
	assert len(before) == 40
	restarted = _restarted(h)
	for job_id in range(1, 41):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id)) == "queued"
	assert restarted.reconcile()["created"] == 0
	assert h.outcomes("ci_rerouted") == [] and h.do.names() == before
	# Its own droplets give no room to another run.
	h.github.run_docs[901] = {**h.github.run_docs[CI_RUN], "id": 901, "display_title": "CI [pr:43]"}
	h.github.pulls[43] = h.github.pulls[42]
	for job_id in range(101, 141):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id, 901, created=h.clock())) == "queued"
	assert restarted.reconcile()["created"] == 0
	assert h.outcomes("ci_rerouted") == [{"run": 901, "reason": "ci_cap", "queued_jobs": 40}]


def test_a_restart_still_counts_the_busy_droplets_of_a_run_against_the_cap() -> None:
	# The credit covers what the run holds; its busy droplets take no queued job.
	h = _ci_harness(max_droplets=100, ci_max_droplets=60)
	_ci_queue(h, *range(1, 41))
	h.scaler.reconcile()
	for name in h.do.names():
		h.github.register(CI_REPO, name, busy=True)
	restarted = _restarted(h)
	for job_id in range(41, 71):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id)) == "queued"
	assert restarted.reconcile()["created"] == 0
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "ci_cap", "queued_jobs": 30}]


def test_a_restart_defers_the_admission_of_a_run_with_droplets_while_runners_are_unknown() -> None:
	# Unread runners would show the run's busy droplets as free room.
	h = _ci_harness(max_droplets=100, ci_max_droplets=60)
	_ci_queue(h, *range(1, 41))
	h.scaler.reconcile()
	for name in h.do.names():
		h.github.register(CI_REPO, name, busy=True)
	restarted = _restarted(h)
	for job_id in range(41, 71):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id)) == "queued"
	h.github.fail["runners"] = ApiError(500, "boom")
	assert restarted.reconcile()["created"] == 0
	assert h.outcomes("ci_rerouted") == [] and not restarted.ci_runs[CI_RUN].get("admitted")
	del h.github.fail["runners"]
	restarted.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "ci_cap", "queued_jobs": 30}]


def test_a_restart_still_reroutes_a_run_with_droplets_for_the_boot_gate_while_runners_are_unknown() -> None:
	# Only the ci_cap check reads runner state; the boot gate does not wait for it.
	h = _ci_harness(max_droplets=100, ci_max_droplets=60)
	_ci_queue(h, *range(1, 41))
	h.scaler.reconcile()
	restarted = _restarted(h)
	for job_id in range(41, 71):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id)) == "queued"
	restarted.ci_boot_paused_until = h.clock() + 600
	h.github.fail["runners"] = ApiError(500, "boom")
	assert restarted.reconcile()["created"] == 0
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "ci_boot_failing", "queued_jobs": 30}]


@pytest.mark.usefixtures("_no_short_cap_hold")
def test_a_run_deferred_while_runners_are_unknown_keeps_its_room_from_a_later_run() -> None:
	# The deferred run is neither admitted nor creating; its room must still be held.
	h = _ci_harness(max_droplets=100, ci_max_droplets=100)
	_ci_queue(h, *range(1, 41))
	h.scaler.reconcile()
	restarted = _restarted(h)
	for job_id in range(1, 61):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id)) == "queued"
	h.github.run_docs[901] = {**h.github.run_docs[CI_RUN], "id": 901, "display_title": "CI [pr:43]"}
	h.github.pulls[43] = h.github.pulls[42]
	for job_id in range(101, 141):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id, 901, created=h.clock())) == "queued"
	h.github.fail["runners"] = ApiError(500, "boom")
	assert restarted.reconcile()["created"] == 0
	# 60 free less the deferred run's 60 leaves less than run 901's reservation;
	# only that held room blocks run 901, so it waits too instead of a reroute.
	assert h.outcomes("ci_rerouted") == [] and not restarted.ci_runs[901].get("admitted")
	del h.github.fail["runners"]
	restarted.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": 901, "reason": "ci_cap", "queued_jobs": 40}]
	assert restarted.ci_runs[CI_RUN].get("admitted")


@pytest.mark.usefixtures("_no_short_cap_hold")
def test_a_run_deferred_while_runners_are_unknown_holds_room_for_its_busy_droplets() -> None:
	# Its busy droplets are unknown while runners are unread; holding only the
	# room beyond its droplets let a later run in and cancelled it next pass.
	h = _ci_harness(max_droplets=100, ci_max_droplets=100)
	_ci_queue(h, *range(1, 41))
	h.scaler.reconcile()
	for name in h.do.names():
		h.github.register(CI_REPO, name, busy=True)
	restarted = _restarted(h)
	for job_id in range(41, 81):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id)) == "queued"
	h.github.run_docs[901] = {**h.github.run_docs[CI_RUN], "id": 901, "display_title": "CI [pr:43]"}
	h.github.pulls[43] = h.github.pulls[42]
	for job_id in range(101, 141):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id, 901, created=h.clock())) == "queued"
	h.github.fail["runners"] = ApiError(500, "boom")
	assert restarted.reconcile()["created"] == 0
	assert h.outcomes("ci_rerouted") == [] and not restarted.ci_runs[901].get("admitted")
	del h.github.fail["runners"]
	restarted.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": 901, "reason": "ci_cap", "queued_jobs": 40}]
	assert restarted.ci_runs[CI_RUN].get("admitted") and not restarted.ci_runs[CI_RUN].get("rerouted")


@pytest.mark.usefixtures("_no_short_cap_hold")
def test_an_overdue_run_behind_a_deferred_run_still_falls_back_while_runners_stay_unknown() -> None:
	# A runner-list outage can outlast ci_queue_fallback_minutes; an overdue run
	# without droplets must not wait behind the held room for ever.
	h = _ci_harness(max_droplets=100, ci_max_droplets=100)
	_ci_queue(h, *range(1, 41))
	h.scaler.reconcile()
	restarted = _restarted(h)
	for job_id in range(1, 61):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id)) == "queued"
	h.github.run_docs[901] = {**h.github.run_docs[CI_RUN], "id": 901, "display_title": "CI [pr:43]"}
	h.github.pulls[43] = h.github.pulls[42]
	for job_id in range(101, 141):
		assert restarted.handle_event("workflow_job", _ci_event("queued", job_id, 901, created=h.clock())) == "queued"
	h.github.fail["runners"] = ApiError(500, "boom")
	assert restarted.reconcile()["created"] == 0
	assert h.outcomes("ci_rerouted") == []
	h.clock.advance(h.config.ci_queue_fallback_minutes * 60 + 1)
	assert restarted.reconcile()["created"] == 0
	assert h.outcomes("ci_rerouted") == [{"run": 901, "reason": "ci_cap", "queued_jobs": 40}]


def test_ci_parity_report_stored_mid_pass_stops_creates_for_an_already_admitted_run() -> None:
	# Issue #11568 review: the webhook thread stores the report while the pass
	# is creating another run's droplets; the later, already-admitted run must
	# be rerouted before its own creates.
	h = _ci_harness(max_droplets=120)
	_ci_queue(h, 1, 2)
	h.scaler.reconcile()
	h.clock.advance(60)
	_ci_add_run(h, 901, 11)
	h.scaler.reconcile()
	assert {line["run"] for line in h.outcomes("ci_admitted")} == {CI_RUN, 901}
	other = next(name for name in h.do.names() if name.startswith("do-runner-ci-901-"))
	create = h.do.create_droplet
	stored: list[str] = []

	def create_then_report(**kwargs: object) -> dict:
		if not stored and str(kwargs["name"]).startswith(f"do-runner-ci-{CI_RUN}-"):
			report = {"result": "boot_failed", "reason": "ci_parity_node_toolcache"}
			stored.append(str(h.scaler.handle_boot_report(other, boot_report_token("s", other), report)))
		return create(**kwargs)

	h.do.create_droplet = create_then_report
	_ci_queue(h, 3)
	assert h.scaler.handle_event("workflow_job", _ci_event("queued", 12, 901, created=h.clock())) == "queued"
	before = h.do.names()
	h.scaler.reconcile()
	assert stored == [str((202, "recorded"))]
	assert [name for name in h.do.names() if name not in before and name.startswith("do-runner-ci-901-")] == []
	assert h.outcomes("ci_rerouted") == [{"run": 901, "reason": "ci_parity_failed", "queued_jobs": 2}]


def test_ci_parity_report_during_a_create_stops_more_creates_for_the_same_run() -> None:
	h = _ci_harness()
	_ci_queue(h, 1)
	h.scaler.reconcile()
	first = h.do.names()[0]
	_ci_queue(h, 2, 3, 4)
	create_droplet_for_ci = h.do.create_droplet

	def create_then_report(**kwargs: object) -> dict:
		created_droplet = create_droplet_for_ci(**kwargs)
		assert h.scaler.handle_boot_report(first, boot_report_token("s", first), {"result": "boot_failed", "reason": "ci_parity_node_toolcache"}) == (202, "recorded")
		return created_droplet

	h.do.create_droplet = create_then_report
	assert h.scaler.reconcile()["created"] == 1
	assert len(h.do.names()) == 2  # the in-flight create completes, but no more start
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "ci_parity_failed", "queued_jobs": 4}]
	assert _calls(h, "cancel_run") == [("cancel_run", CI_REPO, CI_RUN)]
	assert first in h.scaler.boot_reports and h.breaker.state == CLOSED


def test_ci_parity_report_from_an_inherited_droplet_leaves_an_unadmitted_run_alone() -> None:
	h = _ci_harness()
	_ci_queue(h, 1, 2)
	h.scaler.reconcile()
	first = h.do.names()[0]
	restarted = _restarted(h)
	report = {"result": "boot_failed", "reason": "ci_parity_node_toolcache"}
	assert restarted.handle_boot_report(first, boot_report_token("s", first), report) == (202, "recorded")
	restarted.reconcile()
	assert not h.outcomes("ci_rerouted") and not _calls(h, "cancel_run")


def test_a_consumer_droplet_named_like_a_ci_droplet_still_feeds_the_breaker() -> None:
	consumer = "shubhodeep1/ci-123"
	h = Harness(repos=(consumer,), ci_repo=CI_REPO, breaker_consecutive=1)
	assert h.queue(1, repo=consumer) == "queued"
	h.scaler.reconcile()
	name = h.do.names()[0]
	assert name.startswith("do-runner-ci-123-")
	h.do.by_name(name)["status"] = "off"
	h.scaler.reconcile()
	assert "breaker_open" in h.alerter.keys()
	assert not h.outcomes("ci_rerouted") and not _calls(h, "cancel_run")


# --- warm pool (RUNNER_SCALER_WARM_POOL) -----------------------------------


def test_warm_pool_off_by_default_keeps_old_idle_behaviour() -> None:
	h = Harness()
	assert h.config.warm_pool == 0
	h.queue(1)
	h.scaler.reconcile()
	assert len(h.do.droplets) == 1


def test_warm_pool_creates_spare_droplets_split_by_recent_demand() -> None:
	h = Harness(warm_pool=3)
	h.queue(1)
	h.queue(2)
	h.queue(3, repo=OTHER_REPO)
	h.scaler.reconcile()
	# 3 for the queued jobs, then the pool: 2 for REPO (2 of 3 jobs), 1 for OTHER_REPO.
	assert len(h.do.droplets) == 6
	warm = [f for f in h.outcomes("created") if f.get("warm") == 1]
	assert sorted(f["repo"] for f in warm) == [OTHER_REPO, REPO, REPO]
	assert h.outcomes("warm_targets")[-1]["targets"] == f"{OTHER_REPO}:1,{REPO}:2"


def test_warm_idle_droplet_is_kept_past_the_idle_window_and_recycled_when_old() -> None:
	h = Harness(warm_pool=1, max_lifetime_minutes=300, warm_max_age_minutes=60)
	h.queue(1)
	h.scaler.reconcile()
	names = h.do.names()
	assert len(names) == 2
	for name in names:
		h.github.register(REPO, name)
	# The job ran on one droplet and completed; the other idles as the warm spare.
	h.scaler.handle_event("workflow_job", job_event("in_progress", 1, runner_name=names[0]))
	h.scaler.handle_event("workflow_job", job_event("completed", 1, runner_name=names[0], conclusion="success"))
	h.scaler.reconcile()
	assert h.do.names() == [names[1]]
	h.clock.advance(h.config.register_timeout_seconds + 1)
	h.scaler.reconcile()
	# Past the idle window but inside the pool: kept.
	assert h.do.names() == [names[1]]
	h.clock.advance(60 * 60)
	h.scaler.reconcile()
	# Older than warm_max_age: destroyed and replaced by a fresh spare.
	assert names[1] not in h.do.names()
	assert len(h.do.droplets) == 1
	assert any(f["reason"] == "warm_recycled" for f in h.outcomes("destroyed"))


def test_warm_pool_never_exceeds_the_droplet_cap_and_queued_jobs_go_first() -> None:
	h = Harness(warm_pool=5, max_droplets=3)
	for job in (1, 2, 3):
		h.queue(job)
	h.scaler.reconcile()
	assert len(h.do.droplets) == 3
	assert not [f for f in h.outcomes("created") if f.get("warm") == 1]
	assert "cap_reached" not in h.alerter.keys()


def test_warm_targets_keep_the_last_split_when_the_window_is_empty() -> None:
	h = Harness(warm_pool=2, warm_window_minutes=10)
	h.queue(1)
	h.scaler.reconcile()
	first = h.scaler.warm_last
	h.clock.advance(11 * 60)
	assert h.scaler._warm_targets(h.clock()) == first == {REPO: 2}


def test_warm_pool_config_from_env() -> None:
	from runner_scaler.config import from_env as _from_env

	env = {"RUNNER_SCALER_REPOS": REPO, "RUNNER_SCALER_WARM_POOL": "5", "RUNNER_SCALER_WARM_WINDOW_MINUTES": "120", "RUNNER_SCALER_WARM_MAX_AGE_MINUTES": "45"}
	config = _from_env(env, log=lambda *a, **k: None)
	assert (config.warm_pool, config.warm_window_minutes, config.warm_max_age_minutes) == (5, 120, 45)


def test_warm_split_counts_busy_runners_so_a_restart_does_not_skew_it() -> None:
	h = Harness(warm_pool=4)
	# Right after a restart: OTHER_REPO has 3 busy runners, REPO one queued job.
	for i in range(3):
		h.github.register(OTHER_REPO, f"do-runner-other-{i}", busy=True)
	h.queue(1)
	h.scaler.reconcile()
	assert h.scaler.warm_last == {OTHER_REPO: 3, REPO: 1}


def test_dynamic_warm_pool_grows_with_a_burst_and_falls_back_to_the_floor() -> None:
	h = Harness(warm_pool=2, warm_pool_max=12, warm_rate_window_minutes=10, warm_boot_minutes=2, warm_headroom_percent=150)
	h.queue(1)
	h.scaler.reconcile()
	# 1 job in 10 min -> 0.3 expected during a boot -> the floor of 2.
	assert sum(h.scaler.warm_last.values()) == 2
	for job in range(2, 32):
		h.queue(job)
	assert h.scaler._warm_pool_size(h.clock()) == 10  # 31 jobs/10 min x 2 min x 1.5 = 9.3 -> 10
	for job in range(32, 80):
		h.queue(job)
	assert h.scaler._warm_pool_size(h.clock()) == 12  # capped at the ceiling
	h.clock.advance(11 * 60)
	assert h.scaler._warm_pool_size(h.clock()) == 2  # lull: back to the floor


def test_fixed_warm_pool_when_no_ceiling_is_set() -> None:
	h = Harness(warm_pool=5)
	for job in range(1, 50):
		h.queue(job)
	assert h.scaler._warm_pool_size(h.clock()) == 5


def test_dynamic_warm_pool_config_from_env() -> None:
	from runner_scaler.config import from_env as _from_env

	env = {"RUNNER_SCALER_REPOS": REPO, "RUNNER_SCALER_WARM_POOL": "2", "RUNNER_SCALER_WARM_POOL_MAX": "12", "RUNNER_SCALER_WARM_RATE_WINDOW_MINUTES": "5", "RUNNER_SCALER_WARM_BOOT_MINUTES": "3", "RUNNER_SCALER_WARM_HEADROOM_PERCENT": "200"}
	c = _from_env(env, log=lambda *a, **k: None)
	assert (c.warm_pool, c.warm_pool_max, c.warm_rate_window_minutes, c.warm_boot_minutes, c.warm_headroom_percent) == (2, 12, 5, 3, 200)


def test_idle_warm_spare_from_before_a_restart_is_replaced() -> None:
	h = Harness(warm_pool=1)
	h.queue(1)
	h.scaler.reconcile()
	names = h.do.names()
	for name in names:
		h.github.register(REPO, name)
	h.scaler.handle_event("workflow_job", job_event("in_progress", 1, runner_name=names[0]))
	h.scaler.handle_event("workflow_job", job_event("completed", 1, runner_name=names[0], conclusion="success"))
	h.scaler.reconcile()
	assert h.do.names() == [names[1]]
	# A redeploy: a new process with the same droplets and job history.
	h.clock.advance(60)
	h.scaler.process_started = h.clock()
	h.scaler.reconcile()
	assert names[1] not in h.do.names() and len(h.do.droplets) == 1
	assert any(f["reason"] == "warm_stale" for f in h.outcomes("destroyed"))


def _stale_spare() -> tuple[Harness, str]:
	h = Harness(warm_pool=1)
	h.queue(1)
	h.scaler.reconcile()
	used, name = h.do.names()
	for item in (used, name):
		h.github.register(REPO, item)
	h.scaler.handle_event("workflow_job", job_event("in_progress", 1, runner_name=used))
	h.scaler.handle_event("workflow_job", job_event("completed", 1, runner_name=used, conclusion="success"))
	h.scaler.reconcile()
	assert h.do.names() == [name]
	h.clock.advance(60)
	h.scaler.process_started = h.clock()
	return h, name


def test_an_idle_droplet_whose_runner_just_got_a_job_is_kept() -> None:
	# TFMS run 51477978830: the runner list still said idle, the job had started.
	h, name = _stale_spare()
	h.github.fail["delete_runner"] = ApiError(422, "Runner is currently running a job and cannot be deleted.")
	h.scaler.reconcile()
	assert name in h.do.names()
	assert h.outcomes("destroy_held") == [{"reason": "warm_stale", "droplet": name, "status": 422}]
	# It is no longer warm supply, so a fresh spare takes its place.
	assert len(h.do.droplets) == 2


def test_an_idle_droplet_stays_warm_while_github_refuses_the_runner_delete() -> None:
	h, name = _stale_spare()
	h.github.fail["delete_runner"] = ApiError(500, "server error")
	h.scaler.reconcile()
	assert h.do.names() == [name]
	# One refusal per droplet per pass: one log line, and no alert for a short outage.
	assert h.outcomes("destroy_held") == [{"reason": "warm_stale", "droplet": name, "status": 500}]
	assert "destroy_held" not in h.alerter.keys()
	del h.github.fail["delete_runner"]
	h.scaler.reconcile()
	assert name not in h.do.names()
	assert h.scaler.destroy_held_failures == {}


def test_a_runner_delete_refused_three_passes_in_a_row_alerts() -> None:
	h, name = _stale_spare()
	h.github.fail["delete_runner"] = ApiError(503, "unavailable")
	h.scaler.reconcile()
	h.scaler.reconcile()
	assert "destroy_held" not in h.alerter.keys()
	h.scaler.reconcile()
	assert h.do.names() == [name]
	assert len(h.outcomes("destroy_held")) == 3
	assert h.alerter.keys().count("destroy_held") == 1


def test_a_busy_answer_restarts_the_refused_runner_delete_count() -> None:
	h, name = _stale_spare()
	h.github.fail["delete_runner"] = ApiError(503, "unavailable")
	h.scaler.reconcile()
	h.scaler.reconcile()
	assert h.scaler.destroy_held_failures == {name: 2}
	h.github.fail["delete_runner"] = ApiError(422, "Runner is currently running a job and cannot be deleted.")
	h.scaler.reconcile()
	assert h.scaler.destroy_held_failures == {}
	assert "destroy_held" not in h.alerter.keys()


def test_a_runner_seen_busy_restarts_the_refused_runner_delete_count() -> None:
	h, name = _stale_spare()
	h.github.fail["delete_runner"] = ApiError(503, "unavailable")
	h.scaler.reconcile()
	h.scaler.reconcile()
	assert h.scaler.destroy_held_failures == {name: 2}
	h.github.runners[REPO][name]["busy"] = True
	h.scaler.reconcile()
	assert h.scaler.destroy_held_failures == {}
	assert "destroy_held" not in h.alerter.keys()


def test_the_runner_is_deleted_before_its_idle_droplet_and_a_failed_droplet_delete_is_retried(monkeypatch) -> None:
	h, name = _stale_spare()
	delete, seen = h.do.delete_droplet, []

	def refuse(droplet_id: int) -> None:
		seen.append(name in h.github.runners[REPO])
		raise ApiError(500, "server error")

	monkeypatch.setattr(h.do, "delete_droplet", refuse)
	h.scaler.reconcile()
	assert seen == [False] and name in h.do.names()
	monkeypatch.setattr(h.do, "delete_droplet", delete)
	h.scaler.reconcile()
	assert name not in h.do.names() and h.scaler.retired == {}


def test_a_git_stall_report_is_logged_whole_and_keeps_the_exit_reason() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	report = {"result": "runner_exited", "reason": "git_stall", "exit_code": None, "diag": "pid=12 wchan=poll low_speed=1000/900 " + "x" * 2500}
	assert h.scaler.handle_boot_report(name, boot_report_token("s", name), report) == (202, "recorded")
	assert "".join(part["text"] for part in h.outcomes("git_stall")) == report["diag"]
	assert name not in h.scaler.boot_reports and h.do.names() == [name]


def test_a_cancelled_jobs_unuploaded_log_tail_is_logged_whole() -> None:
	h = Harness(public_url=PUBLIC_URL)
	name = "do-runner-digital-pa-00000001"
	tail = "Mem: 7900 7800 100\n" + "\n".join(f"step output line {index}" for index in range(60))
	assert h.scaler.handle_boot_report(name, boot_report_token("s", name), {"result": "runner_exited", "reason": "job_log_unuploaded", "exit_code": 0, "diag": tail}) == (202, "recorded")
	parts = h.outcomes("job_log_tail")
	assert len(parts) > 1 and all(part["droplet"] == name for part in parts)
	assert [part["part"] for part in parts] == list(range(1, len(parts) + 1))
	assert all(len(part["text"]) <= 190 for part in parts)
	joined = "".join(part["text"] for part in parts)
	assert joined.endswith("step output line 59") and "Mem: 7900" in joined
	# An ordinary runner exit logs no tail line.
	h.scaler.handle_boot_report(name, boot_report_token("s", name), {"result": "runner_exited", "reason": "runner_exit_0", "exit_code": 0, "diag": "done"})
	assert len(h.outcomes("job_log_tail")) == len(parts)


def test_job_resources_are_logged_as_fields_for_droplet_sizing() -> None:
	h = Harness(public_url=PUBLIC_URL)
	name = "do-runner-digital-pa-00000001"
	diag = "job=poll secs=455 samples=91 mem_start_mb=610 mem_peak_mb=1430 cpu_avg_cores=0.31 cpu_p95_cores=1.20 nproc=4 disk_used_gb=14 steal_pct=12.5 swapped_out_mb=310 cpu=DO-Premium-AMD evil=1"
	assert h.scaler.handle_boot_report(name, boot_report_token("s", name), {"result": "runner_exited", "reason": "job_resources", "exit_code": 0, "diag": diag}) == (202, "recorded")
	logged = h.outcomes("job_resources")[0]
	assert logged["droplet"] == name and logged["job"] == "poll" and logged["mem_peak_mb"] == "1430" and logged["cpu_p95_cores"] == "1.20"
	assert logged["steal_pct"] == "12.5" and logged["swapped_out_mb"] == "310" and logged["cpu"] == "DO-Premium-AMD"
	assert "evil" not in logged


SIZE_LABELS = (("do-runner-4gb", "s-2vcpu-4gb"), ("do-runner-16gb", "s-8vcpu-16gb"))


def test_size_label_jobs_get_droplets_of_their_own_size_tagged_with_the_label() -> None:
	h = Harness(size_labels=SIZE_LABELS)
	assert h.queue(1, labels=["do-runner-4gb"]) == "queued"
	assert h.queue(2, labels=["do-runner-16gb"]) == "queued"
	assert h.queue(3) == "queued"
	assert h.queue(4, labels=["do-runner-8gb"]) == "ignored_label"
	assert h.scaler.reconcile()["created"] == 3
	by_prefix = {name.rsplit("-", 1)[0]: name for name in h.do.names()}
	assert set(by_prefix) == {"do-runner-4gb-digital-pa", "do-runner-16gb-digital-pa", "do-runner-digital-pa"}
	small = h.do.by_name(by_prefix["do-runner-4gb-digital-pa"])
	assert small["tags"] == ["gh-runner", "gh-runner-repo-digital-pa", "gh-runner-label-do-runner-4gb"]
	assert h.do.by_name(by_prefix["do-runner-digital-pa"])["tags"] == ["gh-runner", "gh-runner-repo-digital-pa"]
	sizes = {call[1].rsplit("-", 1)[0]: call[3] for call in h.do.calls if call[0] == "create"}
	assert sizes == {"do-runner-4gb-digital-pa": "s-2vcpu-4gb", "do-runner-16gb-digital-pa": "s-8vcpu-16gb", "do-runner-digital-pa": "s-4vcpu-8gb"}
	jit_labels = {call[2].rsplit("-", 1)[0]: call[3] for call in h.github.calls if call[0] == "jit"}
	assert jit_labels == {"do-runner-4gb-digital-pa": "do-runner-4gb", "do-runner-16gb-digital-pa": "do-runner-16gb", "do-runner-digital-pa": "do-runner"}
	# Each pool is its own supply: another pass creates nothing more.
	assert h.scaler.reconcile()["created"] == 0


def test_an_idle_droplet_of_one_size_is_no_supply_for_another_sizes_job() -> None:
	h = Harness(size_labels=SIZE_LABELS)
	h.queue(1)
	h.scaler.reconcile()
	base = h.do.names()[0]
	h.github.register(REPO, base)  # online and idle
	h.queue(2, labels=["do-runner-16gb"])
	assert h.scaler.reconcile()["created"] == 1
	assert any(name.startswith("do-runner-16gb-digital-pa-") for name in h.do.names())


def test_full_scan_and_completion_handle_size_label_jobs() -> None:
	h = Harness(size_labels=SIZE_LABELS)
	h.github.runs[(REPO, "queued")] = [{"id": 30}]
	h.github.jobs[30] = [{"id": 5, "status": "queued", "labels": ["do-runner-4gb"], "created_at": "2026-11-18T00:00:00Z"}]
	h.scaler.reconcile()
	assert h.do.names() == ["do-runner-4gb-digital-pa-00000001"]
	assert list(h.scaler.queued[f"{REPO}#do-runner-4gb"]) == [5] and h.scaler.queued[REPO] == {}
	name = h.do.names()[0]
	h.github.register(REPO, name, busy=True)
	h.scaler.handle_event("workflow_job", job_event("in_progress", 5, labels=["do-runner-4gb"], runner_name=name))
	h.scaler.handle_event("workflow_job", job_event("completed", 5, labels=["do-runner-4gb"], runner_name=name, conclusion="success"))
	assert h.scaler.reconcile()["destroyed"] == 1 and not h.do.droplets


def test_size_label_jobs_get_warm_droplets_of_their_own_size() -> None:
	h = Harness(size_labels=SIZE_LABELS, warm_pool=4)
	for job_id in range(1, 4):
		h.queue(job_id, labels=["do-runner-4gb"])
	h.queue(4)
	h.scaler.reconcile()
	warm = [fields for fields in h.outcomes("created") if fields.get("warm")]
	# The 4-job window is 3 do-runner-4gb jobs to 1 do-runner job: the warm pool
	# of 4 splits 3 to 1, each on its own size and name.
	assert sorted(str(fields.get("label")) for fields in warm) == ["None", "do-runner-4gb", "do-runner-4gb", "do-runner-4gb"]
	warm_4gb = [fields["droplet"] for fields in warm if fields.get("label") == "do-runner-4gb"]
	assert all(name.startswith("do-runner-4gb-") for name in warm_4gb)
	assert all(h.do.droplets[name]["size"] == dict(SIZE_LABELS)["do-runner-4gb"] for name in warm_4gb if name in h.do.droplets)


def test_a_droplet_tagged_with_an_unconfigured_label_is_left_to_the_lifetime_rule() -> None:
	h = Harness(size_labels=SIZE_LABELS)
	h.queue(1, labels=["do-runner-4gb"])
	h.scaler.reconcile()
	name = h.do.names()[0]
	dropped = Scaler(config=Harness(size_labels=()).config, github=h.github, do=h.do, breaker=h.breaker, alerter=h.alerter, user_data_template=h.scaler.user_data_template, clock=h.clock, log=h._log, new_suffix=h._suffix)
	dropped.reconcile()
	assert h.do.names() == [name]
	h.clock.advance(h.config.max_lifetime_minutes * 60 + 1)
	dropped.reconcile()
	assert not h.do.droplets


def test_a_job_on_an_unserved_size_label_is_logged_not_dropped_silently() -> None:
	h = Harness(size_labels=SIZE_LABELS)
	assert h.queue(1, labels=["do-runner-8gb"]) == "ignored_label"
	assert [f["label"] for f in h.outcomes("skipped") if f.get("reason") == "label_not_served"] == ["do-runner-8gb"]
	# Other labels, and the per-run CI labels, stay silent.
	h.queue(2, labels=["ubuntu-latest"])
	h.queue(3, labels=["do-runner-ci-7"])
	assert len([f for f in h.outcomes("skipped") if f.get("reason") == "label_not_served"]) == 1


def test_job_reports_do_not_replace_the_stored_runner_exit_report() -> None:
	h = Harness(public_url=PUBLIC_URL)
	name = "do-runner-digital-pa-00000001"
	token = boot_report_token("s", name)
	h.scaler.handle_boot_report(name, token, {"result": "runner_exited", "reason": "runner_exit_1", "exit_code": 1, "diag": "exit"})
	h.scaler.handle_boot_report(name, token, {"result": "runner_exited", "reason": "job_resources", "exit_code": 0, "diag": "job=poll secs=5"})
	h.scaler.handle_boot_report(name, token, {"result": "runner_exited", "reason": "job_log_unuploaded", "exit_code": 1, "diag": "tail"})
	assert h.scaler.boot_reports[name]["reason"] == "runner_exit_1"


def test_a_size_label_that_prefixes_a_repo_slug_keeps_base_runners_in_the_busy_count() -> None:
	h = Harness(size_labels=(("do-runner-digital", "s-2vcpu-4gb"),))
	h.queue(1)
	h.scaler.reconcile()
	base = h.do.names()[0]
	assert base.startswith("do-runner-digital-pa-")
	h.github.register(REPO, base, busy=True)
	busy_seen: list[dict] = []
	original = h.scaler._warm_targets
	h.scaler._warm_targets = lambda now, busy: busy_seen.append(dict(busy)) or original(now, busy)
	h.scaler.reconcile()
	assert busy_seen and busy_seen[-1].get(REPO) == 1


INTERNAL_RUN = {"path": ".github/workflows/internal-cancel-on-pr-close.yml", "event": "pull_request", "display_title": "Close the thing", "head_branch": "ai/issue-7", "pull_requests": []}


@pytest.mark.parametrize("run_overrides", [
	INTERNAL_RUN,
	{**INTERNAL_RUN, "path": ".github/workflows/test-and-mark-stable.yml", "event": "workflow_dispatch", "head_branch": "main"},
	{**INTERNAL_RUN, "path": ".github/workflows/internal-orchestrate-poll.yml", "event": "schedule", "head_branch": "main"},
])
def test_internal_runs_of_this_repository_are_admitted_without_a_pr(run_overrides: dict) -> None:
	h = _ci_harness(run_overrides)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.do.names() == ["do-runner-ci-900-00000001"]
	assert h.outcomes("ci_admitted") == [{"run": CI_RUN, "pr": None, "queued_jobs": 1}]
	assert not any(call[0] == "pull" for call in h.github.calls)


@pytest.mark.parametrize(("run_overrides", "detail"), [
	({**INTERNAL_RUN, "head_repository": {"full_name": "someone/coding-workflows"}}, "head_repository"),
	({**INTERNAL_RUN, "run_attempt": 2}, "rerun_attempt"),
])
def test_an_internal_run_that_does_not_qualify_is_rerouted(run_overrides: dict, detail: str) -> None:
	h = _ci_harness(run_overrides)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.do.names() == []
	assert {"reason": "ci_job_rejected", "run": CI_RUN, "detail": detail} in h.outcomes("skipped")
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "rejected", "queued_jobs": 1}]


def test_a_rejected_internal_re_run_attempt_is_re_run_on_hosted_runners() -> None:
	h = _ci_harness({**INTERNAL_RUN, "run_attempt": 2})
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "rejected", "queued_jobs": 1}]
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	h.scaler.reconcile()
	assert _calls(h, "rerun_failed_jobs") == [("rerun_failed_jobs", CI_REPO, CI_RUN)]
	assert not any(fields.get("reason") == "already_rerun" for fields in h.outcomes("ci_reroute_skipped"))


@pytest.mark.parametrize("workflow", ["runner-image-rebake.yml", "runner-scaler-health-probe.yml", "runner-env-gap-check.yml", "rollback-stable.yml"])
def test_runner_and_rollback_workflows_never_get_a_droplet(workflow: str) -> None:
	h = _ci_harness({**INTERNAL_RUN, "path": f".github/workflows/{workflow}"})
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.do.names() == []
	assert {"reason": "ci_job_rejected", "run": CI_RUN, "detail": "wrong_path"} in h.outcomes("skipped")


def _backlog(h: Harness, wait: int) -> None:
	from runner_scaler_fakes import iso

	h.github.runs[(CI_REPO, "queued")] = [{"id": 77, "path": ".github/workflows/internal-cancel-on-pr-close.yml", "run_attempt": 1, "event": "pull_request"}]
	h.github.jobs[77] = [{"id": 770, "name": "cancel / cancel-active-runs", "status": "queued", "labels": ["ubuntu-latest"], "created_at": iso(h.clock() - wait)}]


def test_overflow_variable_follows_the_hosted_backlog_with_hysteresis() -> None:
	h = _ci_harness()
	_backlog(h, 1000)
	h.scaler.reconcile()
	assert h.github.variables == {"CW_DO_OVERFLOW": "true"}
	assert h.outcomes("ci_overflow")[-1] == {"value": "true", "hosted_wait_s": 1000}
	assert h.scaler.ci_overflow_status()["overflow"] is True
	writes = [call for call in h.github.calls if call[0] == "set_variable"]
	# Between the off and on thresholds the value stays; below off it turns off.
	_backlog(h, 400)
	h.scaler._full_scan_ci(h.clock())
	assert [call for call in h.github.calls if call[0] == "set_variable"] == writes
	_backlog(h, 100)
	h.scaler._full_scan_ci(h.clock())
	assert h.github.variables == {"CW_DO_OVERFLOW": "false"}
	assert [call[0] for call in h.github.calls].count("get_variable") == 1


def _shards(h: Harness, queued: int, ran: list[tuple[int, int | None]], *, wait: int = 3000, name: str = "tests-system-python", labels: tuple[str, ...] = ("ubuntu-26.04",)) -> None:
	"""One hosted ci.yml run: `queued` shards created `wait` s ago, and (started, ended) s ago of the others."""
	from runner_scaler_fakes import iso

	now = h.clock()
	h.github.runs[(CI_REPO, "in_progress")] = [{"id": 88, "path": ".github/workflows/ci.yml", "run_attempt": 1, "event": "workflow_dispatch", "display_title": "CI [pr:42] [delta]"}]
	h.github.jobs[88] = [
		{"id": 8800 + i, "name": f"{name} ({i})", "status": "completed" if ended is not None else "in_progress", "conclusion": "success" if ended is not None else None,
			"labels": list(labels), "created_at": iso(now - wait), "started_at": iso(now - started), "completed_at": iso(now - ended) if ended is not None else None}
		for i, (started, ended) in enumerate(ran)
	] + [{"id": 8900 + i, "name": f"{name} ({50 + i})", "status": "queued", "conclusion": None, "labels": list(labels), "created_at": iso(now - wait)} for i in range(queued)]


@pytest.mark.parametrize("queued, ran, kwargs, expected", [
	# Never at the limit of 8: waiting for a runner since it was created.
	(22, [(1700, 700)] * 7 + [(600, None)] * 3, {}, 3000),
	(5, [], {}, 3000),
	# At the limit now: held by its own max-parallel.
	(5, [(2000, None)] * 8, {}, 0),
	# At the limit until a sibling finished 400 s ago.
	(5, [(2000, 400)] + [(2000, None)] * 7, {}, 400),
	# A finish and a start in the same second still leave the limit full.
	(5, [(2000, 400)] + [(2000, None)] * 7 + [(400, None)], {}, 0),
	(0, [(2000, None)] * 3, {}, 0),
	(5, [(2000, None)] * 3, {"name": "orchestrate-poll"}, 0),
	# Not a listed matrix, or a run on droplets.
	(5, [], {"name": "some-other-matrix"}, 0),
	(5, [], {"labels": ("do-runner-ci-88",)}, 0),
])
def test_queued_shards_count_while_their_matrix_has_a_free_slot(queued: int, ran: list, kwargs: dict, expected: int) -> None:
	h = _ci_harness()
	_shards(h, queued, ran, **kwargs)
	h.scaler._full_scan_ci(h.clock())
	assert h.outcomes("ci_hosted_backlog")[-1]["oldest_queued_seconds"] == expected
	assert h.scaler.ci_overflow_status()["overflow"] is (expected >= 900)


def test_a_stale_shard_in_one_matrix_does_not_hide_a_fresh_wait_in_another() -> None:
	from runner_scaler_fakes import iso

	h = _ci_harness()
	_shards(h, 5, [])
	h.github.jobs[88].append({"id": 8999, "name": "orchestrate-poll (0)", "status": "queued", "conclusion": None, "labels": ["ubuntu-26.04"], "created_at": iso(h.clock() - 7 * 3600)})
	h.scaler._full_scan_ci(h.clock())
	assert h.outcomes("ci_hosted_backlog")[-1]["oldest_queued_seconds"] == 3000


def test_a_shard_held_for_hours_counts_from_the_slot_a_sibling_just_freed() -> None:
	# Queued 7 h behind its own max-parallel of 8; a sibling finished 600 s ago.
	h = _ci_harness()
	_shards(h, 1, [(7 * 3600 - 100, 600)] + [(7 * 3600 - 100, None)] * 7, wait=7 * 3600)
	h.scaler._full_scan_ci(h.clock())
	assert h.outcomes("ci_hosted_backlog")[-1]["oldest_queued_seconds"] == 600


def test_matrix_limits_match_ci_yml() -> None:
	from pathlib import Path

	from runner_scaler.reconcile import CI_MATRIX_MAX_PARALLEL

	text = (Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml").read_text(encoding="utf-8")
	found = {}
	job = ""
	for line in text.splitlines():
		if line.startswith("  ") and line[2:3].isalpha() and line.endswith(":"):
			job = line.strip()[:-1]
		elif line.startswith("      max-parallel: "):
			found[job] = line.split(": ", 1)[1]
	assert set(found) == set(CI_MATRIX_MAX_PARALLEL)
	for name, limit in CI_MATRIX_MAX_PARALLEL.items():
		if name == "tests-system-python":
			assert "vars.CI_SYSTEM_PYTHON_MAX_PARALLEL" in found[name]
		elif found[name].startswith("${{"):
			# Issue #11868: only the droplet arm differs; the hosted fallback
			# is the limit the hosted backlog measurement uses.
			assert found[name].endswith(f"|| '{limit}') }}}}"), name
			assert "inputs.self_hosted == 'true'" in found[name], name
			# The droplet arm never starts fewer legs than the hosted cap.
			assert int(found[name].split("&& '")[-1].split("'")[0]) >= limit, name
		else:
			assert found[name] == str(limit), name


def test_overflow_variable_write_failure_is_logged_and_retried() -> None:
	from runner_scaler.api import ApiError

	h = _ci_harness()
	h.github.fail["set_variable"] = ApiError(403, "Resource not accessible by integration")
	_backlog(h, 1000)
	h.scaler.reconcile()
	assert h.outcomes("ci_overflow_variable_failed") == [{"action": "write", "status": 403, "value": "true"}]
	assert h.scaler.ci_overflow_status()["overflow"] is False
	del h.github.fail["set_variable"]
	h.scaler._full_scan_ci(h.clock())
	assert h.github.variables == {"CW_DO_OVERFLOW": "true"}


def test_overflow_variable_off_writes_nothing() -> None:
	from runner_scaler.config import from_env

	assert from_env({"RUNNER_SCALER_CI_OVERFLOW_VARIABLE": "off"}).ci_overflow_variable == ""
	assert from_env({}).ci_overflow_variable == "CW_DO_OVERFLOW"
	h = _ci_harness(ci_overflow_variable="")
	_backlog(h, 5000)
	h.scaler.reconcile()
	assert not any(call[0] in ("get_variable", "set_variable") for call in h.github.calls)


def test_a_rerouted_internal_run_is_re_run_without_a_pr() -> None:
	h = _ci_harness(INTERNAL_RUN, ci_max_droplets=0)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted")
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	summary = h.scaler.reconcile()
	assert summary["reruns"] == 1
	assert _calls(h, "rerun_failed_jobs") == [("rerun_failed_jobs", CI_REPO, CI_RUN)]
	assert not any(call[0] == "pull" for call in h.github.calls)


def test_a_rerouted_run_held_open_by_a_droplet_job_is_force_cancelled_once() -> None:
	h = _ci_harness({**INTERNAL_RUN, "status": "in_progress", "conclusion": None}, ci_max_droplets=0)
	label = [f"do-runner-ci-{CI_RUN}"]
	h.github.jobs[CI_RUN] = [
		{"id": 1, "status": "completed", "labels": label},
		{"id": 2, "status": "queued", "labels": label},
		{"id": 3, "status": "in_progress", "labels": ["ubuntu-26.04"]},
	]
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted")
	h.clock.advance(60)
	h.scaler.reconcile()
	# A hosted job of the run is still going: let it finish.
	assert _calls(h, "force_cancel_run") == []
	h.github.jobs[CI_RUN][2]["status"] = "completed"
	for _ in range(3):
		h.clock.advance(30)
		h.scaler.reconcile()
	assert _calls(h, "force_cancel_run") == [("force_cancel_run", CI_REPO, CI_RUN)]
	assert _calls(h, "rerun_failed_jobs") == []
	h.github.run_docs[CI_RUN].update(status="completed", conclusion="cancelled")
	h.clock.advance(30)
	assert h.scaler.reconcile()["reruns"] == 1


INTEGRATION_BRANCH = "orchestrator/project-12068"
INTEGRATION_RUN = {"event": "push", "display_title": "chore: sync main", "head_branch": INTEGRATION_BRANCH, "pull_requests": []}


def test_an_integration_branch_push_ci_run_is_admitted_without_a_pr() -> None:
	h = _ci_harness(INTEGRATION_RUN)
	_ci_queue(h, 1, 2)
	h.scaler.reconcile()
	assert h.do.names() == ["do-runner-ci-900-00000001", "do-runner-ci-900-00000002"]
	assert h.outcomes("ci_admitted") == [{"run": CI_RUN, "pr": None, "queued_jobs": 2}]
	assert not any(call[0] == "pull" for call in h.github.calls)


@pytest.mark.usefixtures("_no_short_cap_hold")
def test_an_integration_push_run_reserves_the_cap_room_of_a_full_run() -> None:
	h = _ci_harness(INTEGRATION_RUN, ci_max_droplets=43)
	assert reconcile_module.CI_RUN_KIND_RESERVE["integration"] == reconcile_module.CI_RUN_RESERVED_JOBS
	h.github.run_docs[901] = {**h.github.run_docs[CI_RUN], "id": 901}
	_ci_queue(h, 1)
	event = _ci_event("queued", 2)
	event["workflow_job"].update(run_id=901, labels=["do-runner-ci-901"])
	assert h.scaler.handle_event("workflow_job", event) == "queued"
	h.scaler.reconcile()
	assert [fields["run"] for fields in h.outcomes("ci_admitted")] == [CI_RUN]
	assert h.outcomes("ci_rerouted") == [{"run": 901, "reason": "ci_cap", "queued_jobs": 1}]


@pytest.mark.parametrize(("run_overrides", "detail"), [
	({**INTEGRATION_RUN, "head_branch": "main"}, "wrong_event"),
	({**INTEGRATION_RUN, "head_branch": "ai/issue-7"}, "wrong_event"),
	({**INTEGRATION_RUN, "head_branch": "orchestrator/project-12x"}, "wrong_event"),
	({**INTEGRATION_RUN, "event": "schedule"}, "wrong_event"),
	({**INTEGRATION_RUN, "head_repository": {"full_name": "someone/coding-workflows"}}, "head_repository"),
	({**INTEGRATION_RUN, "run_attempt": 2}, "rerun_attempt"),
])
def test_other_push_ci_runs_never_get_a_droplet(run_overrides: dict, detail: str) -> None:
	h = _ci_harness(run_overrides)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.do.names() == []
	assert {"reason": "ci_job_rejected", "run": CI_RUN, "detail": detail} in h.outcomes("skipped")


@pytest.mark.parametrize("branch", ["orchestrator/project-12x", "orchestrator/project-0", "orchestrator/project-12068-fix", "Orchestrator/project-5", "orchestrator/Project-12068"])
def test_a_routed_push_of_a_non_numeric_project_branch_goes_back_to_hosted_runners(branch: str) -> None:
	# ci.yml routes on the orchestrator/project- prefix; the scaler admits only a numeric suffix.
	h = _ci_harness({**INTEGRATION_RUN, "head_branch": branch})
	h.github.newest_push_runs[branch] = CI_RUN
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.do.names() == []
	assert {"reason": "ci_job_rejected", "run": CI_RUN, "detail": "wrong_event"} in h.outcomes("skipped")
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "rejected", "queued_jobs": 1}]
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	assert h.scaler.reconcile()["reruns"] == 1
	assert not any(call[0] == "pull" for call in h.github.calls)


@pytest.mark.parametrize(("newest", "reruns"), [(CI_RUN, 1), (None, 1), (CI_RUN + 1, 0)])
def test_a_rerouted_integration_run_is_re_run_only_while_it_is_the_newest_push(newest: int | None, reruns: int) -> None:
	h = _ci_harness(INTEGRATION_RUN, ci_max_droplets=0)
	if newest is not None:
		h.github.newest_push_runs[INTEGRATION_BRANCH] = newest
	_ci_queue(h, 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted")
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	assert h.scaler.reconcile()["reruns"] == reruns
	assert len(_calls(h, "rerun_failed_jobs")) == reruns
	if not reruns:
		assert h.outcomes("ci_reroute_skipped")[-1]["reason"] == "superseded_head"


@pytest.mark.parametrize("branch", [INTEGRATION_BRANCH, "orchestrator/project-12x", "Orchestrator/project-5"])
def test_an_integration_run_rerouted_before_validation_gets_the_push_give_up_note(branch: str) -> None:
	# The run read failed at admission, so the reroute stored no kind; the pending
	# re-run's run read records it, and the give-up alert names no review sweep.
	# A routed name the scaler does not admit is recorded too, not dropped as not_final_ci.
	h = _ci_harness({**INTEGRATION_RUN, "head_branch": branch})
	h.github.fail["get_run"] = ApiError(502, "bad gateway")
	_ci_queue(h, 1)
	h.scaler.reconcile()
	h.clock.advance(h.config.ci_queue_fallback_minutes * 60 + 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "validation_unavailable", "queued_jobs": 1}]
	assert "kind" not in h.scaler.ci_runs[CI_RUN]
	del h.github.fail["get_run"]
	h.github.fail["latest_push_run"] = ApiError(502, "bad gateway")
	for _ in range(8):
		h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
		h.scaler.reconcile()
	assert h.outcomes("ci_reroute_given_up")
	texts = [text for key, text in h.alerter.alerts if key == f"rerun_given_up:{CI_REPO}"]
	assert texts and "push to the branch again" in texts[-1] and "review sweep" not in texts[-1]
	assert h.scaler.ci_runs[CI_RUN]["kind"] == "integration"
	assert not h.outcomes("ci_reroute_skipped")
	assert h.outcomes("rerun_deferred")[-1]["reason"] == "push_run_read_failed"


@pytest.mark.parametrize("branch", ["orchestrator/project-12x", "Orchestrator/project-5"])
def test_a_non_admitted_routed_push_rerouted_before_validation_is_re_run_hosted(branch: str) -> None:
	h = _ci_harness({**INTEGRATION_RUN, "head_branch": branch})
	h.github.fail["get_run"] = ApiError(502, "bad gateway")
	_ci_queue(h, 1)
	h.scaler.reconcile()
	h.clock.advance(h.config.ci_queue_fallback_minutes * 60 + 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "validation_unavailable", "queued_jobs": 1}]
	del h.github.fail["get_run"]
	h.github.newest_push_runs[branch] = CI_RUN
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	assert h.scaler.reconcile()["reruns"] == 1
	assert not h.outcomes("ci_reroute_skipped")


def test_a_failed_newest_push_read_defers_the_integration_rerun() -> None:
	h = _ci_harness(INTEGRATION_RUN, ci_max_droplets=0)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	h.github.fail["latest_push_run"] = ApiError(502, "bad gateway")
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	assert h.scaler.reconcile()["reruns"] == 0
	assert h.outcomes("rerun_deferred")[-1]["reason"] == "push_run_read_failed"
	del h.github.fail["latest_push_run"]
	h.clock.advance(PENDING_RERUN_RETRY_SECONDS)
	assert h.scaler.reconcile()["reruns"] == 1


def test_a_months_old_stuck_queued_job_is_not_a_hosted_wait() -> None:
	from runner_scaler_fakes import iso

	h = _ci_harness()
	h.github.runs[(CI_REPO, "queued")] = [{"id": 77, "path": ".github/workflows/internal-cancel-on-pr-close.yml", "run_attempt": 1, "event": "pull_request"}]
	h.github.jobs[77] = [
		{"id": 770, "name": "stuck", "status": "queued", "labels": ["ubuntu-latest"], "created_at": iso(h.clock() - 120 * 86400)},
		{"id": 771, "name": "waiting", "status": "queued", "labels": ["ubuntu-latest"], "created_at": iso(h.clock() - 600)},
	]
	h.scaler.reconcile()
	assert h.scaler.ci_overflow_status()["hosted_oldest_queued_seconds"] == 600
	assert h.github.variables.get("CW_DO_OVERFLOW") != "true"


def test_a_job_left_unassigned_beside_an_idle_runner_gets_one_fresh_droplet() -> None:
	from runner_scaler.reconcile import IDLE_STALL_SECONDS

	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	h.github.register(REPO, name)  # online and idle, but GitHub does not assign the job
	h.scaler.reconcile()
	assert h.do.names() == [name]
	h.clock.advance(IDLE_STALL_SECONDS + 1)
	h.scaler.reconcile()
	assert len(h.do.droplets) == 2
	assert h.outcomes("idle_stall")[0]["idle"] == 1
	# At most one nudge per window: the new droplet is booting supply anyway.
	h.scaler.reconcile()
	assert len(h.do.droplets) == 2


def test_a_full_repository_wide_page_keeps_internal_jobs_and_reports_incomplete() -> None:
	# The repository-wide listing reads one page per status: when it is full, an
	# internal run's known job may sit in an unread run, so the complete
	# rebuild of the workflow-filtered passes must not drop it.
	h = _ci_harness(INTERNAL_RUN, scan_max_runs=2, boot_timeout_seconds=900)
	_ci_queue(h, 1)
	original = h.github.list_runs

	def list_runs(repo: str, *, status: str, per_page: int, workflow: str = "") -> list:
		if workflow:
			return []
		original(repo, status=status, per_page=per_page, workflow=workflow)
		return [{"id": 70 + n, "path": ".github/workflows/other.yml", "run_attempt": 1, "event": "push"} for n in range(per_page)]

	h.github.list_runs = list_runs
	h.scaler.reconcile()
	assert h.outcomes("ci_admitted") == [{"run": CI_RUN, "pr": None, "queued_jobs": 1}]
	h.clock.advance(h.config.full_scan_seconds + 1)
	h.scaler.reconcile()
	assert list(h.scaler.ci_queued.get(CI_RUN, {})) == [1]
	assert h.scaler.ci_overflow_status()["complete"] == 0
	assert h.outcomes("ci_hosted_backlog")[-1]["complete"] == 0
	assert any(fields.get("reason") == "page_full" and fields.get("workflow") == "" for fields in h.outcomes("scan_incomplete"))


def _ci_queue_4gb(h: Harness, *job_ids: int) -> None:
	for job_id in job_ids:
		event = _ci_event("queued", job_id)
		event["workflow_job"]["labels"] = [f"do-runner-ci-{CI_RUN}-4gb"]
		assert h.scaler.handle_event("workflow_job", event) == "queued"


def test_a_4gb_ci_job_gets_a_4gb_droplet_with_the_ci_4gb_profile() -> None:
	h = _ci_harness(ci_droplet_size="s-4vcpu-8gb")
	_ci_queue(h, 1)
	_ci_queue_4gb(h, 2, 3)
	h.scaler.reconcile()
	creates = {call[1]: call[3] for call in h.do.calls if call[0] == "create"}
	assert creates == {
		"do-runner-ci-900-00000001": "s-4vcpu-8gb",
		"do-runner-ci-900-4gb-00000002": "s-2vcpu-4gb",
		"do-runner-ci-900-4gb-00000003": "s-2vcpu-4gb",
	}
	assert ("jit", CI_REPO, "do-runner-ci-900-4gb-00000002", "do-runner-ci-900-4gb") in _calls(h, "jit")
	assert 'RUNNER_PROFILE="ci-4gb"' in h.do.user_data["do-runner-ci-900-4gb-00000002"]
	assert 'RUNNER_PROFILE="ci"' in h.do.user_data["do-runner-ci-900-00000001"]
	# Booting supply of each size covers its own jobs: nothing more is created.
	h.scaler.reconcile()
	assert len(h.do.names()) == 3


def test_an_idle_4gb_ci_runner_is_no_supply_for_a_full_size_job() -> None:
	h = _ci_harness()
	_ci_queue_4gb(h, 1)
	h.scaler.reconcile()
	small = h.do.names()[0]
	h.github.register(CI_REPO, small)  # online and idle
	_ci_queue(h, 2)
	h.scaler.reconcile()
	assert sorted(h.do.names()) == ["do-runner-ci-900-00000002", small]


def test_the_ci_4gb_label_names_its_run_and_size() -> None:
	from runner_scaler.reconcile import ci_label_run, ci_label_size

	assert ci_label_run(["do-runner-ci-900-4gb"]) == 900 and ci_label_size(["do-runner-ci-900-4gb"]) == "4gb"
	assert ci_label_size(["do-runner-ci-900"]) == ""
	assert ci_label_run(["do-runner-ci-900-16gb"]) is None
	from runner_scaler.config import from_env

	assert from_env({}).ci_small_droplet_size == "s-2vcpu-4gb"


def _job_resources(h: Harness, name: str, diag: str) -> None:
	assert h.scaler.handle_boot_report(name, boot_report_token("s", name), {"result": "runner_exited", "reason": "job_resources", "exit_code": 1, "diag": diag}) == (202, "recorded")


def test_an_oom_kill_on_a_4gb_ci_droplet_moves_that_job_to_the_8gb_list() -> None:
	h = _ci_harness(public_url=PUBLIC_URL)
	h.github.variables["CW_CI_8GB_JOBS"] = "tests-sync-quick"
	small = "do-runner-ci-900-4gb-00000001"
	_job_resources(h, small, "job=tests-system-python__3_ secs=600 mem_peak_mb=3790 mem_total_mb=3910 oom_kills=2")
	assert h.outcomes("ci_4gb_oom")[0]["job"] == "tests-system-python"
	h.scaler.reconcile()
	assert h.github.variables["CW_CI_8GB_JOBS"] == "tests-sync-quick,tests-system-python"
	assert h.outcomes("ci_8gb_jobs") == [{"added": "tests-system-python", "value": "tests-sync-quick,tests-system-python"}]
	# Once listed, a second OOM report writes nothing more.
	_job_resources(h, small, "job=tests-system-python__4_ oom_kills=1")
	writes = len([call for call in h.github.calls if call[0] == "set_variable"])
	h.scaler.reconcile()
	assert len([call for call in h.github.calls if call[0] == "set_variable"]) == writes


def test_no_oom_kill_or_a_full_size_droplet_changes_no_list() -> None:
	h = _ci_harness(public_url=PUBLIC_URL)
	_job_resources(h, "do-runner-ci-900-4gb-00000001", "job=tests-system-python__3_ mem_peak_mb=2000 oom_kills=0")
	_job_resources(h, "do-runner-ci-900-00000002", "job=static-checks mem_peak_mb=7800 oom_kills=3")
	_job_resources(h, "do-runner-digital-pa-00000003", "job=poll oom_kills=3")
	h.scaler.reconcile()
	assert "CW_CI_8GB_JOBS" not in h.github.variables and not h.outcomes("ci_4gb_oom")


def test_a_failed_8gb_list_write_is_retried_next_pass() -> None:
	h = _ci_harness(public_url=PUBLIC_URL)
	_job_resources(h, "do-runner-ci-900-4gb-00000001", "job=tests-sync-quick oom_kills=1")
	h.github.fail["set_variable"] = ApiError(403, "forbidden")
	h.scaler.reconcile()
	assert h.outcomes("ci_8gb_jobs_variable_failed")[-1] == {"action": "write", "status": 403}
	del h.github.fail["set_variable"]
	h.scaler.reconcile()
	assert h.github.variables["CW_CI_8GB_JOBS"] == "tests-sync-quick"


def test_the_8gb_list_variable_can_be_turned_off() -> None:
	from runner_scaler.config import from_env

	assert from_env({}).ci_8gb_jobs_variable == "CW_CI_8GB_JOBS"
	assert from_env({"RUNNER_SCALER_CI_8GB_JOBS_VARIABLE": "off"}).ci_8gb_jobs_variable == ""


def test_an_oom_report_from_a_consumer_droplet_whose_name_looks_like_ci_changes_no_list() -> None:
	# A consumer repository with slug `ci-900-4gb` makes `do-runner-ci-900-4gb-<hex>`.
	h = _ci_harness(public_url=PUBLIC_URL, repos=("shubhodeep1/ci-900-4gb",))
	_job_resources(h, "do-runner-ci-900-4gb-00000001", "job=tests-system-python oom_kills=1")
	h.scaler.created["do-runner-ci-900-4gb-00000002"] = (h.clock(), "shubhodeep1/ci-900-4gb")
	_job_resources(h, "do-runner-ci-900-4gb-00000002", "job=tests-system-python oom_kills=1")
	h.scaler.reconcile()
	assert "CW_CI_8GB_JOBS" not in h.github.variables and not h.outcomes("ci_4gb_oom")


def test_a_non_ascii_oom_kill_count_is_ignored() -> None:
	h = _ci_harness(public_url=PUBLIC_URL)
	_job_resources(h, "do-runner-ci-900-4gb-00000001", "job=tests-system-python oom_kills=²")
	assert not h.outcomes("ci_4gb_oom")


def test_a_slow_ci_boot_gets_one_replacement_and_still_holds_the_queue_timeout() -> None:
	h = _ci_harness(boot_timeout_seconds=900)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	first = h.do.names()[0]
	h.clock.advance(h.config.boot_spare_seconds + 1)
	h.scaler.reconcile()
	assert first in h.do.names() and len(h.do.names()) == 2
	h.scaler.reconcile()
	assert len(h.do.names()) == 2
	# Overdue with both boots slow and no capacity for a third: not rerouted yet.
	h.do.fail["create"] = ApiError(422, "no capacity")
	h.clock.advance(h.config.ci_queue_fallback_minutes * 60 - 60)
	h.scaler.reconcile()
	assert not h.outcomes("ci_rerouted")


def test_a_slow_ci_boots_timeout_does_not_reroute_while_its_replacement_boots() -> None:
	# A 480 s boot timeout: the slow droplet times out while the replacement is
	# ~240 s old, so not slow itself; no full scan in between.
	h = _ci_harness(boot_timeout_seconds=480, full_scan_seconds=86400)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	first = h.do.names()[0]
	h.clock.advance(h.config.boot_spare_seconds + 1)
	h.scaler.reconcile()
	spare = next(name for name in h.do.names() if name != first)
	h.clock.advance(h.config.boot_timeout_seconds - h.config.boot_spare_seconds)
	h.scaler.reconcile()
	assert h.do.names() == [spare]
	assert not h.outcomes("ci_rerouted")
	# The replacement fails too: its own outcome reroutes the run.
	h.clock.advance(h.config.boot_timeout_seconds + 1)
	h.scaler.reconcile()
	assert [(item["run"], item["reason"]) for item in h.outcomes("ci_rerouted")] == [(CI_RUN, "boot_failed")]


def test_a_spares_own_spare_does_not_hold_the_reroute_again() -> None:
	# Every boot is slow: A is held once by its spare B, but B's failure reroutes
	# even though a third droplet C was started beside B while it was slow.
	h = _ci_harness(full_scan_seconds=86400)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	h.clock.advance(h.config.boot_spare_seconds + 1)
	h.scaler.reconcile()
	assert len(h.do.names()) == 2
	h.clock.advance(h.config.boot_timeout_seconds - h.config.boot_spare_seconds)
	h.scaler.reconcile()
	assert not h.outcomes("ci_rerouted")
	h.clock.advance(2)
	h.scaler.reconcile()
	assert len(h.do.names()) == 2
	h.clock.advance(h.config.boot_spare_seconds - 1)
	h.scaler.reconcile()
	assert [(item["run"], item["reason"]) for item in h.outcomes("ci_rerouted")] == [(CI_RUN, "boot_failed")]


def test_a_boot_spare_at_or_above_the_boot_timeout_keeps_unlisted_droplets_as_supply() -> None:
	h = Harness(boot_spare_seconds=840)
	h.queue(1)
	h.scaler.reconcile()
	first = h.do.names()[0]
	assert not h.scaler._slow_boot(first, h.clock() + 900)


def test_an_unlisted_droplet_past_an_inert_spare_age_still_counts_as_supply() -> None:
	h = Harness(boot_spare_seconds=840, full_scan_seconds=86400)
	h.queue(1)
	h.scaler.reconcile()
	h.do.droplets.pop(h.do.by_name(h.do.names()[0])["id"])  # the listing lags the create
	h.clock.advance(850)  # past the inert spare age, before the register timeout and the full scan
	h.scaler.reconcile()
	assert len([call for call in h.do.calls if call[0] == "create"]) == 1


def test_a_boot_spare_at_or_above_the_boot_timeout_logs_config_invalid() -> None:
	from runner_scaler.config import from_env

	lines: list[tuple[str, dict]] = []
	config = from_env({"RUNNER_SCALER_BOOT_SPARE_SECONDS": "840"}, log=lambda outcome, **fields: lines.append((outcome, fields)))
	assert config.boot_spare_seconds == 840
	assert ("config_invalid", {"key": "RUNNER_SCALER_BOOT_SPARE_SECONDS", "reason": "not_below_boot_timeout", "using": 840}) in lines
	lines.clear()
	assert from_env({}, log=lambda outcome, **fields: lines.append((outcome, fields))).boot_spare_seconds == 240
	assert not [fields for outcome, fields in lines if fields.get("key") == "RUNNER_SCALER_BOOT_SPARE_SECONDS"]


def test_an_idle_4gb_runner_does_not_hold_a_full_size_jobs_queue_timeout() -> None:
	h = _ci_harness()
	_ci_queue_4gb(h, 1)
	h.scaler.reconcile()
	small = h.do.names()[0]
	h.github.register(CI_REPO, small)  # online and idle: supply only for the -4gb job
	h.do.fail["create"] = ApiError(422, "no capacity")
	_ci_queue(h, 2)
	h.scaler.reconcile()
	assert not h.outcomes("ci_rerouted")
	h.clock.advance(h.config.ci_queue_fallback_minutes * 60 + 1)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "queue_timeout", "queued_jobs": 2}]


def test_a_full_size_create_does_not_hold_a_starved_4gb_jobs_queue_timeout() -> None:
	h = _ci_harness(boot_timeout_seconds=900)
	real_create = h.scaler._create

	def create(pool, now, warm=False, *, ci_run=None, ci_size=""):
		if ci_size == "4gb":
			return False  # no 4 GB capacity: the create leaves no droplet
		return real_create(pool, now, warm, ci_run=ci_run, ci_size=ci_size)

	h.scaler._create = create
	_ci_queue_4gb(h, 1)
	_ci_queue(h, 2)
	h.scaler.reconcile()
	assert len(h.do.names()) == 1
	h.clock.advance(h.config.ci_queue_fallback_minutes * 60 + 1)
	# A new full-size job gets a droplet this pass; the 4 GB job still has none.
	_ci_queue(h, 3)
	h.scaler.reconcile()
	assert h.outcomes("ci_rerouted") == [{"run": CI_RUN, "reason": "queue_timeout", "queued_jobs": 3}]


def _stuck_harness(suffix: str = " [delta]", wait: int = 1000, started: int = 2, queued: tuple[str, ...] = ("tests-main-delta", "lint"), run_overrides: dict | None = None, **config: object) -> Harness:
	from runner_scaler_fakes import iso

	h = _ci_harness({"id": 77, "display_title": f"CI [pr:42]{suffix}", "status": "queued", "conclusion": None, **(run_overrides or {})}, **config)
	h.github.run_docs[77] = h.github.run_docs.pop(CI_RUN)
	h.github.variables["CI_SELF_HOSTED_ENABLED"] = "true"
	h.github.runs[(CI_REPO, "queued")] = [h.github.run_docs[77]]
	created = iso(h.clock() - wait)
	h.github.jobs[77] = [{"id": 1000 + i, "name": f"done-{i}", "status": "completed", "conclusion": "success", "labels": ["ubuntu-latest"], "created_at": created} for i in range(started)]
	h.github.jobs[77].append({"id": 1099, "name": "tests-sync-quick", "status": "completed", "conclusion": "skipped", "labels": ["ubuntu-latest"], "created_at": created})
	h.github.jobs[77] += [{"id": 1100 + i, "name": name, "status": "queued", "conclusion": None, "labels": ["ubuntu-latest"], "created_at": created} for i, name in enumerate(queued)]
	return h


@pytest.mark.parametrize("suffix, extra, mode", [
	(" [delta]", {"pr_delta": "true"}, "delta"), (" [sync-quick]", {"sync_quick": "true"}, "sync-quick"), ("", {}, "full"),
])
def test_a_stuck_hosted_ci_run_is_started_again_on_droplets(suffix: str, extra: dict, mode: str) -> None:
	h = _stuck_harness(suffix)
	h.scaler.reconcile()
	assert _calls(h, "dispatch") == [("dispatch", CI_REPO, "ci.yml", "ai/issue-7", {"pr_number": "42", "head_sha": CI_SHA, "self_hosted": "true", **extra})]
	assert h.outcomes("ci_moved") == [{"run": 77, "pr": 42, "waited_s": 1000, "mode": mode, "rule": "stuck", "attempt": 1}]
	# The same head is never moved twice.
	h.scaler._full_scan_ci(h.clock())
	assert len(_calls(h, "dispatch")) == 1


@pytest.mark.parametrize("jobs_after_s, backlog, moved", [(60, 2000, True), (-60, 2000, False), (60, 600, False)])
def test_jobs_created_on_hosted_runners_during_the_overflow_move_at_once(jobs_after_s: int, backlog: int, moved: bool) -> None:
	from runner_scaler_fakes import iso

	h = _ci_harness()
	_backlog(h, 1000)
	h.scaler._full_scan_ci(h.clock())
	since = h.clock()
	h.clock.advance(300)
	_backlog(h, backlog)
	# The run itself is older than the overflow: only its second stage is new.
	fresh = _stuck_harness(run_overrides={"created_at": iso(since - 600)})
	run = {**fresh.github.run_docs[77], "id": 78}
	h.github.variables["CI_SELF_HOSTED_ENABLED"] = "true"
	h.github.runs[(CI_REPO, "queued")].append(run)
	h.github.jobs[78] = [{**job, "created_at": iso(since + jobs_after_s)} for job in fresh.github.jobs[77]]
	h.scaler._full_scan_ci(h.clock())
	assert [fields["run"] for fields in h.outcomes("ci_moved")] == ([78] if moved else [])


@pytest.mark.parametrize("second_stage_after_s, moved", [(60, True), (-60, False)])
def test_a_first_stage_job_queued_before_the_overflow_does_not_hide_a_late_second_stage(second_stage_after_s: int, moved: bool) -> None:
	from runner_scaler_fakes import iso

	h = _ci_harness()
	_backlog(h, 1000)
	h.scaler._full_scan_ci(h.clock())
	since = h.clock()
	h.clock.advance(300)
	_backlog(h, 2000)
	fresh = _stuck_harness(queued=("static-checks", "tests-hooks-and-orchestrator", "lint"), run_overrides={"created_at": iso(since - 600)})
	run = {**fresh.github.run_docs[77], "id": 78}
	h.github.variables["CI_SELF_HOSTED_ENABLED"] = "true"
	h.github.runs[(CI_REPO, "queued")].append(run)
	# static-checks has queued since before the overflow; the second stage is new.
	h.github.jobs[78] = [{**job, "created_at": iso(since - 120 if job["name"] == "static-checks" else since + second_stage_after_s)} for job in fresh.github.jobs[77]]
	h.scaler._full_scan_ci(h.clock())
	assert h.outcomes("ci_moved") == ([{"run": 78, "pr": 42, "waited_s": 420, "mode": "delta", "rule": "created_during_overflow", "attempt": 1}] if moved else [])


@pytest.mark.parametrize("static_checks, started, moved", [("success", 3, True), ("success", 4, False), ("failure", 0, False)])
def test_the_first_stage_of_ci_does_not_count_as_started(static_checks: str, started: int, moved: bool) -> None:
	h = _stuck_harness(started=started, queued=("tests-hooks-and-orchestrator", "lint"))
	for i, (name, conclusion) in enumerate((("tests-main-delta", "success"), ("static-checks", static_checks))):
		h.github.jobs[77].append({"id": 1200 + i, "name": name, "status": "completed", "conclusion": conclusion, "labels": ["ubuntu-latest"], "created_at": h.github.jobs[77][-1]["created_at"]})
	h.scaler.reconcile()
	assert len(h.outcomes("ci_moved")) == int(moved)


def test_a_replaced_run_is_force_cancelled_until_it_completes() -> None:
	h = _stuck_harness()
	h.scaler.reconcile()
	assert _calls(h, "force_cancel_run") == []
	h.clock.advance(61)
	h.scaler.reconcile()
	assert _calls(h, "force_cancel_run") == [("force_cancel_run", CI_REPO, 77)]
	h.github.run_docs[77]["status"] = "completed"
	h.clock.advance(61)
	h.scaler.reconcile()
	assert h.scaler.ci_moved_runs == {}
	assert len(_calls(h, "force_cancel_run")) == 1


def test_a_replaced_run_that_never_ends_is_given_up_with_an_alert() -> None:
	h = _stuck_harness()
	h.scaler.reconcile()
	h.clock.advance(1801)
	h.scaler.reconcile()
	assert h.scaler.ci_moved_runs == {}
	assert "ci_move_given_up:77" in h.alerter.keys()


def test_a_replaced_run_that_is_gone_is_dropped_without_an_alert() -> None:
	from runner_scaler.api import ApiError

	h = _stuck_harness()
	h.scaler.reconcile()
	h.github.fail["get_run"] = ApiError(404, "gone")
	h.clock.advance(61)
	h.scaler._ci_finish_moved_runs(h.clock())
	assert h.scaler.ci_moved_runs == {}
	h.clock.advance(1801)
	h.scaler._ci_finish_moved_runs(h.clock())
	assert not [key for key in h.alerter.keys() if key.startswith("ci_move_given_up")]


def test_live_ci_droplets_of_other_runs_hold_the_move() -> None:
	from runner_scaler.config import repo_slug
	from runner_scaler_fakes import iso

	h = _stuck_harness()
	for n in range(20):
		h.do.droplets[900 + n] = {"id": 900 + n, "name": f"do-runner-ci-555-{n:x}", "status": "active", "created_at": iso(h.clock()), "tags": ["gh-runner", f"gh-runner-repo-{repo_slug(CI_REPO)}"]}
	h.scaler.reconcile()
	assert _calls(h, "dispatch") == []
	assert h.outcomes("ci_move_held") == [{"reason": "ci_cap", "runs": 1}]


def test_off_or_expired_ci_droplets_do_not_hold_the_move() -> None:
	from runner_scaler.config import repo_slug
	from runner_scaler_fakes import iso

	h = _stuck_harness()
	for n in range(20):
		# Destroyed later in the same pass, as admission sees them.
		status, created = ("off", iso(h.clock())) if n % 2 else ("active", "2020-01-01T00:00:00Z")
		h.do.droplets[900 + n] = {"id": 900 + n, "name": f"do-runner-ci-555-{n:x}", "status": status, "created_at": created, "tags": ["gh-runner", f"gh-runner-repo-{repo_slug(CI_REPO)}"]}
	h.scaler.reconcile()
	assert len(_calls(h, "dispatch")) == 1 and not h.outcomes("ci_move_held")


def test_an_unlisted_ci_create_holds_the_move() -> None:
	h = _stuck_harness()
	for n in range(20):
		h.scaler.created[f"do-runner-ci-555-{n:08x}"] = (h.clock(), CI_REPO)
	h.scaler.reconcile()
	assert _calls(h, "dispatch") == []
	assert h.outcomes("ci_move_held") == [{"reason": "ci_cap", "runs": 1}]


def test_a_ci_cap_below_a_full_reserve_still_moves_like_admission() -> None:
	h = _stuck_harness(ci_max_droplets=40)
	h.scaler.reconcile()
	assert len(_calls(h, "dispatch")) == 1


def test_a_pr_already_on_droplets_is_not_moved_again_after_a_restart() -> None:
	h = _stuck_harness()
	newer = {**h.github.run_docs[77], "id": 78, "status": "in_progress"}
	h.github.run_docs[78] = newer
	h.github.runs[(CI_REPO, "in_progress")] = [newer]
	h.github.jobs[78] = [{"id": 3000, "name": "tests-main-delta", "status": "in_progress", "labels": ["do-runner-ci-78"], "created_at": h.github.jobs[77][0]["created_at"]}]
	h.scaler.reconcile()
	assert _calls(h, "dispatch") == []


def test_a_skipped_run_is_not_read_again() -> None:
	h = _stuck_harness()
	h.github.pulls[42]["state"] = "closed"
	h.scaler.reconcile()
	h.scaler._full_scan_ci(h.clock())
	assert len(_calls(h, "get_pull")) == 1
	assert len(h.outcomes("ci_move_skipped")) == 1


@pytest.mark.parametrize("kwargs", [
	{"started": 4},
	{"queued": ("lint", "budget-watch")},
	{"queued": ("orchestrate-poll (1)", "tests-system-python (3)")},
	{"suffix": "", "queued": ("static-checks", "lint")},
	{"wait": 7 * 3600},
	{"run_overrides": {"run_attempt": 2}},
	{"run_overrides": {"event": "push", "display_title": "chore: x"}},
	{"run_overrides": {"head_repository": {"full_name": "someone/fork"}}},
	{"run_overrides": {"head_sha": "b" * 40}},
	{"run_overrides": {"head_branch": "-x"}},
	{"ci_move_stuck_runs": False},
	{"dry_run": True},
	{"ci_max_droplets": 0},
])
def test_other_hosted_runs_are_left_alone(kwargs: dict) -> None:
	h = _stuck_harness(**kwargs)
	# The overflow is already on, whatever the measured wait says.
	h.github.variables["CW_DO_OVERFLOW"] = "true"
	h.scaler._full_scan_ci(h.clock())
	assert _calls(h, "dispatch") == [] and _calls(h, "force_cancel_run") == []


@pytest.mark.parametrize("reason, attempt, moved", [("ci_cap", 2, True), ("ci_cap", 3, False), ("boot_failed", 2, False), ("", 2, False)])
def test_a_run_sent_back_for_the_cap_returns_to_droplets_once_there_is_room(reason: str, attempt: int, moved: bool) -> None:
	h = _stuck_harness(run_overrides={"run_attempt": attempt})
	# A job that finished on a droplet in attempt 1 keeps its label.
	h.github.jobs[77][0]["labels"] = ["do-runner-ci-77"]
	if reason:
		h.scaler._ci_reroute(77, reason, 2, h.clock())
		h.scaler.pending_ci_reroutes.clear()
	h.github.variables["CW_DO_OVERFLOW"] = "true"
	h.scaler._full_scan_ci(h.clock())
	assert [fields["run"] for fields in h.outcomes("ci_moved")] == ([77] if moved else [])
	assert len(_calls(h, "dispatch")) == int(moved)
	# The same head is never moved twice.
	h.scaler._full_scan_ci(h.clock())
	assert len(_calls(h, "dispatch")) == int(moved)


def test_a_run_sent_back_for_the_cap_waits_while_the_cap_is_still_full() -> None:
	h = _stuck_harness(run_overrides={"run_attempt": 2}, ci_max_droplets=50)
	h.scaler._ci_reroute(77, "ci_cap", 2, h.clock())
	h.scaler.pending_ci_reroutes.clear()
	h.github.variables["CW_DO_OVERFLOW"] = "true"
	h.scaler.ci_move_live = {500: 20}
	h.scaler._full_scan_ci(h.clock())
	assert h.outcomes("ci_moved") == [] and h.outcomes("ci_move_held")[-1]["reason"] == "ci_cap"
	h.scaler.ci_move_live = {}
	h.scaler._full_scan_ci(h.clock())
	assert [fields["run"] for fields in h.outcomes("ci_moved")] == [77]


@pytest.mark.parametrize("other, other_pr, moved", [(76, 42, True), (76, 43, False), (78, 42, False)])
def test_a_replaced_final_ci_run_holds_no_room_against_the_move(other: int, other_pr: int, moved: bool) -> None:
	"""The moved run cancels the older final run of its own PR, so only that run's reservation is ignored."""
	h = _stuck_harness(run_overrides={"run_attempt": 2}, ci_max_droplets=50)
	h.scaler._ci_reroute(77, "ci_cap", 2, h.clock())
	h.scaler.pending_ci_reroutes.clear()
	h.github.variables["CW_DO_OVERFLOW"] = "true"
	h.scaler.ci_runs[other] = {"admitted": True, "kind": "final", "pr": other_pr, "last_activity": h.clock()}
	h.scaler._full_scan_ci(h.clock())
	assert [fields["run"] for fields in h.outcomes("ci_moved")] == ([77] if moved else [])
	assert moved or h.outcomes("ci_move_held")[-1]["reason"] == "ci_cap"


@pytest.mark.parametrize("newer, moved", [(80, True), (75, False)])
def test_a_replaced_final_ci_run_of_another_pr_holds_no_room_against_the_move(newer: int, moved: bool) -> None:
	"""PR 43's run 76 is replaced by its newer run 80 (not a move candidate), so 76 holds no room for PR 42's move."""
	h = _stuck_harness(run_overrides={"run_attempt": 2}, ci_max_droplets=50)
	h.scaler._ci_reroute(77, "ci_cap", 2, h.clock())
	h.scaler.pending_ci_reroutes.clear()
	h.github.variables["CW_DO_OVERFLOW"] = "true"
	h.scaler.ci_runs[76] = {"admitted": True, "kind": "final", "pr": 43, "last_activity": h.clock()}
	h.scaler.ci_runs[newer] = {"kind": "final", "pr": 43, "first_seen": h.clock(), "last_activity": h.clock()}
	h.scaler._full_scan_ci(h.clock())
	assert [fields["run"] for fields in h.outcomes("ci_moved")] == ([77] if moved else [])
	assert moved or h.outcomes("ci_move_held")[-1]["reason"] == "ci_cap"


@pytest.mark.parametrize("cap_held, queued, moved", [(True, True, False), (True, False, True), (False, True, True)])
def test_a_queued_run_waiting_for_cap_room_holds_its_room_against_the_move(cap_held: bool, queued: bool, moved: bool) -> None:
	"""Run 76 of PR 43 waits under _ci_cap_hold; admission gives it the room first, so the move must not spend it."""
	h = _stuck_harness(run_overrides={"run_attempt": 2}, ci_max_droplets=50)
	h.scaler._ci_reroute(77, "ci_cap", 2, h.clock())
	h.scaler.pending_ci_reroutes.clear()
	h.github.variables["CW_DO_OVERFLOW"] = "true"
	h.scaler.ci_runs[76] = {"kind": "final", "pr": 43, "first_seen": h.clock(), "last_activity": h.clock(), **({"cap_held": True} if cap_held else {})}
	if queued:
		h.scaler.ci_queued[76] = {5001: h.clock()}
	h.scaler._full_scan_ci(h.clock())
	assert [fields["run"] for fields in h.outcomes("ci_moved")] == ([77] if moved else [])
	assert moved or h.outcomes("ci_move_held")[-1]["reason"] == "ci_cap"


def test_a_short_wait_or_a_run_on_droplets_is_not_moved() -> None:
	h = _stuck_harness(wait=800)
	h.github.variables["CW_DO_OVERFLOW"] = "true"
	h.scaler._full_scan_ci(h.clock())
	h.github.jobs[77][-1]["labels"] = ["do-runner-ci-77"]
	h.clock.advance(1000)
	h.scaler._full_scan_ci(h.clock())
	assert _calls(h, "dispatch") == []


def test_a_closed_or_moved_on_pr_is_not_moved() -> None:
	h = _stuck_harness()
	h.github.pulls[42]["state"] = "closed"
	h.scaler.reconcile()
	assert _calls(h, "dispatch") == []
	assert h.outcomes("ci_move_skipped") == [{"run": 77, "pr": 42, "reason": "pr_not_open"}]


def test_moves_wait_while_droplets_fail_or_the_rollback_switch_is_off() -> None:
	h = _stuck_harness()
	h.scaler.ci_boot_failures = 1
	h.scaler.reconcile()
	assert h.outcomes("ci_move_held") == [{"reason": "droplets_failing", "runs": 1}]
	h.scaler.ci_boot_failures = 0
	h.github.variables["CI_SELF_HOSTED_ENABLED"] = "false"
	h.scaler._full_scan_ci(h.clock())
	assert h.outcomes("ci_move_held")[-1] == {"reason": "self_hosted_off", "runs": 1}
	assert _calls(h, "dispatch") == []


@pytest.mark.parametrize("status, limited, tries", [(403, True, 2), (429, True, 2), (403, False, 2), (422, False, 1), (502, False, 1), (0, False, 1)])
def test_a_failed_dispatch_leaves_the_old_run_alone(status: int, limited: bool, tries: int) -> None:
	from runner_scaler.api import ApiError, RateLimited

	h = _stuck_harness()
	h.github.fail["dispatch"] = (RateLimited if limited else ApiError)(status, "no")
	h.scaler.reconcile()
	h.scaler._full_scan_ci(h.clock())
	# Only a 4xx refusal is tried again: a lost success response (0, 5xx) must not start two runs,
	# and a 422 (the branch's ci.yml refuses the inputs) is refused for good.
	assert len(_calls(h, "dispatch")) == tries
	h.clock.advance(120)
	h.scaler._ci_finish_moved_runs(h.clock())
	assert _calls(h, "force_cancel_run") == []


def test_a_refused_dispatch_gives_its_slot_to_the_next_run() -> None:
	from runner_scaler_fakes import iso

	h = _stuck_harness(ci_max_droplets=200, max_droplets=280)
	runs = []
	for n, wait in ((1, 1000), (2, 3000), (3, 2000)):
		sha = str(n) * 40
		runs.append({**h.github.run_docs[77], "id": 200 + n, "display_title": f"CI [pr:{n}] [delta]", "head_sha": sha, "head_branch": f"ai/issue-{n}"})
		h.github.pulls[n] = {"state": "open", "head": {"ref": f"ai/issue-{n}", "sha": sha, "repo": {"full_name": CI_REPO}}}
		h.github.jobs[200 + n] = [{"id": 2000 + n, "name": "tests-main-delta", "status": "queued", "labels": ["ubuntu-latest"], "created_at": iso(h.clock() - wait)}]
	h.github.runs[(CI_REPO, "queued")] = runs
	dispatch = h.github.dispatch_workflow

	def refuse_pr_2(repo: str, workflow: str, *, ref: str, inputs: dict[str, str]) -> None:
		dispatch(repo, workflow, ref=ref, inputs=inputs)
		if inputs["pr_number"] == "2":
			raise ApiError(422, "Unexpected inputs provided")

	h.github.dispatch_workflow = refuse_pr_2
	h.scaler.reconcile()
	assert [fields["pr"] for fields in h.outcomes("ci_moved")] == [3, 1]
	assert {"run": 202, "pr": 2, "reason": "dispatch_refused"} in h.outcomes("ci_move_skipped")
	# The refused run is not tried again on the next scan.
	h.scaler._full_scan_ci(h.clock())
	assert len(_calls(h, "dispatch")) == 3


@pytest.mark.parametrize("error", [ApiError(403, "forbidden"), RateLimited(429, "slow down"), ApiError(404, "no workflow")])
def test_a_refused_dispatch_keeps_the_scan_within_its_move_limit(error: ApiError) -> None:
	from runner_scaler_fakes import iso

	h = _stuck_harness(ci_max_droplets=200, max_droplets=280)
	runs = []
	for n, wait in ((1, 1000), (2, 3000), (3, 2000)):
		sha = str(n) * 40
		runs.append({**h.github.run_docs[77], "id": 200 + n, "display_title": f"CI [pr:{n}] [delta]", "head_sha": sha, "head_branch": f"ai/issue-{n}"})
		h.github.pulls[n] = {"state": "open", "head": {"ref": f"ai/issue-{n}", "sha": sha, "repo": {"full_name": CI_REPO}}}
		h.github.jobs[200 + n] = [{"id": 2000 + n, "name": "tests-main-delta", "status": "queued", "labels": ["ubuntu-latest"], "created_at": iso(h.clock() - wait)}]
	h.github.runs[(CI_REPO, "queued")] = runs
	h.github.fail["dispatch"] = error
	h.scaler.reconcile()
	# A rate limit or a 403 stops the scan; any other non-422 refusal keeps its slot used.
	assert len(_calls(h, "dispatch")) == (2 if error.status == 404 else 1)
	assert not h.outcomes("ci_moved") and not h.scaler.ci_move_skipped_runs


@pytest.mark.parametrize("error, reads", [(ApiError(403, "forbidden"), 1), (RateLimited(429, "slow down"), 1), (ApiError(502, "bad gateway"), 3)])
def test_a_refused_pull_read_stops_the_scan_on_a_rate_limit(error: ApiError, reads: int) -> None:
	from runner_scaler_fakes import iso

	h = _stuck_harness(ci_max_droplets=200, max_droplets=280)
	runs = []
	for n, wait in ((1, 1000), (2, 3000), (3, 2000)):
		sha = str(n) * 40
		runs.append({**h.github.run_docs[77], "id": 200 + n, "display_title": f"CI [pr:{n}] [delta]", "head_sha": sha, "head_branch": f"ai/issue-{n}"})
		h.github.pulls[n] = {"state": "open", "head": {"ref": f"ai/issue-{n}", "sha": sha, "repo": {"full_name": CI_REPO}}}
		h.github.jobs[200 + n] = [{"id": 2000 + n, "name": "tests-main-delta", "status": "queued", "labels": ["ubuntu-latest"], "created_at": iso(h.clock() - wait)}]
	h.github.runs[(CI_REPO, "queued")] = runs
	h.github.fail["get_pull"] = error
	h.scaler.reconcile()
	# A rate limit or a 403 stops the scan; any other read failure moves on to the next run.
	assert len(_calls(h, "get_pull")) == reads
	assert _calls(h, "dispatch") == [] and not h.scaler.ci_move_skipped_runs


def test_at_most_two_runs_move_per_scan_longest_wait_first() -> None:
	from runner_scaler_fakes import iso

	h = _stuck_harness(ci_max_droplets=200, max_droplets=280)
	runs = []
	for n, wait in ((1, 1000), (2, 3000), (3, 2000)):
		sha = str(n) * 40
		runs.append({**h.github.run_docs[77], "id": 200 + n, "display_title": f"CI [pr:{n}] [delta]", "head_sha": sha, "head_branch": f"ai/issue-{n}"})
		h.github.pulls[n] = {"state": "open", "head": {"ref": f"ai/issue-{n}", "sha": sha, "repo": {"full_name": CI_REPO}}}
		h.github.jobs[200 + n] = [{"id": 2000 + n, "name": "tests-main-delta", "status": "queued", "labels": ["ubuntu-latest"], "created_at": iso(h.clock() - wait)}]
	h.github.runs[(CI_REPO, "queued")] = runs
	h.scaler.reconcile()
	assert [fields["pr"] for fields in h.outcomes("ci_moved")] == [2, 3]
	h.scaler._full_scan_ci(h.clock())
	assert [fields["pr"] for fields in h.outcomes("ci_moved")] == [2, 3, 1]


def test_move_switch_defaults_on() -> None:
	from runner_scaler.config import from_env

	assert from_env({}).ci_move_stuck_runs is True
	assert from_env({"RUNNER_SCALER_CI_MOVE_STUCK_RUNS": "false"}).ci_move_stuck_runs is False


FALLBACK_VPC = "22222222-2222-4222-8222-222222222222"
SOLD_OUT = ApiError(422, "Size is not available in this region.")


def _create_regions(h: Harness) -> list[tuple[str, str]]:
	return [(call[2], call[6]) for call in h.do.calls if call[0] == "create"]


def test_a_sold_out_size_is_created_in_the_fallback_region_and_its_own_vpc() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.do.fail["create:nyc3"] = SOLD_OUT
	h.queue(1)
	h.scaler.reconcile()
	assert _create_regions(h) == [("nyc3", VPC), ("nyc1", FALLBACK_VPC)]
	assert len(h.do.names()) == 1 and not h.outcomes("create_failed") and not h.alerter.alerts
	assert h.outcomes("region_fallback")[0]["region"] == "nyc1" and h.outcomes("created")[0]["region"] == "nyc1"


def test_the_main_region_is_used_while_it_has_the_size() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	assert _create_regions(h) == [("nyc3", VPC)] and h.outcomes("created")[0]["region"] is None


@pytest.mark.parametrize("error, config", [
	(ApiError(0, "timed out"), {"fallback_region": "nyc1", "fallback_vpc_uuid": FALLBACK_VPC}),
	(ApiError(500, "size is not available"), {"fallback_region": "nyc1", "fallback_vpc_uuid": FALLBACK_VPC}),
	(ApiError(422, "creating this/these droplet(s) will exceed your droplet limit"), {"fallback_region": "nyc1", "fallback_vpc_uuid": FALLBACK_VPC}),
	(SOLD_OUT, {}),
	(SOLD_OUT, {"fallback_region": "nyc1"}),
	(SOLD_OUT, {"fallback_region": "nyc3", "fallback_vpc_uuid": FALLBACK_VPC}),
])
def test_no_other_failure_or_partial_setting_uses_the_fallback_region(error: ApiError, config: dict[str, str]) -> None:
	h = Harness(**config)
	h.do.fail["create:nyc3"] = error
	h.queue(1)
	h.scaler.reconcile()
	assert {region for region, _vpc in _create_regions(h)} == {"nyc3"}
	assert h.outcomes("create_failed") and not h.outcomes("region_fallback")


def test_a_refusal_in_both_regions_is_a_failed_create() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.do.fail["create"] = SOLD_OUT
	h.queue(1)
	h.scaler.reconcile()
	assert [region for region, _vpc in _create_regions(h)][:2] == ["nyc3", "nyc1"]
	assert not h.do.names() and h.outcomes("create_failed")[0]["reason"] == "droplet_create_failed"
	assert not h.github.runners.get(REPO)


def _vanish(h: Harness, name: str) -> None:
	del h.do.droplets[h.do.by_name(name)["id"]]


def test_a_vanished_droplet_is_replaced_in_the_fallback_region_after_a_minute() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	first = h.do.names()[0]
	_vanish(h, first)
	h.clock.advance(15)
	h.scaler.reconcile()
	h.clock.advance(59)
	h.scaler.reconcile()
	assert not h.do.names() and not h.outcomes("droplet_vanished")
	h.clock.advance(1)
	h.scaler.reconcile()
	assert _create_regions(h) == [("nyc3", VPC), ("nyc1", FALLBACK_VPC)]
	assert [line["droplet"] for line in h.outcomes("droplet_vanished")] == [first]
	assert h.outcomes("region_fallback")[0]["reason"] == "vanished"
	# One replacement only.
	h.clock.advance(15)
	h.scaler.reconcile()
	assert len(h.do.names()) == 1


def test_a_slow_boot_is_replaced_once_in_the_fallback_region() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC, full_scan_seconds=86400)
	h.queue(1)
	h.scaler.reconcile()
	h.clock.advance(h.config.boot_spare_seconds - 1)
	h.scaler.reconcile()
	assert _create_regions(h) == [("nyc3", VPC)]
	h.clock.advance(2)
	h.scaler.reconcile()
	assert _create_regions(h) == [("nyc3", VPC), ("nyc1", FALLBACK_VPC)]
	assert [line["reason"] for line in h.outcomes("region_fallback")] == ["slow_boot"]
	h.clock.advance(15)
	h.scaler.reconcile()
	assert len(_create_regions(h)) == 2
	# The replacement is slow too: its own replacement goes back to the main region.
	h.clock.advance(h.config.boot_spare_seconds)
	h.scaler.reconcile()
	assert [region for region, _vpc in _create_regions(h)] == ["nyc3", "nyc1", "nyc3"]


def test_a_slow_ci_boot_is_replaced_in_the_fallback_region() -> None:
	h = _ci_harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	h.clock.advance(h.config.boot_spare_seconds + 1)
	h.scaler.reconcile()
	assert [region for region, _vpc in _create_regions(h)] == ["nyc3", "nyc1"]


def test_a_slow_droplet_that_registers_drops_its_unused_credit() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	h.scaler._credit_slow_boot(name, h.clock())
	assert [credit[1:] for entries in h.scaler.vanished_credits.values() for credit in entries] == [(name, "slow_boot")]
	h.github.runners[REPO][name]["status"] = "online"
	h.clock.advance(15)
	h.scaler.reconcile()
	assert not any(h.scaler.vanished_credits.values()) and not h.scaler.slow_credited


def test_a_slow_droplet_that_then_vanishes_gets_no_second_credit() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC, full_scan_seconds=86400)
	h.queue(1)
	h.scaler.reconcile()
	first = h.do.names()[0]
	h.clock.advance(h.config.boot_spare_seconds + 1)
	h.scaler.reconcile()
	assert [region for region, _vpc in _create_regions(h)] == ["nyc3", "nyc1"]
	_vanish(h, first)
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	assert [line["droplet"] for line in h.outcomes("droplet_vanished")] == [first]
	assert not any(h.scaler.vanished_credits.values())


def test_a_slow_droplet_destroyed_without_a_boot_failure_drops_its_unused_credit() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	h.scaler._credit_slow_boot(name, h.clock())
	h.do.by_name(name)["status"] = "off"
	h.github.runners[REPO].pop(name, None)
	h.clock.advance(15)
	h.scaler.reconcile()
	assert [line["reason"] for line in h.outcomes("destroyed")] == ["powered_off"]
	assert "nyc1" not in [region for region, _vpc in _create_regions(h)]
	assert not any(h.scaler.vanished_credits.values()) and name not in h.scaler.slow_credited


def test_a_slow_droplet_powered_off_while_the_runner_list_fails_keeps_its_credit() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	h.scaler._credit_slow_boot(name, h.clock())
	h.do.by_name(name)["status"] = "off"
	h.github.fail["runners"] = ApiError(500, "boom")
	h.clock.advance(15)
	h.scaler.reconcile()
	del h.github.fail["runners"]
	assert [line["reason"] for line in h.outcomes("destroyed")] == ["powered_off"]
	assert [credit[1:] for entries in h.scaler.vanished_credits.values() for credit in entries] == [(name, "slow_boot")]


def test_a_vanished_droplet_without_a_fallback_is_replaced_in_the_main_region() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	_vanish(h, h.do.names()[0])
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	assert [region for region, _vpc in _create_regions(h)] == ["nyc3", "nyc3"] and not h.outcomes("region_fallback")


def test_a_droplet_listed_late_counts_as_supply_again() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	late = h.do.by_name(name)
	_vanish(h, name)
	h.clock.advance(15)
	h.scaler.reconcile()
	h.do.droplets[late["id"]] = late
	h.clock.advance(60)
	h.scaler.reconcile()
	assert h.do.names() == [name] and not h.outcomes("droplet_vanished")


def test_a_vanished_ci_droplet_is_replaced_in_the_fallback_region() -> None:
	h = _ci_harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	_ci_queue(h, 1)
	h.scaler.reconcile()
	_vanish(h, h.do.names()[0])
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	assert [region for region, _vpc in _create_regions(h)] == ["nyc3", "nyc1"] and len(h.do.names()) == 1


def test_a_replacement_refused_in_the_fallback_region_goes_to_the_main_region() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	_vanish(h, h.do.names()[0])
	h.do.fail["create:nyc1"] = SOLD_OUT
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	assert [region for region, _vpc in _create_regions(h)] == ["nyc3", "nyc1", "nyc3"] and len(h.do.names()) == 1


def test_a_droplet_listed_after_it_vanished_counts_as_supply_again() -> None:
	h = Harness()
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	late = h.do.by_name(name)
	_vanish(h, name)
	# The replacement's create fails, so only the vanished droplet is left.
	h.do.fail["create"] = ApiError(500, "boom")
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	assert [line["droplet"] for line in h.outcomes("droplet_vanished")] == [name]
	del h.do.fail["create"]
	h.do.droplets[late["id"]] = late
	h.clock.advance(15)
	h.scaler.reconcile()
	assert h.do.names() == [name]


def test_a_transient_fallback_error_keeps_the_vanished_replacement_in_the_fallback_region() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	_vanish(h, h.do.names()[0])
	h.do.fail["create:nyc1"] = ApiError(503, "unavailable")
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	del h.do.fail["create:nyc1"]
	h.clock.advance(15)
	h.scaler.reconcile()
	assert [region for region, _vpc in _create_regions(h)] == ["nyc3", "nyc1", "nyc1"] and len(h.do.names()) == 1


def test_an_ambiguous_create_that_never_shows_up_is_replaced_in_the_fallback_region() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.do.fail["create"] = ApiError(0, "TimeoutError")
	h.queue(1)
	h.scaler.reconcile()
	del h.do.fail["create"]
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	assert h.outcomes("droplet_vanished")[0]["size"]
	assert [region for region, _vpc in _create_regions(h)] == ["nyc3", "nyc1"] and len(h.do.names()) == 1


def test_a_fallback_refusal_of_a_vanished_replacement_is_logged() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	_vanish(h, h.do.names()[0])
	h.do.fail["create:nyc1"] = SOLD_OUT
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	refused = h.outcomes("region_fallback_refused")
	assert [(line["region"], line["status"], line["reason"]) for line in refused] == [("nyc1", 422, "vanished")]
	assert "refused" not in h.outcomes("region_fallback")[0]


def test_a_permanent_fallback_error_sends_the_vanished_replacement_to_the_main_region() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	_vanish(h, h.do.names()[0])
	h.do.fail["create:nyc1"] = ApiError(403, "forbidden")
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	assert [region for region, _vpc in _create_regions(h)] == ["nyc3", "nyc1", "nyc3"] and len(h.do.names()) == 1
	assert [(line["status"], line["reason"]) for line in h.outcomes("region_fallback_refused")] == [(403, "vanished")]
	assert not any(h.scaler.vanished_credits.values())


def test_a_vanished_droplet_listed_again_drops_its_unused_credit() -> None:
	h = Harness(max_droplets=1, fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	name = h.do.names()[0]
	late = h.do.by_name(name)
	_vanish(h, name)
	# At the cap, the vanished droplet's slot blocks its replacement.
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	assert [line["droplet"] for line in h.outcomes("droplet_vanished")] == [name]
	assert any(h.scaler.vanished_credits.values())
	h.do.droplets[late["id"]] = late
	h.clock.advance(15)
	h.scaler.reconcile()
	assert not any(h.scaler.vanished_credits.values())


def test_an_ambiguous_fallback_create_records_the_fallback_region() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	_vanish(h, h.do.names()[0])
	h.do.fail["create:nyc1"] = ApiError(0, "TimeoutError")
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	del h.do.fail["create:nyc1"]
	ambiguous = [call[1] for call in h.do.calls if call[0] == "create"][1]
	assert h.scaler.created_in[ambiguous][1] == "nyc1"
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	vanished = {line["droplet"]: line.get("region") for line in h.outcomes("droplet_vanished")}
	assert vanished.get(ambiguous) == "nyc1"


def test_a_rate_limited_403_in_the_fallback_region_keeps_the_vanished_replacement_there() -> None:
	h = Harness(fallback_region="nyc1", fallback_vpc_uuid=FALLBACK_VPC)
	h.queue(1)
	h.scaler.reconcile()
	_vanish(h, h.do.names()[0])
	h.do.fail["create:nyc1"] = RateLimited(403, "rate limit")
	for seconds in (15, 60):
		h.clock.advance(seconds)
		h.scaler.reconcile()
	assert not h.outcomes("region_fallback_refused")
	del h.do.fail["create:nyc1"]
	h.clock.advance(15)
	h.scaler.reconcile()
	assert [region for region, _vpc in _create_regions(h)] == ["nyc3", "nyc1", "nyc1"] and len(h.do.names()) == 1
