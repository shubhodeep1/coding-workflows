## Cadence: weekly

Look at the last week of the group. Allowed kind, cap (extra items are
dropped, first ones kept) and the suggested `data` shape:

- `ambassador_shortlist` (at most 20): the top genuine, helpful members of the
  week, best first, each with a reason. Skip users listed in
  `tg_group_settings.excluded_user_ids` (read it through the bridge with a
  request whose collection field names `tg_group_settings`, and keep the field
  name in your projection; the workflow drops proposals for users on that list,
  and drops every proposal of the run when no successful `tg_group_settings`
  request returns the list). Every item needs a top-level integer
  `data.user_id`; items without one are dropped.
  `{"user_id": <int>, "rank": <int 1-20>, "reason": "<one or two sentences>"}`
