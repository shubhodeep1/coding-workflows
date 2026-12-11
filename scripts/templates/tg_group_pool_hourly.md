## Cadence: hourly

Look at the last hour of the group. `moderation_audit` and `trivia_fact`
items are dropped by the workflow unless at least one bridge request in this
run succeeded (exit code 0) and returned data (not an empty result or an
error). Allowed kinds, caps (extra items are
dropped, first ones kept) and the suggested `data` shape:

- `moderation_audit` (at most 20): a likely missed or wrong moderation
  verdict in the last hour of `group_messages`, compared with `tg_mod_actions`.
  `{"message_id": <int>, "chat_id": <int>, "user_id": <int>,
  "current_verdict": "<verdict or none>", "suggested_verdict": "<verdict>",
  "reason": "<one or two sentences>"}`
- `promo_copy` (at most 3): a draft promotional card text for FT.Games / FUN.
  `{"text": "<at most 500 characters>"}`
- `trivia_fact` (at most 5): an FT.Games or FUN fact drawn only from data this
  run read; never invent numbers. `{"text": "<the fact>", "source": "<collection
  or doc it came from>"}`
- `activity_nudge` (at most 1): one conversation starter for a quiet group.
  `{"text": "<at most 300 characters>"}`
