<!-- changelog: fixed -->
- **A merged PR is no longer left without an activation verdict after one failed GitHub API read.** The activation-verify job of `.github/workflows/issue_pr_status.yml` read `branches/main` (and, in consumers, the `stable` tag) once, before any checkout. Any transient failure (rate limit, 5xx) ended the job. The job is `continue-on-error`, so nothing alerted and nothing recorded the missing verdict. The daily activation audit found 8 such merges in 30 days.

The support reads now retry through `gh_api_retry`. It comes from the same trusted pre-support bootstrap copy `review_autofix.yml` uses (#6634): `main` here, and `stable` or the pinned commit in consumers. Without that copy the reads use plain `gh api` as before. If a read still fails, the resolve step still fails closed. A new step, `Record unverified activation`, then writes the `ai:operator-step` entry `activation-unverified-pr-<n>` and sends one WARNING Telegram, so the merge gets graded later. If the bootstrap copy is unavailable or too old to write the entry, the step still sends that WARNING directly. The retries are bounded (3 attempts, at most 120 s per rate-limit wait). When `main` is found unprotected, the entry and the alert ask you to restore its branch protection first.

What this means for operators: re-run the failed `activation-verify` job named in the entry once the GitHub API is healthy, then tick the step. No variable changes.

### For contributors

`scripts/activation_verify.sh` has a new `unverified` mode (function `activation_record_unverified`). The resolve step writes the `unverified_reason` output with one of these tokens: `main_read_failed`, `main_unprotected`, `stable_tag_unavailable` or `annotated_tag_unavailable`. The extra API calls happen only on failure: retried reads, then the operator-step writer's usual calls.
