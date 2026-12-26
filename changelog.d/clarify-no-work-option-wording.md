<!-- changelog: fixed -->
- **The clarify prompt fixes the wording of a no-work option.** Refs #11134, #11916, #11920, #11922 (issue #11930).

  - `prompts/_templates/mode-clarify.txt` and `prompts/mode-clarify.txt` now tell the model that an option meaning "this issue needs no change" starts with exactly `Build nothing; close this issue as not planned.`, followed by a past-tense reason such as `Already delivered by #N.`, and uses no work word, even as a noun.
  - A "build nothing" answer written that way passes `not_planned_decision` (`scripts/plan_superseded_merged_pr.py`), so `plan.yml` closes the issue as not planned instead of parking it `ai:blocked` with `Not-planned close skipped: option_not_no_work`. The matcher and its guards are unchanged.
