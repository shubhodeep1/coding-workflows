<!-- changelog: changed -->
- **Support-source checkouts no longer leave GH_PAT in `.codex-workflow-src/.git/config`.** The `actions/checkout` steps that clone the workflow support source into `.codex-workflow-src` (and their `main` fallbacks) in `cancel_on_pr_close.yml`, `sync_ai_labels.yml`, `orchestrate.yml` and `orchestrate_clarify_respond.yml` now set `persist-credentials: false`. The token is still used for the clone itself, but it is no longer stored as an `http.extraheader` for the rest of the job. Nothing later in those jobs runs network git in that directory (only local `git rev-parse`), so behaviour is unchanged. The `.codex-workflow-src-main` snapshot checkouts are left for a later batch.

Refs #12690
