<!-- changelog: fixed -->
- **Workflow-heal implement runs no longer send a prompt the model cannot accept.** Refs #11138, Refs #8262 (issue #11177).

  - The heal route keeps the agents files inline only while the static context is under `STATIC_CONTEXT_HEAL_INLINE_MAX_BYTES` (default 400000 bytes). Over it the repository's own agents file is indexed (the heal editor reads it from the workspace), and a consumer's canonical agents file is inlined up to the last section that fits, followed by an index of the rest. `STATIC_CONTEXT_AGENTS implement ... reason=heal_route|heal_route_over_budget|heal_route_trimmed bytes=<n>` shows which.
  - A Claude result "Prompt is too long" is now the outcome `prompt_too_long`, not `crashed`: no other account is tried and the implement loop stops at once with `IMPLEMENT_PROMPT_TOO_LONG source=engine`, instead of retrying the same prompt and ending as "stuck in exploration".
  - The implement step fails before any engine call when the assembled prompt is over `IMPLEMENT_PROMPT_MAX_BYTES` (default 3200000 bytes), logging `IMPLEMENT_PROMPT_TOO_LONG source=preflight`.

What this means for consumer repos: nothing to do. Both limits have defaults; set the repository variables to change them. Refs #11115.
