# Web egress allowlist review 2026-12-20

- Outcome: `done`
- Mode: `apply`
- Gate version: `p5-1`
- Artifacts read: 300; records: 157; malformed lines: 0; invalid hosts: 0; skipped members: 0; unreadable artifacts: 0; skipped repositories: 0; incomplete reads: 2

## Demand decisions

| Host | Decision | Reason | Runs | Repos | Subjects | Days | Tranco rank | Registered |
|---|---|---|---|---|---|---|---|---|
| `api.github.com` | rejected | below_min_runs | 1 | 1 | 0 | 1 | - | - |
| `cli.github.com` | added | gates_passed | 2 | 1 | 2 | 1 | 30 | 2007-10-09 |
| `github.com` | rejected | denylist | 8 | 1 | 6 | 1 | - | - |
| `raw.githubusercontent.com` | rejected | below_min_runs | 1 | 1 | 1 | 1 | - | - |

## Probation upkeep

- Refreshed: none
- Expired: none

### Evidence for `cli.github.com`

- Run: https://github.com/shubhodeep1/coding-workflows/actions/runs/50453559031
- Run: https://github.com/shubhodeep1/coding-workflows/actions/runs/50485678403
- Subject: `shubhodeep1/coding-workflows#11520`
- Subject: `shubhodeep1/coding-workflows#11538`
