#!/usr/bin/env bash
# Body of the "Detect review-blocked break-glass override" step in
# .github/workflows/review_autofix.yml, moved out of the workflow to keep it
# at or under 380,000 bytes, well under the 430,000-byte contract-test
# ceiling and GitHub's 512,000-byte workflow file limit (#12447). The step
# sources this file in its own shell, so the step's id:, if: and env: stay in
# the workflow; edit those there.
set -euo pipefail
echo "REVIEW_BREAK_GLASS=false" >> "$GITHUB_ENV"
echo "REVIEW_BREAK_GLASS_COMMENTER=" >> "$GITHUB_ENV"

case "$(printf '%s' "${REVIEW_BREAK_GLASS_ENABLED:-false}" | tr '[:upper:]' '[:lower:]')" in
  1|true|yes|on) ;;
  *) exit 0 ;;
esac

if [ ! -s "${PR_ISSUE_COMMENTS_FILE:-}" ] && [ ! -s "${PR_REVIEWS_FILE:-}" ]; then
  echo "Review-blocked break-glass scan inputs missing; continuing with override disabled."
  exit 0
fi

PYTHONSAFEPATH=1 PYTHONDONTWRITEBYTECODE=1 python3 - <<'PY' >> "$GITHUB_ENV"
import json
import os
import re
from pathlib import Path

issue_comments_path = os.environ.get("PR_ISSUE_COMMENTS_FILE", "")
reviews_path = os.environ.get("PR_REVIEWS_FILE", "")
pattern = re.compile(r"^@codex break-glass\b")

def load(path_text: str):
    if not path_text:
        return []
    path = Path(path_text)
    if not path.exists() or path.stat().st_size == 0:
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]

matches = []
for entry in load(issue_comments_path) + load(reviews_path):
    user = entry.get("user") or {}
    if not isinstance(user, dict) or user.get("type") != "User":
        continue
    body = entry.get("body")
    if not isinstance(body, str) or not pattern.match(body):
        continue
    sort_key = entry.get("created_at") or entry.get("submitted_at") or entry.get("updated_at") or ""
    try:
        ident = int(entry.get("id") or 0)
    except (TypeError, ValueError):
        ident = 0
    matches.append((sort_key, ident, str(user.get("login") or "unknown")))

if matches:
    matches.sort()
    print("REVIEW_BREAK_GLASS=true")
    print(f"REVIEW_BREAK_GLASS_COMMENTER={matches[-1][2]}")
PY
