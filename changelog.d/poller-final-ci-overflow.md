<!-- changelog: fixed -->
- **Final CI started by the orchestrate poller can overflow to droplets.** The poller and the PR-close workflow stage `pr_checks_lib.sh` without the two scripts it runs next to itself, so each final CI they started logged `overflow=hosted reason=helper_missing` and queued on GitHub-hosted runners however long the wait was. They now stage `final_ci_overflow.sh` and `ci_docs_only_paths.sh` too, as the review sweep does; a docs-only PR's final CI also skips its test jobs from these two paths.

What this means for consumer repos: the droplet overflow applies only to coding-workflows. A docs-only final CI applies wherever the repository's `ci.yml` accepts it, as it already does from the review sweep.
