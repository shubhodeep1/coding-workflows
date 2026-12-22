<!-- changelog: fixed -->
- **The release-gate script tests no longer fail on slower runners.** The tests that run the Phase 4 and Phase 4b shell scripts stopped them after 30 or 60 seconds. On DigitalOcean droplets `test_phase4b_queued_grace_budget_starts_when_the_run_leaves_the_queue` needs longer, and it failed final CI for #11698 and #11689. The limit is now 180 seconds; it only guards against a hang.

What this means for consumer repos: nothing changes; this is a test-only change.
