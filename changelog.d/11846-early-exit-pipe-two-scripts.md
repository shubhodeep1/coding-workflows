<!-- changelog: fixed -->
- **A missing branch is no longer reported as a failed lookup at random, and the final-CI shard summary no longer stops with exit 141.**

`scripts/resolve_integration_ref.sh` piped GitHub's error text into a quiet `grep`. When `grep` found the 404 early, the writer could be stopped by a broken pipe, and the script then read the 404 as a lookup error. `scripts/ci_poll_shard_judge.sh` had the same fault with `head`. Both now read the text directly, without a second process that writes it. Both failed the final CI of PR #12295 in run 52174383176, which had nothing to do with that PR.

What this means for operators: fewer final CI runs fail for a reason outside the pull request, and an issue for a deleted branch gets the right reason (`branch_missing`).
