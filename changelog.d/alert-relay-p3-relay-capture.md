<!-- changelog: added -->
- **Switch to stop public alert-inbox capture once the alert relay is live.** Refs #11021, Refs #10895.

  - New key `relay_capture` in `.github/ai/alert_inbox.json`, shipped `false`. When it is JSON `true`, `alert_inbox_mode` in `scripts/alert_inbox_capture.sh` returns `off`, so alerts are no longer also sent by `repository_dispatch` to the public `alert-inbox-intake.yml` (the relay already stores them in the private inbox).
  - A missing key, `false` or any non-boolean value keeps today's behaviour, so the shipped config changes nothing. The intake workflow, `alert_inbox_store.sh` and the dispatch path stay in place.
  - Rollback: set `relay_capture` back to `false`.

What this means for consumer repos: nothing to do.
