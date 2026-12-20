<!-- changelog: changed -->
- **The Python validation-harness families now install Node.js in the app image.** (issue #11264)

  - `python-mongo-flask`, `python-mongo-repo-checks` and `python-repo-checks` add Debian `nodejs` to the existing `apt-get install` line of their `Dockerfile.app.j2`, so `node` is on `PATH` inside the app container. `npm` is not installed. Node families are unchanged.
  - Renderer tests check the exact package list of each family, and the golden fixtures carry the new token.

What this means for consumer repos: after the next `@stable` sync, node-based tests that skipped in AI Validate because node was missing will run, and may fail. A repo that added a `custom_tests` entry running `apt-get install nodejs` as a workaround can remove it. `REQUIRE_NODE_TESTS=1`-style switches keep working, and in `python-repo-checks` and `python-mongo-repo-checks` adding `node` to `slots.canary_tools` makes a missing binary fail the canary. The `python-mongo-flask` canary checks the validate host's PATH, not the app image, so in that family check node with a test that runs `node --version` through the app service.
