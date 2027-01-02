## Cadence: daily

Look at the last day of the group and each active user's history. Skip every
user listed in `tg_group_settings.excluded_user_ids`: propose nothing about
them. Read that list through the bridge with a request whose collection field
names `tg_group_settings` (keep the field name in your projection). The
workflow checks every `telegram_user_id` and every `candidates` entry against
each such list it finds in a successful bridge result: a profile about an
excluded user is dropped, excluded ids are removed from a candidate list, and
a missing or unreadable id drops the whole item. If no successful
`tg_group_settings` request in this run returns an `excluded_user_ids` list
whose every entry is a user id (an empty list counts), the workflow drops
every proposal of the run. Allowed kinds, caps (extra items are dropped, first
ones kept) and the exact `data` shape the backend accepts (any other key set
is dropped):

- `user_profile_update` (at most 50): a genuine-user score for an active user,
  from their organic message ratio, message uniqueness (not copy-paste or
  farming), months active, replies to other users, helpful answers,
  moderation history and their linked account's play activity. Weigh organic
  ratio and uniqueness most: flooding the group must not raise a score.
  `data` has exactly `telegram_user_id` (integer), `genuine_score`,
  `components` and `reasons`. `components` has exactly `organic_ratio`,
  `uniqueness` and `play_activity`, plus `months_active`, `replies_to_others`,
  `helpful_answers` and `moderation_flags` (non-negative integers).
  `genuine_score`, `organic_ratio`, `uniqueness` and `play_activity` are
  decimal strings from `"0"` to `"1"` with at most 6 decimal places (such as
  `"0.82"`, `"0"` or `"1"`), never JSON numbers with a decimal point.
  `reasons` is a list of at most 5 short strings (each 1 to 200 characters).

  ```json
  {"kind": "user_profile_update", "data": {"telegram_user_id": 123456789, "genuine_score": "0.82", "components": {"organic_ratio": "0.9", "uniqueness": "0.75", "play_activity": "0.4", "months_active": 7, "replies_to_others": 31, "helpful_answers": 4, "moderation_flags": 0}, "reasons": ["Mostly organic messages with few repeats.", "Often answers other members' questions."]}}
  ```

- `prize_candidates` (at most 10): users who earned a prize today through
  genuine participation. Send **one** `prize_candidates` item for the run:
  `data` has exactly `day` (the run's UTC date, `YYYY-MM-DD`, from the run
  context) and `candidates`, a list of unique Telegram user IDs (integers),
  best first. Only the first 10 ids are kept and a second item is dropped. No
  amounts.

  ```json
  {"kind": "prize_candidates", "data": {"day": "2027-01-02", "candidates": [123456789, 987654321]}}
  ```
