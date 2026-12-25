<!-- changelog: fixed -->
- **The project judge no longer reviews outdated copies of pipeline scripts.** It stops filing repair issues for code the project branch already has.

`Internal: AI Orchestrate Poller` copies its own support scripts from the released version into the working folder before the judge runs. When the project branch had just been synced with the default branch, `git checkout` kept those older copies, and the judge compared them with the branch's newer tests. On project #11904 it reported a blocker that did not exist and opened issues #12017 and #12018, which held the release. The poller now puts the branch's own files back in `scripts/`, `prompts/` and `.github/ai/` on this path too, as it already did after a forced checkout.

What this means for operators: a project that is finished can complete instead of repeating judge cycles. The log line `JUDGE_CONTEXT_CHECKOUT outcome=plain kept_target=` shows how many files were put back.

### For contributors

The security pass is unchanged: it still runs with the verified support copies (`reason=trusted_support`).
