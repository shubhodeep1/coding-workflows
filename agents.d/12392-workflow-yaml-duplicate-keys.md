<!-- agents: section="Workflow architecture" -->
- Workflow YAML keys in the merged tree (#12392): the `pr-body-lint` job of
  `.github/workflows/pr-checks.yml` has one more step group, "Check changed
  workflow files for duplicate keys in the merged tree" (`id:
  workflow_yaml_keys`, not `continue-on-error`, step timeout 5 minutes). It
  lists the top-level workflow files (`.github/workflows/*.yml`, `*.yaml`,
  `workflow-templates/*.yml`) that differ between the PR merge commit and
  either parent (one `git diff-tree -m` call), leaving out deleted files,
  and fails closed (`outcome=stale_merge_commit`) when the merge commit's
  second parent is not `github.event.pull_request.head.sha` (step `env:`
  `WORKFLOW_YAML_HEAD_SHA`, no token). It runs
  `scripts/check_workflow_yaml_keys.py` on them: a SafeLoader subclass that
  walks the composed node graph and reports a key repeated in one mapping
  (`duplicate_key`, compared by raw scalar text; `<<` merge keys are not
  compared with explicit keys, but a second `<<` in one mapping is a
  duplicate) or a file that does not parse (`parse_error`). Git merges two
  additions to the same step without a conflict, so each side can be valid
  while the merge is not (PR #12374 with #12312, 2026-12-28: GitHub created
  zero-job `failure` runs and no check). No API call, no token; with no such
  file the step logs `outcome=skipped` and runs no Python. Without an
  importable PyYAML it installs a `pyyaml==6.0.2` wheel (`--only-binary=:all:`,
  never a source build) with `pip --target` into the
  runner temp directory (`timeout 120`) and fails closed. The `::error`
  lines are titled "Workflow YAML check (not the PR-body lint)". Fix: merge
  the base into the branch and keep one of the two keys.

<!-- agents: section="Stable log prefixes (contractual)" -->
- `WORKFLOW_YAML_KEYS` (`scripts/check_workflow_yaml_keys.py` and the `workflow_yaml_keys` step of `.github/workflows/pr-checks.yml`, #12392): per file `file=<path> outcome=<ok|duplicate_key|parse_error> key=<key|-> line=<n|0>` (path and key with whitespace and control characters replaced by `_`, key capped at 80 characters); step level `outcome=skipped reason=no_workflow_files files=0`, `outcome=checking files=<n>`, `outcome=not_a_merge_commit`, `outcome=stale_merge_commit`, `outcome=enumerate_failed`, `outcome=error reason=pyyaml_unavailable`; the script alone prints `outcome=error reason=pyyaml_missing`.
LOG_PREFIX.name=WORKFLOW_YAML_KEYS
