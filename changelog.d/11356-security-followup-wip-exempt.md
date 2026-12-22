<!-- changelog: fixed -->
- **A security follow-up of an open pull request is no longer held by `PIPELINE_WIP_CAP`.** Refs #11139, Refs #11091 (issue #11356).

  - A consolidated security-audit follow-up (`ai:security` label, first line `<!-- ai:security-finding:`, exactly one `- Pull request: #N` line before `## Findings`; the label is the trust anchor, the body author is not checked) whose pull request `N` is open in the same repository now gets its automatic `/approved` without a cap hold (`PIPELINE_WIP_CAP outcome=pass ... reason=security_followup_of_in_flight_pr`). Before, the follow-up waited for a slot that the pull request it gates was already using, and the merge stalled (`followups_stalled`).
  - The open pull request numbers come from the open-pulls read the cap already makes, so there is no new API call. A body that does not parse, a missing label, a fork pull request or a pull request that is not open keeps the normal cap decision.

What this means for consumer repos: nothing changes where `PIPELINE_WIP_CAP` is off (the default outside the workflow source repository). Where the cap is on, security follow-ups of open pull requests are approved without waiting for a free slot.
