<!-- changelog: fixed -->
- **A final CI run cut off only at a job time limit that an open CI budget issue already covers now gets one automatic re-run of its failed jobs instead of a review round.**

The CI budget watch opens an `ai:ci-budget` issue when a job runs close to its `timeout-minutes`. While issue #10413 was open for `tests-system-python`, four final CI runs (46462259048, 46465022884, 46509172239, 46539384382) lost only that job to its 20-minute limit, with no failed test. Each one posted `ci/final=failure` and went back to review. Two of them also queued a second 46-job final suite for the same head. Each run then needed a manual re-run of its failed jobs, and each added one to two hours to a merge-lease holder.

`scripts/ci_cancelled_rerun.py classify-run` can now return `budget_timeout`. The conditions are:

- `lint` failed only at "Require every CI job to succeed";
- every job `lint` names was cancelled with the timeout annotation, and none of their steps failed;
- the head and base copies of `ci.yml` agree on that job's limit;
- for each such job's base name, an open `ai:ci-budget` issue opened by a bot or a repository member carries `<!-- ai:ci-budget:v1 kind=job_duration subject=<job> -->`.

`scripts/review_final_ci_failed.sh` treats that verdict like the existing infra verdicts: it logs `outcome=infra_rerun_deferred reason=budget_timeout`, posts no marker and dispatches no review. On its next tick, the review sweep's "Re-run cancelled CI failed jobs once" step re-runs the failed jobs once (`CI_CANCELLED_RERUN ... reason=budget_timeout final_ci=true`, under the same once-per-head cap). The deferral posts no marker, so if the budget issue is closed or the base limit changes before the sweep's tick, the sweep still re-runs the run once on the strength of the deferral notice on the `final-ci-failed` job, rather than leaving the PR with neither a re-run nor a hand-back. The same holds when `CI_BUDGET_TIMEOUT_RERUN_ENABLED` is turned off after the deferral. If attempt 2 times out again, the PR is handed back as before. The stale-workflow verdict (#10093) still takes precedence. A failed issues read, a missing marker, a failed step or any other red job keeps today's hand-back.

| The numbers that matter | Value |
| --- | --- |
| Extra API calls per qualifying failed run (in the run) | 1 open-issues read (the 2 contents reads are the stale check's) |
| Extra API calls in the sweep | at most 1 open-issues read per tick, plus 2 contents reads per fully matched candidate, plus 1 annotations read of the `final-ci-failed` job when a final-CI candidate's own check fails, within the 5 classifications per tick |
| Re-runs per head | at most 1 (existing cap) |
| New repo variables | `CI_BUDGET_TIMEOUT_RERUN_ENABLED` (default `true`) |
| New jobs or workflows | none; a qualifying run no longer queues a second full final suite |

What this means for operators: a known-slow job hitting its limit no longer needs a manual re-run, provided its budget issue is open. Set `CI_BUDGET_TIMEOUT_RERUN_ENABLED=false` to hand such runs back to review as before.
