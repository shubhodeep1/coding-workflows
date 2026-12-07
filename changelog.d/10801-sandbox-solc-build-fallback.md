<!-- changelog: fixed -->
- **A failed solc install no longer fails the whole isolated sandbox image build.**
  - When `SANDBOX_SOLC_VERSIONS` is set and every image build attempt fails, `scripts/codex_isolated_exec.sh` now prints the installer's `CODEX_ISOLATION solc_install version=<v> outcome=<token>` lines (taken from the full build output, in both the prebuilt-image and plain `docker build` paths, before the output is deleted), warns `::warning::CODEX_ISOLATION solc_install_failed; building the sandbox image without solc`, and builds once more from the default context without the solc build arg. The run fails as before only if that build also fails.
  - The default image context without `SANDBOX_SOLC_VERSIONS` is unchanged, so the fallback build has the same input hash as the prebuilt image. The raw variable is never logged.

What this means for consumer repos: after the next `@stable` sync, an implement run in a repo that sets `SANDBOX_SOLC_VERSIONS` keeps going without solc when the solc download or checksum check fails, and the log names the installer outcome. No switch changes.

Refs #10795, Refs #10801.
