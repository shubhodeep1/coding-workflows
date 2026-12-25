<!-- changelog: fixed -->
- **The implementer is now told never to write a test that opens a `changelog.d/` or `agents.d/` fragment by name.** Such a test passes in its own pull request and fails on the default branch after the next fold.

The daily `@stable` sync folds fragments into `CHANGELOG.md` and the agents file, then deletes them. In tele-funtoken-msg-scoring the sync of 2026-12-24 deleted two fragments that blog experiment tests opened by name. Both tests failed on `main` from then on, and the runtime validation of an unrelated project failed with them. The rule is in `prompts/mode-implement.txt` and its template.

What this means for consumer repos: after the next stable release, new pipeline pull requests should no longer add tests that break on a sync.
