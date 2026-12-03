#!/usr/bin/env python3
"""Claude pool capacity tiers (claude-pool-capacity-tiers plan, Phase 1).

Covers `tier_gates` in scripts/claude_engine.py (defaults, validation, the
order rule and the `gate_utilization` precedence), the role -> tier table,
the per-tier `order.<tier>` lists and reason files scripts/claude_pool_token.sh
writes from one set of fake probes, and the tier-aware account list and
fallback reason of scripts/ai_engine.sh `claude_run`.

The pool and engine fixtures are imported from tests/test_claude_pool_token.py
and tests/test_ai_engine.py; no test function is imported, so nothing runs
twice.
"""

from __future__ import annotations

import json
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from scripts import claude_engine as ce  # noqa: E402
import test_ai_engine  # noqa: E402
import test_claude_pool_token  # noqa: E402
from test_ai_engine import _accounts, _bash, _calls, _claude_run, _rc  # noqa: E402,F401
from test_claude_pool_token import _Stub, _run  # noqa: E402,F401

# Shared fixtures bound by assignment, not import, so the test parameters
# that request them are not F811 redefinitions of an imported name.
sandbox = test_ai_engine.sandbox
env = test_claude_pool_token.env

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE = REPO_ROOT / "scripts" / "claude_engine.py"
AI_ENGINE = REPO_ROOT / "scripts" / "ai_engine.sh"
SANDBOX_SCRIPT = REPO_ROOT / "scripts" / "review_untrusted_sandbox.sh"

EXPECTED_TIERS = {
	"core": [
		"CLARIFY", "CLARIFY_RESPOND", "PLAN", "IMPLEMENT", "IMPLEMENT_REPAIR", "IMPLEMENT_DIAGNOSE",
		"ORCHESTRATE", "REVIEW_EDITOR", "REVIEW_CONSOLIDATOR", "CONFLICT_RESOLVER", "RB_JUDGE",
		"WAVE_JUDGE", "STALL_JUDGE", "INTEGRATION_JUDGE", "SECURITY_JUDGE", "SECURITY_AUDIT",
	],
	"standard": [
		"VALIDATE", "VALIDATE_SELF_HEAL", "VALIDATION_REFRESH", "CHECK_TRIAGE", "WORKFLOW_HEAL",
		"ACTIVATION_VERIFY", "UNBLOCK_JUDGE", "LOG_ANALYSIS", "LOG_AUDIT",
	],
	"utility": [
		"LOG_SUMMARY", "RETRO", "MATERIALITY", "SUMMARISER", "BEHAVIOURAL_SMOKE", "PANEL_REVIEWER",
		"MEMORY_LEARNINGS", "SOFT_ERROR_ANALYZER", "JUDGE_INTERIM",
	],
}


def _engine_cli(*args: str) -> subprocess.CompletedProcess:
	return subprocess.run(
		[sys.executable, str(ENGINE), *args], capture_output=True, text=True, check=False,
		env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
	)


# --- tier_gates config ---------------------------------------------------------


def test_tier_gate_defaults() -> None:
	assert ce.DEFAULT_TIER_GATES == {"core": 0.95, "standard": 0.85, "utility": 0.75}
	assert ce.DEFAULT_CONFIG["tier_gates"] == {"core": 0.95, "standard": 0.85, "utility": 0.75}
	assert ce.TIERS == ("core", "standard", "utility")
	config, invalid = ce.normalize_config({})
	assert invalid == [] and config["tier_gates"] == ce.DEFAULT_TIER_GATES
	assert config["gate_utilization"] == config["tier_gates"]["core"] == 0.95


def test_checked_in_config_carries_the_default_tier_gates() -> None:
	raw = json.loads((REPO_ROOT / ".github" / "ai" / "claude_engine.json").read_text(encoding="utf-8"))
	assert raw["tier_gates"] == {"core": 0.95, "standard": 0.85, "utility": 0.75}
	config, invalid = ce.normalize_config(raw)
	assert invalid == [] and config["tier_gates"] == ce.DEFAULT_TIER_GATES


@pytest.mark.parametrize("bad", [0, 1.5, -0.1, True, "0.8", None, float("nan")])
@pytest.mark.parametrize("tier", ["standard", "utility"])
def test_invalid_tier_gate_keeps_its_default(tier: str, bad) -> None:
	config, invalid = ce.normalize_config({"tier_gates": {tier: bad}})
	assert f"tier_gates.{tier}" in invalid
	assert config["tier_gates"] == ce.DEFAULT_TIER_GATES


def test_unknown_tier_and_non_object_are_rejected() -> None:
	config, invalid = ce.normalize_config({"tier_gates": {"premium": 0.5}})
	assert invalid == ["tier_gates.premium"] and config["tier_gates"] == ce.DEFAULT_TIER_GATES
	config, invalid = ce.normalize_config({"tier_gates": [0.9, 0.8, 0.7]})
	assert invalid == ["tier_gates"] and config["tier_gates"] == ce.DEFAULT_TIER_GATES


def test_non_monotonic_tier_gates_fall_back_to_the_defaults() -> None:
	config, invalid = ce.normalize_config({"tier_gates": {"core": 0.8, "standard": 0.9, "utility": 0.7}})
	assert "tier_gates" in invalid
	assert config["tier_gates"] == ce.DEFAULT_TIER_GATES
	assert config["gate_utilization"] == 0.95
	config, invalid = ce.normalize_config({"tier_gates": {"standard": 0.7, "utility": 0.8}})
	assert "tier_gates" in invalid and config["tier_gates"] == ce.DEFAULT_TIER_GATES


def test_valid_tier_gates_are_taken() -> None:
	config, invalid = ce.normalize_config({"tier_gates": {"core": 0.95, "standard": 0.9, "utility": 0.6}})
	assert invalid == [] and config["tier_gates"] == {"core": 0.95, "standard": 0.9, "utility": 0.6}


def test_gate_utilization_alone_sets_core() -> None:
	config, invalid = ce.normalize_config({"gate_utilization": 0.9})
	assert invalid == []
	assert config["tier_gates"] == {"core": 0.9, "standard": 0.85, "utility": 0.75}


def test_tier_gates_core_alone_sets_gate_utilization() -> None:
	config, invalid = ce.normalize_config({"tier_gates": {"core": 0.9}})
	assert invalid == []
	assert config["gate_utilization"] == 0.9 and config["tier_gates"]["core"] == 0.9


def test_gate_utilization_wins_over_a_different_core() -> None:
	config, invalid = ce.normalize_config({"gate_utilization": 0.95, "tier_gates": {"core": 0.9}})
	assert invalid == ["tier_gates.core"]
	assert config["gate_utilization"] == 0.95 and config["tier_gates"]["core"] == 0.95
	# The same value in both is no conflict.
	assert ce.normalize_config({"gate_utilization": 0.9, "tier_gates": {"core": 0.9}})[1] == []


def test_a_lowered_gate_utilization_caps_every_tier_without_a_warning() -> None:
	config, invalid = ce.normalize_config({"gate_utilization": 0.5})
	assert invalid == []
	assert config["tier_gates"] == {"core": 0.5, "standard": 0.5, "utility": 0.5}
	config, invalid = ce.normalize_config({"gate_utilization": 0.8})
	assert invalid == [] and config["tier_gates"] == {"core": 0.8, "standard": 0.8, "utility": 0.75}


def test_unreadable_gate_utilization_keeps_core_at_the_default() -> None:
	config, invalid = ce.normalize_config({"gate_utilization": 1.5})
	assert invalid == ["gate_utilization"]
	assert config["gate_utilization"] == config["tier_gates"]["core"] == 0.95


# --- role -> tier --------------------------------------------------------------


def test_role_tier_table() -> None:
	config, _ = ce.normalize_config(None)
	for tier, roles in EXPECTED_TIERS.items():
		for role in roles:
			assert ce.ROLE_TIERS[role] == tier, role
			assert ce.role_tier(config, role) == tier, role
	assert len(ce.ROLE_TIERS) == sum(len(roles) for roles in EXPECTED_TIERS.values())
	# Phase 4 made the review interim judge a read-profile engine role.
	assert "JUDGE_INTERIM" in ce.ROLES and "JUDGE_INTERIM" in ce.READ_ROLES
	assert ce.role_tier(config, "JUDGE_INTERIM") == "utility"
	# Phase 2 made the memory learnings extractor a read-profile engine role.
	assert "MEMORY_LEARNINGS" in ce.ROLES and "MEMORY_LEARNINGS" in ce.READ_ROLES
	# Phase 3 made the release-gate soft-error analyser a read-profile engine role.
	assert "SOFT_ERROR_ANALYZER" in ce.ROLES and "SOFT_ERROR_ANALYZER" in ce.READ_ROLES
	assert ce.role_tier(config, "SOFT_ERROR_ANALYZER") == "utility"


@pytest.mark.parametrize("role", ["CS_INVESTIGATE", "ALERT_TRIAGE", "PLAN_AUDIT", "ISSUE_PR_AUDIT", "SOME_NEW_ROLE"])
def test_unknown_roles_are_core(role: str) -> None:
	config, _ = ce.normalize_config(None)
	assert ce.role_tier(config, role) == "core"


def test_role_defaults_tier_overrides_the_table() -> None:
	config, invalid = ce.normalize_config({"role_defaults": {"LOG_SUMMARY": {"tier": "core"}, "PLAN": {"tier": "utility"}}})
	assert invalid == []
	assert ce.role_tier(config, "LOG_SUMMARY") == "core"
	assert ce.role_tier(config, "PLAN") == "utility"
	assert ce.role_tier(config, "RETRO") == "utility"
	# The override does not change the other role fields.
	assert config["role_defaults"]["LOG_SUMMARY"]["claude_model"] == "claude-sonnet-5-5"


def test_invalid_role_tier_is_rejected() -> None:
	config, invalid = ce.normalize_config({"role_defaults": {"LOG_SUMMARY": {"tier": "gold"}}})
	assert invalid == ["role_defaults.LOG_SUMMARY.tier"]
	assert ce.role_tier(config, "LOG_SUMMARY") == "utility"
	assert "tier" not in config["role_defaults"]["LOG_SUMMARY"]


def test_resolve_role_includes_the_tier() -> None:
	config, _ = ce.normalize_config(None)
	assert ce.resolve_role("LOG_SUMMARY", config, {})["tier"] == "utility"
	assert ce.resolve_role("VALIDATE", config, {})["tier"] == "standard"
	assert ce.resolve_role("PLAN", config, {})["tier"] == "core"
	assert ce.resolve_role("CS_INVESTIGATE", config, {})["tier"] == "core"


def test_cli_resolve_tier_and_tier_gates(tmp_path: Path) -> None:
	empty = tmp_path / "engine.json"
	empty.write_text("{}", encoding="utf-8")
	for args in (("--field", "tier"), ("--tier",)):
		result = _engine_cli("resolve", "--role", "LOG_SUMMARY", "--config", str(empty), *args)
		assert result.returncode == 0, result.stderr
		assert result.stdout.strip() == "utility"
	result = _engine_cli("resolve", "--role", "VALIDATE", "--config", str(empty))
	assert json.loads(result.stdout)["tier"] == "standard"
	result = _engine_cli("tier-gates", "--config", str(empty))
	assert result.returncode == 0 and result.stdout.strip() == "core=0.95 standard=0.85 utility=0.75"
	custom = tmp_path / "custom.json"
	custom.write_text(json.dumps({"gate_utilization": 1, "tier_gates": {"standard": 0.9, "utility": 0.6}}), encoding="utf-8")
	assert _engine_cli("tier-gates", "--config", str(custom)).stdout.strip() == "core=1 standard=0.9 utility=0.6"
	bad = tmp_path / "bad.json"
	bad.write_text(json.dumps({"tier_gates": {"standard": 0.5, "utility": 0.9}}), encoding="utf-8")
	result = _engine_cli("tier-gates", "--config", str(bad))
	assert result.stdout.strip() == "core=0.95 standard=0.85 utility=0.75"
	assert "invalid config value ignored: tier_gates" in result.stderr


def test_known_only_leaves_out_accounts_without_a_reading() -> None:
	probes = [
		{"account": "A", "five_hour": 0.1, "seven_day": 0.2},
		{"account": "B", "five_hour": None, "seven_day": None},
	]
	assert ce.choose_account(probes, 0.75)["order"] == ["A", "B"]
	assert ce.choose_account(probes, 0.75, known_only=True)["order"] == ["A"]
	verdict = ce.choose_account([probes[1]], 0.75, known_only=True)
	assert verdict["outcome"] == "all_gated" and verdict["order"] == []
	# The core list keeps them, as before.
	assert ce.choose_account([probes[1]], 0.95)["order"] == ["B"]


def test_cli_choose_known_only() -> None:
	probes = json.dumps([{"account": "A", "five_hour": 0.1, "seven_day": 0.2}, {"account": "B"}])
	result = subprocess.run(
		[sys.executable, str(ENGINE), "choose", "--gate", "0.75", "--known-only"], input=probes,
		capture_output=True, text=True, check=False, env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
	)
	assert result.returncode == 0, result.stderr
	assert json.loads(result.stdout)["order"] == ["A"]


# --- claude_pool_token.sh ------------------------------------------------------

# A minimal stand-in for the curl calls scripts/claude_pool_token.sh makes
# (-sS -o FILE -w '%{http_code}' --max-time N [-X POST] -H @FILE|-H 'K: V' URL),
# installed only when the host has no curl (the credential-free pre-push
# container), so these tests still reach the loopback broker stub. With a real
# curl on PATH it is never written.
FAKE_CURL = r'''#!/usr/bin/env python3
import sys, urllib.error, urllib.request
args = sys.argv[1:]
out = None
fmt = ""
method = None
headers = {}
url = None
timeout = 30.0
i = 0
while i < len(args):
	arg = args[i]
	if arg in ("-o", "-w", "--max-time", "-X", "-H") and i + 1 < len(args):
		value = args[i + 1]
		i += 2
		if arg == "-o":
			out = value
		elif arg == "-w":
			fmt = value
		elif arg == "--max-time":
			timeout = float(value)
		elif arg == "-X":
			method = value
		else:
			lines = open(value[1:], encoding="utf-8").read().splitlines() if value.startswith("@") else [value]
			for line in lines:
				key, sep, val = line.partition(":")
				if sep:
					headers[key.strip()] = val.strip()
		continue
	if not arg.startswith("-"):
		url = arg
	i += 1
if not url:
	sys.exit(2)
request = urllib.request.Request(url, data=b"" if method == "POST" else None, headers=headers, method=method)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
	response = opener.open(request, timeout=timeout)
	code, body = response.status, response.read()
except urllib.error.HTTPError as exc:
	code, body = exc.code, exc.read()
except Exception:
	sys.stdout.write(fmt.replace("%{http_code}", "000"))
	sys.exit(7)
if out:
	with open(out, "wb") as handle:
		handle.write(body)
sys.stdout.write(fmt.replace("%{http_code}", "%03d" % code))
'''


@pytest.fixture(autouse=True)
def _curl_when_missing(request):
	"""Put FAKE_CURL in the pool fixture's fake bin dir when the host has no curl."""
	if "env" in request.fixturenames and shutil.which("curl") is None:
		pool_env = request.getfixturevalue("env")
		fake = pool_env["tmp"] / "bin" / "curl"
		fake.write_text(FAKE_CURL, encoding="utf-8")
		fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
	yield



def _pool_with_peaks(env: dict, peaks: dict[str, float]) -> None:
	"""Broker accounts named after `peaks`, each probing at that peak; core gate 0.95."""
	config = json.loads(env["config"].read_text(encoding="utf-8"))
	config["gate_utilization"] = 0.95
	env["config"].write_text(json.dumps(config), encoding="utf-8")
	_Stub.broker_body["accounts"] = [{"name": name, "token": f"tok-{name.lower()}"} for name in peaks]
	table = {f"tok-{name.lower()}": {"five": peak, "seven": round(peak - 0.1, 2)} for name, peak in peaks.items()}
	env["env"]["FAKE_PROBE_TABLE"] = json.dumps(table)


def _lines(path: Path) -> list[str]:
	return path.read_text(encoding="utf-8").splitlines()


def _reason(env: dict, tier: str = "") -> str:
	name = "claude-pool-reason" + (f".{tier}" if tier else "")
	return (Path(env["env"]["RUNNER_TEMP"]) / name).read_text(encoding="utf-8").strip()


def test_pool_writes_one_list_per_tier(env: dict) -> None:
	_pool_with_peaks(env, {"ACC_A": 0.65, "ACC_B": 0.75, "ACC_C": 0.85, "ACC_D": 0.95})
	result, outputs = _run(env)
	assert result.returncode == 0, result.stderr
	assert (outputs["available"], outputs["reason"], outputs["accounts"]) == ("true", "selected", "3")
	pool = env["pool"]
	assert set(_lines(pool / "order")) == {"ACC_A", "ACC_B", "ACC_C"}
	assert set(_lines(pool / "order.standard")) == {"ACC_A", "ACC_B"}
	assert _lines(pool / "order.utility") == ["ACC_A"]
	for name in ("order.standard", "order.utility"):
		assert stat.S_IMODE((pool / name).stat().st_mode) == 0o600
	assert (_reason(env), _reason(env, "standard"), _reason(env, "utility")) == ("selected", "selected", "selected")
	# Only the core-gated account loses its token; every tier list is covered.
	assert sorted(p.name for p in (pool / "tokens").iterdir()) == ["ACC_A", "ACC_B", "ACC_C"]
	assert "CLAUDE_POOL tier=standard gate=0.85 outcome=selected accounts=2" in result.stdout
	assert "CLAUDE_POOL tier=utility gate=0.75 outcome=selected accounts=1" in result.stdout
	assert "tier_gates_unavailable" not in result.stdout
	assert "tok-acc" not in result.stdout.replace("::add-mask::tok-acc", "")


def test_done_when_core_two_standard_one_utility_none(env: dict) -> None:
	_pool_with_peaks(env, {"ACC_A": 0.75, "ACC_B": 0.85})
	result, outputs = _run(env)
	assert outputs["available"] == "true", result.stdout + result.stderr
	pool = env["pool"]
	assert set(_lines(pool / "order")) == {"ACC_A", "ACC_B"}
	assert _lines(pool / "order.standard") == ["ACC_A"]
	assert (pool / "order.utility").read_text(encoding="utf-8") == ""
	assert (_reason(env, "standard"), _reason(env, "utility")) == ("selected", "all_gated")
	# What scripts/ai_engine.sh then gives each tier.
	script = (
		f"source {shlex.quote(str(AI_ENGINE))}; "
		"for t in core standard utility; do echo \"$t=$(ai_engine_accounts \"$t\" | sort | tr '\\n' ,)\"; done; "
		"echo \"reason=$(ai_engine_no_account_reason utility)\""
	)
	listed = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False, env=dict(env["env"], CLAUDE_ENGINE_POOL_DIR=str(pool)))
	assert listed.stdout.splitlines() == ["core=ACC_A,ACC_B,", "standard=ACC_A,", "utility=", "reason=all_gated"], listed.stderr


def test_probe_false_gives_three_equal_lists(env: dict) -> None:
	result, outputs = _run(env, CLAUDE_POOL_PROBE="false")
	assert (outputs["available"], outputs["reason"]) == ("true", "probe_skipped")
	pool = env["pool"]
	for name in ("order", "order.standard", "order.utility"):
		assert _lines(pool / name) == ["ALPHA", "BETA"], name
	assert (_reason(env), _reason(env, "standard"), _reason(env, "utility")) == ("probe_skipped",) * 3


def test_core_all_gated_writes_every_tier_reason(env: dict) -> None:
	_pool_with_peaks(env, {"ACC_A": 0.96, "ACC_B": 0.99})
	result, outputs = _run(env)
	assert (outputs["available"], outputs["reason"]) == ("false", "all_gated")
	assert not env["pool"].exists()
	assert (_reason(env), _reason(env, "standard"), _reason(env, "utility")) == ("all_gated",) * 3


def test_invalid_tier_gates_warning_reaches_the_job_log(env: dict) -> None:
	config = json.loads(env["config"].read_text(encoding="utf-8"))
	config["tier_gates"] = {"standard": 0.5, "utility": 0.9}
	env["config"].write_text(json.dumps(config), encoding="utf-8")
	result, outputs = _run(env)
	assert outputs["available"] == "true", result.stdout + result.stderr
	assert "invalid config value ignored: tier_gates" in result.stderr


def test_pool_script_fails_closed_on_a_tier_write_failure() -> None:
	text = (REPO_ROOT / "scripts" / "claude_pool_token.sh").read_text(encoding="utf-8")
	assert text.count("|| finish false pool_write_failed") >= 4
	assert 'write_tier_files "${tier}" "${tier_outcome}" "${tier_names[@]}" || finish false pool_write_failed' in text
	assert 'tier_choose_args=(choose --gate "${tier_gate}" --known-only)' in text
	assert 'engine_py "${tier_choose_args[@]}"' in text
	# A failed list write fails the subshell, not only a failed chmod.
	assert 'printf \'%s\\n\' "$@" > "${tier_order}" || exit 1' in text
	assert ': > "${tier_order}" || exit 1' in text


def test_a_failed_pool_overwrites_stale_tier_reasons(env: dict) -> None:
	runner_temp = Path(env["env"]["RUNNER_TEMP"])
	(runner_temp / "claude-pool-reason.utility").write_text("selected\n", encoding="utf-8")
	result, outputs = _run(env, ACTIONS_ID_TOKEN_REQUEST_URL=None)
	assert outputs["reason"] == "oidc_unavailable"
	assert (_reason(env, "standard"), _reason(env, "utility")) == ("oidc_unavailable", "oidc_unavailable")


def test_rollback_gates_keep_an_account_without_a_reading_in_every_tier(env: dict) -> None:
	# With every tier gate equal to the core gate (the documented rollback),
	# the tier lists equal the core list, unknown readings included.
	config = json.loads(env["config"].read_text(encoding="utf-8"))
	config["gate_utilization"] = 0.95
	config["tier_gates"] = {"core": 0.95, "standard": 0.95, "utility": 0.95}
	env["config"].write_text(json.dumps(config), encoding="utf-8")
	_Stub.broker_body["accounts"] = [{"name": "ACC_X", "token": "tok-x"}]
	env["env"]["FAKE_PROBE_TABLE"] = json.dumps({"tok-x": {"five": None, "seven": None}})
	result, outputs = _run(env)
	assert outputs["available"] == "true", result.stdout + result.stderr
	for name in ("order", "order.standard", "order.utility"):
		assert _lines(env["pool"] / name) == ["ACC_X"], name


def test_a_failed_tier_reason_write_fails_the_pool(env: dict) -> None:
	(Path(env["env"]["RUNNER_TEMP"]) / "claude-pool-reason.utility").mkdir()
	result, outputs = _run(env, CLAUDE_POOL_PROBE="false")
	assert (outputs["available"], outputs["reason"]) == ("false", "pool_write_failed"), result.stdout + result.stderr
	assert not env["pool"].exists()


# --- ai_engine.sh ----------------------------------------------------------------


def _tier_pool(sandbox: dict, utility: list[str] | None) -> None:
	_accounts(sandbox, A="TOK_OK")
	if utility is not None:
		(sandbox["pool"] / "order.utility").write_text("".join(f"{name}\n" for name in utility), encoding="utf-8")
		(sandbox["runner_temp"] / "claude-pool-reason").write_text("selected\n", encoding="utf-8")
		(sandbox["runner_temp"] / "claude-pool-reason.utility").write_text("all_gated\n", encoding="utf-8")


def test_utility_role_with_an_empty_tier_falls_back_with_all_gated(sandbox: dict) -> None:
	_tier_pool(sandbox, [])
	result = _claude_run(sandbox, role="LOG_SUMMARY")
	assert _rc(result) == 75, result.stderr
	assert "AI_ENGINE_FALLBACK role=LOG_SUMMARY reason=all_gated" in result.stderr
	assert "AI_ENGINE_TIER role=LOG_SUMMARY tier=utility gate=0.75 accounts=0" in result.stderr
	assert _calls(sandbox) == []


def test_core_role_still_runs_on_the_same_pool(sandbox: dict) -> None:
	_tier_pool(sandbox, [])
	result = _claude_run(sandbox, role="PLAN")
	assert _rc(result) == 0, result.stderr
	assert "AI_ENGINE_TIER role=PLAN tier=core gate=0.95 accounts=1" in result.stderr
	assert len(_calls(sandbox)) == 1


def test_empty_tier_with_core_accounts_takes_the_codex_fallback_even_with_the_wait_on(sandbox: dict) -> None:
	# Only the tier is out of capacity: no wait record, so the pool-wide
	# capacity tracker that pauses the core roles is never opened.
	_tier_pool(sandbox, [])
	result = _claude_run(sandbox, role="LOG_SUMMARY", CLAUDE_POOL_CAPACITY_WAIT_ENABLED="true")
	assert _rc(result) == 75, result.stderr
	assert "AI_ENGINE_FALLBACK role=LOG_SUMMARY reason=all_gated" in result.stderr
	assert "AI_ENGINE_CAPACITY_WAIT" not in result.stderr
	records = (sandbox["runner_temp"] / "ai-engine-fallback-records.tsv").read_text(encoding="utf-8").splitlines()
	assert records[-1].split("\t")[5] == "codex"


def test_empty_tier_and_empty_core_still_wait_when_the_capacity_wait_is_on(sandbox: dict) -> None:
	_tier_pool(sandbox, [])
	(sandbox["pool"] / "order").write_text("", encoding="utf-8")
	result = _claude_run(sandbox, role="LOG_SUMMARY", CLAUDE_POOL_CAPACITY_WAIT_ENABLED="true")
	assert _rc(result) == 80, result.stderr
	assert "AI_ENGINE_CAPACITY_WAIT role=LOG_SUMMARY reason=all_gated" in result.stderr


def test_tier_used_up_with_a_core_account_left_takes_the_codex_fallback(sandbox: dict) -> None:
	# order.utility=[A] runs out (usage limit) while core still has B: no wait.
	_accounts(sandbox, A="TOK_LIMIT_a", B="TOK_OK_b")
	(sandbox["pool"] / "order.utility").write_text("A\n", encoding="utf-8")
	result = _claude_run(sandbox, role="LOG_SUMMARY", CLAUDE_POOL_CAPACITY_WAIT_ENABLED="true")
	assert _rc(result) == 75, result.stderr
	assert "AI_ENGINE_FALLBACK role=LOG_SUMMARY reason=all_usage_limit" in result.stderr
	assert "AI_ENGINE_CAPACITY_WAIT" not in result.stderr
	assert [call["token"] for call in _calls(sandbox)] == ["TOK_LIMIT_a"]


def test_tier_used_up_with_no_core_account_left_still_waits(sandbox: dict) -> None:
	_accounts(sandbox, A="TOK_LIMIT_a", B="TOK_LIMIT_b")
	(sandbox["pool"] / "order.utility").write_text("A\nB\n", encoding="utf-8")
	result = _claude_run(sandbox, role="LOG_SUMMARY", CLAUDE_POOL_CAPACITY_WAIT_ENABLED="true")
	assert _rc(result) == 80, result.stderr
	assert "AI_ENGINE_CAPACITY_WAIT role=LOG_SUMMARY reason=all_usage_limit" in result.stderr


def test_missing_tier_list_falls_back_to_order(sandbox: dict) -> None:
	_tier_pool(sandbox, None)
	result = _bash(sandbox, "ai_engine_accounts utility; ai_engine_accounts standard; ai_engine_accounts")
	assert result.stdout.split() == ["A", "A", "A"], result.stderr
	assert "CLAUDE_POOL tier_list_missing tier=utility fallback=order" in result.stderr
	result = _claude_run(sandbox, role="LOG_SUMMARY")
	assert _rc(result) == 0, result.stderr
	assert "AI_ENGINE_TIER role=LOG_SUMMARY tier=utility gate=0.75 accounts=1" in result.stderr


def test_symlinked_tier_list_is_ignored(sandbox: dict) -> None:
	_tier_pool(sandbox, None)
	other = sandbox["tmp"] / "other-order"
	other.write_text("A\n", encoding="utf-8")
	(sandbox["pool"] / "order.utility").symlink_to(other)
	(sandbox["pool"] / "order").write_text("", encoding="utf-8")
	assert _bash(sandbox, "ai_engine_accounts utility").stdout.strip() == ""


def test_tier_reason_falls_back_to_the_core_reason(sandbox: dict) -> None:
	reason = sandbox["runner_temp"] / "claude-pool-reason"
	reason.write_text("all_gated\n", encoding="utf-8")
	assert _bash(sandbox, "ai_engine_no_account_reason standard").stdout.strip() == "all_gated"
	(sandbox["runner_temp"] / "claude-pool-reason.standard").write_text("choose_failed\n", encoding="utf-8")
	assert _bash(sandbox, "ai_engine_no_account_reason standard").stdout.strip() == "no_credential"
	assert _bash(sandbox, "ai_engine_no_account_reason").stdout.strip() == "all_gated"


def test_tier_line_is_logged_once_per_role(sandbox: dict) -> None:
	_tier_pool(sandbox, [])
	args = " ".join(shlex.quote(str(part)) for part in (sandbox["prompt"], sandbox["tmp"] / "out.txt", sandbox["work"]))
	result = _bash(sandbox, f"claude_run LOG_SUMMARY {args} || true; claude_run LOG_SUMMARY {args} || true")
	assert result.stderr.count("AI_ENGINE_TIER role=LOG_SUMMARY ") == 1
	assert result.stderr.count("AI_ENGINE_FALLBACK role=LOG_SUMMARY reason=all_gated") == 2


def test_role_tier_helper(sandbox: dict) -> None:
	result = _bash(sandbox, "ai_engine_role_tier LOG_SUMMARY; ai_engine_role_tier VALIDATE; ai_engine_role_tier PLAN; ai_engine_role_tier NOT_A_ROLE; ai_engine_role_tier 'bad role'")
	assert result.stdout.split() == ["utility", "standard", "core", "core", "core"]


def test_review_sandbox_uses_the_tier_account_list() -> None:
	text = SANDBOX_SCRIPT.read_text(encoding="utf-8")
	assert 'claude_tier="$(ai_engine_role_tier "${claude_role}")"' in text
	assert 'mapfile -t claude_accounts < <(ai_engine_accounts "${claude_tier}")' in text
	assert '"$(ai_engine_no_account_reason "${claude_tier}")"' in text
	assert 'ai_engine_tier_fallback "${claude_role}" "${claude_tier}"' in text
	assert "< <(ai_engine_accounts)\n" not in text


def test_format_gate_is_never_empty_or_scientific() -> None:
	assert [ce.format_gate(v) for v in (0.95, 1, 1.0, 0.75, 1e-7, 0.123456789)] == ["0.95", "1", "1", "0.75", "0.0000001", "0.123456789"]
	gates = ce.normalize_config({"tier_gates": {"standard": 1e-6, "utility": 1e-7}})[0]["tier_gates"]
	assert [ce.format_gate(gates[t]) for t in ("standard", "utility")] == ["0.000001", "0.0000001"]


def test_pool_script_fails_closed_on_a_tier_reason_write_failure() -> None:
	text = (REPO_ROOT / "scripts" / "claude_pool_token.sh").read_text(encoding="utf-8")
	assert ') 2>/dev/null || return 1\n\tpool_tier_reasons_written=' in text
	assert 'if ! write_tier_reason "${tier}" "${tier_reason}"; then' in text


def _sandbox_used_up_block() -> str:
	"""The review sandbox's real exit-75 fallback block, run as-is below."""
	text = SANDBOX_SCRIPT.read_text(encoding="utf-8")
	start = text.index('\tif [ "${rc}" -eq "${_AI_ENGINE_EXIT_FALLBACK}" ]; then\n\t\t# Every account at its usage limit')
	end = text.index('\t\trc="${AI_ENGINE_FALLBACK_EXIT}"\n\tfi\n', start) + len('\t\trc="${AI_ENGINE_FALLBACK_EXIT}"\n\tfi\n')
	return text[start:end]


@pytest.mark.parametrize(
	("tier", "tier_accounts", "expected_rc", "waits"),
	[
		("utility", "A", 75, False),  # core still has B outside the tier list
		("utility", "A B", 80, True),  # the tier list is the whole core list
		("core", "A", 80, True),  # a core role keeps the pool-wide wait
	],
)
def test_review_sandbox_used_up_tier_waits_only_without_a_core_account_left(sandbox: dict, tier: str, tier_accounts: str, expected_rc: int, waits: bool) -> None:
	_accounts(sandbox, A="TOK_A", B="TOK_B")
	script = (
		f"claude_role=PANEL_REVIEWER; claude_tier={tier}; claude_accounts=({tier_accounts}); "
		'rc="${_AI_ENGINE_EXIT_FALLBACK}"; all_usage_limit=true\n'
		+ _sandbox_used_up_block()
		+ 'echo "RC=${rc}"'
	)
	result = _bash(sandbox, script, CLAUDE_POOL_CAPACITY_WAIT_ENABLED="true")
	assert f"RC={expected_rc}" in result.stdout, result.stdout + result.stderr
	assert "AI_ENGINE_FALLBACK role=PANEL_REVIEWER reason=all_usage_limit" in result.stderr
	assert ("AI_ENGINE_CAPACITY_WAIT" in result.stderr) is waits


def test_pool_script_logs_a_failed_gate_comparison() -> None:
	text = (REPO_ROOT / "scripts" / "claude_pool_token.sh").read_text(encoding="utf-8")
	assert 'echo "CLAUDE_POOL tier=${tier} gate_compare_failed=true"' in text
	assert "else 3)'" in text
