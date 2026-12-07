<!-- changelog: fixed -->
- **Alert inbox capture no longer dispatches records for a faked repository.** Tests that pose as `test-owner/test-repo` inside a real CI run stopped paging CRITICAL "intake could not store" notices.

Since capture was switched on (#10482), every `tg_send_msg` raised by a test harness that overrides `GITHUB_REPOSITORY` but inherits the run's `GH_TOKEN`, `GITHUB_RUN_ID` and event file became a real `repository_dispatch` to `Alert Inbox Intake`. The intake rejected each one with `source_repo_not_allowed` and sent a CRITICAL Telegram notice per record. `alert_inbox_capture` in `scripts/alert_inbox_capture.sh` now compares `GITHUB_REPOSITORY` with `repository.full_name` in `$GITHUB_EVENT_PATH` and, when they differ, skips the dispatch with `ALERT_INBOX capture outcome=failed reason=repo_mismatch`. The alert still goes to Telegram exactly as for any other capture failure. With no event file, or no repository in it, capture proceeds as before.

| The numbers that matter | Value |
| --- | --- |
| Rejected intake runs from test harnesses, 2026-12-03 to 2026-12-04 | 26 of 73 |
| Dispatches from one pass of `tests/test_orchestrate_integration_ahead_by_gate.py` | 12 before, 0 after |
| Example | intake run 47249477799, source run 47237174709 (Test & Mark Stable) |

What this means for operators: the CRITICAL "Alert inbox intake could not store an alert from test-owner/test-repo" pages from release-gate runs stop, and those runs each save about 12 intake jobs on the shared runner pool. Real alerts from this repository and from consumer repositories are captured as before.
