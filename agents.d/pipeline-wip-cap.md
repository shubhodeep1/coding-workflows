<!-- agents: section="Workflow architecture" -->
Pipeline work-in-progress cap: the two places that post an automatic `/approved` also check how many pipeline pull requests are already in review or CI. `plan.yml`'s "Auto-approve clear plan" step calls `pipeline_wip_cap_hold_check` from `scripts/plan_base_ci_gate.sh` after the red-base hold and right before the `/approved [auto-approved-by-plan]` post. The poller's `_plan_auto_approval_gate` calls `_plan_wip_cap_gate` right after `_plan_red_base_gate`, before any issue-body write. The poller uses the helper only under the red-base trust rule (`PLAN_BASE_CI_GATE_STAGED=true`, regular non-symlinked file). `plan.yml` uses the staged copy under that rule, else the verified support bundle copy `${SUPPORT_SCRIPTS_DIR}/plan_base_ci_gate.sh` (`SUPPORT_SCRIPTS_VERIFY` `exact` or `ref`; see #11006). A helper without the function keeps the old behaviour.

`pipeline_wip_cap_hold_check <repo> <issue> <labels_json> [issue_body] [heal_route]` runs these checks in order:
1. `PIPELINE_WIP_CAP`: a non-negative integer; `0` turns the cap off. Unset or empty means `10` in `shubhodeep1/coding-workflows` and `0` in every other repository. Any other value turns it off with a `::warning::`.
2. Anchored input checks on the repo and issue number.
3. Priority classes that are never held: the heal route, an issue labelled `ai:workflow-heal` whose leading heal header lines include `<!-- workflow-failure-heal:red-main-group=<hex> -->` (the rule of `parse_red_main_group_marker`), and any label listed in `PIPELINE_WIP_CAP_EXEMPT_LABELS` (default `ai:comprehensive-test-pending,ai:priority`) plus `ai:priority`, which is always exempt (`PIPELINE_WIP_CAP_ALWAYS_EXEMPT_LABELS`, #11447).
4. The in-flight set: one `pulls?state=open&per_page=100` read, keeping same-repository heads named `ai/issue-<N>`; when that alone is under the cap, one `issues?state=open&labels=ai:implementing&per_page=100` read adds implement runs that have no pull request yet. A full page of 100 pulls, or any failed or malformed read, does not hold.
5. An issue already in the set passes (`already_in_flight`), so a re-run of work in flight is never held by its own slot.
6. The set size at or above the cap holds (`cap_reached`); otherwise `slot_free`.

It sets `PIPELINE_WIP_HOLD_REASON`, `PIPELINE_WIP_HOLD_IN_FLIGHT` and `PIPELINE_WIP_HOLD_CAP` and returns 0 only for `cap_reached`. The set is kept in `PIPELINE_WIP_IN_FLIGHT_CACHE` for the process. The poller calls `pipeline_wip_cap_note_start <issue>` when `_plan_auto_approval_gate` approves, so one tick cannot hand the same free slot to several issues; a plan held by a later gate reserves nothing.

On a hold, `plan.yml` logs `AI_PHASE_GATE_V1 phase=plan gate=auto_approve reason=pipeline_wip_cap outcome=defer issue=<n>`, writes `auto_approve_hold_reason=pipeline_wip_cap`, adds a step summary, and posts one comment ending in `<!-- ai:pipeline-wip-cap-hold:v1 -->` (skipped when a trusted comment newer than the newest plan comment already has it). "Telegram plan notification" sends that hold at `DEBUG`. The poller logs `AI_PHASE_GATE_V1 phase=stall_recovery gate=auto_approve reason=pipeline_wip_cap outcome=hold issue=<n> in_flight=<n> cap=<n>` and `STALL_SKIP issue=<n> reason=pipeline_wip_cap_hold phase=<phase> action=none`, posts the same hold comment once per plan, only when its later gates would approve the plan (deduplicated against the comments it already has; #11006), and counts no recovery attempt.

Release path: the issue stays at `ai:awaiting-approval`. Once it is past `STALL_THRESHOLD_AWAITING_APPROVAL_MINUTES`, each poller tick re-checks the cap through the `auto_approve` stall action and approves when a slot is free. A maintainer's `/approved` starts it at once. Two plan runs that finish at the same moment can both pass, so the cap can be exceeded by the number of plans finishing together.

Default arithmetic (2026-12-02): the account pool is about 40 concurrent jobs. One head costs about 10.5 runner-hours (a full `ci.yml` run of 46 to 48 jobs is about 9, review about 1.5) over about 1.75 hours, so a pull request that is cycling holds about 6 runners. 70% of the pool is 28 runners, and 28 / 6 = 4.7, rounded up to 5.

API cost: per plan approval about to be posted, 1 pulls read, plus 1 issues read when the pulls are under the cap, plus 1 comments read and 1 post when holding. Per poller process, the same 1 or 2 reads once.

Tests: `tests/test_plan_base_ci_gate.py`.

<!-- agents: section="Stable log prefixes (contractual)" -->
- `PIPELINE_WIP_CAP` (`scripts/plan_base_ci_gate.sh`, sourced by `.github/workflows/plan.yml` "Auto-approve clear plan" and by `_plan_wip_cap_gate` in `scripts/orchestrate_poll_process.sh`). Format: `outcome=<held|pass|skipped> issue=<n|none> in_flight=<n|unknown> cap=<n> reason=<disabled|input_invalid|priority_exempt|in_flight_lookup_failed|already_in_flight|cap_reached|slot_free|queue_waiting|release_blocker_dependency>`
LOG_PREFIX.name=PIPELINE_WIP_CAP
