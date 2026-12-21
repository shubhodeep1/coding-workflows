<!-- changelog: fixed -->
- **Clarify retries the `ai:clarification` label add through `gh issue edit` when the REST labels endpoint fails.**

The "Set clarification phase label" step in `.github/workflows/clarify.yml` failed when the REST labels POST returned `unexpected end of JSON input` on every retry (issue #11453, run 50094051533). The step now falls back to `gh issue edit --add-label` (retried with `gh_retry`'s normal attempt budget), and still fails if both paths fail, because later steps rely on the label. `gh_retry` in `scripts/gh_helpers.sh` now adds one warning on its final failure when stderr is exactly `unexpected end of JSON input`, saying GitHub likely returned an HTTP error status with an empty body.

What this means for operators: fewer clarify failures from a single failing labels endpoint, and clearer logs when GitHub returns an empty error body.
