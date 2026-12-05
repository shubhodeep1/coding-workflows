<!-- changelog: fixed -->
- **The final-CI repair now runs the tests the red final CI named, and no longer reports an unverified gate as "not reproduced".**

On PR #10167 the final CI failed three heads in a row on one assertion, and the final-CI repair reported `not_reproduced` each time. It had only looked at the pre-push test gate's own result: the gate never selected the failing test, and its container run ended `unverified`.

In final-CI repair mode the gate now also runs the failing tests read from the failed jobs' log tails in the run's check-run snapshot, which the review job already collects for the approved head. A named test that fails on the head counts as caused by the head even when the merge-base fails it too, because the final CI on the merge ref shows it must pass. The resolver may then edit that test file. `not_reproduced` now means every named test ran and passed. A gate that ends `unverified`, or a named test that did not run, logs `FINAL_CI_REPAIR ... outcome=fallback reason=unverified`.

| The numbers that matter | Value |
| --- | --- |
| Extra API calls | 0 (reuses the check-run snapshot) |
| Named tests added to a gate run | at most 20 |
| New repo variables, jobs or workflows | none |

What this means for operators: a red final CI whose failing test the gate did not pick gets a repair attempt instead of a "not reproduced" fallback. The attempt caps and the hand-over are unchanged. When the snapshot has no usable log tail, the step warns (`final_ci_tests_unavailable`) and the gate runs as before.
