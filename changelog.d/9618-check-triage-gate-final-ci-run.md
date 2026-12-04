<!-- changelog: fixed -->
- **A check-triage issue filed for a failed final CI now closes on its own once the fix is on `main`.** Until now the resolution gate could never verify such an issue, so it stayed open after its pull request merged.

`scripts/check_triage_resolution.py` accepted a failed run as evidence only when its event was `pull_request`. The pipeline starts a pull request's final CI with `workflow_dispatch` (run name `CI [pr:<n>]`), so every check-triage issue filed for a failed final CI returned `CHECK_TRIAGE_RESOLVED outcome=unverified reason=run_identity_mismatch` on every pass of clarify, the unblock judge and the poller's close sweep. Issue #9618 stayed open and `ai:blocked` for 13 days, 5 of them after PR #9562 had merged with the failing jobs green on `main`. The gate now also accepts the final CI run of the triaged pull request.

| The numbers that matter | Value |
| --- | --- |
| Issue #9618 opened | 2026-11-16 |
| PR #9562 merged | 2026-11-25 17:04 UTC |
| Gate verdict for #9618 before the change | `unverified reason=run_identity_mismatch` |
| Gate verdict for #9618 with the change (dry run on 2026-11-30) | `resolved reason=verified path=merged` |
| New env vars or log prefixes | 0 |

What this means for operators: an open `ai:check-triage` issue titled `CI failure: CI [pr:<n>] on PR #<n>` is closed by the next gate pass after its pull request merges and the failed jobs pass on `main`. Nothing needs to be set.

### For contributors

The dispatched run binds only when all of these hold: its event is `workflow_dispatch`, its workflow path is `.github/workflows/ci.yml`, its run name (`display_title`, or `name`) is exactly `CI [pr:<n>]` for the triaged pull request number, its head commit is the issue header's `Head SHA`, and its head branch is the pull request's head branch. A `[sync-quick]` run, a plain manual dispatch of `ci.yml`, another workflow under the same name, and every other event still give `run_identity_mismatch`. The open-head paths still read `pull_request` runs only, so an open pull request with a failed final CI stays unverified (for example `reason=open_head_run_missing`). Because the run now binds, such an issue gets the failing job's traceback comment once on the clarify and plan path, like every other bound run; before, `run_identity_mismatch` skipped it.
