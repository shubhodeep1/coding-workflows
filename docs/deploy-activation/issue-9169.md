# Deploy-Activation Log — CI re-issue base-branch routing + opt-in sandbox solc

- Reference: #9169   (+ PR #9178, merge commit b9d9db22ac9d58226d53555e7ffe8d7347363377; plan docs/plans/ci-reissue-branch-routing-and-sandbox-solc-plan.md)
- Deploy target: shubhodeep1/coding-workflows (consumer variable on shubhodeep1/fun-token-multi-chain)
- How it runs: implement workflow (`.github/workflows/implement.yml`) in consumers via the `@stable` sync; solc is installed only when `vars.SANDBOX_SOLC_VERSIONS` is non-empty
- Status: LIVE
- Last updated: 2026-12-15
- Last note: LIVE. fun-token-multi-chain implement run 49424952428 (2026-12-15) built its sandbox image with solc 0.8.34.
- Human-steps issue: https://github.com/shubhodeep1/coding-workflows/issues/9647 (closed tracker) and https://github.com/shubhodeep1/coding-workflows/issues/10041 (open tracker) — keys project-9169

## Runbook
1. [x] Set repo variable SANDBOX_SOLC_VERSIONS=0.8.34 on shubhodeep1/fun-token-multi-chain (read at .github/workflows/implement.yml:62, default empty) — done 2026-11-25: owner ran `gh variable set`, `gh variable get` returns 0.8.34
2. [x] Wait for a @stable release that contains b9d9db2 — done 2026-12-15: stable tip c4b4d6c (v1.48.0, 2026-12-14) is ahead of b9d9db2; the promote cycle first released it by 2026-12-07 (stable d5a1608)
3. [x] Confirm shubhodeep1/fun-token-multi-chain synced that release (update_workflows) — done 2026-12-15: .github/workflows/ai-implement.yml:218 calls implement.yml@c4b4d6c63525d973545dc63f0a70720ac66b38b6 (the stable tip)
4. [x] Verify LIVE: the next implement run in fun-token-multi-chain logs `CODEX_ISOLATION solc_versions count=1` and builds the image with solc — done 2026-12-15: run 49424952428 logs `SANDBOX_SOLC_VERSIONS: 0.8.34`, `CODEX_ISOLATION solc_versions count=1`, `SANDBOX_IMAGE ... outcome=built` and `CODEX_ISOLATION image_build attempt=1/3 outcome=ok`, with no `solc_install_failed` fallback warning — covers project-9169 «Set SANDBOX_SOLC_VERSIONS on the Solidity consumer to switch on the sandbox compiler»

## Notes
- The human-steps entry says to expect `CODEX_ISOLATION solc version=0.8.34 outcome=ready`. The code prints `CODEX_ISOLATION solc_install version=<v> outcome=ok` (scripts/codex_isolated_exec.sh:300, :411), so step 4 checks for the code's line.
- Setting the variable before the release is harmless: the implement.yml in v1.47.6 does not read it.
- The variable could not be set from the session: the cloud proxy refuses repository-variable endpoints, and the attached Mac's Claude Code sandbox blocks api.github.com. The owner runs step 1 in their own terminal.
- The project-9169 entry is ticked at step 4, not step 1: its block also asks to confirm the implement-run log lines, which needs the release.
- Correction (2026-12-15): `CODEX_ISOLATION solc_install ... outcome=ok` is never logged on success. build_image_once prints the installer's lines only when a build fails (scripts/codex_isolated_exec.sh at stable c4b4d6c, around lines 627-638). Success shows as `solc_versions count=1` plus a successful image build with no `solc_install_failed` warning, because the Dockerfile's `RUN python3 /tmp/solc_install.py` step fails the build when the install fails.
- The project-9169 step was already ticked in the open tracker #10041 (comment 7473857831, 2026-12-07) by the promote cycle's `operator_step_issue.py tick`, so this session ticked nothing. That tick only checks that stable contains the merge commit; it does not check the variable or a run.
