<!-- changelog: fixed -->
- **Judges and reviewers are now told which committed files their sandbox hides because of the file name.** A merged file is no longer reported as missing only because its path contains `secret` or `credential`.

The review sandbox leaves out every file whose path contains one of those words. On project #12690 the judge could not see the merged `tests/test_workflow_checkout_credentials.py`, reported it as missing and opened #12741 to write it again, which held up the project's final pull request. `scripts/review_untrusted_workspace.py` now records the hidden files and adds their paths to the prompt note that already lists hidden `dist`, `build` and `coverage` directories. The files themselves stay hidden.

| The numbers that matter | Value |
| --- | --- |
| Paths listed per prompt | at most 40 |
| New log field | `REVIEW_ISOLATION_SNAPSHOT hidden_named_files=<n>` |

What this means for operators: projects should no longer get a repeat work item for a merged file with such a name. No setting changes.
