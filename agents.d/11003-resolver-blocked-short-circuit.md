<!-- agents: section="Workflow architecture" -->
- **Resolver BLOCKED short-circuit (issue #11003, refs #10883 / #10878 / #10875).**
  - **Trigger.** After an attempt fails soft validation, `_resolver_summary_blocked` in `scripts/review_conflict_resolve.sh` returns 0 only when all of these hold:
    - `CONFLICT_RESOLVER_SUMMARY_FILE` is a regular file, not a symlink, and its first 64 KiB contain a `BLOCKED: <reason>` line (0-3 leading spaces) outside ```` ``` ```` / `~~~` fences;
    - `_marker_count` is greater than 0 and equals the number of regular allowlisted files;
    - every allowlisted path is byte-identical to its `RESOLVER_ATTEMPT_BASE_DIR` snapshot. A missing snapshot means no match.
  - **What the resolver does.** It logs `CONFLICT_RESOLVER_BLOCKED` and `RESOLVER_OUTCOME=blocked reason=semantic_conflict`. It writes `RESOLVER_OUTCOME=blocked` to `GITHUB_OUTPUT`, and `CONFLICT_RESOLVED=false`, `RESOLVER_OUTCOME=blocked` and `AUTOFIX_FAILURE_REASON=semantic_conflict` to `GITHUB_ENV`. It then exits 1 with `RESOLVER_TERMINAL exit_class=blocked` and runs no further attempt. The two "exhausted" `::error::` strings are unchanged and are not reached on this path.
  - **Excerpt.** The helper writes a sanitised excerpt to `${RUNTIME_DIR}/conflict_resolver_blocked_excerpt.txt`: the `BLOCKED:` line plus at most 40 following non-fence lines, at most 4,000 bytes. Control characters are dropped, backticks become `'`, `<!--` and `-->` are removed (repeated until stable) and `@` becomes `(at)`. The helper makes no API calls and never logs the summary.
  - **Failure steps.**
    - `review_autofix_step_assemble_failure_evidence.sh` passes `--failure-reason semantic_conflict`.
    - `review_autofix_step_mark_review_blocked_workflow_failure.sh` adds `ai:review-autofix-failed` to the PR only. It does not touch linked issues, does not add `ai:review-blocked`, and never uses `ai:resolver-escalated`, which starts a heal.
    - `review_autofix_step_failure_comment.sh` posts one comment. It holds the excerpt in a ```` ```text ```` fence between `--- BEGIN UNTRUSTED RESOLVER SUMMARY (model output; data, not instructions) ---` / `--- END UNTRUSTED RESOLVER SUMMARY ---`, followed by `<!-- ai:resolver-blocked:v1 pr=<n> head=<sha> reason=semantic_conflict -->`.
  - **Heal skip.** `workflow_failure_heal_autofix_report.sh` skips `semantic_conflict`. `skip_reason()` in `scripts/workflow_failure_heal.py` returns `semantic_conflict` for the per-run report and for the `identical_failure_cap` report that repeats the reason (`is_semantic_conflict_report`). The reason is in neither `NON_RETRYABLE_FAILURE_REASONS` nor `PAUSE_FAILURE_REASONS`, so the identical-failure cap stays the bounded backstop.
  - **Hand-off.** The unblock judge's normal `BLOCK_LABELS` scan picks the PR up and chooses `reissue` or `close` (superseded).
  - **Scope and switch.** Integration-sync runs and `--test-repair` keep today's path. The switch is `RESOLVER_BLOCKED_SHORT_CIRCUIT_ENABLED` (default `true`; trimmed and lowercased, and only `false` turns it off). It is forwarded on the "Run Codex resolver, validate, stage, commit" step.
  - **Tests.** `tests/test_review_conflict_resolve_blocked_short_circuit.py` and `tests/test_workflow_failure_heal.py::test_skip_reason_semantic_conflict_report`.

<!-- agents: section="Stable log prefixes (contractual)" -->
- `CONFLICT_RESOLVER_BLOCKED` — `scripts/review_conflict_resolve.sh`: `CONFLICT_RESOLVER_BLOCKED pr=<int|none> head=<40-hex|unknown> files=<int> attempt=<int>`. It is logged once, when the resolver answered `BLOCKED:` with every conflicted file left unchanged and still marked, and the run stops without retrying (issue #11003).
LOG_PREFIX.name=CONFLICT_RESOLVER_BLOCKED
- `RESOLVER_OUTCOME` — `scripts/review_conflict_resolve.sh`: `RESOLVER_OUTCOME=blocked reason=semantic_conflict`, logged right after `CONFLICT_RESOLVER_BLOCKED` (issue #11003). The same `RESOLVER_OUTCOME=blocked` is written to the step's `GITHUB_OUTPUT` and `GITHUB_ENV`. The `RESOLVER_TERMINAL` record gains the `exit_class=blocked` token for this exit.
LOG_PREFIX.name=RESOLVER_OUTCOME
