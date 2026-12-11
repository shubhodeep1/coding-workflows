<!-- changelog: fixed -->
- **The project judge no longer re-files plan items that were dropped on purpose.** Refs #11135.

  - The judge compared the plan's wave schedule with the integration branch and filed "re-delivery" issues for phases an owner had closed as not planned or marked superseded (TFMS #6428 and #6429). Before the judge prompt is built, the poller now works out which plan items were dropped: a wave issue closed with reason `not_planned`, or a plan item the project body or a referenced `docs/*.md` plan marks superseded. The judge prompt lists them under `SKIPPED PLAN ITEMS` with a rule not to report them, and any `new_issues` entry that still names one (by item id or `#<wave issue>`) is dropped on the host.
  - Plan-doc convention: mark a dropped item with `<!-- orchestrator-item: id=<item-id> status=superseded|do-not-implement -->`. A section whose heading or first line starts with "Superseded" or "Do not implement" also counts, for the item ids it names.
  - Logs: `JUDGE_SKIP_NOT_PLANNED`, `JUDGE_SKIP_NOT_PLANNED_FINDING_DROPPED`, `JUDGE_SKIP_NOT_PLANNED_LOOKUP`. Switch: `JUDGE_SKIP_NOT_PLANNED_ENABLED` in the poller environment (default `true`). Failures keep the previous behaviour.

What this means for consumer repos: after the next `@stable` sync, closing an orchestrator sub-issue as "not planned", or marking its plan section superseded, stops the project judge from asking for it again.
