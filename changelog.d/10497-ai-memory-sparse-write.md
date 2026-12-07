<!-- changelog: changed -->
- **Run-ledger and candidate memory writes check out only the files they write.** (issue #10497)

  - `record-run-event` and `record-candidate` no longer check out the whole `ai-memory` branch (128,013 files, 1.45 GB) for one appended line. They clone it with `--no-checkout --filter=blob:none`, so blobs outside the checked-out set are never downloaded, and check out, in cone mode, only the run's ledger directory, `schemas/` and `config/` (plus the issue's `candidates/` directory for `record-candidate`). The commit is the same as before. Any sparse-setup failure, or a write outside that set, falls back to the full checkout before anything is committed, with one stderr line.
  - Switch: `AI_MEMORY_SPARSE_WRITE_ENABLED` (job environment, default `true`). Set it to `false` to restore the full checkout.
  - When `ledger_emit_substate.sh` hits `LEDGER_EMIT_TIMEOUT_SECONDS`, it now stops the call's whole process group (TERM, a 5-second grace, then KILL), so no `git` clone or push keeps running after the limit, and it removes the call's clone directory. The fail-open result and the circuit breaker are unchanged.
  - `AI_MEMORY_TELEMETRY` for both commands gains `sparse` and `checkout_files`.

What this means for consumer repos: after the next `@stable` sync, review, implement and validate runs spend far less time and disk on ledger writes. No variable needs setting.
