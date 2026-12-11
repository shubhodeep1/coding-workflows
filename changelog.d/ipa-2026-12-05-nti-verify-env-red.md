<!-- changelog: changed -->
- **The nothing-to-implement check now says when the gate container itself fails the listed tests.** Refs #10719 (finding AUD-001; issue #10720).

  - `scripts/plan_nothing_to_implement_verify.sh` has a new `env_red` verdict. It applies when every listed test that did not pass is `not_reproduced`/`pre_existing`, meaning it also fails in the gate container on the planning ref, and no test is `unverified` or timed out. The run ends `blocked reason=env_red`, and the note says the failure does not show missing work. The issue stays blocked and is not closed.
  - Failed notes now carry the detail in brackets, for example `(failed: regression)` or `(failed: count_mismatch)`. The text before the bracket is unchanged. Timeout notes are unchanged and still read `(timeout)`.
  - Unchanged: the pass path (close as completed), the `no_tests` path, the switch `PLAN_NOTHING_TO_IMPLEMENT_VERIFY_ENABLED` and the success-no-op marker.

What this means for consumer repos: after the next `@stable` sync, a nothing-to-implement block whose tests fail only because the container already breaks them shows an `env_red` note instead of a plain failed note. The issue still waits for the unblock judge or a human.
