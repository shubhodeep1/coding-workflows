<!-- changelog: fixed -->
- The unblock judge prompt no longer steers a block whose only missing input is evidence (a log line, error text, run URL or run result) to an `operator_step` fix-up that waits for that evidence before any code may change. It now picks `wait` with a condition the pipeline checks itself, or an `operator_step` with `no_code_change: true` and `operator_instructions` naming the exact evidence a person must post. The `_UNSET_OPERATOR_STEP` placeholder rule now covers only values a person must configure (a secret, credential, token or setting). No new settings or log lines.

Refs #12674
