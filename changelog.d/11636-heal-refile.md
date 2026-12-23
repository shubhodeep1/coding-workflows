<!-- changelog: added -->
- **Planning re-files a workflow-heal issue whose answered fix lies outside its heal scope.** Refs #11633 (issue #11636).

  - When the answered decision on an `ai:workflow-heal` issue is "build nothing here, close as not planned and re-file the fix" and names exact repo files, the new `plan.yml` step "Re-file heal decision outside heal scope" opens one new issue as the pipeline account. The issue carries the diagnosis, the answered decisions as the definition of fixed, a `files_touched` list (the named files plus `tests/**`, `changelog.d/*`, `agents.d/*`), `Refs` links and a `- Source issue: #N` footer. The step then closes the heal issue as not planned with a "Re-filed as #M" comment, instead of leaving it `ai:blocked` for a person.
  - It uses the same trust checks as the not-planned close (#11134), skips heal issues on an orchestrator wave or integration branch, and never files twice: it first looks for its own marker comment on the heal issue, then for its own body marker on an existing issue.
  - New repository variable `HEAL_REFILE_ENABLED` (default `true`). New log prefix `HEAL_REFILE`.

What this means for consumer repos: a heal issue whose fix belongs in other files no longer stalls waiting for someone to re-file it. Set `HEAL_REFILE_ENABLED=false` to keep the old blocked behaviour.
