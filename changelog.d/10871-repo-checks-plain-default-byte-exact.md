<!-- changelog: fixed -->
- **python-mongo-repo-checks plain `CUSTOM_TESTS` / `SKIP_TESTS` defaults now reach the runner unchanged.**
  - The rendered `validate.env` writes the generated plain defaults byte-exact, so a custom test such as `echo "x"` no longer runs as `echo \"x\"` when `CUSTOM_TESTS_JSON` is overridden to an empty string.
  - The renderer refuses a `custom_tests` / `skip_tests` list it cannot write byte-exact when the matching `*_JSON` override is empty; otherwise the unused plain default is written empty. This includes a joined value that holds a single quote together with `$` (for example `printf '%s' $HOME`), which used to render and run and is now refused at render in that case; keep the `*_JSON` default to keep such a command (an explicit plain `CUSTOM_TESTS` / `SKIP_TESTS` override goes through the same byte-exact check, so it is refused for such a value too). The `*_JSON` default runs each `custom_tests` entry as its own command, while the plain fallback ran the whole list joined with `&&` as one command, so combine entries that share shell state (for example a `cd` followed by a relative-path check) into a single entry before relying on the `*_JSON` default.
  - The rendered `tests/40_repo_checks.sh` refuses a plain `CUSTOM_TESTS` / `SKIP_TESTS` value holding CR or LF instead of splitting it into several commands or skip entries.

Refs #10871.
