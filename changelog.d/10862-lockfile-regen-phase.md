<!-- changelog: added -->
- **The isolated implement sandbox now regenerates Node lockfiles after the agent edits a manifest.** Refs shubhodeep1/fun-token-multi-chain#986 (issue #10862).

  - After each implement agent turn, `scripts/codex_isolated_exec.sh` finds every Node project whose `package.json` changed and regenerates its existing `package-lock.json`, `yarn.lock` or `pnpm-lock.yaml` when that lockfile is in the issue's `files_touched` scope. Only the manifest and lockfile are staged (never `.npmrc`, source or `file:` packages), into a `--network none` container that reaches the registry only through the allowlisted dependency proxy, with install scripts off. The regenerated lockfile goes through the normal write-back and scope guard, and the refreshed `node_modules` stays in the sandbox for the next attempt, the syntax repair and the pre-push gate.
  - The implement prompt now tells the agent to edit the manifest and leave the lockfile to the sandbox instead of stopping with `BLOCKED`.
  - Each run logs `CODEX_ISOLATION lockfile_regen project=<dir> outcome=<ok|failed|skipped> reason=<...>` per project.

What this means for consumer repos: a security fix that needs a new resolved npm/pnpm/yarn version no longer waits for a person, as long as the issue's `files_touched` lists the lockfile. Set the repository variable `CODEX_LOCKFILE_REGEN_ENABLED` to `false` to keep the earlier behaviour.
