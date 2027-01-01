<!-- changelog: added -->
- **Daily npm dependency advisory issue.** When npm publishes a high or critical advisory for a runtime package in one of a repository's `package-lock.json` files, the daily workflow sync now keeps one open issue about it.

The scheduled run of `update_workflows.yml` gains the step "Scan npm lockfiles for dependency advisories". It reads the tracked lockfiles, asks the npm registry about public packages only (private, linked and local packages are never sent), and skips development-only packages and findings the repository's `security/dependency-audit-allowlist.json` covers. It files the issue once, edits it when the findings change, and never closes it; the pull request that fixes the findings does. A registry or GitHub error writes nothing and never fails the sync. Each run logs `DEPENDENCY_ADVISORY_SCAN`.

What this means for operators: nothing to set up. Set the repository variable `DEPENDENCY_ADVISORY_SCAN_ENABLED` to `false` to turn the scan off.
