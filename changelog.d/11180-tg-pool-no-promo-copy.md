<!-- changelog: changed -->
- **Hourly `tg_group_pool.yml` runs no longer request or keep `promo_copy` proposals.** The hourly prompt no longer asks for them, and `scripts/tg_group_pool.py validate` drops any `promo_copy` item the model returns (`kind_not_for_cadence`); `promo_copy` stays in `KINDS` to mirror the ft.games intake allowlist, which rejects the kind because the banner-rotator routine owns the group cards. Refs #10889, Refs shubhodeep1/tele-funtoken-msg-scoring#6092 (issue #11180).

What this means for consumer repos: nothing; no consumer receives this workflow, and its only caller is tele-funtoken-msg-scoring.
