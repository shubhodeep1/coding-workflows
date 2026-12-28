<!-- changelog: fixed -->
- **The conflict resolver's pre-push test gate now tests only the files the resolver decided.** It no longer tests everything the base branch brought in. On a pull request far behind `main`, the gate used to select tests for every file the merge pulled in: 625 tests on PR #12246, and 604 of them never started within the 15-minute budget. The result was always `unverified`, so every combined resolution on that head was rejected as `prepush_unverified`: first a retry, then a park.

`_resolver_prepush_test_gate` in `scripts/review_conflict_resolve.sh` now hands the unchanged gate a scratch worktree and a base commit. The base is the merged tree with the conflicted paths set back to their pre-merge PR head versions. The scratch worktree sits in the private runtime directory, not in the PR checkout. The gate's changed set is then only the conflicted paths, plus any repair edits the resolver kept. The worktree is synced from the index before each re-run.

Any failure while preparing the scope falls back to the old full selection and logs `PREPUSH_TEST_GATE phase=resolver outcome=warning reason=scope_<token>`, so a failure means more testing, never less. A scoped run logs `outcome=scoped conflicted=<n> changed_before=<n> changed_after=<n>`.

Unchanged: the combined-resolution guard still requires `pass`, the timeout is the same, and clean base-side merges stay covered by `main`'s CI and by final CI on the resolution head.

Not fixed here: a selected path with no runnable test command (`no_test_command`) still makes the result `unverified`.

What this means for operators: nothing to do.
