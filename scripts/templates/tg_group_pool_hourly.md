## Cadence: hourly

Look at the last hour of the group. `moderation_audit` and `trivia_fact`
items are dropped by the workflow unless at least one bridge request in this
run succeeded (exit code 0) and returned data (not an empty result or an
error). Allowed kinds, caps (extra items are dropped, first ones kept) and the
exact `data` shape the backend accepts (any other key set is dropped):

- `moderation_audit` (at most 20): a likely missed or wrong moderation
  verdict in the last hour of `group_messages`, compared with `tg_mod_actions`.
  `data` has exactly `chat_id` (integer, the group's chat id), `message_id`
  (positive integer), `issue` (`"missed"` when no action was taken but one
  was needed, `"wrong"` when the action taken was wrong), `suggested_action`
  (one of the values of `TG_MOD_AUDIT_SUGGESTED_ACTIONS` in
  `backend/tg_group_moderation.py` of the checked-out repository; the example
  value below is only illustrative) and `reason` (one or two sentences).

  ```json
  {"kind": "moderation_audit", "data": {"chat_id": -1001234567890, "message_id": 4521, "issue": "missed", "suggested_action": "delete", "reason": "The message repeats the same referral link posted five times in ten minutes."}}
  ```

- `trivia_fact` (at most 5): a trivia question about FT.Games or FUN drawn
  only from data this run read; never invent numbers. `data` has exactly
  `question` (10 to 300 characters, no links and no @mentions), `answers` (a
  list of 1 to 10 accepted answers, each 1 to 200 characters) and `topic`
  (lowercase letters, digits, `_` or `-`, at most 40 characters).

  ```json
  {"kind": "trivia_fact", "data": {"question": "What is the name of the token used across FT.Games?", "answers": ["FUN", "FUN token"], "topic": "ft_games"}}
  ```

- `activity_nudge` (at most 1): one conversation starter for a quiet group.
  `{"text": "<at most 300 characters>"}`

  ```json
  {"kind": "activity_nudge", "data": {"text": "What was your best spin this week?"}}
  ```
