<!-- changelog: security -->
- **Clarify, plan and implement no longer leave GH_PAT in their support checkouts.** Every support checkout into `.codex-workflow-src` or `.codex-workflow-src-main` now sets `persist-credentials: false`, so the token is no longer written to that checkout's `.git/config`, where later agent or PR-derived steps in the same job could read it.

Those directories are only read locally afterwards (`git rev-parse HEAD` and file copies), so nothing needs the stored credential. Steps that call GitHub still get GH_PAT through their own `env:`. No settings or log lines change. Refs #12690. Refs #12695.
