#!/usr/bin/env bash
# Body of the "Restore same-head partial resume state" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# under GitHub's 512,000-byte workflow file limit (a larger file never
# starts runs). The step sources this file in its own shell, so the step's
# if:, env: and continue-on-error: stay in the workflow; edit those there.
set -euo pipefail

current_head_sha="$(git rev-parse HEAD 2>/dev/null || true)"
if [ -z "${current_head_sha}" ]; then
  echo "::warning::Unable to resolve git HEAD for partial-resume restore; continuing without same-head resume state."
fi

resume_round_limit="${REVIEW_MAX_RESUME_ROUNDS:-3}"
if ! [[ "${resume_round_limit}" =~ ^[1-9][0-9]*$ ]]; then
  echo "::warning::Invalid REVIEW_MAX_RESUME_ROUNDS='${resume_round_limit}'; falling back to 3."
  resume_round_limit=3
fi

resume_env_file="$(mktemp)"
# Issue #12039: log lines from the heredoc go here, because its stdout is
# the GITHUB_ENV payload.
resume_log_file="$(mktemp)"
# Issue #12039: the gate's terminal_rearm_reason, passed through the step's
# env: block. Empty default: main's YAML running a PR-head copy of this helper
# does not set it, which keeps today's restore.
GATE_REARM_REASON="${AUTOFIX_GATE_TERMINAL_REARM_REASON:-}" \
RESUME_LOG_FILE="${resume_log_file}" \
CURRENT_HEAD_SHA="${current_head_sha}" \
CURRENT_BASE_REF="${RETARGETED_BASE_REF:-}" \
CURRENT_BASE_UPDATED_AT="${RETARGETED_BASE_UPDATED_AT:-}" \
CURRENT_BASE_RETARGETED="${RETARGETED_BASE_THIS_RUN:-false}" \
RESUME_ROUND_LIMIT="${resume_round_limit}" \
CURRENT_PREVIOUS_REVIEWS_DIR="${PREVIOUS_REVIEWS_DIR:-}" \
CURRENT_RUNTIME_DIR="${RUNTIME_DIR:-}" \
PYTHONSAFEPATH=1 PYTHONDONTWRITEBYTECODE=1 python3 - <<'PY' > "${resume_env_file}"
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

# Issue #12039: the reasons the review gate re-arms a terminal head for one
# more review. Anything else is treated as no re-arm (fail closed).
# Issue #12765: security_hold_resume is the security-hold sweep's dispatch.
ALLOWED_REARM_REASONS = ("force_review", "final_ci_failed", "stall_retrigger", "security_hold_resume")


def bool_to_env(value: bool) -> str:
    return "true" if value else "false"


def parse_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    parsed: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            parsed.append(item.strip())
    return parsed


def parse_bool(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default


def sanitize_round(value: object) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return parsed if parsed >= 0 else 0


def optional_path(value: str) -> Path | None:
    value = value.strip()
    return Path(value) if value else None


def restore_cached_artifacts(source_dir: Path | None, destination_dir: Path | None) -> int:
    restored = 0
    if source_dir is None or destination_dir is None or not source_dir.is_dir():
        return restored
    try:
        destination_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(
            f"::warning::Could not prepare resume artifact directory {destination_dir}: {exc}",
            file=sys.stderr,
        )
        return restored
    for source_path in sorted(source_dir.iterdir()):
        if not source_path.is_file():
            continue
        try:
            shutil.copy2(source_path, destination_dir / source_path.name)
        except OSError as exc:
            print(
                f"::warning::Could not restore same-head artifact {source_path} -> {destination_dir / source_path.name}: {exc}",
                file=sys.stderr,
            )
            continue
        restored += 1
    return restored


def payload_rearm_reason(payload: dict[str, object]) -> str:
    # Markers written before issue #12039 have no rearm_reason: not re-armed.
    value = payload.get("rearm_reason")
    if isinstance(value, str) and value.strip() in ALLOWED_REARM_REASONS:
        return value.strip()
    return ""


def log_token(value: object) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(value))[:80] or "unknown"


def mark_rearm_used(marker_path: Path, payload: dict[str, object], reason: str) -> bool:
    """Write the gate's re-arm reason into the selected marker in place.

    This runs before any review work, so the record that the re-arm was used
    survives a re-armed run that never reaches partial finalize (a clean
    "not-edited" run, a cancellation, a timeout, a hard failure): the
    always() ledger cache save keeps the marked marker, and a later or queued
    force_review dispatch then sees force_review_already_used. The old
    same-head round folders are pruned only by partial finalize, when the
    re-armed run writes its own round-1 marker. Returns False on any error,
    and the caller then keeps the terminal restore (fail closed).
    """
    updated = dict(payload)
    updated["rearm_reason"] = reason
    tmp_path = marker_path.with_name(marker_path.name + ".rearm.tmp")
    try:
        if marker_path.is_symlink() or marker_path.parent.is_symlink():
            raise OSError("marker or its folder is a symlink")
        tmp_path.unlink(missing_ok=True)
        tmp_path.write_text(json.dumps(updated, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_path, marker_path)
    except OSError as exc:
        print(
            f"::warning::Could not record the terminal re-arm in {marker_path}; keeping the cached terminal state: {exc}",
            file=sys.stderr,
        )
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    return True


log_lines: list[str] = []
gate_rearm_reason = os.environ.get("GATE_REARM_REASON", "").strip()
if gate_rearm_reason and gate_rearm_reason not in ALLOWED_REARM_REASONS:
    print(
        "::warning::Ignoring an unknown terminal re-arm reason from the review gate; a cached terminal state stays terminal.",
        file=sys.stderr,
    )
    gate_rearm_reason = ""

current_head_sha = os.environ.get("CURRENT_HEAD_SHA", "").strip()
current_base_ref = os.environ.get("CURRENT_BASE_REF", "").strip()
current_base_updated_at = os.environ.get("CURRENT_BASE_UPDATED_AT", "").strip()
current_base_retargeted = os.environ.get("CURRENT_BASE_RETARGETED") == "true"
resume_round_limit = os.environ.get("RESUME_ROUND_LIMIT", "3").strip() or "3"
pr_number = os.environ.get("PR_NUMBER", "").strip() or "0"
marker_root = Path(f".ai/review_runtime/pr-{pr_number}")
current_previous_reviews_dir = optional_path(os.environ.get("CURRENT_PREVIOUS_REVIEWS_DIR", ""))
current_runtime_dir = optional_path(os.environ.get("CURRENT_RUNTIME_DIR", ""))

selected_payload: dict[str, object] | None = None
selected_marker: Path | None = None
selected_sort_key: tuple[int, int, str] = (-1, -1, "")
if current_head_sha and marker_root.is_dir():
    for marker_path in sorted(marker_root.glob("round-*/partial_finalize.json")):
        try:
            payload = json.loads(marker_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        head_sha = payload.get("head_sha")
        if not isinstance(head_sha, str) or head_sha.strip() != current_head_sha:
            continue
        marker_base = payload.get("base_ref")
        if marker_base and marker_base != current_base_ref:
            continue
        # Cache restoration can change mtime, and PR updated_at is
        # not a base-change timestamp. Legacy state is unverifiable.
        if not marker_base:
            continue
        resume_round = sanitize_round(payload.get("resume_round"))
        try:
            marker_mtime_ns = marker_path.stat().st_mtime_ns
        except OSError:
            marker_mtime_ns = -1
        sort_key = (resume_round, marker_mtime_ns, marker_path.as_posix())
        if sort_key > selected_sort_key:
            selected_sort_key = sort_key
            selected_payload = payload
            selected_marker = marker_path

exports = {
    "AUTOFIX_RESUME_RESTORED": "false",
    "AUTOFIX_RESUME_TERMINAL": "false",
    "AUTOFIX_RESUME_ROUND": "0",
    "AUTOFIX_RESUME_ROUND_LIMIT": resume_round_limit,
    "AUTOFIX_RESUME_STATE": "fresh",
    "AUTOFIX_RESUME_SHOULD_CONTINUE": "false",
    "AUTOFIX_RESUME_HEAD_SHA": current_head_sha,
    "AUTOFIX_RESUME_COMPLETED_SCOPE": "",
    "AUTOFIX_RESUME_INCOMPLETE_SCOPE": "",
    "AUTOFIX_RESUME_PROGRESS_FINGERPRINT": "",
    "AUTOFIX_RESUME_REASON": "",
    "AUTOFIX_RESUME_PHASE": "",
    "AUTOFIX_RESUME_COMMENT_POSTED": "false",
    "AUTOFIX_RESUME_MARKER_FILE": "",
    "AUTOFIX_RESUME_RESTORED_ARTIFACT_COUNT": "0",
    "AUTOFIX_RESUME_REARM_REASON": "",
}

if selected_payload is not None and selected_marker is not None:
    resume_state = selected_payload.get("resume_state")
    if not isinstance(resume_state, str) or not resume_state.strip():
        resume_state = "resumable"
    resume_state = resume_state.strip()
    resume_should_continue = parse_bool(
        selected_payload.get("resume_should_continue"),
        default=(resume_state == "resumable"),
    )
    # Issue #12039: decide the re-arm before any cached artifact is copied.
    # A terminal state plus a gate re-arm reason starts a fresh round, except
    # force_review on a chain that force_review already re-armed (one full
    # review per head). Resumable states restore as before.
    selected_rearm_reason = payload_rearm_reason(selected_payload)
    force_review_already_used = (
        gate_rearm_reason == "force_review"
        and not resume_should_continue
        and selected_rearm_reason == "force_review"
    )
    rearm_fresh = bool(gate_rearm_reason) and not resume_should_continue and not force_review_already_used
    # A force_review already recorded for this head stays recorded: a later
    # final_ci_failed or stall_retrigger re-arm must not erase it, or the
    # next force_review dispatch would get a second full review.
    effective_rearm_reason = "force_review" if selected_rearm_reason == "force_review" else gate_rearm_reason
    # Record the re-arm before any work runs; if that fails, keep the
    # terminal restore so a run that ends without finalize cannot re-arm again.
    rearm_mark_failed = rearm_fresh and not mark_rearm_used(selected_marker, selected_payload, effective_rearm_reason)
    if rearm_mark_failed:
        rearm_fresh = False
else:
    rearm_fresh = False
    force_review_already_used = False
    rearm_mark_failed = False

if selected_payload is not None and selected_marker is not None and rearm_fresh:
    # Fresh round for this head: keep the default exports (fresh, round 0,
    # not terminal, nothing restored) and copy no cached artifacts. The
    # selected marker now carries rearm_reason; partial finalize prunes the
    # old same-head round folders when it writes this run's round-1 marker.
    exports["AUTOFIX_RESUME_REARM_REASON"] = effective_rearm_reason
    log_lines.append(
        f"AUTOFIX_RESUME_REARM pr={log_token(pr_number)} head_sha={log_token(current_head_sha)} "
        f"reason={gate_rearm_reason} outcome=fresh_round previous_state={log_token(resume_state)} "
        f"previous_round={sanitize_round(selected_payload.get('resume_round'))}"
    )
elif selected_payload is not None and selected_marker is not None:
    if force_review_already_used:
        log_lines.append(
            f"AUTOFIX_RESUME_REARM pr={log_token(pr_number)} head_sha={log_token(current_head_sha)} "
            "reason=force_review_already_used outcome=terminal_restore"
        )
    elif rearm_mark_failed:
        log_lines.append(
            f"AUTOFIX_RESUME_REARM pr={log_token(pr_number)} head_sha={log_token(current_head_sha)} "
            f"reason={gate_rearm_reason} outcome=terminal_restore mark_failed=true"
        )
    restored_artifact_count = 0
    selected_marker_root = selected_marker.parent
    restored_artifact_count += restore_cached_artifacts(
        selected_marker_root / "previous_reviews",
        current_previous_reviews_dir,
    )
    restored_artifact_count += restore_cached_artifacts(
        selected_marker_root / "runtime",
        current_runtime_dir,
    )
    exports.update(
        {
            "AUTOFIX_RESUME_RESTORED": "true",
            "AUTOFIX_RESUME_TERMINAL": bool_to_env(not resume_should_continue),
            "AUTOFIX_RESUME_ROUND": str(sanitize_round(selected_payload.get("resume_round"))),
            "AUTOFIX_RESUME_STATE": resume_state,
            "AUTOFIX_RESUME_SHOULD_CONTINUE": bool_to_env(resume_should_continue),
            "AUTOFIX_RESUME_COMPLETED_SCOPE": ",".join(parse_list(selected_payload.get("completed_scope"))),
            "AUTOFIX_RESUME_INCOMPLETE_SCOPE": ",".join(parse_list(selected_payload.get("incomplete_scope"))),
            "AUTOFIX_RESUME_PROGRESS_FINGERPRINT": str(selected_payload.get("progress_fingerprint", "") or ""),
            "AUTOFIX_RESUME_REASON": str(selected_payload.get("reason", "") or ""),
            "AUTOFIX_RESUME_PHASE": str(selected_payload.get("phase", "") or ""),
            "AUTOFIX_RESUME_COMMENT_POSTED": bool_to_env(parse_bool(selected_payload.get("comment_posted"))),
            "AUTOFIX_RESUME_MARKER_FILE": selected_marker.as_posix(),
            "AUTOFIX_RESUME_RESTORED_ARTIFACT_COUNT": str(restored_artifact_count),
            # Issue #12039: carry the chain's re-arm reason forward so a
            # continuation round's marker keeps it.
            "AUTOFIX_RESUME_REARM_REASON": selected_rearm_reason,
        }
    )

for key, value in exports.items():
    print(f"{key}={value}")

resume_log_path = os.environ.get("RESUME_LOG_FILE", "").strip()
if resume_log_path and log_lines:
    try:
        with open(resume_log_path, "a", encoding="utf-8") as handle:
            for line in log_lines:
                handle.write(line + "\n")
    except OSError as exc:
        print(f"::warning::Could not write the resume re-arm log line: {exc}", file=sys.stderr)
PY

cat "${resume_log_file}"
rm -f "${resume_log_file}"

cat "${resume_env_file}" >> "$GITHUB_ENV"

if grep -q '^AUTOFIX_RESUME_RESTORED=true$' "${resume_env_file}"; then
  echo "Restored same-head partial resume state from $(awk -F= '$1 == "AUTOFIX_RESUME_MARKER_FILE" { print $2 }' "${resume_env_file}" | tail -n 1) with $(awk -F= '$1 == "AUTOFIX_RESUME_RESTORED_ARTIFACT_COUNT" { print $2 }' "${resume_env_file}" | tail -n 1) cached artifacts."
elif grep -q '^AUTOFIX_RESUME_REARM_REASON=[a-z_][a-z_]*$' "${resume_env_file}"; then
  # Issue #12039: a cached terminal state matched but was re-armed.
  echo "Started a fresh round for re-armed terminal HEAD=${current_head_sha:-<unknown>}."
else
  echo "No cached same-head partial resume state matched HEAD=${current_head_sha:-<unknown>}."
fi

rm -f "${resume_env_file}"
