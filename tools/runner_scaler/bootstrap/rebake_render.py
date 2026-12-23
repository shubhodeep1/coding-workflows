"""Helpers for rebake.sh: render runner-boot.sh for bake, verify and
fingerprint runs, and read or change the scaler app's spec (doctl JSON)."""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone

PLACEHOLDERS = {"__RUNNER_JIT_CONFIG__": "BAKE", "__BOOT_REPORT_URL__": "", "__BOOT_REPORT_TOKEN__": ""}
MAIN_CALL = 'main "$@"'
# Placeholders a mode fills on top of PLACEHOLDERS (issue #11568): verify boots
# the snapshot with the ci profile, so self_check also runs ci_parity_check and
# an image that cannot serve CI is never promoted. bake and fingerprint keep
# the placeholder, which means the consumer profile.
MODE_PLACEHOLDERS = {"verify": {"__RUNNER_PROFILE__": "ci"}}
# The ci_parity_check branch that honours the verify tail's skip switch; a
# boot script without it gets no MODE_PLACEHOLDERS (see render()).
CI_PARITY_SKIP_GUARD = '"${CI_PARITY_SKIP_MEMORY:-0}" != "1"'

# Replaces the final `main "$@"` call. Verify mode reuses the script's own
# checks on a droplet booted from the snapshot, but stays on and exits on any
# failure (fail_boot is redefined), so only a passing image powers off.
TAILS = {
	"bake": MAIN_CALL,
	"fingerprint": "bake_fingerprint",
	"verify": """# rebake.sh verify mode: power off only when the baked image passes.
if [ -n "${BAKE_SSH_KEY}" ]; then
	install -d -m 0700 /root/.ssh && printf '%s\\n' "${BAKE_SSH_KEY}" > /root/.ssh/authorized_keys2 && chmod 600 /root/.ssh/authorized_keys2
	# The bake expires root's password (chage -d 0), which refuses every
	# non-interactive login; unexpire it so rebake.sh can read a failure.
	chage -d "$(date +%F)" root || true
fi
fail_boot()
{
	console "outcome=verify_failed reason=$1"
	exit 1
}
is_baked || fail_boot not_baked
systemctl enable --now docker > /dev/null 2>&1 || fail_boot docker_start_failed
create_runner_user || fail_boot runner_user_failed
# Issue #11568 (Q1 A): the verify droplet runs on the bake size, so the
# ci-profile memory floors (droplet size, not image content) are skipped here;
# every other ci_parity_check check runs, after the consumer checks.
CI_PARITY_SKIP_MEMORY=1
self_check
runuser -u "${RUNNER_USER}" -- codex --version | grep -qF "${BAKE_CODEX_VERSIONS[-1]}" || fail_boot codex_missing
for image in "${BAKE_DOCKER_IMAGES[@]}"; do
	docker image inspect "${image}" > /dev/null 2>&1 || fail_boot "docker_image_missing_${image}"
done
for series in "${BAKE_PYTHON_SERIES[@]}"; do
	compgen -G "${TOOL_CACHE_DIR}/Python/${series}.*/x64.complete" > /dev/null || fail_boot "python_missing_${series}"
done
for repo in "${BAKE_REPOS[@]}"; do
	name="${repo#*/}"
	dir="${WORK_DIR}/${name}/${name}"
	[ "$(runuser -u "${RUNNER_USER}" -- git -C "${dir}" config --get remote.origin.url 2> /dev/null)" = "https://github.com/${repo}" ] || fail_boot "repo_missing_${name}"
	runuser -u "${RUNNER_USER}" -- git -C "${dir}" rev-parse -q --verify HEAD > /dev/null || fail_boot "repo_broken_${name}"
done
# DigitalOcean's cloud-init writes an empty authorized_keys on a droplet
# created without SSH keys; only a key left in it means the bake leaked one.
[ ! -s /root/.ssh/authorized_keys ] || fail_boot bake_key_left
[ ! -e "${BAKE_REPO_INBOX}" ] || fail_boot repo_inbox_left
console "outcome=verified fingerprint=$(bake_fingerprint)"
sync || true
shutdown -h now || poweroff -f""",
}


REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
SSH_KEY_RE = re.compile(r"ssh-ed25519 [A-Za-z0-9+/=]+")


def preload_settings(mode: str, environ: dict[str, str]) -> str:
	"""BAKE_REPOS and BAKE_SSH_KEY (bake and verify) from REBAKE_REPOS and REBAKE_SSH_KEY."""
	repos = environ.get("REBAKE_REPOS", "").replace(",", " ").split()
	if mode not in ("bake", "verify") or not repos:
		return ""
	for repo in repos:
		if not REPO_RE.fullmatch(repo):
			raise SystemExit(f"bad repository {repo!r} in REBAKE_REPOS")
	lines = ["BAKE_REPOS=(" + " ".join(repos) + ")"]
	# verify gets the key too, in authorized_keys2 (the image check is only
	# about authorized_keys), so rebake.sh can read why a verify failed.
	if mode in ("bake", "verify"):
		key = " ".join(environ.get("REBAKE_SSH_KEY", "").split()[:2])
		if not SSH_KEY_RE.fullmatch(key):
			raise SystemExit("REBAKE_SSH_KEY must be an ssh-ed25519 public key when REBAKE_REPOS is set")
		lines.append(f"BAKE_SSH_KEY='{key}'")
	return "\n".join(lines) + "\n"


def render(path: str, mode: str, environ: dict[str, str] | None = None) -> str:
	text = open(path, encoding="utf-8").read()
	for placeholder, value in PLACEHOLDERS.items():
		if text.count(placeholder) != 1:
			raise SystemExit(f"expected one {placeholder} in {path}")
		text = text.replace(placeholder, value)
	mode_placeholders = MODE_PLACEHOLDERS.get(mode, {})
	if mode_placeholders and CI_PARITY_SKIP_GUARD not in text:
		# rebake.sh renders the boot script of the app's deploy ref with this
		# (default-branch) renderer. An older script ignores CI_PARITY_SKIP_MEMORY
		# and would fail the memory floors on the bake-size droplet, so verify
		# keeps the consumer-only self-check until the deploy ref catches up.
		print(f"rebake_render: {path} predates CI_PARITY_SKIP_MEMORY; {mode} keeps the consumer profile", file=sys.stderr)
		mode_placeholders = {}
	for placeholder, value in mode_placeholders.items():
		if text.count(placeholder) != 1:
			raise SystemExit(f"expected one {placeholder} in {path}")
		text = text.replace(placeholder, value)
	body = text.rstrip("\n")
	if not body.endswith("\n" + MAIN_CALL):
		raise SystemExit(f"{path} must end with {MAIN_CALL}")
	settings = preload_settings(mode, os.environ if environ is None else environ)
	return body[: -len(MAIN_CALL)] + settings + TAILS[mode] + "\n"


def _services(spec: dict) -> list:
	return spec.get("services") or spec.get("workers") or []


def _envs(spec: dict) -> list:
	envs = []
	for service in _services(spec):
		envs.extend(service.get("envs") or [])
	return envs + list(spec.get("envs") or [])


def spec_field(spec: dict, field: str) -> str:
	if field == "git_ref":
		for service in _services(spec):
			source = service.get("github") or service.get("git") or {}
			if source.get("branch"):
				return source["branch"]
		raise SystemExit("no git branch in the app spec")
	for env in _envs(spec):
		if env.get("key") == field:
			return str(env.get("value") or "")
	return ""


def set_image(spec: dict, image: str) -> dict:
	found = 0
	for env in _envs(spec):
		if env.get("key") == "RUNNER_SCALER_IMAGE":
			env["value"] = image
			found += 1
	if found != 1:
		raise SystemExit(f"expected one RUNNER_SCALER_IMAGE in the app spec, found {found}")
	return spec


def age_hours(created_at: str) -> int:
	created = datetime.fromisoformat(created_at.strip().replace("Z", "+00:00"))
	return int((datetime.now(timezone.utc) - created).total_seconds() // 3600)


def main(argv: list[str]) -> None:
	command = argv[1]
	if command == "render":
		sys.stdout.write(render(argv[2], argv[3]))
	elif command == "spec-field":
		print(spec_field(json.load(open(argv[2], encoding="utf-8")), argv[3]))
	elif command == "set-image":
		print(json.dumps(set_image(json.load(open(argv[2], encoding="utf-8")), argv[3]), indent=2))
	elif command == "age-hours":
		print(age_hours(argv[2]))
	else:
		raise SystemExit(f"unknown command {command}")


if __name__ == "__main__":
	main(sys.argv)
