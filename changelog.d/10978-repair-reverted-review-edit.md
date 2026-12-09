<!-- changelog: fixed -->
- **The review loop's pre-push repair turn can no longer silently throw away the review editor's code change.**
  - When the repair turn of a failing gate run puts every code file the review editor changed back to its committed state, and leaves only pipeline artifacts, the gate now restores the editor's change and reports the gate failure. The round commits the review edit instead of ending as "Editor changes lost".
  - Before each repair turn the log now names the failing tests of the first gate run and shows up to 40 lines of the failing output (`PREPUSH_TEST_GATE_INITIAL_FAIL_DETAIL`), so the cause of a repair is visible.

What this means for consumer repos: after the next `@stable` sync, a review round whose repair turn would have erased the review fix pushes that fix and shows `Status: **fail**` with `Repair turn: reverted (it removed the review edit)` in the pre-push gate section of its PR comment. No switch changes.

Refs shubhodeep1/tele-funtoken-msg-scoring#6180, Refs #10978.
