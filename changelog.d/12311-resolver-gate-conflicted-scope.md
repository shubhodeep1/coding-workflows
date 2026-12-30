<!-- changelog: fixed -->
- **The conflict resolver's pre-push test gate now tests only the files the resolver decided.** It no longer tests everything the base branch brought in. On a pull request far behind `main`, the gate used to select tests for every file the merge pulled in: 625 tests on PR #12246, and 604 of them never started within the 15-minute budget. The result was always `unverified`, so every combined resolution on that head was rejected as `prepush_unverified`: first a retry, then a park.

`_resolver_prepush_test_gate` in `scripts/review_conflict_resolve.sh` now hands the unchanged gate a scratch worktree and a base commit. The base is the merged tree with the conflicted paths set back to their pre-merge PR head versions. The scratch worktree sits in the private runtime directory, not in the PR checkout. The gate's changed set is then only the conflicted paths, plus any repair edits the resolver kept. The worktree is synced from the index before each re-run.

The scoped gate calls, and every git call on the scratch worktree, run without the job's exported `GIT_DIR` / `GIT_WORK_TREE`, which would otherwise point them back at the PR checkout.

The scoped baseline is that merged base, not the pre-merge PR head. So a scoped `pass` that still lists inherited failures, and a scoped `skipped` (the conflicted paths selected no test), are re-run once with the old full selection against the pre-merge PR head. These re-runs log `outcome=warning reason=scope_inherited|scope_selected_none fallback=full_selection status=<scoped status> inherited=<n>`. Without step time left for that run, the result is `unverified` (`fallback=unverified`), and the scoped `result.json` is removed so the detail log does not report a `pass` next to that verdict. A scoped run can therefore only accept what the old gate would. A `skipped` that happens before any selection (the gate module is absent, so no `result.json` is written) is kept as `skipped`: an unscoped run would skip the same way.

A conflicted-path entry that is not at the pre-merge head must be in the resolution or at `MERGE_HEAD` (a modify/delete conflict whose deletion the resolver kept). An entry in none of the three falls back to the full selection (`reason=scope_path_invalid`).

Any failure while preparing the scope falls back to the old full selection and logs `PREPUSH_TEST_GATE phase=resolver outcome=warning reason=scope_<token>`, so a failure means more testing, never less. A scoped run logs `outcome=scoped conflicted=<n> changed_before=<n> changed_after=<n>`.

Unchanged: the combined-resolution guard still requires `pass`, the timeout is the same, and clean base-side merges stay covered by `main`'s CI and by final CI on the resolution head.

Not fixed here: a selected path with no runnable test command (`no_test_command`) still makes the result `unverified`.

What this means for operators: nothing to do.
