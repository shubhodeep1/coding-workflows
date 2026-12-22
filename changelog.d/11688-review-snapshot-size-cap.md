<!-- changelog: fixed -->
- **Reviews and judges work again in repositories with more than 64 MiB of reviewable files.** The review sandbox now accepts a snapshot of up to 256 MiB.

The review sandbox copies a pull request's reviewable text files before any model runs, and refused the copy above 64 MiB. `tele-funtoken-msg-scoring` reached 63.9 MiB on its default branch on 2026-12-22, so pull requests that added a few kilobytes failed `review / codex-agent` with `reviewers_failed`, and orchestrator judges stopped with `sandbox_prepare_failed`. The real reason, `reason=size_limit`, appeared only in the uploaded reviewer logs.

| The numbers that matter | Value |
| --- | --- |
| Old limit | 64 MiB |
| New limit | 256 MiB |
| `tele-funtoken-msg-scoring` `main` on 2026-12-22 | 63.9 MiB |
| `coding-workflows` `main` on 2026-12-22 | 62.2 MiB |

What this means for operators: re-run the affected reviews once the release reaches the repository. No setting changes. The 8 MiB per-file limit and the 5,000-file limit stay as they were.
