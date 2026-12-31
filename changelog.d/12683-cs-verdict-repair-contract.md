<!-- changelog: fixed -->
- **CS triage repair proposals now match what the consumer accepts, and `schema_invalid` says which field failed.**

The consumer of `cs_investigate.yml` dropped every verdict with a repair proposal, because the prompt and the cs_verdict v1 schema described `preconditions` as a list of strings while the consumer requires an object with exact keys per action. The prompt and schema now use the consumer's table: `balance_adjust`, `wof_replay_outcome`, `game_api_replay_level` and `withdrawal_approve`, each with exact `params` and `preconditions` keys (enforced in the schema with `oneOf`, which the stdlib validator in `scripts/cs_verdict.py` now supports), `amount_fun` as a decimal string, and `rationale` at most 500 characters. `withdrawal_reject` is gone; when no action fits, the model escalates as `money_or_security` with no proposal. `root_function` is a code name or `null`.

When a verdict fails the schema, `scripts/cs_verdict.py validate` now logs `CS_VERDICT_SCHEMA_ERRORS count=... shown=... errors=<path:rule>,...` on stderr: schema paths and rule names only (at most 10, each at most 120 characters), never values or model text.

Refs #12683
