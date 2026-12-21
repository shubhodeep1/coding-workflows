# Web egress allowlist review 2026-12-21

- Outcome: `done`
- Mode: `apply`
- Gate version: `p5-1`
- Artifacts read: 300; records: 44; malformed lines: 0; invalid hosts: 0; skipped members: 0; unreadable artifacts: 0; skipped repositories: 0; incomplete reads: 2

## Demand decisions

| Host | Decision | Reason | Runs | Repos | Subjects | Days | Tranco rank | Registered |
|---|---|---|---|---|---|---|---|---|
| `github.com` | rejected | denylist | 4 | 1 | 3 | 2 | - | - |
| `models.opencode.ai` | rejected | below_min_runs | 1 | 1 | 1 | 1 | - | - |
| `registry.npmjs.org` | added | gates_passed | 2 | 1 | 2 | 1 | 2769 | 2010-03-19 |

## Probation upkeep

- Refreshed: none
- Expired: none

### Evidence for `registry.npmjs.org`

- Run: https://github.com/shubhodeep1/coding-workflows/actions/runs/50617592707
- Run: https://github.com/shubhodeep1/coding-workflows/actions/runs/50654631018
- Subject: `shubhodeep1/coding-workflows#11577`
- Subject: `shubhodeep1/coding-workflows#11606`
