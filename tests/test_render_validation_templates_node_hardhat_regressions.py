#!/usr/bin/env python3
"""Regression tests for node-hardhat-solidity validation harness templates."""

from __future__ import annotations

import os
import signal
import subprocess
import tempfile
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "render_validation_templates.py"
SCHEMA_PATH = REPO_ROOT / "scripts" / "templates" / "slot_manifest.schema.json"
TEMPLATES_ROOT = REPO_ROOT / "workflow-templates" / "validation-harness"


def _write_yaml(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")


def _manifest_payload() -> dict:
    return {
        "type": "node-hardhat-solidity",
        "entry": "hardhat.config.ts",
        "port": 8545,
        "slots": {
            "project_name": "demo-project",
            "canary_tools": ["curl", "jq", "node", "npx", "forge", "cast"],
            "tap_plan": 3,
        },
    }


def _run_renderer(manifest_path: Path, output_root: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [
            "python3",
            str(SCRIPT_PATH),
            "--manifest",
            str(manifest_path),
            "--schema",
            str(SCHEMA_PATH),
            "--templates-root",
            str(TEMPLATES_ROOT),
            "--output-root",
            str(output_root),
        ],
        text=True,
        capture_output=True,
        env=env,
    )


def test_log7_foundry_path_persists_in_non_login_shells() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        dockerfile_text = (output_root / "Dockerfile.app").read_text(encoding="utf-8")
        assert "ENV PATH=/root/.foundry/bin:${PATH}" in dockerfile_text


def test_app_image_base_is_node_22_bookworm() -> None:
    # coding-workflows#12754 / fun-token-multi-chain#1249: on Node 20, npm skips
    # the optional @nomicfoundation/edr-linux-x64-gnu binding (engines >= 22),
    # and Hardhat fails with "Cannot find native binding".
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        dockerfile_text = (output_root / "Dockerfile.app").read_text(encoding="utf-8")
        assert dockerfile_text.splitlines()[0] == "FROM node:22-bookworm", dockerfile_text
        assert "node:20" not in dockerfile_text, dockerfile_text


def test_app_image_ignores_consumer_root_dockerignore() -> None:
    # fun-token-multi-chain#579: a consumer root .dockerignore of `**` plus
    # `!services/session-server/...` stripped package.json from /workspace.
    # BuildKit prefers <Dockerfile>.dockerignore next to the Dockerfile, so the
    # harness renders one beside Dockerfile.app that excludes nothing.
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "validation"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        compose = yaml.safe_load((output_root / "docker-compose.test.yml").read_text(encoding="utf-8"))
        dockerfile_rel = compose["services"]["app"]["build"]["dockerfile"]
        assert dockerfile_rel == "validation/Dockerfile.app", dockerfile_rel
        ignore_path = output_root / "Dockerfile.app.dockerignore"
        assert ignore_path.is_file(), "Dockerfile.app.dockerignore was not rendered"
        patterns = [
            line.strip()
            for line in ignore_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        assert patterns == [], f"harness dockerignore must exclude nothing: {patterns}"


def test_node_compose_pins_foundry_image_version() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
        assert "image: ghcr.io/foundry-rs/foundry:v1.3.1" in compose_text
        assert "ghcr.io/foundry-rs/foundry:latest" not in compose_text


def test_log8_rpc_probe_requires_object_result() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        rpc_probe = (output_root / "tests" / "25_rpc_probe.sh").read_text(encoding="utf-8")
        assert 'type == "object"' in rpc_probe
        assert 'has("result") and (.result != null) and (.result | type == "string") and (.result | length > 0)' in rpc_probe
        assert "jq -e '.'" not in rpc_probe


def test_import_audit_runner_and_helper_rendered_with_safe_subprocess_probe() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        runner_text = (output_root / "tests" / "20_import_audit.sh").read_text(encoding="utf-8")
        helper_text = (output_root / "tests" / "_lib" / "import_audit.py").read_text(encoding="utf-8")

        assert "python3" in runner_text
        assert "_lib/import_audit.py" in runner_text
        assert "subprocess.run" in helper_text
        assert "sys.executable" in helper_text
        assert "importlib.import_module" in helper_text


def test_log9_validate_env_values_are_double_quoted() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        env_text = (output_root / "validate.env").read_text(encoding="utf-8")
        for line in env_text.splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            assert '="' in line and line.endswith('"'), f"unquoted validate.env line: {line}"

        assert 'ANVIL_PORT="8545"' in env_text
        assert 'CANARY_TOOLS="curl jq node npx forge cast"' in env_text

        custom_manifest = _manifest_payload()
        custom_manifest["port"] = 9555
        custom_manifest["slots"]["canary_tools"] = ["curl", "jq", "node"]
        _write_yaml(manifest_path, custom_manifest)

        custom_result = _run_renderer(manifest_path, output_root)
        assert custom_result.returncode == 0, custom_result.stderr
        custom_env_text = (output_root / "validate.env").read_text(encoding="utf-8")
        # `manifest.port` is the app HTTP listener port, not the chain RPC port;
        # it must NOT propagate into ANVIL_PORT. The chain RPC port stays at
        # Anvil's default 8545 unless `env_overrides.ANVIL_PORT` is set.
        assert 'ANVIL_PORT="8545"' in custom_env_text
        assert 'ANVIL_PORT="9555"' not in custom_env_text
        assert 'CANARY_TOOLS="curl jq node"' in custom_env_text
        assert 'RPC_URL=""' in env_text
        assert 'RPC_URL=""' in custom_env_text


def test_anvil_port_overridable_via_env_overrides_not_manifest_port() -> None:
    """`env_overrides.ANVIL_PORT` is the supported knob for a non-default chain RPC port.

    Setting `manifest.port` to a value other than 8545 used to leak the app
    HTTP port into ANVIL_PORT, which broke the rendered compose healthcheck
    and RPC routing for any consumer whose app HTTP port differed from
    Anvil's default. The fix decouples the two: keep ANVIL_PORT at 8545 by
    default and let consumers override it via `env_overrides.ANVIL_PORT`.
    """
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        payload = _manifest_payload()
        # App-HTTP-port-like value that must NOT spill into ANVIL_PORT.
        payload["port"] = 8080
        payload["env_overrides"] = {"ANVIL_PORT": "9555"}
        _write_yaml(manifest_path, payload)

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        env_text = (output_root / "validate.env").read_text(encoding="utf-8")
        # The default ANVIL_PORT="8545" line appears first, but env_overrides
        # emits ANVIL_PORT="9555" afterwards, and `set -a; . validate.env`
        # last-write-wins so the override takes effect at source time.
        assert 'ANVIL_PORT="8545"' in env_text, env_text
        assert 'ANVIL_PORT="9555"' in env_text, env_text
        override_pos = env_text.find('ANVIL_PORT="9555"')
        default_pos = env_text.find('ANVIL_PORT="8545"')
        assert override_pos > default_pos, env_text


def test_anvil_compose_command_is_single_element_list_so_sh_c_keeps_flags() -> None:
    """foundry's ENTRYPOINT is ["/bin/sh", "-c"]: command must be a 1-elem list.

    The foundry image's ENTRYPOINT is ["/bin/sh", "-c"]; if compose's
    `command:` is a string, compose tokenizes it into multiple argv elements
    and the resulting exec is `/bin/sh -c anvil --host 0.0.0.0 --port 8545`,
    where sh -c uses only the FIRST non-option arg as the script (anvil)
    and the rest become positional parameters $0, $1, ... — anvil runs
    without flags and binds to its default 127.0.0.1:8545. Rendering the
    command as a single-element list keeps the whole command line in argv[0]
    so sh -c runs the intended script.
    """
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
        parsed = yaml.safe_load(compose_text)
        anvil_command = parsed["services"]["anvil"]["command"]
        assert isinstance(anvil_command, list), f"command must be a list, got {type(anvil_command).__name__}: {anvil_command!r}"
        assert len(anvil_command) == 1, f"command must be single-element, got {anvil_command!r}"
        assert anvil_command[0] == "anvil --host 0.0.0.0 --port ${ANVIL_PORT:-8545}", anvil_command[0]
        # Guard against accidental regression to the folded-scalar / string form
        # that compose would tokenize back into a multi-arg argv.
        assert "command: >-" not in compose_text, compose_text
        assert "command: anvil --host" not in compose_text, compose_text


def test_shutdown_helper_is_rendered_and_invoked() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        helper_file = output_root / "_lib" / "graceful_shutdown.sh"
        test_file = output_root / "tests" / "30_hardhat_test.sh"
        assert helper_file.exists(), "missing graceful shutdown helper"
        assert test_file.exists(), "missing hardhat test runner"

        helper_text = helper_file.read_text(encoding="utf-8")
        assert "graceful_shutdown()" in helper_text
        assert "kill -TERM" in helper_text

        test_text = test_file.read_text(encoding="utf-8")
        assert '. "${ROOT_DIR}/_lib/graceful_shutdown.sh"' in test_text
        assert "graceful_shutdown" in test_text
        assert "npx hardhat test --network localhost" in test_text


def test_compose_dockerfile_path_tracks_output_root_name() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "custom-output"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
        assert "dockerfile: custom-output/Dockerfile.app" in compose_text


def test_env_overrides_propagate_into_validate_env_and_compose() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        payload = _manifest_payload()
        payload["env_overrides"] = {
            "CI": "true",
            "HARDHAT_NETWORK": "hardhat",
            "HARDHAT_TEST_CMD": "npx hardhat test",
            "RPC_URL_ETHEREUM": "https://example.invalid/eth",
        }
        _write_yaml(manifest_path, payload)

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        env_text = (output_root / "validate.env").read_text(encoding="utf-8")
        assert 'CI="true"' in env_text, env_text
        assert 'HARDHAT_NETWORK="hardhat"' in env_text, env_text
        assert 'HARDHAT_TEST_CMD="npx hardhat test"' in env_text, env_text
        assert 'RPC_URL_ETHEREUM="https://example.invalid/eth"' in env_text, env_text
        for line in env_text.splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            assert '="' in line and line.endswith('"'), f"unquoted validate.env line: {line}"

        compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
        # Manifest overrides must beat the compose host-shell fallbacks. When the
        # manifest sets an override, the compose `environment:` block must carry
        # the literal override value (not a `${VAR:-default}` interpolation that
        # depends on the harness host shell).
        assert 'HARDHAT_NETWORK: "hardhat"' in compose_text, compose_text
        assert 'HARDHAT_TEST_CMD: "npx hardhat test"' in compose_text, compose_text
        assert 'CI: "true"' in compose_text, compose_text
        assert 'RPC_URL_ETHEREUM: "https://example.invalid/eth"' in compose_text, compose_text
        # The manifest override must replace the host-shell fallback for the
        # exact key it covers; any remaining `${HARDHAT_NETWORK:-...}` would
        # silently revert the override at compose interpolation time.
        assert "${HARDHAT_NETWORK:-localhost}" not in compose_text, compose_text
        assert "${HARDHAT_TEST_CMD:-" not in compose_text, compose_text


def test_env_overrides_default_compose_falls_back_to_host_shell_when_unset() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
        # No env_overrides → preserve previous default behavior so existing
        # consumer manifests render byte-compatibly.
        assert 'HARDHAT_NETWORK: "${HARDHAT_NETWORK:-localhost}"' in compose_text, compose_text
        assert 'HARDHAT_TEST_CMD: "${HARDHAT_TEST_CMD:-npx hardhat test --network localhost}"' in compose_text, compose_text


def test_rpc_probe_is_skipped_for_in_process_hardhat_network() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        payload = _manifest_payload()
        payload["env_overrides"] = {
            "HARDHAT_NETWORK": "hardhat",
        }
        _write_yaml(manifest_path, payload)

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        rpc_probe = (output_root / "tests" / "25_rpc_probe.sh").read_text(encoding="utf-8")
        assert "# SKIP manifest selects in-process Hardhat network" in rpc_probe, rpc_probe
        # The skip path must not perform any Anvil RPC traffic.
        assert "docker compose" not in rpc_probe, rpc_probe
        assert "http://anvil" not in rpc_probe, rpc_probe


def test_rpc_probe_runs_when_manifest_does_not_select_in_process_hardhat() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        rpc_probe = (output_root / "tests" / "25_rpc_probe.sh").read_text(encoding="utf-8")
        assert "# SKIP manifest selects in-process Hardhat network" not in rpc_probe
        assert "docker compose" in rpc_probe
        # Failure diagnostics must surface curl exit/stderr so a regression of
        # the "empty response" mode is actionable rather than opaque.
        assert "##CURL_EXIT=" in rpc_probe
        assert "curl exit" in rpc_probe


def test_hardhat_test_runner_does_not_clobber_container_env_with_host_shell_value() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        runner_text = (output_root / "tests" / "30_hardhat_test.sh").read_text(encoding="utf-8")
        # `docker compose exec -T -e HARDHAT_TEST_CMD=...` would re-export the
        # harness host shell value into the container and silently override the
        # manifest-driven container env. The runner must rely on the container
        # env (set via env_file + compose environment) instead.
        assert "-e HARDHAT_TEST_CMD" not in runner_text, runner_text
        # Runner must source validate.env so failure diagnostics report the
        # actual command that ran inside the container.
        assert '"${ROOT_DIR}/validate.env"' in runner_text, runner_text
        # `eval` was replaced with `sh -c "${cmd}"` to avoid double-expansion
        # surprises; assert the eval form does not regress.
        assert "eval " not in runner_text, runner_text


def test_env_overrides_escape_shell_metacharacters_in_validate_env() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        payload = _manifest_payload()
        # validate.env is sourced by 30_hardhat_test.sh, so values containing
        # shell metacharacters must be escaped to prevent host-side command
        # substitution / variable expansion.
        payload["env_overrides"] = {
            "WITH_DOLLAR": "value with $HOME and ${PATH}",
            "WITH_BACKTICK": "value with `whoami` substitution",
            "WITH_QUOTE": 'value with "quoted" segment',
            "WITH_BACKSLASH": "value with \\backslash",
        }
        _write_yaml(manifest_path, payload)

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        env_text = (output_root / "validate.env").read_text(encoding="utf-8")
        # `$` is escaped as `\$` so bash double-quoted sourcing keeps the literal.
        assert r'WITH_DOLLAR="value with \$HOME and \${PATH}"' in env_text, env_text
        # Backticks are escaped as `\`` to avoid command substitution on source.
        assert r'WITH_BACKTICK="value with \`whoami\` substitution"' in env_text, env_text
        # Embedded double-quotes are escaped.
        assert r'WITH_QUOTE="value with \"quoted\" segment"' in env_text, env_text
        # Backslashes are doubled so a single literal `\` round-trips.
        assert r'WITH_BACKSLASH="value with \\backslash"' in env_text, env_text


def test_env_overrides_escape_dollar_for_compose_interpolation() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        payload = _manifest_payload()
        # Docker Compose performs `${VAR}` interpolation on values in the
        # `environment:` block; `$` must be escaped as `$$` so a manifest
        # override that itself contains a `$` is preserved literally inside the
        # container instead of being substituted from the harness host env.
        payload["env_overrides"] = {
            "HARDHAT_TEST_CMD": "npx hardhat test $@",
            "HARDHAT_NETWORK": "fork-of-${UPSTREAM_NETWORK}",
            "EXTRA_VAR": "literal-$value",
        }
        _write_yaml(manifest_path, payload)

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
        assert 'HARDHAT_TEST_CMD: "npx hardhat test $$@"' in compose_text, compose_text
        assert 'HARDHAT_NETWORK: "fork-of-$${UPSTREAM_NETWORK}"' in compose_text, compose_text
        assert 'EXTRA_VAR: "literal-$$value"' in compose_text, compose_text

        # Compose YAML must still round-trip through PyYAML cleanly.
        parsed = yaml.safe_load(compose_text)
        assert parsed["services"]["app"]["environment"]["EXTRA_VAR"] == "literal-$$value"


def test_app_service_and_rpc_url_env_overrides_take_effect_in_compose() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        payload = _manifest_payload()
        # Compose's `environment:` block beats `env_file`, so APP_SERVICE and
        # RPC_URL overrides in validate.env alone would be silently ignored.
        # The compose template must bake manifest overrides for these keys too.
        payload["env_overrides"] = {
            "APP_SERVICE": "custom-app",
            "RPC_URL": "https://example.invalid/rpc",
        }
        _write_yaml(manifest_path, payload)

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
        assert 'APP_SERVICE: "custom-app"' in compose_text, compose_text
        assert 'RPC_URL: "https://example.invalid/rpc"' in compose_text, compose_text
        # Default fallbacks must be replaced when the manifest overrides them.
        assert "${APP_SERVICE:-app}" not in compose_text, compose_text
        assert "${RPC_URL:-http://anvil:" not in compose_text, compose_text


def test_rpc_probe_inner_shell_captures_curl_exit_without_set_e() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        rpc_probe = (output_root / "tests" / "25_rpc_probe.sh").read_text(encoding="utf-8")
        # Locate the inner `/bin/sh -c '...'` block and check it specifically;
        # the outer harness script keeps `set -euo pipefail` at the top.
        inner_marker = "/bin/sh -c '"
        inner_start = rpc_probe.find(inner_marker)
        assert inner_start != -1, rpc_probe
        inner_block_end = rpc_probe.find("' >", inner_start)
        assert inner_block_end != -1, rpc_probe
        inner_block = rpc_probe[inner_start:inner_block_end]

        # The inner shell must NOT use `set -e` — that would abort before
        # `printf "##CURL_EXIT=..."` runs on curl failures, so the diagnostic
        # marker would never be written.
        assert "set -eu" not in inner_block, inner_block
        assert "set +e" in inner_block, inner_block
        # Inner shell must capture the curl exit code into a variable, emit it,
        # then exit 0 so docker compose exec succeeds and the host script can
        # parse the marker for diagnostics.
        assert "curl_rc=$?" in inner_block, inner_block
        assert '##CURL_EXIT=%s' in inner_block, inner_block
        assert "exit 0" in inner_block, inner_block


def test_rpc_probe_stderr_diagnostics_prefix_every_line() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        rpc_probe = (output_root / "tests" / "25_rpc_probe.sh").read_text(encoding="utf-8")
        # A multi-line stderr must yield TAP-comment lines for every line, not
        # just the first; loop over lines so consumers see consistent `# ` prefixes.
        assert "while IFS= read -r line" in rpc_probe, rpc_probe
        assert "printf '# stderr: %s\\n' \"${line}\"" in rpc_probe, rpc_probe


def test_rpc_probe_does_not_clobber_container_env_with_host_shell_values() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        rpc_probe = (output_root / "tests" / "25_rpc_probe.sh").read_text(encoding="utf-8")
        non_comment_lines = "\n".join(
            line for line in rpc_probe.splitlines()
            if not line.lstrip().startswith("#")
        )
        # `docker compose exec -T -e RPC_URL=...` re-exports the harness host
        # shell value (which falls back to a default) into the container and
        # silently overrides the manifest-provided container env. The probe
        # must rely on the container env (set via env_file + compose
        # environment) for RPC_URL instead.
        assert "-e RPC_URL" not in non_comment_lines, non_comment_lines
        # The probe must source validate.env so APP_SERVICE / RPC_URL service
        # selection and diagnostics reflect the manifest-provided values.
        assert '"${ROOT_DIR}/validate.env"' in rpc_probe, rpc_probe


def test_schema_rejects_env_overrides_keys_that_are_not_valid_env_var_names() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        payload = _manifest_payload()
        # A key like "FOO:BAR" or "WITH-DASH" is not a POSIX env-var name and
        # would either break the rendered compose YAML or fail to export
        # cleanly inside the container.
        payload["env_overrides"] = {"FOO:BAR": "value"}
        _write_yaml(manifest_path, payload)

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode != 0, result.stdout
        assert "Manifest validation failed" in result.stderr, result.stderr
        assert "env_overrides" in result.stderr, result.stderr


def test_env_overrides_escape_carriage_returns_and_newlines() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        payload = _manifest_payload()
        # A literal newline or CR in an override value would close the YAML
        # double-quoted string mid-line and either silently truncate or break
        # the rendered compose / validate.env file.
        payload["env_overrides"] = {
            "MULTI_LINE": "line1\nline2",
            "WITH_CR": "alpha\rbeta",
        }
        _write_yaml(manifest_path, payload)

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
        # Newlines must be escaped so the YAML stays single-line and
        # syntactically valid; the parsed value will round-trip as the
        # 2-character escape sequence the consumer wrote.
        assert 'MULTI_LINE: "line1\\nline2"' in compose_text, compose_text
        assert 'WITH_CR: "alpha\\rbeta"' in compose_text, compose_text
        # PyYAML must still parse the rendered compose cleanly. YAML's own
        # `\n` escape inside double-quoted strings round-trips a literal `\n`
        # in the source back to a real newline in the parsed value, so the
        # consumer's original newline survives end-to-end without ever
        # spanning multiple source lines.
        parsed = yaml.safe_load(compose_text)
        assert parsed["services"]["app"]["environment"]["MULTI_LINE"] == "line1\nline2"
        assert parsed["services"]["app"]["environment"]["WITH_CR"] == "alpha\rbeta"

        env_text = (output_root / "validate.env").read_text(encoding="utf-8")
        # validate.env is sourced by bash; literal newlines would split the
        # KEY="VALUE" assignment across lines and either fail or leak the rest
        # of the file content into the value.
        assert 'MULTI_LINE="line1\\nline2"' in env_text, env_text
        assert 'WITH_CR="alpha\\rbeta"' in env_text, env_text


def test_rpc_probe_skip_decision_trims_hardhat_network_whitespace() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        payload = _manifest_payload()
        # YAML block scalars / consumer typos commonly leave trailing
        # whitespace; the skip decision must normalize before comparing so a
        # value like "hardhat " still skips the in-process probe.
        payload["env_overrides"] = {"HARDHAT_NETWORK": "  HARDHAT \t"}
        _write_yaml(manifest_path, payload)

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        rpc_probe = (output_root / "tests" / "25_rpc_probe.sh").read_text(encoding="utf-8")
        assert "# SKIP manifest selects in-process Hardhat network" in rpc_probe, rpc_probe

        compose_text = (output_root / "docker-compose.test.yml").read_text(encoding="utf-8")
        # The compose-baked HARDHAT_NETWORK must also be the trimmed,
        # normalized value so the container's hardhat config sees the canonical
        # network name.
        assert 'HARDHAT_NETWORK: "HARDHAT"' in compose_text, compose_text


def _dockerfile_install_script(dockerfile_text: str) -> str:
    """The shell body of the Dockerfile's npm install RUN instruction."""
    lines = dockerfile_text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("RUN if [ -f package-lock.json ]"))
    body: list[str] = []
    for line in lines[start:]:
        body.append(line[len("RUN "):] if not body else line)
        if not line.endswith("\\"):
            break
    return "\n".join(part[:-1] if part.endswith("\\") else part for part in body)


def test_dockerfile_fails_build_when_package_json_missing() -> None:
    # fun-token-multi-chain#579: package.json never reached /workspace, the
    # install step skipped silently, and the failure surfaced later as an npm
    # ENOENT in the test suite. The build must fail at the install step instead.
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        temp_root = Path(td)
        manifest_path = temp_root / "validate.yml"
        output_root = temp_root / "out"
        _write_yaml(manifest_path, _manifest_payload())

        result = _run_renderer(manifest_path, output_root)
        assert result.returncode == 0, result.stderr

        dockerfile_text = (output_root / "Dockerfile.app").read_text(encoding="utf-8")
        assert "skipping npm install" not in dockerfile_text, dockerfile_text
        script = _dockerfile_install_script(dockerfile_text)

        fake_bin = temp_root / "bin"
        fake_bin.mkdir()
        npm_calls = temp_root / "npm_calls"
        fake_npm = fake_bin / "npm"
        fake_npm.write_text(f'#!/bin/sh\necho "$@" >> "{npm_calls}"\n', encoding="utf-8")
        fake_npm.chmod(0o755)
        env = {"PATH": f"{fake_bin}:{os.environ['PATH']}"}

        empty_context = temp_root / "empty"
        empty_context.mkdir()
        missing = subprocess.run(["sh", "-c", script], cwd=empty_context, env=env, text=True, capture_output=True)
        assert missing.returncode == 1, (missing.stdout, missing.stderr)
        assert "harness_error: package.json missing from build context /workspace" in missing.stderr, missing.stderr
        assert not npm_calls.exists(), "npm must not run without package.json"

        project = temp_root / "project"
        project.mkdir()
        (project / "package.json").write_text("{}\n", encoding="utf-8")
        present = subprocess.run(["sh", "-c", script], cwd=project, env=env, text=True, capture_output=True)
        assert present.returncode == 0, (present.stdout, present.stderr)
        assert npm_calls.read_text(encoding="utf-8").split() == ["install"]

        (project / "package-lock.json").write_text("{}\n", encoding="utf-8")
        npm_calls.unlink()
        locked = subprocess.run(["sh", "-c", script], cwd=project, env=env, text=True, capture_output=True)
        assert locked.returncode == 0, (locked.stdout, locked.stderr)
        assert npm_calls.read_text(encoding="utf-8").split() == ["ci"]


def _run_hardhat_test_with_fake_docker(temp_root: Path, precheck_exit: int) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run the rendered 30_hardhat_test.sh with a fake docker on PATH.

    The fake answers the /workspace/package.json precheck with ``precheck_exit``
    and records every other call (the test suite run) in ``suite_calls``.
    """
    manifest_path = temp_root / "validate.yml"
    output_root = temp_root / "validation"
    _write_yaml(manifest_path, _manifest_payload())
    result = _run_renderer(manifest_path, output_root)
    assert result.returncode == 0, result.stderr

    fake_bin = temp_root / "bin"
    fake_bin.mkdir()
    suite_calls = temp_root / "suite_calls"
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'\t*/workspace/package.json*) exit {precheck_exit} ;;\n'
        "esac\n"
        f'echo "$*" >> "{suite_calls}"\n'
        "echo 'suite passed'\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_docker.chmod(0o755)
    env = {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "LOG_DIR": str(temp_root / "logs"),
    }
    # The runner's watchdog leaves a `sleep 300` behind after the suite ends,
    # which would hold a capture pipe open; write to files and kill the
    # process group once the script exits.
    stdout_path = temp_root / "stdout"
    stderr_path = temp_root / "stderr"
    with open(stdout_path, "w", encoding="utf-8") as out, open(stderr_path, "w", encoding="utf-8") as err:
        proc = subprocess.Popen(
            ["bash", str(output_root / "tests" / "30_hardhat_test.sh")],
            cwd=temp_root, env=env, stdout=out, stderr=err, start_new_session=True,
        )
        try:
            returncode = proc.wait(timeout=60)
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    run = subprocess.CompletedProcess(
        proc.args, returncode,
        stdout_path.read_text(encoding="utf-8"), stderr_path.read_text(encoding="utf-8"),
    )
    return run, suite_calls


def test_hardhat_test_reports_missing_project_tree_as_harness_error() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        run, suite_calls = _run_hardhat_test_with_fake_docker(Path(td), 3)
        assert run.returncode == 1, (run.stdout, run.stderr)
        assert "not ok 1 - hardhat test suite" in run.stdout, run.stdout
        assert "# harness_error: project tree not staged at /workspace" in run.stdout, run.stdout
        assert not suite_calls.exists(), "the test suite must not run without the project tree"


def test_hardhat_test_runs_suite_when_project_tree_present() -> None:
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        run, suite_calls = _run_hardhat_test_with_fake_docker(Path(td), 0)
        assert run.returncode == 0, (run.stdout, run.stderr)
        assert "ok 1 - hardhat test suite" in run.stdout, run.stdout
        assert "harness_error" not in run.stdout, run.stdout
        assert suite_calls.read_text(encoding="utf-8").count("exec -T") == 1


def test_hardhat_test_precheck_failure_other_than_missing_file_keeps_old_path() -> None:
    # A precheck that fails for another reason (the service is not running)
    # must not be reported as a missing project tree; the suite run reports it.
    with tempfile.TemporaryDirectory(prefix="render-validation-node-hardhat-") as td:
        run, suite_calls = _run_hardhat_test_with_fake_docker(Path(td), 1)
        assert "harness_error" not in run.stdout, run.stdout
        assert suite_calls.exists(), "the suite run must still be attempted"


def main() -> int:
    tests = [func for name, func in sorted(globals().items()) if name.startswith("test_")]
    failures = 0
    for func in tests:
        name = func.__name__
        try:
            func()
            print(f"PASS {name}")
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {name}: {exc}")
        except Exception as exc:  # pragma: no cover
            failures += 1
            print(f"ERROR {name}: {type(exc).__name__}: {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
