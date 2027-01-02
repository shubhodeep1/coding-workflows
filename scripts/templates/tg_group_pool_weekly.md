## Cadence: weekly

Look at the last week of the group. Allowed kind, cap (extra entries are
dropped, first ones kept) and the exact `data` shape the backend accepts (any
other key set is dropped):

- `ambassador_shortlist` (at most 20): the top genuine, helpful members of the
  week, best first, each with reasons. Send **one** `ambassador_shortlist`
  item for the run: `data` has exactly `week` (the run's ISO week,
  `YYYY-Www`, from the run context) and `candidates`, a list of 1 to 20
  entries, each exactly `{"telegram_user_id": <integer>, "reasons": [...]}`
  with unique ids and at most 5 reasons of 1 to 200 characters. Keep reasons
  short: the whole `data` must stay under 8 KB or the item is dropped. A
  second item is dropped. Skip users listed in `tg_group_settings.excluded_user_ids`
  (read it through the bridge with a request whose collection field names
  `tg_group_settings`, and keep the field name in your projection). The
  workflow removes every entry whose `telegram_user_id` is on that list, drops
  the item when an id is missing or unreadable or no entry is left, and drops
  every proposal of the run when no successful `tg_group_settings` request
  returns the list.

  ```json
  {"kind": "ambassador_shortlist", "data": {"week": "2027-W01", "candidates": [{"telegram_user_id": 123456789, "reasons": ["Answers newcomers' questions every day.", "Never flagged by moderation."]}]}}
  ```
