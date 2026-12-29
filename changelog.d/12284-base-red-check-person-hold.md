<!-- changelog: added -->
- **A reviewed pull request whose only red optional check is also red on its base now goes to a person instead of waiting with nobody assigned.**

Auto-merge stays withheld when an optional check fails (#11281). When the same check already fails on the base, no later review round can turn it green, so the pull request used to sit with no hold, no alert and no owner (fun-token-multi-chain PR #1187). The scheduled poller now finds that state, posts one comment on the pull request with the check names, the pull request and base run links, the changed files and the rule for deciding, adds the normal `ai:needs-human` hold and sends a Telegram warning, once per head (a second short comment is added only when updating the first one fails). Nothing is merged automatically.

| The numbers that matter | Value |
| --- | --- |
| Pull requests checked per poll | up to 120 |
| Comments per pull request head | 1 (2 when a marker rewrite fails) |

What this means for operators: these pull requests now show up in the items waiting for a person. Set the repository variable `STALL_BASE_RED_CHECK_JUDGE_ENABLED` to `false` to turn it off.
