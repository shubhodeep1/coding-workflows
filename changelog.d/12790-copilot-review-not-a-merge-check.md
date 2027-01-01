<!-- changelog: fixed -->
- **A failed Copilot review no longer stops the pipeline from merging an approved pull request.** Every project pull request had been held this way since 2027-01-01.

On a base branch without required checks, such as an `orchestrator/project-*` branch, the review run withholds auto-merge when any check on the head has failed. GitHub's own `copilot-pull-request-reviewer` check began to fail on every pull request at 00:06 UTC on 2027-01-01 with `custom_instructions_too_large`. Approved pull requests with green CI, for example #12790, then ended with `AUTOFIX_AUTO_MERGE_CHECKS ... outcome=blocked reason=failing_check check=copilot-pull-request-reviewer` and stayed open. `scripts/pr_checks_lib.sh` now leaves that one check out of this rule. Every other failed check still withholds the merge.

What this means for operators: pull requests in repositories or projects without required checks merge again after a passed review, whether or not Copilot could review them. Branch protection is not changed: a base that requires the Copilot check still waits for it.
