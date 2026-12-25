<!-- agents: section="Stable log prefixes (contractual)" -->
- `AUTOFIX_CI_RUN_ADOPTED` (`scripts/pr_checks_lib.sh` `_pr_ci_adopt_unlisted_cancelled_runs`): `head_sha=<sha> run=<id> reason=cancelled_unlisted`, one line per cancelled CI run that `actions/runs?head_sha=` left out and the required-checks wait bound to CI after a direct read, so a newer green run supersedes its failed `lint`.
LOG_PREFIX.name=AUTOFIX_CI_RUN_ADOPTED
