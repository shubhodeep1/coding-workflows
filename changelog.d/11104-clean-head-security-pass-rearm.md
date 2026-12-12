<!-- changelog: fixed -->
- **A head whose review came back clean but whose security pass never posted a result is now sent to its security pass, instead of being skipped for good.**

On PR #11095 (run 48693419275, head `83ae258c`, 2026-12-11) the review wrote its clean marker, then the `GH_PAT` account hit its rate limit and the single-issue security pass held (`markers_unverifiable detail=fresh_read_failed`). No security-pass marker was posted, so `ai-review/head-gate` stayed `pending`. Every later review of that head (sweep cron, poller re-dispatch, `force-review`) was skipped as clean, and the poller's retries ignored a review run that had ended `success`. The PR moved again only after a manual base sync.

The review gate now re-arms such a head. When no security-pass marker from the pipeline account for the head is newer than the clean marker, the head is eligible for the pass, and the head's newest `ai-review/head-gate` status is not a success posted by the pipeline account, the gate logs `AUTOFIX_GATE_CLEAN_SAME_HEAD_CHECK outcome=rearm reason=security_pass_missing` and sends the head to the existing `deterministic-skip-merge` job (`det_skip_reason=security_pass_missing_same_head`, `det_skip_security_pass=true`). That job's security pass starts the audit, or reads its result, before any head-gate success; the reviewer panel and the editor do not run again. When the skip job could not run the pass (`force-review`, a merge conflict, an `ai-sync/stable` head, `AUTOFIX_SKIP_RUNS_SECURITY_PASS` not `true`), the full review runs instead, logged `outcome=no_skip reason=security_pass_missing ... route_block=<token>`. A head that is not eligible for the pass, or whose PR has `ai:security-pass-failed` (the exhausted pass never posts a marker, so re-arming would re-run the review on every dispatch), keeps the plain clean skip, with no extra read.

The orchestrator poller also re-dispatches one review per head for an issue-less PR in this state, once its pending head gate, posted by the pipeline account, is older than `REVIEW_DEAD_PR_RETRY_AFTER_MINUTES` (`ISSUELESS_REVIEW_RETRY ... reason=security_pass_held`, marker `issueless-review-retry:v1 ... support=none reason=security_pass_held`). It uses the comments and head-gate status it already reads. The stale pending head gate stands in for "the newest review run ended `success`": the poller's snapshot has no run conclusion, and a run still in progress makes the dispatch log `outcome=in_flight` instead.

The security pass's `markers_read` log line now prints `author=unknown` when the author read did not return a GitHub login, instead of the response body.

| The numbers that matter | Value |
| --- | --- |
| Extra API calls in the gate | at most 1 status read, only for a clean head with no pass result |
| Extra reads in the poller | 0 |
| New jobs or workflows | none |
| New repo variable | `CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED` (default `true`) |

What this means for operators: a clean-reviewed head whose security pass held now gets its pass, and then its `ai-review/head-gate`, on the next review dispatch, with no new commit. To go back to the plain clean skip in the review gate, set `CLEAN_SAME_HEAD_SECURITY_PASS_REQUIRED_ENABLED=false`; any value other than `true` or `false` does the same with a warning. The poller's retry reads the switch only from its own environment (empty or `true` on, anything else off); `orchestrate_poll.yml` does not forward the repository variable yet, so the repository variable alone does not stop that one retry per head.

Refs #11104
