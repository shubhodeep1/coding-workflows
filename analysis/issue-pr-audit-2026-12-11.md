<!-- issue-pr-audit: window_start=2026-12-10T06:25:20Z window_end=2026-12-11T06:17:06Z run=48725070908 repos=1 -->
## Executive Summary
- The audit saw nothing this run. Every GitHub read failed: the repository listing fell back to the host repository only (`fallback=self`), and the host `shubhodeep1/coding-workflows` itself ended `status=read_failed` with 0 items read. So 0 items were in the window, 0 were flagged, 0 were deep-reviewed, there were 0 new blocked items and the clean sample was empty.
- 48 known blocked items carry over unchanged from the previous audit (37 private across 7 private repositories, 11 in `shubhodeep1/coding-workflows`). None of them was re-read, so their state and root causes are unconfirmed this run.
- The audit data does not show why the reads failed. Possible causes are an expired or revoked `GH_PAT`, missing scope, rate limiting or a GitHub outage. The cause sits in the token or in GitHub, so it goes under Observations.
- One fix plan for the audit automation, AUD-001. When every read fails, the run still sets `digest_ready=true`, spends a full model run on an empty digest, and never logs or passes on the HTTP status it already captured. That leaves the failure undiagnosable from the report.
- The previous report's plan ("AUD-001: Tier-1 `duplicate_title` flags later generations of one workflow-heal lineage…") had no new evidence this run, because no items were read.

## Coverage
- shubhodeep1/coding-workflows: 0 items in window, 0 flagged, 0 deep-reviewed, 0 new blocked, 11 blocked carried over, 1 read failure (`status=read_failed`). Coverage gap: the listing or details read failed, so this window (from cursor 2026-12-10T06:25:20Z) was not audited. The cursor was not clamped, and the next run keeps the old cursor and re-reads it.
- discovery: 0 repositories discovered, 1 audited, 0 skipped as archived, 0 excluded, `truncated_by_repo_cap=0`. Coverage gap: the repository listing failed (`fallback=self`), so every repository other than the host went unaudited. That covers the 7 private repositories that hold carried blocked items (`private:1e3b8be2`, `private:57126e9c`, `private:64eb8aad`, `private:97b772f2`, `private:aa1bda27`, `private:fa127352`, `private:ff011075`) and any other repository the token reaches.
- No open earlier audit report PRs are listed, so this run re-reads no earlier window.

## Unnecessary Items
none

## Incorrectly Resolved Items
none

## Blocked Items
- private:1e3b8be2#482 — blocked since 2026-12-08T07:17:09Z (age 2d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:1e3b8be2#495 — blocked since 2026-10-29T01:57:37Z (age 43d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:57126e9c#255 — blocked since 2026-12-06T08:10:31Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:57126e9c#268 — blocked since 2026-11-25T18:22:35Z (age 15d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:64eb8aad#316 — blocked since 2026-12-06T08:13:57Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:64eb8aad#744 — blocked since 2026-11-24T02:39:21Z (age 17d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:64eb8aad#839 — blocked since 2026-12-07T01:55:50Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:64eb8aad#841 — blocked since 2026-12-07T07:57:28Z (age 3d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:64eb8aad#842 — blocked since 2026-12-07T07:59:19Z (age 3d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:64eb8aad#843 — blocked since 2026-12-07T09:25:29Z (age 3d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:64eb8aad#844 — blocked since 2026-12-07T09:25:29Z (age 3d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#4572 — blocked since 2026-12-06T08:12:35Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#4749 — blocked since 2026-12-04T05:13:51Z (age 7d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6063 — blocked since 2026-12-06T06:33:47Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6064 — blocked since 2026-12-06T06:34:05Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6068 — blocked since 2026-12-06T19:40:16Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6069 — blocked since 2026-12-06T19:41:27Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6095 — blocked since 2026-12-07T03:41:56Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6096 — blocked since 2026-12-07T03:51:27Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6104 — blocked since 2026-12-07T05:34:06Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6129 — blocked since 2026-12-07T15:19:48Z (age 3d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6136 — blocked since 2026-12-07T18:22:58Z (age 3d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6137 — blocked since 2026-12-10T05:52:11Z (age 1d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6161 — blocked since 2026-12-08T02:51:25Z (age 3d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6174 — blocked since 2026-12-08T06:49:37Z (age 2d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6186 — blocked since 2026-12-08T10:40:01Z (age 2d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:97b772f2#6194 — blocked since 2026-12-08T14:54:20Z (age 2d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:aa1bda27#9 — blocked since 2026-11-22T03:19:35Z (age 19d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:aa1bda27#16 — blocked since 2026-11-30T10:18:17Z (age 10d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:aa1bda27#20 — blocked since 2026-12-06T08:07:12Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:aa1bda27#51 — blocked since 2026-11-22T18:54:00Z (age 18d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:aa1bda27#54 — blocked since 2026-11-22T18:54:01Z (age 18d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:fa127352#38 — blocked since 2026-11-30T10:21:06Z (age 10d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:fa127352#41 — blocked since 2026-11-28T06:36:21Z (age 12d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:fa127352#50 — blocked since 2026-12-09T02:48:25Z (age 2d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:fa127352#79 — blocked since 2026-12-04T05:12:14Z (age 7d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- private:ff011075#640 — blocked since 2026-12-06T08:13:51Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the repository was not listed (discovery fallback) — observation
- https://github.com/shubhodeep1/coding-workflows/issues/3576 — blocked since 2026-11-29T05:37:33Z (age 12d) — labels/latch not re-read this run — carried over; not re-diagnosed because the host read failed — observation
- https://github.com/shubhodeep1/coding-workflows/issues/3577 — blocked since 2026-11-30T10:13:49Z (age 10d) — labels/latch not re-read this run — carried over; not re-diagnosed because the host read failed — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10453 — blocked since 2026-12-09T01:53:09Z (age 2d) — labels/latch not re-read this run — carried over; not re-diagnosed because the host read failed — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10511 — blocked since 2026-12-08T13:33:06Z (age 2d) — labels/latch not re-read this run — carried over; not re-diagnosed because the host read failed — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10802 — blocked since 2026-12-07T04:41:04Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the host read failed — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10814 — blocked since 2026-12-07T18:12:32Z (age 3d) — labels/latch not re-read this run — carried over; not re-diagnosed because the host read failed — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10830 — blocked since 2026-12-07T04:55:33Z (age 4d) — labels/latch not re-read this run — carried over; not re-diagnosed because the host read failed — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10858 — blocked since 2026-12-07T13:20:10Z (age 3d) — labels/latch not re-read this run — carried over; not re-diagnosed because the host read failed — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10916 — blocked since 2026-12-09T04:02:04Z (age 2d) — labels/latch not re-read this run — carried over; not re-diagnosed because the host read failed — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10944 — blocked since 2026-12-09T02:59:55Z (age 2d) — labels/latch not re-read this run — carried over; not re-diagnosed because the host read failed — observation
- https://github.com/shubhodeep1/coding-workflows/issues/10963 — blocked since 2026-12-09T02:12:46Z (age 2d) — labels/latch not re-read this run — carried over; not re-diagnosed because the host read failed — observation

There are no new blocked items this run, so there are no evidence bullets.

## Fix Plans

### AUD-001: When every GitHub read fails, the audit still runs the model on an empty digest and drops the HTTP status that would explain why
**Root cause:** The audit fails open per repository, but nothing handles the case where every read fails, and the error is never shown.
- `discover_repos` in `scripts/issue_pr_audit.py` (lines 360–364) catches `ApiError` from `user/repos` and records only `fallback=self`. The HTTP status in the exception is thrown away.
- `collect` (lines 947–951) swallows a failed `user` call in the same way.
- `collect` (lines 977–979) stores the per-repository error, including `gh_api_failed status=<code>` from the transport at line 304, in `record["error"]`. But `classify` (lines 1255–1258) logs only `outcome=read_failed`, and `render_model_input` (lines 1482–1498) never passes the error on.
- `ipa_collect` in `scripts/issue_pr_audit_run.sh` (lines 98–110) sets `digest_ready=true` even when no repository was read. So `.github/workflows/workflow-log-analysis.yml` (step `issue_pr_audit_analyze`, line 637) starts a full model run of up to `ISSUE_PR_AUDIT_TIMEOUT_MINUTES` (35) on a digest with no data.

The collect step uses `GH_TOKEN: ${{ secrets.GH_PAT }}` (line 610) with no fallback. A bad or expired PAT therefore looks exactly like this run: user lookup, listing and host read all fail. The operator cannot tell a dead PAT from a GitHub outage.

**Evidence:** Run 48725070908 coverage shows `shubhodeep1/coding-workflows … status=read_failed` and `discovery: discovered=0 audited=1 … fallback=self (repository listing failed: only the host was audited)`. No status code appears anywhere in the audit data, and all 48 known blocked items were carried over without being re-read.

**Change:**
1. `scripts/issue_pr_audit.py`, `discover_repos` (lines 357–364): store the failed status in `stats["fallback_error"] = str(exc)`. The value is the status token only, never the body, matching the redaction rule at lines 302–304.
2. `collect` (lines 947–959): record the `user` call failure the same way (`pipeline_login_error`), and add `listing_error=<status>` to the `ISSUE_PR_AUDIT_REPOS` log line.
3. `classify` (lines 1254–1258): copy `record.get("error")` into `cov["error"]` and print it in the `ISSUE_PR_AUDIT_REPO … outcome=read_failed error=<status>` log line. Set `digest["all_reads_failed"] = True` when no record has `status == "ok"`.
4. `render_model_input` (lines 1482–1498): add ` error=<status>` to each failed coverage line and to the discovery fallback text.
5. `scripts/issue_pr_audit_run.sh`, `ipa_collect` (after line 104): when the digest has `all_reads_failed`, print `ISSUE_PR_AUDIT_SKIPPED reason=all_reads_failed status=<status>` and a `::warning::` annotation naming the status (for example, 401 suggests `GH_PAT` is expired or revoked). Then return without setting `digest_ready`. The cursor and the carried blocked entries already stay untouched: `next_state` keeps failed repositories at their old cursor (classify, lines 1255–1260; carry-over at lines 1328–1341).

Do not add a new step or job to `workflow-log-analysis.yml`. The `digest_ready` gate at line 637 already skips analyze and deliver.

**Tests:** Add these to `tests/test_issue_pr_audit.py`:
- A fake transport that raises `ApiError("gh_api_failed status=401")` on every call. Assert that `collect` stores `fallback_error`, and that `classify` sets `all_reads_failed` and keeps the old cursor and every carried blocked entry.
- `render_model_input` includes `error=401` in the failed coverage line.
- A mixed case (host fails, one other repository succeeds) does not set `all_reads_failed`.
- A shell test that `ipa_collect` does not write `digest_ready=true` when `all_reads_failed` is set.

**Expected saving:** Each fully blind daily run stops spending one model run (up to 35 minutes, high reasoning) and stops opening an empty report PR. The cause (token, scope, rate limit or outage) becomes visible in the job log on the first failing day, not after several silent reports.

**Risk:** Low. The change only adds log fields and an earlier skip when no repository was read; partial failures behave as before. A wrong `all_reads_failed` check could suppress a report that had data. The mixed-case test guards that. The status token must stay body-free so no untrusted text or secrets reach public logs.

**Existing tracking:** None. There is no open `ai:workflow-heal` issue on this. The previous report's AUD-001 covers `duplicate_title` and is unrelated.

## Observations
- **Underlying read failure (not shipped automation, cause unknown):** In run 48725070908 the `user`, `user/repos` and host repository reads all failed. The data does not show the status code. That pattern fits an expired, revoked or under-scoped `GH_PAT` (the collect step uses `secrets.GH_PAT` with no fallback, `.github/workflows/workflow-log-analysis.yml` line 610), account-wide rate limiting, or a GitHub API outage. Fixing a credential is an operator or secret-rotation task, not a code change. Once AUD-001 lands, the next blind run's `ISSUE_PR_AUDIT_SKIPPED reason=all_reads_failed status=<code>` line will tell these apart.
- Five carried blocked items are 15 days old or more and could not be re-checked this run: private:1e3b8be2#495 (43d), private:aa1bda27#9 (19d), private:aa1bda27#51 (18d), private:aa1bda27#54 (18d), private:64eb8aad#744 (17d). Two more are just under: private:57126e9c#268 (15d 12h) and private:fa127352#41 (12d). They need a fresh diagnosis on the next run that reads their repositories.

## Clean Items
- Counts per category: none (no items were read this run).
- Clean sample verdicts: none (the sample was empty because the host read failed).
- Reviewed — no issue: none

## Metrics Appendix

- API calls: rest=12 graphql=0 failed=4
- Items in window: 0; flagged: 0; deep-reviewed: 0; blocked: 48
- Left out at the model input size cap: new blocked 0; flagged 0; clean sample 0; known blocked 0
- Open earlier audit report PRs (window re-read): 0
- engine rc: 0
- model attempt: 1
- model cost: unavailable
- model seconds: 171
- model tokens: unavailable
