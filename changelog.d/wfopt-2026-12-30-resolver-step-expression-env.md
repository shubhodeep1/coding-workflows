<!-- changelog: changed -->
- **The "Resolve integration ref" steps in `plan.yml` and `clarify.yml` no longer contain a `${{ }}` expression.** GitHub rejects a `run:` body that contains an expression once it passes about 21,000 characters, and these resolver bodies are among the largest interpolated ones. They now read the repository and commit from the runner's `GITHUB_REPOSITORY` / `GITHUB_SHA` instead of `${{ github.repository }}` / `${{ github.sha }}`; both workflows run only through `workflow_call`, where those values are the caller's, as before. Body lengths: `plan.yml` 16,756 to 16,740 characters, `clarify.yml` 12,792 to 12,776. Behaviour is unchanged and there is nothing to configure.

Refs #12593
