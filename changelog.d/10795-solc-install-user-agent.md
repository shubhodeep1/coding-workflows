<!-- changelog: fixed -->
- **Sandbox images with `SANDBOX_SOLC_VERSIONS` build again.** The solc installer now sends its own User-Agent. Refs #10795.

  Since 2026-12-06, `binaries.soliditylang.org` (behind Cloudflare) has answered Python's default `Python-urllib/x.y` User-Agent with HTTP 403, error 1010. The generated `solc_install.py` in `scripts/codex_isolated_exec.sh` used that default. Every sandbox image that opts in to solc therefore failed to build with `CODEX_ISOLATION sandbox image build failed`, and every clarify, plan or implement run in that repository failed before the agent started (for example fun-token-multi-chain#984 and #986). The installer now sends `coding-workflows-solc-install/1`. The host check, redirect check, sha256 check and ELF check are unchanged.

What this means for consumer repos: repositories that set `SANDBOX_SOLC_VERSIONS` (fun-token-multi-chain sets `0.8.34`) can run implement again once this fix reaches their `@stable` pin. Repositories without that variable are unaffected.
