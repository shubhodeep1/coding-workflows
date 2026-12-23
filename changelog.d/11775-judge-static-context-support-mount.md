<!-- changelog: fixed -->
- **Integration, security-pass and review-blocked judges no longer send a prompt too long for the model.** Refs #11706, Refs #11684, Refs #11177, Refs #8269 (issue #11775).

  - These three judges used to inline the whole agents file (over 2 MB here), so the integration judge was refused before it read the conflict and the final PR stayed dirty until its lifetime dispatches ran out. They now get an index of the poller's own agents file, which the judge reads from a read-only `/support` mount, or, when the sandbox helper cannot mount it, a copy trimmed to `POLLER_JUDGE_STATIC_AGENTS_TRIM_MAX_BYTES` (default 400000 bytes). The agents file in the PR or merge worktree is still never used.
  - Every poller judge prompt over `POLLER_JUDGE_PROMPT_MAX_BYTES` (default 1000000 bytes) gets the trimmed agents block instead, when that makes the prompt smaller; `POLLER_JUDGE_PROMPT_SIZE` logs the result.
  - When the engine still refuses a prompt as too long, the integration judge logs `reason=prompt_too_long`, alerts once, and does not resend the identical prompt (`INTEGRATION_JUDGE_SKIPPED`) or spend another dispatch on it; after `INTEGRATION_CONFLICT_LIFETIME_MAX` such skips the existing lifetime cap ends the loop. The security-pass and review-blocked judges skip their identical second attempt.

What this means for consumer repos: nothing to do. Both limits have defaults; until the next stable release ships the new sandbox capability marker, the integration and security-pass judges use the trimmed copy.
