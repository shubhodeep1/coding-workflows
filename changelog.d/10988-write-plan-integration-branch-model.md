<!-- changelog: changed -->
- **/write-plan, /implement-plan-ai and /apply-analysis now describe integration-branch delivery.** (issue #10988)

  - The commands no longer say that each phase merges straight to production. Each phase PR merges into the project's integration branch (`orchestrator/project-<N>`) after review and CI; after every wave passes validation and the security pass, one final PR carries the project to the default branch, and that merge is the production release.
  - `/write-plan` still requires every phase to be complete on its own (build and tests pass on the integration branch after it merges) and keeps phases that touch the same file ordered. It drops the per-phase "production-safe at merge" and "independently mergeable" requirements, allows a phase to depend on an earlier one, and applies the production-safety bar to the whole project at the final PR. The `Phases & Merge Strategy` heading is unchanged.

What this means for consumer repos: after the stable sync, new `/write-plan` plans no longer require each phase to be production-safe at merge, and they may declare ordered phases. Existing plans are not rewritten.
