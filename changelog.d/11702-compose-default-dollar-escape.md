<!-- changelog: fixed -->
- **Validation harness Compose defaults keep `custom_tests` / `skip_tests` byte-exact.** (issue #11702)

  - In `python-mongo-repo-checks`, the `CUSTOM_TESTS_JSON`, `SKIP_TESTS_JSON`, `CUSTOM_TESTS` and `SKIP_TESTS` defaults in the rendered `docker-compose.test.yml` now escape `$` as `$$`. Before this, Compose replaced `$name`, `${name}` and similar text with an empty string or a host value; for example, a retry loop's `sleep $attempt` lost its wait. A `"` or `\` in `skip_tests` no longer breaks the YAML.
  - In both `python-mongo-repo-checks` and `node-runtime`, a default that contains `{` or `}` is now written as a literal value without the `${VAR:-...}` wrapper, so Compose no longer cuts it off at the first `}`. The `python-mongo-repo-checks` repo-check runner still passes the host value with `docker compose exec -e`. The `node-runtime` runner reads the Compose `environment:` entry, so there a host or `validate.env` `CUSTOM_TESTS_JSON` / `SKIP_TESTS_JSON` no longer overrides a list that contains a brace.
  - The new renderer filter `compose_env_default` (`scripts/render_validation_templates.py`) does this escaping. Manifests with no `$`, quotes, backslashes or braces render exactly as before.

What this means for consumer repos: nothing to set; the fix arrives with the next `@stable` sync.
