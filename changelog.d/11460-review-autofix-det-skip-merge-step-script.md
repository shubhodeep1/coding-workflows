<!-- changelog: changed -->
- **The review workflow is smaller again.** The body of the `deterministic-skip-merge` step "Mark PR review-skipped, mark linked issues ready-to-merge, enable auto-merge" in `.github/workflows/review_autofix.yml` moved to `scripts/review_autofix_step_deterministic_skip_merge.sh`, read only from the job's SHA-verified support checkout. The workflow drops from about 409,000 to about 378,400 bytes, 50,000+ bytes under the 430,000-byte test ceiling. The step behaves as before, except that a failed or unverified support checkout now fails the step instead of running a degraded copy that already refused auto-merge. Refs #11460

  What this means for consumer repos: nothing to configure; the next `@stable` sync brings the script and the workflow in one commit.
