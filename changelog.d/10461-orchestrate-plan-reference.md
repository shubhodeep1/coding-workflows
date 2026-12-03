<!-- changelog: fixed -->
- **The orchestrator now reads a referenced plan that has not merged yet.** Refs #10461.

  - `/implement-plan-ai` and `/implement-plan-claude` hand a plan to the orchestrator by reference (`- Path:`, `- Branch:`, `- PR:` lines). The decomposer has no shell, so a plan whose PR was still open was never read and projects were decomposed blind. A new step, "Fetch referenced plan" in `orchestrate.yml`, reads each referenced plan from the same repository (the default-branch checkout, else the named branch, else the head branch of a same-repository PR) with the job token, and "Build Codex prompt" appends the text under `=== REFERENCED PLAN ===`. At most 3 plans of at most 200 KiB each; paths must be `docs/**.md`. It logs `ORCHESTRATE_PLAN_REFERENCE` and fails open: with no reference lines, or when nothing can be read, the prompt is the same as before.
  - Switch: `ORCHESTRATE_PLAN_REFERENCE_FETCH_ENABLED` (default `true`). Set it to `false` to turn the fetch off.
  - The command text no longer claims the decomposer can fetch a branch, and it now fixes the reference block format.

What this means for consumer repos: after the next `@stable` sync, an orchestrator dispatch that references a plan on an unmerged branch decomposes from the plan's text. Set the repository variable to `false` to keep the previous behaviour.
