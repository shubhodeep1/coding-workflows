<!-- changelog: fixed -->
- **`env_overrides` now reach the app container for the Python validation families.** Refs #10750, #10742, shubhodeep1/mongo-explorer#98.

  - `python-mongo-flask`, `python-mongo-repo-checks` and `python-repo-checks` render every `env_overrides` entry from `.ai/validate.yml` into `services.app.environment` of `docker-compose.test.yml`, with the same quoting and `$$` escaping the node families use. Before this change those families dropped the values without a word.
  - An override that names a key the template already sets (for example `MONGO_URL` or `APP_SERVICE`) replaces the built-in default instead of being emitted twice.
  - `scripts/render_validation_templates.py` now refuses a render (exit 1, nothing written) when a family's templates would drop or alter an override, and it checks override keys and values itself even when a caller passes a looser `--schema`. Error messages name keys only, never values.
  - An override value that contains a control character other than tab, CR or LF (or DEL, a C1 control U+0080-U+009F such as NEL, or the YAML line breaks U+2028 and U+2029) is refused with an error that names the key. An override key spelled `true`, `False`, `NULL` or another YAML 1.2 bool/null word is refused too, because docker compose would not read it as that variable name. A rendered compose file that is not valid YAML gets its own error instead of being reported as dropped overrides.

What this means for consumer repos: after the next `@stable` sync, repos on these three families get their `env_overrides` inside the validation container (for example dry-run flags, blank API keys or a test Mongo URI). Inline `VAR=... cmd` workarounds in `custom_tests` keep working and can be removed.
