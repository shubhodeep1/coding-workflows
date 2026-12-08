## Cadence: weekly

Look at the last week of the group. Allowed kind, cap (extra items are
dropped, first ones kept) and the suggested `data` shape:

- `ambassador_shortlist` (at most 20): the top genuine, helpful members of the
  week, best first, each with a reason. Skip users listed in
  `tg_group_settings.excluded_user_ids` (read it through the bridge; the
  workflow drops proposals for users on that list).
  `{"user_id": <int>, "rank": <int 1-20>, "reason": "<one or two sentences>"}`
