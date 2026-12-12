<!-- changelog: changed -->
- **Activation verification now reports gates that live in a called repository or an external system.** Issue #11183.

  - When a merged workflow calls a reusable workflow in another repository, `scripts/activation_verify.sh` runs the new `scripts/activation_cross_repo.py` before the model call. It gives the model the callee's interface at the pinned ref, whether the callee exists there yet, deterministic caller/callee mismatches (missing required input, unknown input, missing required secret, downloaded artifact the callee never uploads, output never read), the callee repository's open operator steps naming the callee, and the external allowlists in `scripts/activation_external_gates.json` (agent DB bridge OIDC, Claude pool broker).
  - The model turns them into `code` and `operator` gaps of this repository's own verdict and operator-step entry. A callee not yet at the pinned ref is a release-pending gap `@stable contains <repo>@<sha>` (no issue, no operator step).
  - No extra API call when no changed workflow calls another repository. Switch: `ACTIVATION_CROSS_REPO_ENABLED` (default `true`).

What this means for consumer repos: after the next `@stable` sync, a merged workflow that calls a coding-workflows reusable workflow gets an activation entry that also lists the caller/callee mismatches, the callee's own pending operator steps and the external allowlists it needs, so an operator can activate from that entry alone. Set the repository variable `ACTIVATION_CROSS_REPO_ENABLED=false` to turn it off.
