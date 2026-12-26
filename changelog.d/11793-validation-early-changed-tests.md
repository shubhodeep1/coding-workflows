<!-- changelog: changed -->
- **Project validation runs changed and synced test files first.** Issue #11793.

  - In the `python-mongo-repo-checks` family, `scripts/validate_process.sh` lists, before any model phase, the `test_*.py` files that differ between the project branch's fork point from the default branch and the validated commit: files the project changed and files that arrived through a default-branch sync. It hands the list to the harness as `validation/early_tests.json`.
  - `tests/40_repo_checks.sh` runs those files once, as their own check, after the setup entries of `custom_tests` and before the first pytest group, with that group's env and pytest options (including `-k`, `--deselect`, `-m` and `--ignore`; only coverage, JUnit and cache-ordering options are left out) in the same container. The check is limited to the paths that group names (`tests/` when it names none), and capped at 40 files and 15 minutes.
  - A failing test ends the run with the normal failed verdict and names the failing tests, so the fix-up starts within minutes. A pass, a timeout or any other outcome continues with every `custom_tests` entry exactly as before; nothing leaves the full run.
  - New log prefixes `VALIDATION_EARLY_TESTS` (harness) and `VALIDATION_EARLY_TESTS_LIST` (host). File names from the repository are filtered against a strict path pattern and passed only as separate arguments, never through a shell string.

What this means for consumer repos: nothing to do. Repos on the `python-mongo-repo-checks` family get the early check after the next `@stable` sync; other families are unchanged.
