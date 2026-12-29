<!-- changelog: fixed -->
- **A used-up account allowance no longer stops the review gate at its first read.** GitHub counts every call of the owner's account together, whatever token makes it, so when that count reached 5,000 the `GH_PAT` was refused. On 28 December two review gates then stopped in "Resolve trusted review support commit" with exit 75, although that step only reads public data of `shubhodeep1/coding-workflows`. The step now makes those reads (`branches/main`, `branches/promote-candidate`, the `stable` tag) with the job's own token first, which has a separate allowance. It uses `GH_PAT` only when the job token is missing, refused, or gives an answer that fails a check. Every trust check (allowed refs, `protected == true`, a full commit SHA) still runs on the answer used, and an answer that fails one is read again with `GH_PAT` before the step refuses. `GH_READ_TOKEN_ENABLED=false` still switches the job-token reads off.
- **The `GH_PAT_BUDGET` end line now shows the count GitHub enforces.** `gh_pat_budget end` and the review gate's end step take `remaining` and `reset` from the headers of one normal REST call (`gh_core_budget_from_headers`, #11866), not from `/rate_limit`, which reports a different count and pointed two investigations the wrong way. When the header read gives nothing, the line comes from `/rate_limit` as before. The keys and their order do not change; `used_in_job` is `unknown` when the header value is used, because the start value came from `/rate_limit`.

| The numbers that matter | Value |
| --- | --- |
| Extra API calls when the job token answers | 0 |
| Extra core call per job end (header read) | 1 |
| Line keys and order | unchanged |

What this means for operators: nothing to do.
