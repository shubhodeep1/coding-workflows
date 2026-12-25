<!-- changelog: changed -->
- **Internal (test-only): clearer name for the implement install-codex pin test.** In `tests/test_implement_npm_prefix_guard.py`, `test_install_dependencies_pin_is_unchanged` is renamed to `test_install_dependencies_uses_immutable_install_codex_pin` and gains a docstring: the test checks that the "Install dependencies" step uses the install-codex action pinned to a full 40-character commit SHA (not a branch, tag or short SHA) and runs under `if: env.SKIP_IMPLEMENT != 'true'`. The pin regex and assertions are unchanged, and `.github/workflows/implement.yml` is not edited. Refs #11350, Refs #11359.

What this means for consumer repos: nothing to do; test-only change.
