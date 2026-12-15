<!-- agents: section="DigitalOcean resources" -->
Runner scaler fleet (#9725). All three live in the DigitalOcean team "My Team". The `runner-scaler` row is what `/seed-repo` reads as "fleet deployed"; a consumer uses the fleet only once it is listed in `RUNNER_SCALER_REPOS` and has `PIPELINE_RUNS_ON=do-runner`.

| Resource | Type | ID | Notes |
|---|---|---|---|
| runner-scaler | app (App Platform) | `d0c0ef1d-f436-49fb-a919-4d5819d1ba99` | `https://runner-scaler-wlmas.ondigitalocean.app`, nyc1, 1× apps-s-1vcpu-0.5gb, `deploy_on_push` from `stable` (`tools/runner_scaler/`). Service component is named `coding-workflows-tools-runner-sc` (wizard default, not `runner-scaler`). Six secrets are app-level encrypted env vars set by the owner, not in the spec. GitHub App `shubhodeep1-runner-scaler` (id 5817015) posts `workflow_job` and `workflow_run` to `/webhook`. Uptime check `runner-scaler-healthz` (`0ccd8cca-d4b0-48a2-bf70-bc6eede81d6a`) on `/healthz`. |
| runner-scaler-nyc3 | vpc | `7bc70530-0855-4815-a216-fccb54bcc5e3` | nyc3, 10.108.0.0/20; the scaler's `RUNNER_SCALER_VPC_UUID`. Runner droplets (s-4vcpu-8gb, tag `gh-runner`) are created here. |
| gh-runner-no-inbound | firewall | `c40cd9ef-da0f-4358-a021-898dd6511d50` | Applies to tag `gh-runner`: no inbound rules, all outbound. |
