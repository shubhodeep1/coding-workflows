<!-- agents: section="Workflow architecture" -->
- **Resolver stacked-line retry and long doc/prompt line provenance exception (issue #12912).**
  - **`--stacked-lines-only`.** `scripts/check_resolver_diff.sh --stacked-lines-only` runs only invariant 2c (`_resolver_stacked_gate`, the same scan, parent exemption and `RESOLVER_STACKED_LINE` lines) on the touched set, then exits 0 or 1. Invariants 1, 2, 2b, 3 and 4 are skipped. The default run is unchanged.
  - **In-loop check.** `scripts/review_conflict_resolve.sh` `_verify_no_stacked_lines` runs that mode after provenance passes, on every attempt except the last, in the source repository only (`IS_WORKFLOW_SOURCE_REPO=true`; consumers run no `check_resolver_diff.sh` after the loop). It uses the checker from the absolute `SUPPORT_SCRIPTS_DIR` (not a symlink) and a private copy of `RESOLVER_ALLOWLIST_FILE`, and writes the checker's stderr to `RESOLVER_STACKED_LINE_REPORT_FILE` (default `${RUNTIME_DIR}/resolver_stacked_line_report.txt`).
    - A hit sets `_prev_attempt_failure_kind="stacked_line"` and retries. It does not count toward `_resolver_provenance_failures`.
    - The retry renders inline feedback (`_retry_prompt_outcome="stacked_line-prelude"`): only the `RESOLVER_STACKED_LINE reason=stacked_line` lines, capped at 4 KiB, control characters stripped, fenced as untrusted data. It asks for one line carrying both sides' edits. If none fits, it asks for no edits, every marker left and a `BLOCKED: <reason>` summary line (what `_resolver_summary_blocked` accepts); integration-sync runs, or runs with `RESOLVER_BLOCKED_SHORT_CIRCUIT_ENABLED=false`, are asked to leave the markers and explain instead.
    - A missing checker, any exit code other than 0 or 1, or exit 1 with only `reason=stacked_line_check_error` lines warns and fails open inside the loop only.
    - The last attempt skips the check, so the unchanged gate after the loop still prints today's lines and fails closed with exit class `scope`.
  - **Provenance exception.** When a combined block has exactly one added line over `COMBINED_LINE_CAP`, `bounds` is waived only if all of these hold:
    - the path is `doc` or `prompt` (`stacked_kind`, the Python twin of `_resolver_stacked_line_kind`);
    - the line is at most `LONG_DOC_LINE_CAP` (64 KiB);
    - each of the block's base, ours and theirs sections holds exactly one line of at least 200 characters;
    - `long_doc_line_ok` finds the line's words (at most 4000 per line) equal to the base line with every word edit of both sides applied in base order. Two sides' edits meeting at an insertion point may come in either order (at most 8 such points, 4 edits each). Overlapping edits, or invented, dropped, moved or reworded words, keep `bounds`.

    The accepted line still counts as a new combined line, is listed in the commit body, and goes through the combined syntax check (the full checker, including 2c).
