## Cadence: daily

Look at the last day of the group and each active user's history. Skip every
user listed in `tg_group_settings.excluded_user_ids`: propose nothing about
them. Read that list through the bridge with a request whose collection field
names `tg_group_settings` (keep the field name in your projection): the
workflow drops every proposal whose `user_id` is on a list it finds in a
successful bridge result. If no successful `tg_group_settings` request in this
run returns an `excluded_user_ids` list whose every entry is a user id (an
empty list counts), the workflow drops every proposal of the run. Every item
needs a top-level integer `data.user_id`; items without one are dropped.
Allowed kinds, caps (extra items are dropped, first ones kept) and the
suggested `data` shape:

- `user_profile_update` (at most 50): a genuine-user score for an active user,
  from their organic message ratio, message uniqueness (not copy-paste or
  farming), months active, replies to other users, moderation history and
  their linked account's play aggregates. Weigh organic ratio and uniqueness
  most: flooding the group must not raise a score.
  `{"user_id": <int>, "genuine_score": "<decimal string 0-1>",
  "signals": {"organic_ratio": "<decimal string>", "uniqueness": "<decimal
  string>", "months_active": <int>, "replies_to_others": <int>,
  "moderation_history": "<short summary>", "play_aggregates": "<short
  summary>"}}`
- `prize_candidates` (at most 10): users who earned a prize today through
  genuine participation. No amounts; if one is unavoidable, a decimal string.
  `{"user_id": <int>, "reason": "<one or two sentences>"}`
