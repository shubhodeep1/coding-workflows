#!/usr/bin/env python3
"""Static contract of the droplet boot script and the scaler's deployment files (plan Phase 2)."""

from __future__ import annotations

import os
import re
import subprocess
import shutil

import pytest
from pathlib import Path

try:
	import yaml
except ImportError:  # pragma: no cover - CI installs PyYAML; the offline pre-push gate container has none
	yaml = None

from runner_scaler_fakes import BOOT_SCRIPT, SCALER_ROOT
from runner_scaler.config import Config, from_env, repo_slug
from runner_scaler.reconcile import BOOT_REPORT_TOKEN_PLACEHOLDER, BOOT_REPORT_URL_PLACEHOLDER, JIT_PLACEHOLDER, JOB_RESOURCE_KEYS

TEXT = BOOT_SCRIPT.read_text(encoding="utf-8")
REPO_ROOT = Path(__file__).resolve().parent.parent


def _fallback_scalar(raw: str) -> object:
	raw = raw.strip()
	if raw in ("true", "false"):
		return raw == "true"
	if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
		return raw[1:-1]
	return raw


def _load_app_spec_service(text: str) -> dict:
	"""Return services[0] of app.yaml, parsed by PyYAML when it is installed.

	Without PyYAML, a minimal parser reads the same block-style layout so the
	assertions below still check the parsed contract instead of erroring.
	"""
	if yaml is not None:
		return yaml.safe_load(text)["services"][0]
	service: dict = {}
	section: str | None = None
	item: dict | None = None
	for line in text.splitlines():
		if not line.strip() or line.lstrip().startswith("#"):
			continue
		indent = len(line) - len(line.lstrip(" "))
		body = line.strip()
		if indent < 4:
			if service and indent <= 2 and not body.startswith("- "):
				break
			if body.startswith("- "):
				body = body[2:]
				indent = 4
			else:
				continue
		key, _, value = body.partition(":")
		if indent == 4:
			section, item = None, None
			if value.strip():
				service[key] = _fallback_scalar(value)
			else:
				section = key
				service[key] = [] if key == "envs" else {}
		elif section == "envs":
			if key.startswith("- "):
				item = {}
				service["envs"].append(item)
				key = key[2:]
			assert item is not None
			item[key] = _fallback_scalar(value)
		elif section is not None:
			service[section][key] = _fallback_scalar(value)
	return service


def test_runner_release_is_pinned_and_checksummed() -> None:
	version = re.search(r'^RUNNER_VERSION="(\d+\.\d+\.\d+)"$', TEXT, re.MULTILINE)
	digest = re.search(r'^RUNNER_SHA256="([0-9a-f]{64})"$', TEXT, re.MULTILINE)
	assert version and digest
	assert "sha256sum -c" in TEXT
	assert "actions-runner-linux-x64-${RUNNER_VERSION}.tar.gz" in TEXT


def test_runner_release_is_the_current_one() -> None:
	# 2.338.2 was a release behind when the 2026-12-16 canary failed every boot.
	assert 'RUNNER_VERSION="2.339.0"' in TEXT
	assert 'RUNNER_SHA256="f0838d46be1acab720e7d01fdb60ff7b3b5b6c763c3de9d045aadfcbbb4a1599"' in TEXT


def test_boot_report_is_sent_before_every_power_off() -> None:
	assert TEXT.count(BOOT_REPORT_URL_PLACEHOLDER) == 1 and TEXT.count(BOOT_REPORT_TOKEN_PLACEHOLDER) == 1
	fail_boot = TEXT[TEXT.index("fail_boot()"):TEXT.index("retry()")]
	assert fail_boot.index("boot_report boot_failed") < fail_boot.index("shutdown -h now")
	main = TEXT[TEXT.index("main()"):]
	assert main.index("boot_report runner_exited") < main.index("shutdown -h now")
	report = TEXT[TEXT.index("boot_report()"):TEXT.index("fail_boot()")]
	assert "--proto '=https'" in report and "--max-time 10" in report
	assert "return 0" in report  # a failed report never fails the boot script
	assert "/dev/tty1" in TEXT  # the Recovery Console shows tty1, not the serial port


def test_placeholder_appears_exactly_once_and_is_validated_before_use() -> None:
	assert TEXT.count(JIT_PLACEHOLDER) == 1
	assert "fail_boot jit_config_invalid" in TEXT


def test_self_check_runs_before_the_runner_and_powers_off_on_failure() -> None:
	# Inside main(): bake() also calls self_check, earlier in the file.
	main = TEXT[TEXT.index("main()\n{"):]
	assert main.index("\tself_check\n") < main.index("./run.sh --jitconfig")
	fail_boot = TEXT[TEXT.index("fail_boot()"):TEXT.index("retry()")]
	assert "shutdown -h now" in fail_boot
	for command in ("docker", "gh", "git", "jq", "shellcheck", "python3"):
		assert re.search(rf"SELF_CHECK_COMMANDS=\([^)]*\b{command}\b", TEXT), command
	assert 'docker info' in TEXT and "python3 -m venv" in TEXT
	for package in ("docker-ce", "docker-compose-plugin", "docker-ce-rootless-extras", "uidmap"):
		assert re.search(rf"DOCKER_PACKAGES=\([^)]*\b{re.escape(package)}\b", TEXT), package
	assert not re.search(r"APT_PACKAGES=\([^)]*\bdocker\.io\b", TEXT)
	assert 'DOCKER_APT_KEY_FINGERPRINT="9DC858229FC7DD38854AE2D88D81803C0EBFCD88"' in TEXT
	assert "command -v dockerd-rootless.sh > /dev/null || fail_boot docker_rootless_missing" in TEXT
	assert '"${APT_PACKAGES[*]} ${DOCKER_PACKAGES[*]}"' in TEXT.split("bake_fingerprint()", 1)[1].split("sha256sum", 1)[0]
	assert "docker compose version > /dev/null || fail_boot docker_compose_missing" in TEXT
	assert "hello-world" not in TEXT  # no Docker Hub pull in the self-check
	assert TEXT.index("90-runner-lock-timeout") < TEXT.index("installdependencies.sh\" > /dev/null")
	assert 'DPkg::Lock::Timeout \"300\";' in TEXT
	assert TEXT.count("DPkg::Lock::Timeout=300") == 6


def test_runner_runs_unprivileged_and_the_droplet_holds_no_scaler_credential() -> None:
	assert 'runuser -u "${RUNNER_USER}" -- bash -c' in TEXT
	assert 'RUNNER_USER="runner"' in TEXT
	for secret in ("RUNNER_SCALER_DO_TOKEN", "RUNNER_SCALER_GH_APP_PRIVATE_KEY", "RUNNER_SCALER_WEBHOOK_SECRET", "DIGITALOCEAN_ACCESS_TOKEN", "GH_TOKEN", "GH_PAT"):
		assert secret not in TEXT


def test_script_uses_tabs_for_indentation() -> None:
	assert not re.search(r"^ {2,}\S", TEXT, re.MULTILINE)


def test_app_spec_builds_from_stable_with_health_check_and_secret_placeholders() -> None:
	service = _load_app_spec_service((SCALER_ROOT / "app.yaml").read_text(encoding="utf-8"))
	assert service["github"] == {"repo": "shubhodeep1/coding-workflows", "branch": "stable", "deploy_on_push": True}
	assert service["source_dir"] == "tools/runner_scaler"
	assert service["dockerfile_path"] == "tools/runner_scaler/Dockerfile"
	assert service["health_check"]["http_path"] == "/healthz"
	envs = {item["key"]: item for item in service["envs"]}
	assert envs["RUNNER_SCALER_DRY_RUN"]["value"] == "true"  # first deploy is a dry run (rollout R3)
	assert envs["RUNNER_SCALER_REPOS"]["value"] == ""
	assert envs["RUNNER_SCALER_VPC_UUID"]["value"] == ""  # set at rollout to the dedicated runner VPC
	assert envs["RUNNER_SCALER_PUBLIC_URL"]["value"] == "${APP_URL}"  # where droplets post boot reports
	for secret in ("RUNNER_SCALER_DO_TOKEN", "RUNNER_SCALER_GH_APP_ID", "RUNNER_SCALER_GH_APP_PRIVATE_KEY", "RUNNER_SCALER_WEBHOOK_SECRET", "TG_BOT_SECRET"):
		assert envs[secret]["type"] == "SECRET" and "value" not in envs[secret]


def test_dockerfile_runs_the_package_as_nobody() -> None:
	text = (SCALER_ROOT / "Dockerfile").read_text(encoding="utf-8")
	assert "USER nobody" in text and 'CMD ["python", "-m", "runner_scaler"]' in text
	assert "COPY bootstrap /app/bootstrap" in text
	pins = (SCALER_ROOT / "requirements.txt").read_text(encoding="utf-8")
	assert all("==" in line for line in pins.splitlines() if line and not line.startswith("#"))


def test_config_defaults_match_the_plan() -> None:
	config = from_env({})
	assert config == Config()
	assert (config.label, config.droplet_size, config.region, config.image) == ("do-runner", "s-4vcpu-8gb", "nyc3", "ubuntu-26-04-x64")
	assert (config.max_droplets, config.reconcile_seconds, config.full_scan_seconds) == (60, 120, 600)
	assert (config.register_timeout_seconds, config.max_lifetime_minutes, config.queue_alert_minutes) == (900, 300, 10)
	assert not config.active and config.rerun_enabled and not config.dry_run
	# Issue #11568: the CI boot gate the live stopgap ran with (2 failures, 1800 s).
	assert (config.ci_boot_failure_limit, config.ci_boot_pause_minutes) == (2, 30)
	assert (from_env({"RUNNER_SCALER_CI_BOOT_FAILURE_LIMIT": "5", "RUNNER_SCALER_CI_BOOT_PAUSE_MINUTES": "90"}).ci_boot_failure_limit, from_env({"RUNNER_SCALER_CI_BOOT_PAUSE_MINUTES": "90"}).ci_boot_pause_minutes) == (5, 90)


def test_config_rejects_bad_values_without_failing() -> None:
	lines: list[tuple[str, dict]] = []
	config = from_env(
		{
			"RUNNER_SCALER_REPOS": "shubhodeep1/digital_pa, not a repo,shubhodeep1/bitsafe.io shubhodeep1/digital_pa",
			"RUNNER_SCALER_MAX_DROPLETS": "-3",
			"RUNNER_SCALER_DRY_RUN": "maybe",
			"RUNNER_SCALER_DROPLET_SIZE": "s-4vcpu-8gb; rm",
			"RUNNER_SCALER_GH_APP_PRIVATE_KEY": "line1\\nline2",
			"RUNNER_SCALER_CI_BOOT_FAILURE_LIMIT": "0",
			"RUNNER_SCALER_CI_BOOT_PAUSE_MINUTES": "1441",
		},
		log=lambda outcome, **fields: lines.append((outcome, fields)),
	)
	assert config.repos == ("shubhodeep1/digital_pa", "shubhodeep1/bitsafe.io")
	assert config.max_droplets == 60 and config.dry_run is False and config.droplet_size == "s-4vcpu-8gb"
	assert (config.ci_boot_failure_limit, config.ci_boot_pause_minutes) == (2, 30)
	assert {fields["key"] for outcome, fields in lines if outcome == "config_invalid"} >= {"RUNNER_SCALER_CI_BOOT_FAILURE_LIMIT", "RUNNER_SCALER_CI_BOOT_PAUSE_MINUTES"}
	assert config.gh_app_private_key == "line1\nline2"
	assert {fields["key"] for outcome, fields in lines if outcome == "config_invalid"} >= {"RUNNER_SCALER_REPOS", "RUNNER_SCALER_MAX_DROPLETS", "RUNNER_SCALER_DRY_RUN", "RUNNER_SCALER_DROPLET_SIZE"}
	assert config.missing_credentials() == ["RUNNER_SCALER_DO_TOKEN", "RUNNER_SCALER_GH_APP_ID", "RUNNER_SCALER_WEBHOOK_SECRET"]
	assert config.missing_required()[-1] == "RUNNER_SCALER_VPC_UUID"


def test_config_never_serves_coding_workflows_and_validates_the_vpc() -> None:
	lines: list[tuple[str, dict]] = []
	config = from_env(
		{"RUNNER_SCALER_REPOS": "shubhodeep1/Coding-Workflows shubhodeep1/digital_pa", "RUNNER_SCALER_VPC_UUID": "not-a-uuid"},
		log=lambda outcome, **fields: lines.append((outcome, fields)),
	)
	assert config.repos == ("shubhodeep1/digital_pa",)
	assert config.vpc_uuid == ""
	reasons = {fields.get("reason") for outcome, fields in lines if outcome == "config_invalid"}
	assert "excluded_repo" in reasons
	assert from_env({"RUNNER_SCALER_VPC_UUID": "5a4f0c1e-0000-4000-8000-00000000abcd"}).vpc_uuid == "5a4f0c1e-0000-4000-8000-00000000abcd"


def test_public_url_is_an_https_origin_and_falls_back_to_app_url() -> None:
	assert from_env({"APP_URL": "https://runner-scaler-wlmas.ondigitalocean.app/"}).public_url == "https://runner-scaler-wlmas.ondigitalocean.app"
	assert from_env({"RUNNER_SCALER_PUBLIC_URL": "https://a.example", "APP_URL": "https://b.example"}).public_url == "https://a.example"
	lines: list[tuple[str, dict]] = []
	assert from_env({"RUNNER_SCALER_PUBLIC_URL": "http://insecure.example"}, log=lambda outcome, **fields: lines.append((outcome, fields))).public_url == ""
	assert lines and lines[0][1]["key"] == "RUNNER_SCALER_PUBLIC_URL"


def test_repo_slugs_are_droplet_and_tag_safe() -> None:
	assert repo_slug("shubhodeep1/bitsafe.io") == "bitsafe-io"
	assert repo_slug("shubhodeep1/digital_pa") == "digital-pa"
	assert repo_slug("o/" + "x" * 90) == "x" * 40
	assert re.fullmatch(r"[a-z0-9-]+", repo_slug("o/--Weird__Name.."))


def test_self_check_waits_for_docker_before_failing() -> None:
	# needrestart can restart dockerd right after the runner's dependency install.
	wait = TEXT[TEXT.index("wait_for_docker()"):TEXT.index("self_check()")]
	assert "$(seq 1 12)" in wait and "sleep 5" in wait and 'docker info' in wait
	assert "docker_info_failed" in wait
	self_check = TEXT[TEXT.index("self_check()"):TEXT.index("main()")]
	assert "wait_for_docker || fail_boot docker_unreachable" in self_check


def test_boot_script_drops_privileges_with_runuser_not_sudo() -> None:
	# Root's password is expired on droplets created without an SSH key, so
	# sudo's PAM account check fails there; runuser does not run it.
	assert "sudo -u" not in TEXT
	# 13 since issue #11421 (ci_parity_check reads the runner user's open-file limit).
	assert TEXT.count('runuser -u "${RUNNER_USER}" --') == 13


def test_runner_user_can_install_global_npm_packages() -> None:
	# Workflows `npm install -g` the Codex CLI as the runner user, as on GitHub-hosted runners.
	setup = TEXT[TEXT.index("create_runner_user()"):TEXT.index("wait_for_docker()")]
	assert 'chown -R "${RUNNER_USER}:${RUNNER_USER}" /usr/local/lib/node_modules /usr/local/bin' in setup
	assert "test -w /usr/local/lib/node_modules || fail_boot npm_global_not_writable" in TEXT


def test_ssh_keys_parse_ids_and_fingerprints_and_skip_bad_entries() -> None:
	logged: list[tuple] = []
	config = from_env({"RUNNER_SCALER_SSH_KEYS": "123, 3B:16:BF:E4:8B:00:8B:B8:59:8C:A9:D3:F0:19:45:FA ssh-rsa-AAAA 123"}, log=lambda *a, **k: logged.append((a, k)))
	assert config.ssh_keys == ("123", "3b:16:bf:e4:8b:00:8b:b8:59:8c:a9:d3:f0:19:45:fa")
	assert any(k.get("key") == "RUNNER_SCALER_SSH_KEYS" for _, k in logged)
	assert from_env({}).ssh_keys == ()


def test_bake_mode_installs_prewarms_marks_and_powers_off_without_a_runner() -> None:
	bake = TEXT[TEXT.index("bake()\n{"):TEXT.index("self_check()\n{")]
	assert "retry prewarm" in bake and "self_check" in bake
	assert 'bake_fingerprint > "${BAKE_MARKER}"' in bake
	assert "cloud-init clean" in bake and "shutdown -h now" in bake
	assert "run.sh" not in bake
	main = TEXT[TEXT.index("main()\n{"):]
	# Bake runs after the installs and before the runner could ever start.
	assert main.index('[ "${JIT_CONFIG}" = "BAKE" ] && bake') < main.index("./run.sh")
	assert '[ "${JIT_CONFIG}" = "BAKE" ] || [[ "${JIT_CONFIG}" =~' in TEXT


def test_baked_image_skips_installs_only_when_the_fingerprint_matches() -> None:
	main = TEXT[TEXT.index("main()\n{"):]
	assert '[ "${JIT_CONFIG}" != "BAKE" ] && is_baked' in main
	for step in ("retry install_packages", "retry install_gh", "retry install_docker", "retry install_runner"):
		guard = main.rfind('if [ "${baked}" = false ]; then', 0, main.index(step))
		assert guard != -1, step
	fingerprint = TEXT[TEXT.index("bake_fingerprint()"):TEXT.index("is_baked()")]
	for part in ("RUNNER_VERSION", "APT_PACKAGES", "BAKE_CODEX_VERSIONS", "BAKE_DOCKER_IMAGES"):
		assert part in fingerprint
	# Every boot still sets up the user and the npm/docker access it needs.
	assert main.index("create_runner_user ||") < main.index("self_check\n")


def test_prewarmed_codex_versions_are_the_routed_workflows_defaults() -> None:
	# Only workflows whose jobs can run on droplets (they read PIPELINE_RUNS_ON).
	defaults = set()
	for path in (REPO_ROOT / ".github" / "workflows").glob("*.yml"):
		text = path.read_text(encoding="utf-8")
		if "PIPELINE_RUNS_ON" in text:
			defaults |= set(re.findall(r"vars\.CODEX_VERSION \|\| 'v([0-9.]+)'", text))
	assert defaults, "no CODEX_VERSION default found"
	baked = set(re.search(r"^BAKE_CODEX_VERSIONS=\(([^)]*)\)$", TEXT, re.M).group(1).split())
	assert defaults == baked, (defaults, baked)


def test_prewarmed_docker_image_is_the_review_sandbox_base() -> None:
	dockerfile = (REPO_ROOT / "scripts" / "review_sandbox" / "Dockerfile").read_text(encoding="utf-8")
	base = re.search(r"^FROM (\S+)", dockerfile, re.M).group(1)
	assert f"BAKE_DOCKER_IMAGES=({base})" in TEXT



def _rebake_render():
	import importlib.util
	path = BOOT_SCRIPT.parent / "rebake_render.py"
	spec = importlib.util.spec_from_file_location("rebake_render", path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def test_rebake_renders_bake_verify_and_fingerprint_from_the_boot_script() -> None:
	import subprocess
	render = _rebake_render()
	bake = render.render(str(BOOT_SCRIPT), "bake")
	assert 'JIT_CONFIG="BAKE"' in bake and 'BOOT_REPORT_URL=""' in bake
	assert bake.rstrip().endswith('main "$@"')
	verify = render.render(str(BOOT_SCRIPT), "verify")
	tail = verify[verify.rindex("# rebake.sh verify mode"):]
	# A failing check must leave the droplet on: fail_boot exits instead of powering off.
	assert "exit 1" in tail[: tail.index("is_baked")] and "shutdown" not in tail[: tail.index("is_baked")]
	assert tail.index("self_check") < tail.index("shutdown -h now")
	assert 'main "$@"' not in tail
	fingerprint = render.render(str(BOOT_SCRIPT), "fingerprint")
	result = subprocess.run(["bash", "-c", fingerprint], capture_output=True, text=True, check=True)
	assert re.fullmatch(r"[0-9a-f]{16}\n", result.stdout)
	for mode in ("bake", "verify", "fingerprint"):
		subprocess.run(["bash", "-n"], input=render.render(str(BOOT_SCRIPT), mode), text=True, check=True)


def test_rebake_reads_and_sets_the_app_spec() -> None:
	render = _rebake_render()
	spec = {
		"services": [{
			"github": {"repo": "o/r", "branch": "stable"},
			"envs": [{"key": "RUNNER_SCALER_IMAGE", "value": "1"}, {"key": "RUNNER_SCALER_REGION", "value": "nyc3"}],
		}],
		"envs": [{"key": "TOKEN", "type": "SECRET", "value": "EV[x]"}],
	}
	assert render.spec_field(spec, "git_ref") == "stable"
	assert render.spec_field(spec, "RUNNER_SCALER_REGION") == "nyc3"
	assert render.spec_field(spec, "MISSING") == ""
	updated = render.set_image(spec, "259782140")
	assert updated["services"][0]["envs"][0]["value"] == "259782140"
	assert updated["envs"][0]["value"] == "EV[x]"  # secrets round-trip untouched
	assert render.age_hours("2000-01-01T00:00:00Z") > 24


def test_rebake_script_never_touches_scaler_droplets_and_verifies_before_deploying() -> None:
	text = (BOOT_SCRIPT.parent / "rebake.sh").read_text(encoding="utf-8")
	assert "gh-runner" not in text.replace("never gh-runner", "")
	assert "--tag-name runner-bake" in text
	assert "trap cleanup EXIT" in text
	assert text.index('"${WORK}/verify.sh"') < text.index("doctl apps update")
	assert "snapshot delete \"${snapshot}\"" in text[: text.index("doctl apps update")]
	# A rollback (a newer runner-bake snapshot than the app's image) holds
	# before any bake, so the next daily run does not redeploy over it.
	assert "outcome=held reason=rollback" in text
	assert text.index("outcome=held reason=rollback") < text.index('create_droplet "${snapshot_name}"')


def test_rebake_log_registry_lists_every_outcome_and_reason_the_script_emits() -> None:
	# Issue #11430: the registry omitted keep_snapshots and orphan_sweep_skipped.
	# agents_section folds pending agents.d/ fragments, so this holds before and
	# after the release fold; every `REBAKE` bullet counts (fragments add reasons).
	from agents_doc import agents_section
	text = (BOOT_SCRIPT.parent / "rebake.sh").read_text(encoding="utf-8")
	section = agents_section("Stable log prefixes (contractual)")
	bullets = "\n".join(line for line in section.splitlines() if line.startswith("- `REBAKE`"))
	assert bullets, "no `REBAKE` bullet in the Stable log prefixes registry"
	emitted = re.findall(r'log "outcome=([a-z_]+)(?: reason=([a-z_]+))?', text)
	outcomes = {outcome for outcome, _ in emitted}
	reasons = {reason for _, reason in emitted if reason}
	listed_outcomes = {name for group in re.findall(r"outcome=([a-z_|]+)", bullets) for name in group.split("|")}
	listed_reasons = {name for group in re.findall(r"reason=([a-z_|]+)", bullets) for name in group.split("|")}
	assert not outcomes - listed_outcomes, f"REBAKE outcomes missing from the registry: {sorted(outcomes - listed_outcomes)}"
	assert not reasons - listed_reasons, f"REBAKE reasons missing from the registry: {sorted(reasons - listed_reasons)}"
	assert "`keep_snapshots` adds `value=<v>`" in bullets


def test_rebake_workflow_pins_doctl_and_skips_without_a_token() -> None:
	workflow = (REPO_ROOT / ".github" / "workflows" / "runner-image-rebake.yml").read_text(encoding="utf-8")
	assert re.search(r"DOCTL_SHA256: '[0-9a-f]{64}'", workflow)
	assert "sha256sum -c -" in workflow
	assert "secrets.RUNNER_REBAKE_DO_TOKEN" in workflow
	assert "steps.token.outputs.present == 'true'" in workflow
	assert "bash tools/runner_scaler/bootstrap/rebake.sh" in workflow
	# Default-branch checkout: a dispatch on another branch must not run its scripts with secrets.
	assert "ref: ${{ github.event.repository.default_branch || github.ref_name }}" in workflow


def test_tool_cache_matches_github_hosted_runners_on_every_boot() -> None:
	# coding-workflows#11377: tool-cache Python links libpython via
	# RUNPATH=/opt/hostedtoolcache; elsewhere every `env -i python3` exits 127.
	assert 'TOOL_CACHE_DIR="/opt/hostedtoolcache"' in TEXT
	user = TEXT[TEXT.index("create_runner_user()\n{"):TEXT.index("configure_runner_env()\n{")]
	assert 'install -d -o "${RUNNER_USER}" -g "${RUNNER_USER}" "${TOOL_CACHE_DIR}"' in user
	env = TEXT[TEXT.index("configure_runner_env()\n{"):TEXT.index("wait_for_docker()\n{")]
	assert "AGENT_TOOLSDIRECTORY=%s\\nRUNNER_TOOL_CACHE=%s" in env
	assert '"${RUNNER_DIR}/.env"' in env
	check = TEXT[TEXT.index("self_check()\n{"):TEXT.index("main()\n{")]
	assert 'test -w "${TOOL_CACHE_DIR}" || fail_boot tool_cache_unwritable' in check
	main = TEXT[TEXT.index("main()\n{"):]
	# Outside the `baked=false` install branches, so snapshot boots get it too,
	# and before the runner starts.
	configure = main.index("configure_runner_env ||")
	assert configure > main.rindex("fi\n", 0, configure)
	assert main.index("create_runner_user ||") < configure < main.index("./run.sh")
	assert configure > main.index('[ "${JIT_CONFIG}" = "BAKE" ] && bake')


def test_configure_runner_env_keeps_other_keys_and_replaces_ours(tmp_path) -> None:
	import subprocess
	env = TEXT[TEXT.index("configure_runner_env()\n{"):TEXT.index("wait_for_docker()\n{")]
	(tmp_path / ".env").write_text("LANG=C.UTF-8\nRUNNER_TOOL_CACHE=/old\n", encoding="utf-8")
	script = f'RUNNER_DIR="{tmp_path}"; TOOL_CACHE_DIR=/opt/hostedtoolcache; RUNNER_USER="$(id -un)"\nchown() {{ :; }}\nchgrp() {{ :; }}\nchmod() {{ :; }}\n{env}\nconfigure_runner_env'
	subprocess.run(["bash", "-c", script], check=True)
	assert (tmp_path / ".env").read_text(encoding="utf-8") == (
		"LANG=C.UTF-8\nAGENT_TOOLSDIRECTORY=/opt/hostedtoolcache\nRUNNER_TOOL_CACHE=/opt/hostedtoolcache\n"
	)


def test_baked_python_series_are_the_routed_workflows_setup_python_versions() -> None:
	requested = set()
	for path in (REPO_ROOT / ".github" / "workflows").glob("*.yml"):
		text = path.read_text(encoding="utf-8")
		if "PIPELINE_RUNS_ON" in text:
			requested |= set(re.findall(r"python-version: *['\"]?(\d+\.\d+)", text))
	baked = set(re.search(r"^BAKE_PYTHON_SERIES=\(([^)]*)\)$", TEXT, re.M).group(1).split())
	assert requested and requested == baked, (requested, baked)
	prewarm = TEXT[TEXT.index("prewarm()\n{"):TEXT.index("bake()\n{")]
	assert 'prewarm_python "${series}"' in prewarm
	# The python-versions tarball ships setup.sh without the executable bit.
	assert "bash ./setup.sh" in TEXT
	fingerprint = TEXT[TEXT.index("bake_fingerprint()"):TEXT.index("is_baked()")]
	assert "BAKE_PYTHON_SERIES" in fingerprint and "TOOL_CACHE_DIR" in fingerprint


def test_self_check_runs_every_tool_cache_python_with_an_empty_environment() -> None:
	# coding-workflows#11377: jobs stayed green while `env -i python3` exited 127.
	check = TEXT[TEXT.index("check_toolcache_python()\n{"):TEXT.index("prewarm()\n{")]
	assert '"${TOOL_CACHE_DIR}"/Python/*/x64/bin/python3' in check
	assert "env -i PATH=" in check
	assert 'fail_boot "toolcache_python_broken_${version}"' in check
	self_check = TEXT[TEXT.index("self_check()\n{"):TEXT.index("main()\n{")]
	assert "check_toolcache_python" in self_check
	verify = _rebake_render().render(str(BOOT_SCRIPT), "verify")
	tail = verify[verify.rindex("# rebake.sh verify mode"):]
	assert 'fail_boot "python_missing_${series}"' in tail


def _env_gap():
	import importlib.util
	path = BOOT_SCRIPT.parent.parent / "env_gap_check.py"
	spec = importlib.util.spec_from_file_location("env_gap_check", path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def test_env_gap_markers_skip_echoed_script_and_env_lines() -> None:
	gap = _env_gap()
	log = "\n".join([
		"2026-12-16T08:27:58.6437241Z \x1b[36;1m  echo \"error while loading shared libraries\"\x1b[0m",
		"2026-12-16T08:27:36.9510920Z   SOME_FLAG: EACCES",
		"2026-12-16T08:42:26.2594333Z JUDGE_ISOLATION role=STALL_JUDGE issue=6706 outcome=deferred reason=unknown",
		"2026-12-16T08:42:27.0000000Z python3: error while loading shared libraries: libpython3.12.so.1.0",
	])
	found = gap.markers_in(log)
	assert set(found) == {"judge_isolation_deferred", "shared_library_missing"}
	assert found["shared_library_missing"].startswith("python3: error while loading")


def test_env_gap_markers_skip_pre_push_gate_report_lines() -> None:
	gap = _env_gap()
	log = "\n".join([
		"2026-12-17T13:19:47.8250766Z - `tests/test_fantasy_helpers.py`: `tests/test_fantasy_helpers.py::test_x` (merge-base: `ModuleNotFoundError: No module named 'fantasy_position_reclass'`)",
		"2026-12-17T13:20:00.0000000Z ModuleNotFoundError: No module named 'yaml'",
	])
	found = gap.markers_in(log)
	assert set(found) == {"module_not_found"}
	assert "yaml" in found["module_not_found"]
	assert gap.markers_in(log.splitlines()[0]) == {}


def test_env_gap_skips_errors_quoted_in_a_memory_write_result() -> None:
	gap = _env_gap()
	quoted = (
		'2026-12-25T06:41:55.1424811Z {"checkout_files": 1225, "did_push": true, "ok": true, "operation_result": '
		'{"record": {"details": "=== CONSENSUS FINDINGS === ModuleNotFoundError: No module named \'arb_recorder\'"}}}'
	)
	real = "2026-12-25T06:42:00.0000000Z ModuleNotFoundError: No module named 'yaml'"
	assert gap.markers_in(quoted) == {}
	found = gap.markers_in("\n".join([quoted, real]))
	assert set(found) == {"module_not_found"}
	assert "yaml" in found["module_not_found"]
	# Other JSON lines, such as a tool's own error output, still count.
	assert set(gap.markers_in('2026-12-25T06:42:00Z {"error": "cp: Permission denied"}')) == {"permission_denied"}


def test_env_gap_reports_only_droplet_only_markers() -> None:
	from datetime import datetime, timedelta, timezone
	gap = _env_gap()
	now = datetime.now(timezone.utc)
	stamp = lambda minutes: (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731

	def job(job_id, name, droplet, conclusion="success"):
		return {"id": job_id, "name": name, "labels": ["do-runner"] if droplet else ["ubuntu-latest"],
			"status": "completed", "conclusion": conclusion, "completed_at": stamp(5),
			"html_url": f"https://x/{job_id}", "runner_name": "r"}


	class Fake:
		calls = 0
		logs = {
			1: "2026-12-16T08:00:00Z JUDGE_ISOLATION role=X outcome=deferred\n2026-12-16T08:00:01Z cp: Permission denied",
			2: "2026-12-16T08:00:01Z cp: Permission denied",
			3: "2026-12-16T08:00:00Z bash: jq: command not found",
		}

		def get_json(self, path):
			if "/workflows/10/runs" in path:
				return {"workflow_runs": [{"id": 200}]}
			if "/workflows/11/runs" in path:
				return {"workflow_runs": []}
			if path.endswith("/runs/100/jobs?per_page=100"):
				return {"jobs": [job(1, "poll", True)]}
			if path.endswith("/runs/101/jobs?per_page=100"):
				return {"jobs": [job(3, "lint", True, "failure")]}
			if path.endswith("/runs/200/jobs?per_page=100"):
				return {"jobs": [job(2, "poll", False)]}
			if "/actions/runs?" in path:
				return {"workflow_runs": [
					{"id": 100, "workflow_id": 10, "name": "Poller", "updated_at": stamp(4)},
					{"id": 101, "workflow_id": 11, "name": "Lint", "updated_at": stamp(4)},
					{"id": 102, "workflow_id": 12, "name": "Old", "updated_at": stamp(500)},
				]}
			raise AssertionError(path)

		def job_log(self, repo, job_id):
			return self.logs[job_id]

	summary = gap.check(Fake(), ["o/r"], now - timedelta(minutes=70), 8)
	gaps = {(g["job"], g["marker"]) for g in summary["gaps"]}
	# Judge deferral only on the droplet; Permission denied also on hosted; the
	# lint job has no hosted history, so its marker counts as a gap.
	assert gaps == {("poll", "judge_isolation_deferred"), ("lint", "command_not_found")}
	assert {(s["job"], s["marker"]) for s in summary["shared"]} == {("poll", "permission_denied")}
	assert "Likely fix" in gap.telegram_text(summary)


def test_env_gap_window_scan_seeds_run_jobs_cache() -> None:
	# REUSE-001: a completed run's jobs listing read by the window scan is not
	# read again by the baseline lookup; in-progress runs and failed reads are.
	from datetime import datetime, timedelta, timezone
	gap = _env_gap()
	now = datetime.now(timezone.utc)
	stamp = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

	def job(job_id, name, droplet):
		return {"id": job_id, "name": name, "labels": ["do-runner"] if droplet else ["ubuntu-latest"],
			"status": "completed", "conclusion": "success", "completed_at": stamp,
			"html_url": f"https://x/{job_id}", "runner_name": "r"}

	class Fake:
		calls = 0
		logs = {
			1: "2026-12-16T08:00:00Z JUDGE_ISOLATION role=X outcome=deferred\n2026-12-16T08:00:01Z cp: Permission denied",
			2: "2026-12-16T08:00:01Z cp: Permission denied",
			3: "2026-12-16T08:00:00Z bash: jq: command not found",
		}

		def __init__(self):
			self.paths: list[str] = []

		def get_json(self, path):
			self.paths.append(path)
			if "/workflows/10/runs" in path:
				return {"workflow_runs": [{"id": 100}, {"id": 102}]}
			if "/workflows/11/runs" in path:
				return {"workflow_runs": [{"id": 101}]}
			if path.endswith("/runs/100/jobs?per_page=100"):
				return {"jobs": [job(1, "poll", True)]}
			if path.endswith("/runs/101/jobs?per_page=100"):
				return {"jobs": [job(3, "lint", True)]}
			if path.endswith("/runs/102/jobs?per_page=100"):
				if self.paths.count(path) == 1:
					raise OSError("jobs listing down")
				return {"jobs": [job(2, "poll", False)]}
			if "/actions/runs?" in path:
				return {"workflow_runs": [
					{"id": 100, "workflow_id": 10, "name": "Poller", "status": "completed", "updated_at": stamp},
					{"id": 101, "workflow_id": 11, "name": "Lint", "status": "in_progress", "updated_at": stamp},
					{"id": 102, "workflow_id": 12, "name": "Other", "status": "completed", "updated_at": stamp},
				]}
			raise AssertionError(path)

		def job_log(self, repo, job_id):
			return self.logs[job_id]

	def reads(fake, run_id):
		return fake.paths.count(f"/repos/o/r/actions/runs/{run_id}/jobs?per_page=100")

	fake = Fake()
	summary = gap.check(fake, ["o/r"], now - timedelta(minutes=70), 8)
	assert reads(fake, 100) == 1  # completed: the baseline lookup reused the window read
	assert reads(fake, 101) == 2  # in progress: read again
	assert reads(fake, 102) == 2  # failed read: never cached, read again
	assert {(g["job"], g["marker"]) for g in summary["gaps"]} == {("poll", "judge_isolation_deferred"), ("lint", "command_not_found")}
	assert {(s["job"], s["marker"]) for s in summary["shared"]} == {("poll", "permission_denied")}
	assert summary["shared"][0]["hosted_job"] == "https://x/2"
	assert any("run 102: jobs list failed" in e for e in summary["errors"])

	fake, cache, errors = Fake(), {}, []
	gap.recent_droplet_jobs(fake, "o/r", now - timedelta(minutes=70), 8, errors, run_jobs_cache=cache)
	assert set(cache) == {("o/r", 100)} and len(errors) == 1
	# Without a cache the window scan behaves as before.
	fake, errors = Fake(), []
	assert {j["id"] for j in gap.recent_droplet_jobs(fake, "o/r", now - timedelta(minutes=70), 8, errors)} == {1, 3}
	assert len(errors) == 1


def test_env_gap_failure_classification(monkeypatch, capsys) -> None:
	# Pins main()'s gate; merge resolution b33f48f once dropped the quiet-hour clause.
	gap = _env_gap()
	monkeypatch.setenv("GH_TOKEN", "t")
	base = {"since": "x", "api_calls": 0, "gaps": [], "shared": [], "repos_failed": 0}
	cases = [  # (jobs_scanned, repos_listed, jobs_found, errors, repos_failed) -> (rc, outcome)
		((0, 1, 0, ["r run 1: jobs list failed"], 0), (0, "partial")),  # quiet hour
		((3, 2, 3, ["r: list failed"], 1), (1, "error")),  # a repository not checked
		((0, 0, 0, ["r: list failed"], 0), (1, "error")),  # nothing listed
		((0, 1, 2, ["r job 1: log failed"], 0), (1, "error")),  # logs unreadable
		((2, 1, 2, [], 0), (0, "clean")),
	]
	for (scanned, listed, found, errors, failed), (rc, outcome) in cases:
		summary = dict(base, jobs_scanned=scanned, repos_listed=listed, jobs_found=found, errors=errors, repos_failed=failed)
		monkeypatch.setattr(gap, "check", lambda *a, s=summary: s)
		assert gap.main(["--repos", "o/r"]) == rc
		assert f"outcome={outcome} " in capsys.readouterr().out


def test_env_gap_repository_with_every_run_unread_fails() -> None:
	from datetime import datetime, timedelta, timezone
	gap = _env_gap()
	now = datetime.now(timezone.utc)

	class Fake:
		calls = 0

		def get_json(self, path):
			if "/actions/runs?" in path:
				return {"workflow_runs": [{"id": 1, "workflow_id": 9, "updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}]}
			raise OSError("boom")

	summary = gap.check(Fake(), ["o/r"], now - timedelta(minutes=70), 8)
	assert summary["repos_failed"] == 1 and any("jobs list failed" in e for e in summary["errors"])
	assert summary["repos_failed_names"] == ["o/r"] and summary["logs_failed"] == []


def test_env_gap_gaps_with_failed_listing_alert_names_repo(monkeypatch, tmp_path) -> None:
	# #11433: gaps plus a failed listing raised TypeError in telegram_text and exited 1.
	import json
	from datetime import datetime, timedelta, timezone
	gap = _env_gap()
	now = datetime.now(timezone.utc)
	stamp = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

	class Fake:
		calls = 0

		def get_json(self, path):
			if path.startswith("/repos/o/bad/"):
				raise OSError("listing down")
			if "/workflows/11/runs" in path:
				return {"workflow_runs": []}
			if path.endswith("/runs/100/jobs?per_page=100"):
				return {"jobs": [{"id": 3, "name": "lint", "labels": ["do-runner"], "status": "completed", "conclusion": "failure",
					"completed_at": stamp, "html_url": "https://x/3", "runner_name": "r"}]}
			if "/actions/runs?" in path:
				return {"workflow_runs": [{"id": 100, "workflow_id": 11, "name": "Lint", "updated_at": stamp}]}
			raise AssertionError(path)

		def job_log(self, repo, job_id):
			return "2026-12-16T08:00:00Z bash: jq: command not found"

	monkeypatch.setenv("GH_TOKEN", "t")
	monkeypatch.setattr(gap, "Client", lambda token: Fake())
	out, tg = tmp_path / "summary.json", tmp_path / "tg.txt"
	assert gap.main(["--repos", "o/bad,o/r", "--output", str(out), "--telegram-output", str(tg)]) == 2
	text = tg.read_text(encoding="utf-8")
	assert "o/r / Lint / lint: command_not_found" in text
	assert "Not scanned (listing failed): o/bad" in text.splitlines()
	summary = json.loads(out.read_text(encoding="utf-8"))
	assert summary["repos_failed"] == 1 and summary["repos_failed_names"] == ["o/bad"] and summary["logs_failed"] == []


def test_env_gap_telegram_text_lists_failed_repos_and_logs() -> None:
	gap = _env_gap()
	entry = {"repo": "o/r", "workflow": "W", "job": "j", "marker": "eacces", "line": "EACCES", "droplet_job": "https://x/1", "hosted_job": None}
	text = gap.telegram_text({"gaps": [entry], "repos_failed": 1, "repos_failed_names": ["o/bad"], "logs_failed": ["o/r job 7"]})
	assert "Not scanned (listing failed): o/bad" in text
	assert "Not scanned (log read failed): o/r job 7" in text
	# A summary with only the count (no names) must not join an int.
	assert "Not scanned (listing failed): 2 repository(ies)" in gap.telegram_text({"gaps": [entry], "repos_failed": 2})


def test_env_gap_check_declares_each_accumulator_once() -> None:
	import inspect
	source = inspect.getsource(_env_gap().check)
	assert len(re.findall(r"^\tbaseline_cache\b.*=", source, re.M)) == 1
	assert len(re.findall(r"^\trepos_failed\b[^_].*=", source, re.M)) == 1


def test_env_gap_workflow_runs_hourly_and_alerts() -> None:
	workflow = (REPO_ROOT / ".github" / "workflows" / "runner-env-gap-check.yml").read_text(encoding="utf-8")
	assert "cron: '41 * * * *'" in workflow
	assert "python3 tools/runner_scaler/env_gap_check.py" in workflow
	assert "secrets.GH_PAT" in workflow and "tg_send_msg" in workflow
	# Default-branch checkout: a dispatch on another branch must not run its scan with GH_PAT.
	assert "ref: ${{ github.event.repository.default_branch || github.ref_name }}" in workflow


KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyOnlyForTests0123456789abcdefABCD"


def test_rebake_renders_the_repository_preload_into_bake_and_verify_only() -> None:
	render = _rebake_render()
	env = {"REBAKE_REPOS": "o/a,o/b.io", "REBAKE_SSH_KEY": KEY + " runner-bake"}
	bake = render.render(str(BOOT_SCRIPT), "bake", env)
	assert "BAKE_REPOS=(o/a o/b.io)\nBAKE_SSH_KEY='" + KEY + "'\nmain \"$@\"" in bake
	verify = render.render(str(BOOT_SCRIPT), "verify", env)
	assert "BAKE_REPOS=(o/a o/b.io)" in verify and "BAKE_SSH_KEY='" in verify
	# verify puts the key in authorized_keys2 only, so bake_key_left still
	# checks the snapshot's authorized_keys.
	assert "/root/.ssh/authorized_keys2" in verify and "> /root/.ssh/authorized_keys\n" not in verify.split("# rebake.sh verify mode", 1)[1]
	assert "BAKE_REPOS=(o/" not in render.render(str(BOOT_SCRIPT), "fingerprint", env)
	assert "BAKE_REPOS=(o/" not in render.render(str(BOOT_SCRIPT), "bake", {})
	for bad in ({"REBAKE_REPOS": "o/a;rm -rf /", "REBAKE_SSH_KEY": KEY}, {"REBAKE_REPOS": "o/a", "REBAKE_SSH_KEY": "ssh-rsa AAAA"}):
		with pytest.raises(SystemExit):
			render.render(str(BOOT_SCRIPT), "bake", bad)
	import subprocess
	for mode in ("bake", "verify"):
		subprocess.run(["bash", "-n"], input=render.render(str(BOOT_SCRIPT), mode, env), text=True, check=True)
	tail = verify[verify.rindex("# rebake.sh verify mode"):]
	# The baked image ships each clone, and neither the key nor the inbox.
	assert 'config --get remote.origin.url' in tail and '"https://github.com/${repo}"' in tail
	assert "fail_boot bake_key_left" in tail and "fail_boot repo_inbox_left" in tail


def test_bake_preloads_repositories_where_actions_checkout_reuses_them() -> None:
	preload = TEXT[TEXT.index("preload_repos()\n{"):TEXT.index("bake()\n{")]
	# The runner's workspace path for a repository, and the exact origin URL
	# actions/checkout compares before reusing a clone.
	assert 'dir="${WORK_DIR}/${name}/${name}"' in preload
	assert 'WORK_DIR="${RUNNER_DIR}/_work"' in TEXT
	assert 'remote set-url origin "https://github.com/${repo}"' in preload
	assert 'runuser -u "${RUNNER_USER}" -- git clone' in preload
	assert preload.rstrip().endswith("close_repo_inbox\n}")
	close = TEXT[TEXT.index("close_repo_inbox()\n{"):TEXT.index("preload_repos()\n{")]
	assert "rm -f /root/.ssh/authorized_keys" in close and "chage -d 0 root" in close
	bake = TEXT[TEXT.index("bake()\n{"):TEXT.index("self_check()\n{")]
	assert bake.index("open_repo_inbox") < bake.index("retry prewarm") < bake.index("preload_repos") < bake.index("self_check") < bake.index("bake_fingerprint >")


def test_rebake_sends_repositories_without_the_token_leaving_the_machine() -> None:
	text = (BOOT_SCRIPT.parent / "rebake.sh").read_text(encoding="utf-8")
	send = text[text.index("send_repos()\n{"):text.index("delete_droplet()\n{")]
	assert "GIT_CONFIG_VALUE_0=" in send and "x-access-token" in send
	assert "@github.com" not in send  # never a token in a URL
	assert "bundle create" in send and "scp" in send and "touch /root/bake-repos/.done" in send
	assert "GH_TOKEN" not in text[text.index('create_droplet "${snapshot_name}"'):]
	assert text.index("send_repos \"${droplet}\"") < text.index('wait_powered_off "${droplet}" "${BAKE_TIMEOUT_SECONDS}"')
	assert 'MAX_AGE_HOURS="${REBAKE_MAX_AGE_HOURS:-20}"' in text
	workflow = (REPO_ROOT / ".github" / "workflows" / "runner-image-rebake.yml").read_text(encoding="utf-8")
	assert "GH_TOKEN: ${{ secrets.GH_PAT }}" in workflow
	assert "REBAKE_MAX_AGE_HOURS: ${{ vars.REBAKE_MAX_AGE_HOURS || '20' }}" in workflow


def test_droplet_keeps_only_its_own_repositorys_preloaded_clone(tmp_path) -> None:
	import base64
	import json
	import subprocess
	main = TEXT[TEXT.index("main()\n{"):]
	# After the self-check, before the runner starts, and fatal on failure.
	assert main.index('console "outcome=self_check_passed"') < main.index("prune_preloaded_repos || fail_boot preload_prune_failed") < main.index("./run.sh")
	funcs = TEXT[TEXT.index("jit_repo()\n{"):TEXT.index("main()\n{")]
	work = tmp_path / "_work"
	runner = base64.b64encode(b'\xef\xbb\xbf{"gitHubUrl": "https://github.com/o/b.io", "agentName": "x"}').decode()
	jit = base64.b64encode(json.dumps({".runner": runner, ".credentials": "eA=="}).encode()).decode()

	def prepare() -> None:
		for name in ("a", "b.io"):
			(work / name / name / ".git").mkdir(parents=True, exist_ok=True)
			(work / name / name / ".git" / "config").write_text(f'[remote "origin"]\n\turl = https://github.com/o/{name}\n', encoding="utf-8")
		(work / ".hidden").mkdir(exist_ok=True)

	def prune(jit_config: str) -> list[str]:
		script = f'console() {{ :; }}\nWORK_DIR="{work}"\nJIT_CONFIG="{jit_config}"\n{funcs}\nprune_preloaded_repos'
		subprocess.run(["bash", "-c", script], check=True)
		return sorted(path.name for path in work.iterdir())

	prepare()
	assert prune(jit) == ["b.io"]
	prepare()
	assert prune("not-a-jit-config") == []


def _boot_main_script(tmp_path: Path, baked: bool, create_cache: bool, rootless: bool = True) -> tuple[str, Path, Path]:
	"""Run runner-boot.sh's real create_runner_user, configure_runner_env,
	self_check and main under stubs (#11412): every boot path must leave a
	runner-writable tool cache before run.sh, or fail the boot.

	The docker compose and rootless checks are stubbed so the result does not
	depend on the host image (#11481): `docker` is a shell function, and
	`dockerd-rootless.sh` is an executable in a stub directory first on PATH
	(left out when rootless is False, so the boot guard can be seen firing)."""
	stub_bin = tmp_path / "stub-bin"
	stub_bin.mkdir(parents=True, exist_ok=True)
	if rootless:
		rootless_stub = stub_bin / "dockerd-rootless.sh"
		rootless_stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
		rootless_stub.chmod(0o755)
	funcs = (
		TEXT[TEXT.index("create_runner_user()\n{"):TEXT.index("wait_for_docker()\n{")]
		+ TEXT[TEXT.index("self_check()\n{"):TEXT.index("jit_repo()\n{")]
		+ TEXT[TEXT.index("main()\n{"):TEXT.rindex('main "$@"')]
	)
	root = tmp_path / "root"
	for sub in ("etc/sudoers.d", "usr/local"):
		(root / sub).mkdir(parents=True)
	funcs = funcs.replace("/etc/sudoers.d/", f"{root}/etc/sudoers.d/").replace("/usr/local/", f"{root}/usr/local/")
	funcs = funcs.replace("/tmp/runner-exit-diag.log", f"{tmp_path}/runner-exit-diag.log")
	runner_dir = tmp_path / "runner"
	runner_dir.mkdir()
	cache = tmp_path / "hostedtoolcache"
	log = tmp_path / "boot.log"
	run_sh = runner_dir / "run.sh"
	run_sh.write_text(f'#!/usr/bin/env bash\nif [ -d "{cache}" ] && [ -w "{cache}" ]; then echo "RUN cache_writable=1" >> "{log}"; else echo "RUN cache_writable=0" >> "{log}"; fi\n', encoding="utf-8")
	run_sh.chmod(0o755)
	stubs = "\n".join([
		f'export PATH="{stub_bin}:$PATH"',
		f'RUNNER_USER="$(id -un)"; RUNNER_DIR="{runner_dir}"; TOOL_CACHE_DIR="{cache}"',
		f'SELF_CHECK_COMMANDS=(); MIN_FREE_DISK_GB=0; JIT_CONFIG="{"A" * 120}"; RUN_LOG="{tmp_path}/run.log"; BOOT_LOG="{log}"',
		f'CREATE_CACHE={1 if create_cache else 0}; BAKED={1 if baked else 0}',
		"for stub in add_swap console boot_report job_resources_report shutdown poweroff sync systemctl useradd usermod chown chgrp chmod prune_preloaded_repos check_toolcache_python wait_for_docker gh python3 bake_fingerprint id docker; do eval \"${stub}() { return 0; }\"; done",
		"df() { printf 'Avail\\n50G\\n'; }",
		# Never the host's git: configure_git_transport runs `git config --system`,
		# which would write the host's /etc/gitconfig.
		'git() { echo "GIT $*" >> "${BOOT_LOG}"; [ "${GIT_CONFIG_FAILS:-0}" = 0 ]; }',
		'retry() { "$@"; }',
		'hold_background_updates() { echo "INSTALL hold_background_updates" >> "${BOOT_LOG}"; }',
		'install_packages() { echo "INSTALL packages" >> "${BOOT_LOG}"; }',
		'install_gh() { echo "INSTALL gh" >> "${BOOT_LOG}"; }',
		# main's fresh-boot path also runs `retry install_docker` (#11481).
		'install_docker() { echo "INSTALL docker" >> "${BOOT_LOG}"; }',
		'install_runner() { echo "INSTALL runner" >> "${BOOT_LOG}"; }',
		'is_baked() { [ "${BAKED}" = 1 ]; }',
		'fail_boot() { echo "FAIL $1" >> "${BOOT_LOG}"; exit 1; }',
		# run.sh goes through bash so a noexec tmp_path (the offline pre-push
		# container mounts /tmp noexec) still runs it.
		r'runuser() { shift 3; [ "$1" = bash ] && [ "$2" = -c ] && set -- bash -c "${3/.\/run.sh/bash .\/run.sh}" "${@:4}"; "$@"; }',
		'install() { [ "${CREATE_CACHE}" = 1 ] && command mkdir -p "${@: -1}"; return 0; }',
	])
	# funcs carries the real add_swap (between create_runner_user and
	# wait_for_docker), so stub it after them: never touch the host's swap.
	return f"{stubs}\n{funcs}\nadd_swap() {{ return 0; }}\nmain\n", log, cache


def _run_boot_main(tmp_path: Path, baked: bool, create_cache: bool, rootless: bool = True, path: str | None = None):
	import subprocess
	# Without an explicit PATH a host dockerd-rootless.sh would hide the guard (#11481).
	assert rootless or path is not None, "rootless=False needs an explicit PATH"
	script, log, cache = _boot_main_script(tmp_path, baked, create_cache, rootless=rootless)
	if path is None:
		result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
	else:
		bash = shutil.which("bash")
		assert bash is not None
		result = subprocess.run([bash, "-c", script], capture_output=True, text=True, check=False, env={**os.environ, "PATH": path})
	lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
	return result, lines, cache


def test_baked_snapshot_boot_creates_tool_cache_before_the_runner_starts(tmp_path) -> None:
	for baked in (True, False):
		case = tmp_path / ("baked" if baked else "fresh")
		case.mkdir()
		result, lines, cache = _run_boot_main(case, baked=baked, create_cache=True)
		assert result.returncode == 0, (baked, result.stderr, lines)
		assert not [line for line in lines if line.startswith("FAIL")], lines
		assert any(line.startswith("INSTALL") for line in lines) is (not baked), lines
		assert cache.is_dir() and os.access(cache, os.W_OK)
		env = (case / "runner" / ".env").read_text(encoding="utf-8").splitlines()
		assert f"RUNNER_TOOL_CACHE={cache}" in env and f"AGENT_TOOLSDIRECTORY={cache}" in env
		# run.sh saw the cache already in place and writable.
		assert lines[-1] == "RUN cache_writable=1", lines


def test_every_boot_sets_git_to_http1_and_goes_on_when_that_fails(tmp_path, monkeypatch) -> None:
	# GitHub cut the HTTP/2 stream of a review checkout's blob download on 3
	# droplets (2026-12-20 to 2026-12-26). Baked droplets need it too, so it is
	# set at boot, before the runner starts, and never fails the boot.
	for fails in ("0", "1"):
		monkeypatch.setenv("GIT_CONFIG_FAILS", fails)
		for baked in (True, False):
			case = tmp_path / f"{'baked' if baked else 'fresh'}-{fails}"
			case.mkdir()
			result, lines, _cache = _run_boot_main(case, baked=baked, create_cache=True)
			assert result.returncode == 0, (baked, fails, result.stderr, lines)
			assert lines.count("GIT config --system http.version HTTP/1.1") == 1, lines
			# Far above the 1 byte/s of the server's keepalives, which kept a limit of 1 from firing.
			assert lines.count("GIT config --system http.lowSpeedLimit 1000") == 1, lines
			# Above the longest normal whole-history fetch (about 10 min).
			assert lines.count("GIT config --system http.lowSpeedTime 900") == (0 if fails == "1" else 1), lines
			assert lines[-1] == "RUN cache_writable=1", lines
	# The harness above runs without errexit; the boot script runs under
	# `set -euo pipefail`, so check the failed write is tolerated there too.
	func = TEXT[TEXT.index("configure_git_transport()\n{"):TEXT.index("add_swap()\n{")]
	strict = f'set -euo pipefail\nconsole() {{ echo "CONSOLE $*"; }}\ngit() {{ return 1; }}\n{func}\nconfigure_git_transport\necho AFTER\n'
	result = subprocess.run(["bash", "-c", strict], capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	assert result.stdout.splitlines() == ["CONSOLE outcome=git_transport_default", "CONSOLE outcome=git_stall_timeout_default", "AFTER"], result.stdout


def test_swap_is_added_only_on_8gb_droplets_without_swap(tmp_path: Path) -> None:
	func = TEXT[TEXT.index("add_swap()\n{"):TEXT.index("stalled_git_fetches()\n{")]
	stubs = 'console() { echo "CONSOLE $*"; }\nfallocate() { echo "FALLOCATE $*"; : > "$3"; }\nmkswap() { [ "${MKSWAP_FAILS}" = 0 ]; }\nswapon() { echo "SWAPON"; }\nsysctl() { return 1; }'
	script = f'set -euo pipefail\n{stubs}\n{func}\nadd_swap "$1" "$2" || console "outcome=swap_missing"\necho AFTER\n'
	added = ["SWAPON", "CONSOLE outcome=swap_added size_mb=8192", "AFTER"]
	# MemTotal in MB, SwapTotal in MB, mkswap fails -> the lines after fallocate's.
	for total, swap, fails, expected in ((7935, 0, 0, added), (3915, 0, 0, None), (15986, 0, 0, None), (7935, 4096, 0, None), (7935, 0, 1, ["CONSOLE outcome=swap_missing", "AFTER"])):
		meminfo, swapfile = tmp_path / "meminfo", tmp_path / "swapfile"
		swapfile.unlink(missing_ok=True)
		meminfo.write_text(f"MemTotal: {total * 1024} kB\nSwapTotal: {swap * 1024} kB\n", encoding="utf-8")
		result = subprocess.run(["bash", "-c", script, "t", str(meminfo), str(swapfile)], capture_output=True, text=True, check=False, env={**os.environ, "MKSWAP_FAILS": str(fails)})
		assert result.returncode == 0, result.stderr
		lines = result.stdout.splitlines()
		assert lines == (["AFTER"] if expected is None else [f"FALLOCATE -l 8G {swapfile}", *expected]), (total, swap, fails, lines)
		assert swapfile.exists() == (expected is added)
	main = TEXT[TEXT.index("main()\n{"):]
	assert main.index("bake\n") < main.index("add_swap ||") < main.index("run.sh --jitconfig")


def _stall_proc(root: Path, pid: int, ppid: int, comm: str, args: list[str], cpu: int, start: int = 7) -> None:
	entry = root / str(pid)
	entry.mkdir(parents=True, exist_ok=True)
	(entry / "stat").write_text(f"{pid} ({comm}) S {ppid} " + "0 " * 9 + f"{cpu} 0 " + "0 " * 6 + f"{start} 0\n", encoding="utf-8")
	(entry / "cmdline").write_text("\0".join(args) + "\0", encoding="utf-8")


def _stall_pass(tmp_path: Path, samples: int = 3, quick: int = 0) -> list[str]:
	func = TEXT[TEXT.index("stalled_git_fetches()\n{"):TEXT.index("watch_git_stalls()\n{")]
	extra = f' "$1/../ss" {quick}' if quick else ""
	# The fake /proc files belong to this uid. `id` is stubbed because a
	# container uid may have no passwd entry, so `id -un` / `id -u <name>` fail.
	script = f'set -euo pipefail\nid() {{ echo {os.getuid()}; }}\nRUNNER_USER="runner"\n{func}\nstalled_git_fetches "$1" "$2" {samples}{extra}\n'
	result = subprocess.run(["bash", "-c", script, "t", str(tmp_path / "proc"), str(tmp_path / "state.json")], capture_output=True, text=True, check=False)
	assert result.returncode == 0, result.stderr
	return result.stdout.split()


def _stall_tree(tmp_path: Path, command: list[str], cpu: int = 5) -> Path:
	proc = tmp_path / "proc"
	_stall_proc(proc, 10, 1, "git", ["git", "-c", "protocol.version=2", *command], cpu)
	_stall_proc(proc, 11, 10, "git", ["/usr/lib/git-core/git", "remote-https", "origin", "https://x"], 0)
	_stall_proc(proc, 12, 11, "git-remote-http", ["/usr/lib/git-core/git-remote-https", "origin", "https://x"], 3)
	return proc


def test_an_idle_git_fetch_is_listed_only_after_all_its_samples(tmp_path) -> None:
	_stall_tree(tmp_path, ["fetch", "--no-tags", "origin"])
	assert [_stall_pass(tmp_path) for _ in range(4)] == [[], [], [], ["12"]]


def test_a_listed_helper_is_not_listed_again_on_the_next_pass(tmp_path) -> None:
	# A helper that outlives SIGTERM is reported once per idle window, not every pass.
	_stall_tree(tmp_path, ["fetch", "origin"])
	assert [_stall_pass(tmp_path) for _ in range(8)] == [[], [], [], ["12"], [], [], ["12"], []]


def test_a_slow_download_that_keeps_reading_is_never_listed(tmp_path) -> None:
	# Little CPU, but the helper passes over 100 kB a pass on to git: http.lowSpeedLimit
	# lets it run. curl's recv() leaves rchar flat; the pipe write to git counts in wchar.
	proc = _stall_tree(tmp_path, ["fetch", "origin"])
	for read in range(6):
		(proc / "12" / "io").write_text(f"rchar: 4096\nwchar: {read * 120000}\n", encoding="utf-8")
		assert _stall_pass(tmp_path) == []


def test_a_helper_whose_pipe_counters_stay_flat_is_listed(tmp_path) -> None:
	proc = _stall_tree(tmp_path, ["fetch", "origin"])
	(proc / "12" / "io").write_text("rchar: 4096\nwchar: 2000\n", encoding="utf-8")
	assert [_stall_pass(tmp_path) for _ in range(4)] == [[], [], [], ["12"]]


def _stall_sockets(tmp_path: Path, received: int | None) -> None:
	text = "State Recv-Q Send-Q Local Address:Port Peer Address:Port Process\n"
	text += 'ESTAB 0 0 10.0.0.2:22 10.0.0.9:5000 users:(("sshd",pid=99,fd=4))\n\t cubic rto:204 bytes_sent:9 bytes_received:777 segs_out:5\n'
	text += 'ESTAB 0 0 10.0.0.2:41000 140.82.112.4:443 users:(("git-remote-http",pid=12,fd=5))\n\t cubic rto:204 bytes_sent:517'
	text += f" bytes_received:{received} segs_out:5\n" if received else " segs_out:5\n"
	(tmp_path / "ss").write_text(text, encoding="utf-8")


def test_a_fetch_that_receives_nothing_is_listed_after_the_quick_samples(tmp_path) -> None:
	proc = _stall_tree(tmp_path, ["fetch", "origin"])
	(proc / "12" / "io").write_text("rchar: 300000\nwchar: 200\n", encoding="utf-8")
	_stall_sockets(tmp_path, None)
	assert [_stall_pass(tmp_path, 16, 2) for _ in range(4)] == [[], [], ["12"], []]


def test_a_silent_fetch_that_outlives_sigterm_is_listed_again_only_after_all_samples(tmp_path) -> None:
	proc = _stall_tree(tmp_path, ["fetch", "origin"])
	(proc / "12" / "io").write_text("rchar: 300000\nwchar: 200\n", encoding="utf-8")
	_stall_sockets(tmp_path, None)
	listed = [index for index in range(20) if _stall_pass(tmp_path, 16, 2) == ["12"]]
	assert listed == [2, 18]


def test_a_fetch_whose_server_sends_keepalives_waits_for_all_samples(tmp_path) -> None:
	proc = _stall_tree(tmp_path, ["fetch", "origin"])
	(proc / "12" / "io").write_text("rchar: 300000\nwchar: 200\n", encoding="utf-8")
	for number in range(8):
		_stall_sockets(tmp_path, 4000 + number * 60)
		assert _stall_pass(tmp_path, 16, 2) == []


def test_the_quick_samples_need_socket_data_and_an_unstarted_download(tmp_path) -> None:
	proc = _stall_tree(tmp_path, ["fetch", "origin"])
	(proc / "12" / "io").write_text("rchar: 300000\nwchar: 200\n", encoding="utf-8")
	(tmp_path / "ss").write_text("", encoding="utf-8")  # ss failed
	assert [_stall_pass(tmp_path, 16, 2) for _ in range(5)] == [[]] * 5
	# It has already passed a pack on to git: only the long check applies.
	(proc / "12" / "io").write_text("rchar: 300000\nwchar: 5000000\n", encoding="utf-8")
	_stall_sockets(tmp_path, 5000000)
	assert [_stall_pass(tmp_path, 16, 2) for _ in range(6)] == [[]] * 6


def test_a_fetch_whose_socket_ss_does_not_list_waits_for_all_samples(tmp_path) -> None:
	# Valid ss output without the helper (its socket is in another network namespace).
	proc = _stall_tree(tmp_path, ["fetch", "origin"])
	(proc / "12" / "io").write_text("rchar: 300000\nwchar: 200\n", encoding="utf-8")
	_stall_sockets(tmp_path, None)
	text = (tmp_path / "ss").read_text(encoding="utf-8")
	(tmp_path / "ss").write_text(text[:text.index("ESTAB 0 0 10.0.0.2:41000")], encoding="utf-8")
	assert [_stall_pass(tmp_path, 16, 2) for _ in range(6)] == [[]] * 6


def test_a_fetch_that_uses_cpu_or_is_new_starts_its_idle_count_again(tmp_path) -> None:
	proc = _stall_tree(tmp_path, ["fetch", "origin"])
	for cpu in (200, 400, 600, 800, 1000):
		# index-pack after the download: the helper is idle, git is not.
		_stall_proc(proc, 13, 10, "git", ["git", "index-pack", "--stdin"], cpu)
		assert _stall_pass(tmp_path) == []
	_stall_pass(tmp_path)
	_stall_pass(tmp_path)
	_stall_proc(proc, 12, 11, "git-remote-http", ["git-remote-https", "origin", "https://x"], 3, start=99)
	assert _stall_pass(tmp_path) == []


def test_the_idle_helper_of_a_git_push_is_never_listed(tmp_path) -> None:
	# It waits while a pre-push hook runs, for as long as that takes.
	_stall_tree(tmp_path, ["push", "origin", "HEAD:refs/heads/x"])
	assert [_stall_pass(tmp_path) for _ in range(6)] == [[]] * 6


def test_the_git_stall_watch_runs_during_the_job_and_stops_with_it() -> None:
	main = TEXT[TEXT.index("main()\n{"):]
	start = main.index("watch_git_stalls > /dev/null 2>&1 &")
	assert start < main.index("./run.sh --jitconfig") < main.index('pkill -P "${git_watch}"') < main.index('boot_report runner_exited "runner_exit_${rc}"')
	watch = TEXT[TEXT.index("watch_git_stalls()\n{"):TEXT.index("wait_for_docker()\n{")]
	assert "stalled_git_fetches /proc /tmp/git-stall.json 8 /tmp/git-stall.ss 2" in watch and "sleep 60" in watch
	assert watch.index("ss -tnpi > /tmp/git-stall.ss") < watch.index("stalled_git_fetches /proc")
	# A hung ss is stopped, and a failed capture never ends the watch under errexit.
	capture = next(item for item in watch.splitlines() if "ss -tnpi > /tmp/git-stall.ss" in item)
	assert "timeout 20 ss -tnpi > /tmp/git-stall.ss" in capture and capture.rstrip().endswith("2> /dev/null || true")
	assert watch.index("/tmp/git-stall.log") < watch.index("kill -TERM") < watch.index("boot_report runner_exited git_stall")
	# A failing pass is logged once and never ends the loop.
	assert 'console "outcome=git_stall_watch_failed"' in watch and not re.search(r"\b(exit|break|return)\b", watch)


def test_the_git_stall_snapshot_masks_tokens_before_the_cut() -> None:
	watch = TEXT[TEXT.index("watch_git_stalls()\n{"):TEXT.index("wait_for_docker()\n{")]
	line = next(item for item in watch.splitlines() if "ps -u" in item)
	expr = line[line.index("sed -E '") + len("sed -E '"):]
	expr = expr[:expr.index("'")]
	assert line.index("sed -E") < line.index("cut -c1-120")
	sample = "12 11 600 00:00:00 S /usr/lib/git-core/git-remote-https origin https://x-access-token:ghs_abc@github.com/o/r -c http.extraheader=AUTHORIZATION: basic " + "Q" * 40 + "\n"
	result = subprocess.run(["sed", "-E", expr], input=sample, capture_output=True, text=True, check=True)
	assert "ghs_abc" not in result.stdout and "Q" * 32 not in result.stdout, result.stdout
	assert "https://<redacted>@github.com/o/r" in result.stdout, result.stdout


def test_baked_snapshot_boot_fails_without_a_writable_tool_cache(tmp_path) -> None:
	result, lines, cache = _run_boot_main(tmp_path, baked=True, create_cache=False)
	assert result.returncode != 0
	assert "FAIL tool_cache_unwritable" in lines, (lines, result.stderr)
	assert not [line for line in lines if line.startswith("RUN")], lines
	assert not cache.exists()
	bake = TEXT[TEXT.index("bake()\n{"):TEXT.index("self_check()\n{")]
	assert bake.index("\tself_check\n") < bake.index('bake_fingerprint > "${BAKE_MARKER}"')


def _host_tool_path(tmp_path: Path) -> str:
	"""A PATH holding only the host tools the boot harness runs, and no docker
	binaries, so a test sees the harness ignore the host's docker install (#11481)."""
	host_bin = tmp_path / "host-bin"
	host_bin.mkdir()
	for tool in ("bash", "id", "mkdir", "grep", "mv", "tail", "tr", "ls", "head", "rm"):
		found = shutil.which(tool)
		assert found is not None, tool
		(host_bin / tool).symlink_to(found)
	return str(host_bin)


def test_boot_harness_does_not_read_the_host_docker_install(tmp_path) -> None:
	# Nightly run 50208364522: ubuntu-latest 20261214.36.1 has no
	# dockerd-rootless.sh, and the harness failed `docker_rootless_missing`.
	for baked in (True, False):
		case = tmp_path / ("baked" if baked else "fresh")
		case.mkdir()
		result, lines, _cache = _run_boot_main(case, baked=baked, create_cache=True, path=_host_tool_path(case))
		assert "command not found" not in result.stderr, result.stderr
		assert result.returncode == 0, (baked, result.stderr, lines)
		assert not [line for line in lines if line.startswith("FAIL")], lines
		assert lines[-1] == "RUN cache_writable=1", lines


def test_boot_self_check_still_fails_without_rootless_docker(tmp_path) -> None:
	result, lines, _cache = _run_boot_main(tmp_path, baked=True, create_cache=True, rootless=False, path=_host_tool_path(tmp_path))
	assert result.returncode != 0
	assert "FAIL docker_rootless_missing" in lines, (lines, result.stderr)
	assert not [line for line in lines if line.startswith("RUN")], lines


def test_runner_user_can_recreate_a_deleted_tool_cache() -> None:
	# review_autofix's free-disk-space step deletes AGENT_TOOLSDIRECTORY with
	# sudo; on droplets setup-node then failed `EACCES: mkdir /opt/hostedtoolcache`.
	# In create_runner_user, which the bake and its verify also run before
	# self_check (in configure_runner_env the rebake's verify failed).
	user = TEXT[TEXT.index("create_runner_user()\n{"):TEXT.index("configure_runner_env()\n{")]
	assert 'chgrp "${RUNNER_USER}" "${TOOL_CACHE_DIR%/*}" && chmod 1775 "${TOOL_CACHE_DIR%/*}" || return 1' in user
	env = TEXT[TEXT.index("configure_runner_env()\n{"):TEXT.index("wait_for_docker()\n{")]
	assert "chmod 1775" not in env
	check = TEXT[TEXT.index("self_check()\n{"):TEXT.index("main()\n{")]
	assert 'test -w "${TOOL_CACHE_DIR%/*}" || fail_boot tool_cache_parent_unwritable' in check


def test_ci_profile_placeholder_and_parity_check_only_under_the_ci_profile() -> None:
	"""Issue #11421: a ci-profile droplet checks hosted ubuntu-26.04 parity before its runner starts."""
	assert TEXT.count("__RUNNER_PROFILE__") == 1
	assert 'RUNNER_PROFILE="__RUNNER_PROFILE__"' in TEXT
	self_check = TEXT[TEXT.index("self_check()\n{"):TEXT.index("jit_repo()")]
	assert 'if [ "${RUNNER_PROFILE}" = "ci" ]; then\n\t\tci_parity_check\n\telif [ "${RUNNER_PROFILE}" = "ci-4gb" ]; then\n\t\tCI_PARITY_MIN_MEM_MB="${CI_SMALL_PARITY_MIN_MEM_MB}" CI_PARITY_MIN_AVAIL_MB="${CI_SMALL_PARITY_MIN_AVAIL_MB}" ci_parity_check\n\tfi' in self_check
	# The ci-4gb floors fit an s-2vcpu-4gb droplet (about 3.9 GB total).
	assert "CI_SMALL_PARITY_MIN_MEM_MB=3500" in TEXT and "CI_SMALL_PARITY_MIN_AVAIL_MB=2500" in TEXT
	parity = TEXT[TEXT.index("ci_parity_check()\n{"):TEXT.index("self_check()\n{")]
	for reason in ("ci_parity_python", "ci_parity_docker", "ci_parity_node", "ci_parity_node_toolcache", "ci_parity_locale", "ci_parity_nofile", "ci_parity_memory", "ci_parity_memory_available"):
		assert f"fail_boot {reason}" in parity, reason
	assert 'CI_PARITY_PYTHON_SERIES="3.14"' in TEXT
	# Runtime checks change no bake content, so the snapshot fingerprint is unchanged.
	fingerprint = TEXT[TEXT.index("bake_fingerprint()"):TEXT.index("is_baked()")]
	assert "CI_PARITY" not in fingerprint and "RUNNER_PROFILE" not in fingerprint


def test_ci_parity_check_fails_the_boot_on_a_mismatch() -> None:
	import subprocess

	parity = TEXT[TEXT.index("ci_parity_check()\n{"):TEXT.index("self_check()\n{")]
	script = "\n".join([
		'CI_PARITY_PYTHON_SERIES="0.1"', "CI_PARITY_MIN_NOFILE=1", "CI_PARITY_MIN_MEM_MB=1", 'RUNNER_USER="nobody"',
		'CI_PARITY_NOFILE_LIMITS_FILE="/dev/null"',
		'fail_boot() { echo "FAIL $1"; exit 3; }', 'console() { echo "$*"; }',
		parity, "ci_parity_check",
	])
	result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
	assert result.returncode == 3 and "FAIL ci_parity_python" in result.stdout


def test_baked_node_series_is_what_ci_yml_asks_setup_node_for() -> None:
	"""Issue #11421: the routed ci.yml jobs find their Node in the tool cache, and the fingerprint covers it."""
	workflow = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
	requested = set(re.findall(r'^\s+node-version:\s*"?([0-9]+)"?\s*$', workflow, re.M))
	baked = set(re.search(r"^BAKE_NODE_SERIES=\(([^)]*)\)$", TEXT, re.M).group(1).split())
	assert requested and requested == baked, (requested, baked)
	prewarm = TEXT[TEXT.index("prewarm()\n{"):TEXT.index("bake()\n{")]
	assert 'prewarm_node "${series}"' in prewarm
	node = TEXT[TEXT.index("prewarm_node()\n{"):TEXT.index("check_toolcache_python()\n{")]
	assert '"${TOOL_CACHE_DIR}/node/${version}/x64"' in node and 'touch "${dest}.complete"' in node
	fingerprint = TEXT[TEXT.index("bake_fingerprint()"):TEXT.index("is_baked()")]
	assert "BAKE_NODE_SERIES" in fingerprint and "BAKE_DOCKER_IMAGES" in fingerprint
	assert 'CI_PARITY_NODE_SERIES="22"' in TEXT


def _parity_run(tmp_path, *, node_version: str | None, min_avail_mb: int, skip_memory: bool = False, fail_boot_def: str | None = None) -> "subprocess.CompletedProcess[str]":
	import subprocess

	cache = tmp_path / "toolcache"
	if node_version is not None:
		bin_dir = cache / "node" / node_version / "x64" / "bin"
		bin_dir.mkdir(parents=True)
		node = bin_dir / "node"
		node.write_text(f"#!/bin/sh\necho v{node_version}\n", encoding="utf-8")
		node.chmod(0o755)
		(cache / "node" / node_version / "x64.complete").write_text("", encoding="utf-8")
	parity = TEXT[TEXT.index("ci_parity_check()\n{"):TEXT.index("self_check()\n{")]
	script = "\n".join([
		# The boot script's own shell options: a pipeline that fails must not skip fail_boot.
		"set -euo pipefail",
		'CI_PARITY_PYTHON_SERIES="3.14"', 'CI_PARITY_NODE_SERIES="22"', "CI_PARITY_MIN_NOFILE=1", "CI_PARITY_MIN_MEM_MB=1",
		f"CI_PARITY_MIN_AVAIL_MB={min_avail_mb}", f'TOOL_CACHE_DIR="{cache}"', 'RUNNER_USER="nobody"',
		# Never the host's limits.d, also when the suite runs as root.
		f'CI_PARITY_NOFILE_LIMITS_FILE="{tmp_path}/90-runner-nofile.conf"',
		*(["CI_PARITY_SKIP_MEMORY=1"] if skip_memory else []),
		'shutdown() { echo SHUTDOWN; }', 'poweroff() { echo POWEROFF; }',
		fail_boot_def or 'fail_boot() { echo "FAIL $1"; exit 3; }', 'console() { echo "$*"; }',
		"python3() { echo 3.14; }", "docker() { return 0; }", "node() { return 0; }", "locale() { echo C.utf8; }",
		"runuser() { echo 1048576; }",
		parity, "ci_parity_check",
	])
	return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)


def test_ci_parity_check_requires_the_tool_cache_node_and_available_memory(tmp_path) -> None:
	result = _parity_run(tmp_path / "missing", node_version=None, min_avail_mb=1)
	assert result.returncode == 3 and "FAIL ci_parity_node_toolcache" in result.stdout, result.stdout + result.stderr
	result = _parity_run(tmp_path / "wrong", node_version="20.1.0", min_avail_mb=1)
	assert "FAIL ci_parity_node_toolcache" in result.stdout
	import os

	probe = tmp_path / "probe.sh"
	probe.write_text("#!/bin/sh\n", encoding="utf-8")
	probe.chmod(0o755)
	if not os.access(probe, os.X_OK):
		pytest.skip("tmp_path is mounted noexec: the fake tool-cache node cannot run")
	result = _parity_run(tmp_path / "low", node_version="22.9.0", min_avail_mb=10**9)
	assert result.returncode == 3 and "FAIL ci_parity_memory_available" in result.stdout, result.stdout + result.stderr
	result = _parity_run(tmp_path / "ok", node_version="22.9.0", min_avail_mb=1)
	assert result.returncode == 0 and "outcome=ci_parity_passed python=3.14 node=v22.9.0" in result.stdout, result.stdout + result.stderr


def test_rebake_verify_runs_the_ci_profile_image_checks_without_memory_floors(tmp_path) -> None:
	"""Issue #11568 (Q1 A): verify boots the snapshot with the ci profile and every image check, but no memory floor."""
	render = _rebake_render()
	verify = render.render(str(BOOT_SCRIPT), "verify")
	assert 'RUNNER_PROFILE="ci"' in verify and "__RUNNER_PROFILE__" not in verify
	tail = verify[verify.rindex("# rebake.sh verify mode"):]
	assert tail.index("\nCI_PARITY_SKIP_MEMORY=1\n") < tail.index("\nself_check\n")
	# self_check runs the consumer checks, then ci_parity_check under the ci profile.
	self_check = TEXT[TEXT.index("self_check()\n{"):TEXT.index("jit_repo()")]
	assert self_check.index("check_toolcache_python") < self_check.index("ci_parity_check")
	for mode in ("bake", "fingerprint"):
		text = render.render(str(BOOT_SCRIPT), mode)
		assert 'RUNNER_PROFILE="__RUNNER_PROFILE__"' in text and "CI_PARITY_SKIP_MEMORY=1" not in text
	# Every droplet the scaler boots keeps the memory floors.
	from runner_scaler.reconcile import render_user_data

	user_data = render_user_data(TEXT, "A" * 120, profile="ci")
	assert "\nCI_PARITY_SKIP_MEMORY=0\n" in user_data and "CI_PARITY_SKIP_MEMORY=1" not in user_data
	probe = tmp_path / "probe.sh"
	probe.write_text("#!/bin/sh\n", encoding="utf-8")
	probe.chmod(0o755)
	if not os.access(probe, os.X_OK):
		pytest.skip("tmp_path is mounted noexec: the fake tool-cache node cannot run")
	result = _parity_run(tmp_path / "skip", node_version="22.9.0", min_avail_mb=10**9, skip_memory=True)
	assert result.returncode == 0 and "node=v22.9.0 nofile=1048576 mem_mb=skipped avail_mb=skipped" in result.stdout, result.stdout + result.stderr
	result = _parity_run(tmp_path / "floors", node_version="22.9.0", min_avail_mb=10**9)
	assert result.returncode == 3 and "FAIL ci_parity_memory_available" in result.stdout, result.stdout + result.stderr


def test_rebake_verify_keeps_the_consumer_profile_for_a_boot_script_without_the_skip_switch(tmp_path) -> None:
	"""Issue #11568 review: rebake.sh renders the deploy ref's boot script; an older one keeps the consumer verify."""
	render = _rebake_render()
	assert render.CI_PARITY_SKIP_GUARD in TEXT
	stale = tmp_path / "runner-boot.sh"
	stale.write_text(TEXT.replace(render.CI_PARITY_SKIP_GUARD, '"x" = "x"'), encoding="utf-8")
	verify = render.render(str(stale), "verify")
	assert 'RUNNER_PROFILE="__RUNNER_PROFILE__"' in verify and 'RUNNER_PROFILE="ci"' not in verify


def test_rebake_verify_ci_parity_failure_is_not_promoted(tmp_path) -> None:
	"""Issue #11568: a snapshot failing ci_parity_check stays on, so rebake.sh deletes it before any app update."""
	render = _rebake_render()
	# The verify render reaches ci_parity_check: self_check runs it under the ci profile.
	assert 'RUNNER_PROFILE="ci"' in render.render(str(BOOT_SCRIPT), "verify")
	tail = render.TAILS["verify"]
	start = tail.index("fail_boot()\n{")
	verify_fail_boot = tail[start:tail.index("\n}\n", start) + 2]
	result = _parity_run(tmp_path / "missing", node_version=None, min_avail_mb=1, skip_memory=True, fail_boot_def=verify_fail_boot)
	assert result.returncode == 1, result.stdout + result.stderr
	assert "outcome=verify_failed reason=ci_parity_node_toolcache" in result.stdout
	assert "SHUTDOWN" not in result.stdout and "POWEROFF" not in result.stdout
	rebake = (BOOT_SCRIPT.parent / "rebake.sh").read_text(encoding="utf-8")
	failed = rebake[rebake.index('if ! wait_powered_off "${droplet}" "${VERIFY_TIMEOUT_SECONDS}"'):rebake.index("doctl apps update")]
	branch = failed[: failed.index("\n\tfi\n")]
	assert 'snapshot delete "${snapshot}"' in branch and "reason=verify_failed" in branch
	assert branch.rstrip().endswith("exit 1")


def test_rebake_streams_the_bake_log_so_a_failed_bake_says_why() -> None:
	rebake = (Path(__file__).resolve().parents[1] / "tools/runner_scaler/bootstrap/rebake.sh").read_text(encoding="utf-8")
	send = rebake[rebake.index("send_repos()\n{"):rebake.index("delete_droplet()\n{")]
	assert "tail -n +1 -F /var/log/cloud-init-output.log" in send
	assert "REBAKE bake_log " in send
	assert send.index("tail -n +1 -F") < send.index("touch /root/bake-repos/.done")


def test_rebake_prints_the_verify_droplets_boot_lines_on_failure() -> None:
	rebake = (Path(__file__).resolve().parents[1] / "tools/runner_scaler/bootstrap/rebake.sh").read_text(encoding="utf-8")
	failed = rebake[rebake.index('if ! wait_powered_off "${droplet}" "${VERIFY_TIMEOUT_SECONDS}"'):rebake.index("reason=verify_failed")]
	assert "REBAKE verify_log " in failed and "grep '^RUNNER_BOOT ' /var/log/cloud-init-output.log" in failed


def test_verify_accepts_cloud_inits_empty_authorized_keys_and_is_readable() -> None:
	import importlib.util

	spec = importlib.util.spec_from_file_location("rebake_render", Path(__file__).resolve().parents[1] / "tools/runner_scaler/bootstrap/rebake_render.py")
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	verify = module.TAILS["verify"]
	assert "[ ! -s /root/.ssh/authorized_keys ] || fail_boot bake_key_left" in verify
	assert "[ ! -e /root/.ssh/authorized_keys ]" not in verify
	assert verify.index('chage -d "$(date +%F)" root') < verify.index("fail_boot()")


def test_a_cancelled_jobs_unuploaded_log_pages_are_reported_before_power_off() -> None:
	main = TEXT[TEXT.index("main()"):]
	report = main.index("boot_report runner_exited job_log_unuploaded")
	assert main.index('boot_report runner_exited "runner_exit_${rc}"') < report < main.index("shutdown -h now")
	assert '"${RUNNER_DIR}"/_diag/pages/*.log' in main and "oom-kill" in main and "cat /tmp/runner-ps.log" in main
	# The process snapshot runs beside the job, masks credentials and stops with it.
	assert main.index('ps -u "${RUNNER_USER}" -o pid,etimes') < main.index("exec ./run.sh") < main.index('kill "${ps_watch}"')
	assert "--jitconfig <redacted>" in main and "{32,}/<redacted>/g" in main


def test_each_job_reports_its_memory_and_cpu_for_droplet_sizing() -> None:
	main = TEXT[TEXT.index("main()"):]
	assert main.index("/tmp/runner-usage.log") < main.index("exec ./run.sh") < main.index('kill "${ps_watch}" "${usage_watch}"')
	# The samplers hold no stdout or stderr of the boot script, and their sleeps die with them.
	assert "done ) > /dev/null 2>&1 &" in main and "done >> /tmp/runner-usage.log ) 2> /dev/null &" in main
	assert main.index('pkill -P "${usage_watch}"') < main.index('kill "${ps_watch}" "${usage_watch}"')
	assert main.index('boot_report runner_exited "runner_exit_${rc}"') < main.index("job_resources_report ||") < main.index("shutdown -h now")
	report = TEXT[TEXT.index("job_resources_report()"):TEXT.index("main()")]
	assert "Running job: " in report and "boot_report runner_exited job_resources" in report
	assert "asort(" not in report.replace("no asort()", "")  # Ubuntu's awk is mawk
	# The scaler's 8 GB fallback (reconcile._ci_note_oom) reads these two fields.
	assert "mem_total_mb=%d oom_kills=%d" in report and "/proc/meminfo" in report
	# Only system-wide OOM kills count: a memory cgroup (container cap) kill is filtered out.
	assert "dmesg 2> /dev/null | grep -i 'out of memory: kill' | grep -c -v -i 'memory cgroup out of memory'" in report
	# Kills logged during bootstrap are not the job's: the baseline is taken before run.sh and subtracted.
	assert '-v oom_base="$(cat /tmp/runner-oom-base' in report and "ooms -= oom_base; if (ooms < 0) ooms = 0" in report
	# Steal (the host's share of the CPU) and the CPU model tell a slow host from slow tests.
	assert "prev_steal=${cst}" in main and "steal += $4" in report and 'if (cpu == "") cpu = "unknown"' in report
	fmt = re.search(r'printf "(job=%s[^"]*)\\n"', report).group(1)
	assert [field.split("=")[0] for field in fmt.split()] == list(JOB_RESOURCE_KEYS)
	assert main.index("> /tmp/runner-oom-base") < main.index("exec ./run.sh")
	# Pages swapped out before the job are not the job's either.
	assert '-v swap_base="$(cat /tmp/runner-swap-base' in report and "if (swapped < 0) swapped = 0" in report
	assert main.index("> /tmp/runner-swap-base") < main.index("exec ./run.sh")


def test_size_labels_parse_and_reject_bad_entries() -> None:
	lines: list[tuple[str, dict]] = []
	config = from_env(
		{"RUNNER_SCALER_SIZE_LABELS": "do-runner-4gb=s-2vcpu-4gb, do-runner-16gb=s-8vcpu-16gb,other-4gb=s-2vcpu-4gb,do-runner-ci-1=s-1vcpu-1gb,do-runner-4gb=s-1vcpu-2gb,do-runner-x=Bad_Size"},
		lambda outcome, **fields: lines.append((outcome, fields)),
	)
	assert config.size_labels == (("do-runner-4gb", "s-2vcpu-4gb"), ("do-runner-16gb", "s-8vcpu-16gb"))
	skipped = [fields["entry"] for outcome, fields in lines if outcome == "config_invalid" and fields["key"] == "RUNNER_SCALER_SIZE_LABELS"]
	assert skipped == ["other-4gb=s-2vcpu-4gb", "do-runner-ci-1=s-1vcpu-1gb", "do-runner-4gb=s-1vcpu-2gb", "do-runner-x=Bad_Size"]
	assert from_env({}).size_labels == ()


def test_rebake_bakes_on_the_bake_size_when_the_app_sets_one() -> None:
	rebake = (Path(__file__).resolve().parents[1] / "tools/runner_scaler/bootstrap/rebake.sh").read_text(encoding="utf-8")
	main = rebake[rebake.index("main()"):]
	assert main.index("spec_field RUNNER_SCALER_BAKE_SIZE") < main.index('SIZE="${bake_size:-${SIZE}}"') < main.index('log "ref=${ref}')


def test_env_gap_counts_size_label_jobs_as_droplet_jobs() -> None:
	gap = _env_gap()
	assert gap.is_droplet({"labels": ["do-runner"]}) and gap.is_droplet({"labels": ["do-runner-4gb"]}) and gap.is_droplet({"labels": ["do-runner-16gb"]})
	assert not gap.is_droplet({"labels": ["do-runner-ci-123"]}) and not gap.is_droplet({"labels": ["ubuntu-latest"]}) and not gap.is_droplet({})


def test_the_job_tail_report_keeps_the_kernel_memory_and_page_lines_in_its_4000_bytes() -> None:
	main = TEXT[TEXT.index("main()"):]
	block = main[main.index('if [ -n "${job_pages}" ]; then'):main.index("boot_report runner_exited job_log_unuploaded")]
	# The capped snapshot comes first, so boot_report's last-4000-byte cut keeps the rest.
	assert "cat /tmp/runner-ps.log 2> /dev/null | head -c 1200" in block
	assert block.index("head -c 1200") < block.index("dmesg") < block.index("free -m") < block.index('tail -n 8 "${job_pages}"')
	# The token mask runs before the 160-column cut.
	assert main.index("s/[A-Za-z0-9+") < main.index("| cut -c1-160")
	# Byte caps hold the budget whatever `cut -c` counts, and keep the newest bytes.
	assert "| cut -c1-200 | tail -c 1005" in block and 'tail -n 8 "${job_pages}" | cut -c1-200 | tail -c 1608' in block
	assert "head -c 1005" not in block and "head -c 1608" not in block
	# The 1200-byte cap keeps the top CPU users and the youngest runner processes.
	assert main.index("--sort=-pcpu | head -n 5") < main.index("--sort=etimes | head -n 18")


def test_image_never_updates_itself_or_restarts_cloud_init_at_boot(tmp_path) -> None:
	"""Issue #11969: apt-daily-upgrade ran on first boot, and needrestart restarted
	cloud-init-main.service before cloud-init reached this script."""
	import subprocess
	body = TEXT[TEXT.index("hold_background_updates()\n{"):TEXT.index("install_security_updates()\n{")]
	(tmp_path / "etc/apt/apt.conf.d").mkdir(parents=True)
	log = tmp_path / "systemctl.log"
	script = f'systemctl() {{ echo "$*" >> "{log}"; }}\n{body.replace("/etc/", f"{tmp_path}/etc/")}\nhold_background_updates'
	subprocess.run(["bash", "-euo", "pipefail", "-c", script], check=True)
	assert (tmp_path / "etc/needrestart/conf.d/99-runner.conf").read_text(encoding="utf-8") == "$nrconf{restart} = 'l';\n"
	assert (tmp_path / "etc/apt/apt.conf.d/99-runner-no-periodic").read_text(encoding="utf-8") == 'APT::Periodic::Enable "0";\n'
	assert log.read_text(encoding="utf-8").splitlines() == [
		"mask --now apt-daily.timer apt-daily-upgrade.timer",
		"mask apt-daily.service apt-daily-upgrade.service",
	]
	main = TEXT[TEXT.index("main()\n{"):]
	assert main.index("hold_background_updates ||") < main.index("retry install_packages")


def test_bake_installs_security_updates_and_fails_without_them() -> None:
	bake = TEXT[TEXT.index("bake()\n{"):TEXT.index("self_check()\n{")]
	assert "retry install_security_updates || fail_boot security_updates_failed" in bake
	assert bake.index("install_security_updates") < bake.index("cloud-init clean")


def test_rebake_copies_the_verified_image_to_the_fallback_region_before_deploying() -> None:
	main = (BOOT_SCRIPT.parent / "rebake.sh").read_text(encoding="utf-8").split("main()", 1)[1]
	copy = 'if timeout "${TRANSFER_TIMEOUT_SECONDS}" doctl compute image-action transfer "${snapshot}" --region "${fallback_region}" --wait'
	# The copy runs before the spec re-read, so the re-read, the image_changed
	# check and the write-back stay back to back.
	reread = main.index("doctl apps spec get", main.index("outcome=verified"))
	assert main.index("outcome=verified") < main.index(copy) < reread < main.index("reason=image_changed") < main.index("doctl apps update")
	assert '[ -n "${fallback_vpc}" ]' in main[main.index("outcome=verified"):main.index(copy)]
	# A failed copy warns and the deploy goes on.
	failed = main[main.index("outcome=transfer_failed"):reread]
	assert "::warning::" in failed and "exit" not in failed and "return" not in failed
