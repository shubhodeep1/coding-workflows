<!-- changelog: fixed -->
- **The validation support checkout retries a dropped connection and logs why it failed.** Refs #12041 (issue #12049).

  - `checkout_support_ref` in `scripts/stage_workflow_support.sh` now tries the support clone and fetch up to 3 times. It waits 2 s and then 4 s, so one call adds at most 6 s, and it removes the partial checkout before every try. Before, it tried once and threw away git's error, so one dropped connection ended the run with no reason given (run 51870451144).
  - Every failed try prints one `::warning::Support checkout of <repo>@<ref> failed (try n/3): <git error>` line. Credentials are removed from git's error first: the remote URL becomes `<support-remote>`, the token becomes `***`, and any other `user:secret@` in a URL becomes `***@`. The URL itself is never printed.
  - A ref or commit that does not exist is not retried. After the last try the helper still fails, and its callers still fail closed with the same `::error::` lines as before.

What this means for consumer repos: nothing to do.
