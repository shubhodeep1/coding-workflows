# Replies

## 2026-12-18T00:25Z R1 — fixed
- Confirmed: droplets installed only docker.io + docker-buildx, so `docker compose` was missing.
- Launcher stopgap: #11455's change (install docker-compose-v2, boot self-check `docker_compose_missing`) applied to CW stable and hotfix/runner-scaler-live as db7a88f; scaler redeployed 00:07Z; droplets created since then boot and register (boot_failed=0).
- Long-term: #11455 itself (merge-lease wait) plus #11464 for the message; no new issue.
- Posted /revalidate on TFMS #6772 and #6797.
- Until the rebake below lands, boots take the full install path (~4 min).

## 2026-12-18T00:25Z R2 — fixed
- RUNNER_REBAKE_DO_TOKEN was replaced with a token that has image:create (owner, 2026-12-17 ~23:20Z); docs fixed on stable (c1bb8ff).
- The first rerun was cancelled so the image includes the compose fix; forced rebake run 50190542196 is in progress.
