<!-- changelog: security -->
- **The read-only GitHub App token folder can never reach an isolated agent, reviewer, validation or test container.** Refs #12405 (Phase 1, step 7 of `docs/plans/github-app-read-allowance-plan.md`). The validation sandbox self-check now refuses `GH_APP_READ_TOKEN_DIR` in the sandbox environment and checks that the sandbox user cannot list the folder; the workspace copier skips the folder and never writes into it; an include, home or static-context path that reaches the folder fails the run; and the review sandbox checks every mount source before each container starts. A new test pins every list that strips `GH_PAT` from a child environment, so a new list without the App name fails CI.

| The numbers that matter | Value |
| --- | --- |
| Guards active before a token is fetched | none (they act only while the folder exists) |
| Workflows that fetch the token today | none (Phase 3 adds the steps) |

What this means for operators: nothing changes yet. Runs behave as before until a workflow starts fetching the token.
