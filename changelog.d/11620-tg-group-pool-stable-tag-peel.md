<!-- changelog: fixed -->
- `tg_group_pool.yml` called at `@stable` now peels the annotated `stable` tag to its commit (the #11060 peel), so the "Verify trusted Telegram group pool support" step no longer fails every scheduled run; a CI discovery guard in `tests/test_stable_tag_support_peel.py` now requires the peel in every resolve step that accepts the `stable` tag (#11620).
