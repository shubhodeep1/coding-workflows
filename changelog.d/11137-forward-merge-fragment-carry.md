<!-- changelog: fixed -->
- **The forward-merge no longer stalls when `main` edited a fragment that the release already folded.** Refs #11137, Refs #11136.

  - When `stable` folded and deleted a `changelog.d/` or `agents.d/` fragment that `main` edited afterwards, the "Attempt direct merge into main" step of `.github/workflows/forward-merge-stable-to-main.yml` now keeps the deletion and swaps the folded body in `CHANGELOG.md` or `agents.md` for `main`'s version, then commits and pushes the merge. Before, the merge stopped on a modify/delete conflict and every promote cycle skipped with `base_not_ancestor` until the fallback PR was resolved.
  - The text replacement is the new `carry` subcommand of `scripts/assemble_changelog.py` and `scripts/assemble_agents.py`. It applies only when every conflicting path is such a fragment and each folded body is found exactly once; otherwise the existing conflict path runs unchanged.
  - Each fragment logs `FORWARD_MERGE_FRAGMENT_CARRY fragment=<path> outcome=carried|fallback`. `FORWARD_MERGE_FRAGMENT_CARRY_ENABLED` (default `true`) turns it off.

What this means for consumer repos: nothing; the forward-merge workflow runs only in this repository.
