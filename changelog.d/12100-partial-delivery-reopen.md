<!-- changelog: fixed -->
- **A partially delivered issue that is already closed at merge time is reopened when the pipeline closed it.** Refs #10660 (issue #12100).

  - `issue_pr_status.yml` reads each linked issue's state, close time and last closer from the GraphQL queries it already makes. When a merged, bound partial-delivery PR finds its issue closed by the pipeline login no more than 600 seconds after the merge, the issue is reopened, returned to `ai:clarification`, and gets the remaining-items and restart comments.
  - A closed issue that fails the guard (closed by someone else, outside the window, or close data unreadable) is left as it is and logged as `PARTIAL_DELIVERY ... outcome=kept_closed reason=<token>`.
  - A PR body that names the partial-delivery marker without an exact marker line now logs `outcome=skip reason=marker_absent`.

What this means for consumer repos: nothing to do; `PARTIAL_DELIVERY_TRACKING_ENABLED=false` still turns the whole partial-delivery handling off.
