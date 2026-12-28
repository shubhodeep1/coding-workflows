<!-- changelog: fixed -->
- **The autofix and implement editors can now fix committed env templates.** Refs shubhodeep1/fun-token-multi-chain#1169 (issue #11542).

  - A tracked `.env.example`, `.env.sample` or `.env.template` is visible in the implement and review editor workspaces when its content holds no credential-shaped value; `.env`, `.env.local` and untracked templates stay hidden.
  - The implement editor writes a template back only when the issue's `files_touched` names its exact path; the review editor may edit an existing template but not create one. Every write is checked for credential shapes before the host is touched, and a refusal is logged with the path and a reason key.
  - The names live in one shared allow-list (`ENV_TEMPLATE_NAMES` in `scripts/codex_isolated_workspace.py`), which the validation harness now reuses.
  - New switch `CODEX_ENV_TEMPLATE_WRITE_ENABLED` (default `true`); new log prefix `REVIEW_ISOLATION_ENV_TEMPLATE`.

What this means for consumer repos: nothing to do; set the repository variable `CODEX_ENV_TEMPLATE_WRITE_ENABLED=false` to restore the blanket `.env*` hide.
