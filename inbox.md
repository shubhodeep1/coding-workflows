# Reports

## 2026-12-18T00:03Z R1
- repo / run or PR link: shubhodeep1/tele-funtoken-msg-scoring validation run https://github.com/shubhodeep1/tele-funtoken-msg-scoring/actions/runs/50185016905 (tracking #6797, runner do-runner-tele-funtoken-msg-scoring-b259bb35); same failure on tracking #6772
- symptom (exact error line): `unknown shorthand flag: 'f' in -f` from `docker compose -f validation/docker-compose.test.yml config --quiet` (the pre-flight then reports "docker compose config failed (YAML/schema invalid)", which is wrong)
- first seen / how many runs: first 2026-12-17 16:42 UTC (TFMS #6772); at least 3 validation runs across #6772 and #6797, latest 2026-12-17 23:41 UTC
- suspected cause (optional): the runner image has no docker compose v2 plugin. The boot-time install is cw PR #11455 (open, waiting for the merge lease). The pipeline is fixing the misleading message in cw #11464. Both TFMS projects need /revalidate once runners have compose.

## 2026-12-18T00:03Z R2
- repo / run or PR link: shubhodeep1/coding-workflows Runner Image Rebake run https://github.com/shubhodeep1/coding-workflows/actions/runs/50166852242
- symptom (exact error line): `Forbidden: missing image:create`
- first seen / how many runs: 2026-12-17 21:54 UTC, 1 run (owner-dispatched); no leftover bake droplet (38 droplets listed, none named bake)
- suspected cause (optional): the DigitalOcean token the rebake uses lacks the image:create scope. This blocks a rebake that would carry the compose fix from R1.
