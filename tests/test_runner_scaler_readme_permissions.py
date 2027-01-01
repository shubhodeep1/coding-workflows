"""README lists every GitHub App permission the runner scaler needs (Refs #11583, issue #11617)."""

from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
GITHUB_APP = ROOT / "tools" / "runner_scaler" / "runner_scaler" / "github_app.py"


def _app_secrets_bullet() -> str:
	lines = README.read_text(encoding="utf-8").splitlines()
	for index, line in enumerate(lines):
		if line.startswith("- ") and "`RUNNER_SCALER_GH_APP_ID`" in line and "`RUNNER_SCALER_GH_APP_PRIVATE_KEY`" in line:
			collected = [line]
			for follow in lines[index + 1:]:
				if follow.startswith("- ") or not follow.strip():
					break
				collected.append(follow)
			return " ".join(" ".join(collected).split())
	raise AssertionError("README has no RUNNER_SCALER_GH_APP_ID / RUNNER_SCALER_GH_APP_PRIVATE_KEY bullet")


def test_readme_app_permissions_include_variables():
	bullet = _app_secrets_bullet()
	assert "Variables read and write" in bullet
	assert "RUNNER_SCALER_CI_OVERFLOW_VARIABLE" in bullet
	for permission in ("Actions read and write", "Administration read and write", "Checks read", "Metadata read"):
		assert permission in bullet, permission


def test_scaler_code_still_needs_variables_permission():
	source = GITHUB_APP.read_text(encoding="utf-8")
	assert "def set_variable" in source
	assert '"Variables: write"' in source
