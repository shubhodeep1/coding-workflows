"""forward-merge-stable-to-main.yml must finish its checkout inside its limit.

Issue #10363: the only job had `timeout-minutes: 5` and started with a
full-history checkout (`fetch-depth: 0`) of a repository with about 5,257
branches and 503 tags. That checkout took 4 min 43 s in run 46241815417, and
runs 46216140636, 46262388456 and 46262798404 were cancelled inside it, so
`stable` stayed out of `main` and the promote cycle skipped with
`base_not_ancestor`.

The job now checks out `main` at depth 1 without tags and fetches the full
history of `main` and `stable` only, inside the existing bounded retry, with
a 15-minute limit. lint-plan-archival.yml's two-dot diff needs only the two
commits, so it drops `fetch-depth: 0` too.

The behaviour tests run the real step bodies against a local origin.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

try:
	import yaml
except ImportError:  # pragma: no cover - exercised in containers without PyYAML
	# The pre-push gate runs in a container without PyYAML; fall back to the
	# small block-YAML reader below (same approach as
	# tests/test_check_failure_triage_post_stage.py) instead of skipping.
	yaml = None

REPO_ROOT = Path(__file__).resolve().parent.parent
FORWARD_MERGE = REPO_ROOT / ".github" / "workflows" / "forward-merge-stable-to-main.yml"
PLAN_ARCHIVAL = REPO_ROOT / ".github" / "workflows" / "lint-plan-archival.yml"
CHECK_STEP = "Check whether forward-merge is needed"
DIRECT_STEP = "Attempt direct merge into main"
VERIFY_STEP = "Verify forward-merge landed on main"
ENUMERATE_STEP = "Enumerate added files in PR"
MAIN_REFSPEC = "+refs/heads/main:refs/remotes/origin/main"
STABLE_REFSPEC = "+refs/heads/stable:refs/remotes/origin/stable"


def _indent(line: str) -> int:
	return len(line) - len(line.lstrip(" "))


def _scalar(raw: str):
	"""A plain, quoted or flow-sequence scalar from a workflow line."""
	text = raw.strip()
	if text[:1] in ("'", '"'):
		quote = text[0]
		end = text.find(quote, 1)
		while quote == "'" and end != -1 and text[end + 1:end + 2] == "'":
			end = text.find(quote, end + 2)
		inner = text[1:end] if end != -1 else text[1:]
		return inner.replace("''", "'") if quote == "'" else inner
	comment = text.find(" #")
	if comment != -1:
		text = text[:comment].rstrip()
	if text.startswith("[") and text.endswith("]"):
		return [_scalar(item) for item in text[1:-1].split(",") if item.strip()]
	if text in ("", "~", "null"):
		return None
	if text in ("true", "false"):
		return text == "true"
	if text.lstrip("-").isdigit():
		return int(text)
	return text


def _load_workflow_without_yaml(text: str):
	"""Read the block-YAML subset GitHub workflows here use (mappings,
	sequences, `|`/`>` block scalars, plain/quoted/flow scalars)."""
	lines = text.splitlines()

	def meaningful(i: int) -> int:
		while i < len(lines):
			stripped = lines[i].strip()
			if stripped and not stripped.startswith("#") and stripped != "---":
				return i
			i += 1
		return i

	def block_scalar(header: str, i: int, parent_indent: int):
		body: list[str] = []
		block_indent = None
		while i < len(lines):
			line = lines[i]
			if line.strip():
				if _indent(line) <= parent_indent:
					break
				if block_indent is None:
					block_indent = _indent(line)
				body.append(line[block_indent:])
			else:
				body.append("")
			i += 1
		while body and not body[-1]:
			body.pop()
		if header.startswith(">"):
			value = " ".join(part for part in body if part)
		else:
			value = "\n".join(body)
		if not header.endswith("-") and value:
			value += "\n"
		return value, i

	def value_after(rest: str, i: int, indent: int, allow_same_indent_seq: bool):
		rest_text = rest.strip()
		if rest_text[:1] in ("|", ">"):
			return block_scalar(rest_text.split()[0], i + 1, indent)
		if rest_text and not rest_text.startswith("#"):
			return _scalar(rest_text), i + 1
		nxt = meaningful(i + 1)
		if nxt < len(lines):
			child_indent = _indent(lines[nxt])
			child_is_seq = lines[nxt].lstrip().startswith("-")
			if child_indent > indent or (allow_same_indent_seq and child_indent == indent and child_is_seq):
				return node(nxt)
		return None, i + 1

	def mapping(i: int, indent: int):
		result: dict = {}
		while True:
			i = meaningful(i)
			if i >= len(lines) or _indent(lines[i]) != indent or lines[i].lstrip().startswith("- "):
				return result, i
			content = lines[i].strip()
			if content[:1] in ("'", '"'):
				end = content.find(content[0], 1)
				key, rest = content[1:end], content[end + 1:]
				rest = rest[1:] if rest.startswith(":") else rest
			else:
				key, _, rest = content.partition(":")
			result[key.strip()], i = value_after(rest, i, indent, True)

	def sequence(i: int, indent: int):
		result: list = []
		while True:
			i = meaningful(i)
			if i >= len(lines) or _indent(lines[i]) != indent or not lines[i].lstrip().startswith("-"):
				return result, i
			content = lines[i].strip()[1:].strip()
			if not content:
				item, i = node(meaningful(i + 1))
			elif ": " in content or content.endswith(":"):
				lines[i] = " " * (indent + 2) + content
				item, i = mapping(i, indent + 2)
			else:
				item, i = _scalar(content), i + 1
			result.append(item)

	def node(i: int):
		indent = _indent(lines[i])
		if lines[i].lstrip().startswith("-"):
			return sequence(i, indent)
		return mapping(i, indent)

	start = meaningful(0)
	return node(start)[0] if start < len(lines) else None


def _workflow(path: Path) -> dict:
	text = path.read_text(encoding="utf-8")
	if yaml is None:
		return _load_workflow_without_yaml(text)
	return yaml.safe_load(text)


def _steps(path: Path, job: str) -> list[dict]:
	return _workflow(path)["jobs"][job]["steps"]


def _step(path: Path, job: str, name: str) -> dict:
	for step in _steps(path, job):
		if step.get("name") == name:
			return step
	raise AssertionError(f"step {name!r} not found in {path.name}")


def _checkout(path: Path, job: str) -> dict:
	steps = [s for s in _steps(path, job) if str(s.get("uses", "")).startswith("actions/checkout@")]
	assert len(steps) == 1, path.name
	return steps[0]


def _env() -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "BASH_ENV"}
	env.update(
		{
			"GIT_AUTHOR_NAME": "t",
			"GIT_AUTHOR_EMAIL": "t@example.com",
			"GIT_COMMITTER_NAME": "t",
			"GIT_COMMITTER_EMAIL": "t@example.com",
			"GIT_CONFIG_NOSYSTEM": "1",
			"HOME": env.get("HOME", "/tmp"),
		}
	)
	return env


def _git(repo: Path, *args: str) -> str:
	return subprocess.run(["git", *args], cwd=repo, env=_env(), check=True, text=True, capture_output=True).stdout.strip()


def _commit(repo: Path, name: str) -> str:
	(repo / name).write_text(name + "\n", encoding="utf-8")
	_git(repo, "add", name)
	_git(repo, "commit", "-q", "-m", name)
	return _git(repo, "rev-parse", "HEAD")


def _origin(tmp: Path) -> Path:
	"""A bare origin: main (3 commits), stable = main + 1, an extra branch and a tag."""
	work = tmp / "work"
	work.mkdir()
	_git(work, "init", "-q", "-b", "main")
	for name in ("a", "b", "c"):
		_commit(work, name)
	_git(work, "tag", "-a", "v1.0.0", "-m", "v1.0.0")
	_git(work, "checkout", "-q", "-b", "other")
	_commit(work, "other")
	_git(work, "checkout", "-q", "-b", "stable", "main")
	_commit(work, "fix")
	origin = tmp / "origin.git"
	_git(tmp, "clone", "-q", "--bare", str(work), str(origin))
	_git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
	return origin


def _shallow_checkout(tmp: Path, origin: Path) -> Path:
	"""What actions/checkout does with ref: main, fetch-depth: 1, fetch-tags: false."""
	clone = tmp / "clone"
	clone.mkdir()
	_git(clone, "init", "-q")
	_git(clone, "remote", "add", "origin", f"file://{origin}")
	_git(clone, "fetch", "-q", "--no-tags", "--depth=1", "origin", MAIN_REFSPEC)
	_git(clone, "checkout", "-q", "-B", "main", "refs/remotes/origin/main")
	assert _git(clone, "rev-parse", "--is-shallow-repository") == "true"
	return clone


def test_job_limit_leaves_room_for_the_checkout() -> None:
	job = _workflow(FORWARD_MERGE)["jobs"]["forward-merge"]
	assert int(job["timeout-minutes"]) >= 15


def test_checkout_is_shallow_and_tagless() -> None:
	checkout = _checkout(FORWARD_MERGE, "forward-merge")
	with_ = checkout.get("with", {})
	assert with_.get("ref") == "main"
	assert str(with_.get("fetch-depth", 1)) != "0", "full-history checkout of every branch and tag (issue #10363)"
	assert with_.get("fetch-tags") in (None, False, "false")


def test_check_step_fetches_main_and_stable_only() -> None:
	body = _step(FORWARD_MERGE, "forward-merge", CHECK_STEP)["run"]
	assert _step(FORWARD_MERGE, "forward-merge", CHECK_STEP).get("id") == "check"
	assert "${{" not in body
	assert "--no-tags" in body and "--unshallow" in body
	assert MAIN_REFSPEC in body and STABLE_REFSPEC in body
	assert 'while [ "$fetch_attempt" -le 3 ]' in body
	assert "git rev-parse --is-shallow-repository" in body
	assert "git fetch origin stable main" not in body


def test_direct_and_verify_steps_fetch_without_tags() -> None:
	for name in (DIRECT_STEP, VERIFY_STEP):
		body = _step(FORWARD_MERGE, "forward-merge", name)["run"]
		assert "git fetch --no-tags origin" in body, name
		assert MAIN_REFSPEC in body and STABLE_REFSPEC in body, name
		assert 'while [ "$fetch_attempt" -le 3 ]' in body, name


def test_check_step_unshallows_two_refs_and_counts_ahead() -> None:
	body = _step(FORWARD_MERGE, "forward-merge", CHECK_STEP)["run"]
	with tempfile.TemporaryDirectory() as raw:
		tmp = Path(raw)
		origin = _origin(tmp)
		clone = _shallow_checkout(tmp, origin)
		output = tmp / "out.txt"
		output.write_text("", encoding="utf-8")
		env = _env()
		env["GITHUB_OUTPUT"] = str(output)
		proc = subprocess.run(["bash", "-c", body], cwd=clone, env=env, text=True, capture_output=True, timeout=120)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert "ahead=1" in output.read_text(encoding="utf-8")
		assert _git(clone, "rev-parse", "--is-shallow-repository") == "false"
		assert _git(clone, "rev-list", "--count", "refs/remotes/origin/main") == "3"
		assert _git(clone, "tag", "-l") == ""
		remote_refs = _git(clone, "for-each-ref", "--format=%(refname)", "refs/remotes/origin/").split()
		assert sorted(remote_refs) == ["refs/remotes/origin/main", "refs/remotes/origin/stable"]
		_git(clone, "merge-base", "--is-ancestor", "refs/remotes/origin/main", "refs/remotes/origin/stable")


def test_check_step_fails_when_the_fetch_keeps_failing() -> None:
	body = _step(FORWARD_MERGE, "forward-merge", CHECK_STEP)["run"].replace('sleep "${backoff}"', "true")
	with tempfile.TemporaryDirectory() as raw:
		tmp = Path(raw)
		origin = _origin(tmp)
		clone = _shallow_checkout(tmp, origin)
		_git(clone, "remote", "set-url", "origin", f"file://{tmp / 'missing.git'}")
		env = _env()
		env["GITHUB_OUTPUT"] = str(tmp / "out.txt")
		proc = subprocess.run(["bash", "-c", body], cwd=clone, env=env, text=True, capture_output=True, timeout=120)
	assert proc.returncode != 0
	assert "Failed to fetch origin/stable + origin/main after 3 attempts" in proc.stdout


def test_plan_archival_lint_drops_full_history() -> None:
	checkout = _checkout(PLAN_ARCHIVAL, "lint")
	assert str(checkout.get("with", {}).get("fetch-depth", 1)) != "0"
	assert int(_workflow(PLAN_ARCHIVAL)["jobs"]["lint"]["timeout-minutes"]) == 5
	body = _step(PLAN_ARCHIVAL, "lint", ENUMERATE_STEP)["run"]
	assert "${{" not in body
	assert "^[0-9a-f]{40}$" in body
	assert 'git fetch --no-tags --depth=1 origin "${BASE_SHA}" "${HEAD_SHA}"' in body
	assert 'while [ "$fetch_attempt" -le 3 ]' in body


def test_plan_archival_enumerate_step_lists_added_files_from_a_shallow_checkout() -> None:
	with tempfile.TemporaryDirectory() as raw:
		tmp = Path(raw)
		origin = _origin(tmp)
		clone = _shallow_checkout(tmp, origin)
		out_dir = tmp / "lint"
		out_dir.mkdir()
		body = _step(PLAN_ARCHIVAL, "lint", ENUMERATE_STEP)["run"].replace("/tmp/plan-archival-lint", str(out_dir))
		env = _env()
		env["BASE_SHA"] = _git(Path(origin), "rev-parse", "refs/heads/main")
		env["HEAD_SHA"] = _git(Path(origin), "rev-parse", "refs/heads/stable")
		proc = subprocess.run(["bash", "-c", body], cwd=clone, env=env, text=True, capture_output=True, timeout=120)
		assert proc.returncode == 0, proc.stdout + proc.stderr
		assert (out_dir / "added.txt").read_text(encoding="utf-8").split() == ["fix"]
		env["HEAD_SHA"] = "--upload-pack=touch /tmp/x"
		bad = subprocess.run(["bash", "-c", body], cwd=clone, env=env, text=True, capture_output=True, timeout=120)
	assert bad.returncode != 0
	assert "not a 40-hex commit id" in bad.stdout
