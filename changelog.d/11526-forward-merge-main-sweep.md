<!-- changelog: fixed -->
- **Forward-merge PRs whose `stable` content is already on `main` are now closed.** Refs #11526, Refs #11393, Refs #11381.

  - #11393 stayed open with red final CI for 3 days after #11381 had put all of `stable` into `main`. Its own resolve and autofix commits still differed from `main`, so merging it would have rolled 6 files back.
  - `.github/workflows/forward-merge-stable-to-main.yml` gains two steps that run `scripts/forward_merge_main_sweep.sh`. The first runs on every path, including when `stable` is already in `main`; the second runs after a fallback PR is opened or reused. Each closes an open `auto/forward-merge-stable-*` PR only when every merge base of its head with `stable` is already on `main`, names the PR or commit that carried `stable`, and keeps the branch.
  - A failed listing, fetch or ancestry check closes nothing. The run still makes one PR listing: the fallback step reuses the sweep's list.
  - New `FORWARD_MERGE_FALLBACK` outcomes: `superseded_by_main`, `main_sweep_kept`, `main_sweep_skipped`, `main_sweep_done` and `listing_reused`.

What this means for consumer repos: nothing; the forward-merge workflow runs only in this repository.
