<!-- changelog: fixed -->
- **The implement "Collect PR metadata and changed files" step no longer cuts the changed-file list short.** The PR head ref is read with `gh_retry gh pr view --json headRefName`, and the file list now comes from the paginated REST read `gh_retry gh api --paginate repos/<repo>/pulls/<n>/files?per_page=100` instead of `gh pr view --json files`, which could stop at 100 files and had no retry. The list is written to a temp file and moved into place only when the whole read succeeds, so a failed or partial read falls back to the existing `git show` list. The `PR_METADATA_FILE` JSON shape is unchanged; the step makes two API calls on success instead of one.

Refs #12633
