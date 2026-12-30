<!-- changelog: fixed -->
- **The daily issue/PR audit stops flagging plan-autopilot PRs and plan-decision issues for different plans as duplicate titles.** Refs #12468 (audit AUD-005).

  - `GENERATED_CHORE_REF_RE` (`scripts/issue_pr_audit.py`) now also matches plan-autopilot heads (`ai/plan-autopilot-<YYYYMMDD>-<sha7>`, with an optional `-2`/`-3` retry suffix, copied from `MAINTENANCE_BRANCH_RE` in `scripts/plan_autopilot.py`), so `duplicate_title` skips them. A clean autopilot PR is now counted as `generated_chore_clean` instead of `human_pr_clean`.
  - Two trusted (owner, member, collaborator or the pipeline login) issues labelled `ai:plan-decision` compare the plan named by their `ai:plan-decision:v1 plan=` marker instead of their title: different plans are not flagged, the same plan still is. The marker is read from the full body; conflicting markers, an untrusted author, a missing label or a missing marker fall back to the title. Items known only from the state still compare by title hash.
  - In a redacted (private) repository the plan-decision marker is not read.
  - `ai:ci-budget` issues are unchanged: same-title re-files are still flagged.

What this means for consumer repos: nothing to do; the change only affects the advisory audit report.
