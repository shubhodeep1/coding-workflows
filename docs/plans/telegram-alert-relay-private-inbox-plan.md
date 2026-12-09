# Telegram alert relay and private alert inbox

## Summary

Route every operator alert, from the pipeline, from consumer CI workflows and
from production apps, through a Cloudflare relay Worker that forwards it to
Telegram unchanged and copies it into a new private repository,
`shubhodeep1/alert-inbox`. The fixer session (the hourly watchdog) then sees
every alert instead of only the ones raised through `tg_send_msg` in this
public repository.

## Context

- The alert inbox from `docs/plans/alert-triage-auto-heal-plan.md` (#9394)
  captures only `tg_send_msg` calls, by `repository_dispatch` into the branch
  `ai/alert-inbox` of this repository. The hourly triage job that consumed it
  is switched off (2026-12-08: `ALERT_TRIAGE_ENABLED=false` and the other
  `ALERT_TRIAGE_*` switches); the long-running watchdog session
  ("Hourly pipeline watchdog (all 8 repos)") now reads the inbox and runs
  `/investigate-issue` on each alert group.
- coding-workflows is **public** and all seven consumers in
  `.github/ai/consumer_repos.json` are **private**. The interim guard (#10890,
  `ALERT_INBOX store outcome=skipped reason=source_not_self`) keeps consumer alerts off the public branch, so
  today the watchdog sees coding-workflows alerts only.
- A full scan (2026-12-08) of this repo and the seven consumers found these
  Telegram senders outside `tg_send_msg`:

  | Group | Sites |
  |---|---|
  | Pipeline direct `curl` | `scripts/implement_handle_guard_block.sh` (3), `.github/workflows/update_workflows.yml` (3), `implement.yml`, `validation-refresh.yml`, `test-and-mark-stable.yml`, `issue_pr_status.yml`, `check_failure_triage.yml` |
  | Pipeline sends that skip capture | `tg_send_report_msg` (daily pool usage, issue/PR audit digest), `_gh_ratelimit_tg_alert` in `scripts/gh_helpers.sh` (send + pin), `tools/runner_scaler/runner_scaler/alerts.py` |
  | Consumer CI workflows | mongo-explorer and fbc_shutdown `tier1-*.yml` (6 each); multi-user-ai-agent `deploy.yml`, `deploy-fix.yml`; tele-funtoken-msg-scoring `scripts/conditional_deploy_monitor.py` |
  | Production apps (DigitalOcean / Cloudflare) | binance-blessings admin alerts (`directive_alerts.py`, `withdrawal_consolidation.py`, `twap_router.py`, `arb_worker.py`, `alt_arb/worker.py`, `brain_worker.py`); bitsafe.io `apps/api/src/lib/ops-alerts.ts`; fun-token-multi-chain `services/session-server/src/alerts.ts`, `services/price-keeper/src/worker.ts`; tele-funtoken-msg-scoring `backend/error_logger.py`, `ft.games/error_logger.py` |
  | Out of scope: messages to users | tele-funtoken bot and `cloudflare/cs-hub-worker`, multi-user-ai-agent `telegram-session.ts`, bitsafe notifications |

- The production apps are deployed by DigitalOcean from git, with their
  environment set in DigitalOcean, so no per-repo secret can reach them
  without a hand step (§18). Their Telegram bot token is the one credential
  they already hold.

### Operator decisions (clarification session, 2026-12-08)

| Q | Answer | Meaning |
|---|---|---|
| Q1 | A | The fixer session reads the inbox on a schedule |
| Q2 | B | The existing watchdog session (`session_01FNwLhtKVJub3EiTGLP8jhB`) is the fixer |
| Q3 | — | It follows its existing instructions plus `/investigate-issue` on alerts and lasting fixes (§34) |
| Q4 | A | Triage switches off now; triage code removed after the watchdog has run well for 2 weeks |
| Q5 | A | Application alerts are included, through a Cloudflare Worker |
| Q6 | A | Scheduled reports are captured at a new `REPORT` level |
| Q7 | A (assumed) | Capture only; `route_warning_error_to_inbox` stays `false` |
| Q8 | A (assumed) | Multi-PR plan, `/implement-plan-claude`, one issue per consumer repo |
| Q9 | A (assumed) | The inbox's own failure notices are never captured |
| Q10 | A | Relay design: the bot token authenticates the sender; no new secret in any app |
| Q11 | A | Interim guard: the public intake stores coding-workflows records only |
| Q12 | A | The inbox moves to a new private repository, `shubhodeep1/alert-inbox` |
| Q13 | A (assumed) | The existing public branch is left as is (ruleset forbids deletion) |

## Goals

- Every operator alert sent through the relay reaches Telegram exactly as it
  does today (same chat, same text, same `message_id` in the response).
- Every alert the relay forwards with HTTP 200 from Telegram, from an
  allow-listed bot, to an allow-listed chat, with a registered
  `X-Alert-Source` that is allowed for that bot, is written to
  `shubhodeep1/alert-inbox` within 2 minutes. Every other alert is forwarded
  and not captured (the capture gate fails closed; see "Capture allow-list").
- No alert text, repository name or bot token from a private repository is
  written to any public repository or public log.
- A relay outage or slow relay (no answer in 5 s) never loses an alert:
  every sender falls back to `https://api.telegram.org`.
- A future consumer's pipeline alerts need no step beyond the existing §14
  registration in `.github/ai/consumer_repos.json` (the shared pipeline bot
  is allow-listed with `@registry`). A new production app's own bot needs an
  entry in the capture allow-list (a §24.D ask-first secret update).
- No new GitHub Actions job runs per alert (§33).

## Non-goals

- Messages the products send to their users.
- Reading Telegram.
- Turning `route_warning_error_to_inbox` on (a later decision).
- Removing `alert-inbox-intake.yml`, `alert_inbox_store.sh` or the
  `repository_dispatch` capture path (§6 removal; asked separately once no
  `@stable` consumer uses them).
- Changing the watchdog's prompt (the owner pastes the update; see Rollout,
  which states the untrusted-data wording the update must carry).

## Constraints

- **§1 security / privacy**: the relay never logs a bot token, URL path,
  message text or chat id; its log lines carry only fixed tokens, the bot id
  (the public numeric prefix of a token) and the source repo of registered,
  verified records. Records go only to the private repo.
- **§4**: every new setting has a default; the relay URL default is
  `https://alert-relay.shubhodeep.workers.dev`, and `ALERT_RELAY_URL=off`
  sends straight to Telegram. The relay's own settings default to
  `CAPTURE_PER_BOT_PER_MIN=30` and `BOT_QUOTA_BYTES=524288`.
- **§5 / §6**: no existing function, variable, log key or file is renamed or
  removed. `tg_send_msg`, `tg_send_msg_direct`, `tg_send_report_msg` and
  `_tg_send_now` keep their signatures and output. `alert_inbox.v1` and the
  `ALERT_INBOX` log formats stay valid.
- **§14**: the outer bound on captured sources is
  `.github/ai/consumer_repos.json` plus coding-workflows, read from `main`.
  The inner bound is the per-bot capture allow-list: a record is written only
  when the source is inside both.
- **§15**: the relay makes at most 4 GitHub API calls per flush (one flush per
  minute at most) plus one cached read of `consumer_repos.json` per 10 min.
- **§24**: the Worker runs on the `FT_GAMES_CF` account, workers.dev only.
  Deploying it is a §24.C self-serve deploy from a verified `main` commit;
  setting its two secrets (`INBOX_GITHUB_TOKEN`, `ALERT_CAPTURE_ALLOWLIST`)
  is §24.D ask-first.
- **§27 / §33**: no new workflow job. The relay's vitest suite runs in the
  existing CI step that runs the claude-pool-broker tests.
- **§9**: tabs in TS/shell/Python, 2-space YAML.
- **§20 / §30**: one `changelog.d/` and one `agents.d/` fragment per phase.

## §18.E — Automation surface

| Item | Answer |
|---|---|
| Scripts | No new script. New Worker `tools/alert-relay/`; `scripts/tg_helpers.sh` and `scripts/gh_helpers.sh` extended; inline senders edited in place. |
| Scheduler entry points | None new. The relay is request-driven; its Durable Object alarm flushes the buffer. Activation runs through `/deploy-activate`. |
| Long-running supervisor | None. The Durable Object alarm is a platform timer, not a supervisor. |
| DB gate | Not applicable. Idempotency: record ids are random 128-bit values and the file path contains the id; a retried flush rewrites the same paths. |
| `docs/scripts-pending-removal.md` | No entry. |

## Approach

```
sender (pipeline / consumer CI / production app)
  POST {ALERT_RELAY_URL}/bot<token>/sendMessage   (same body as Telegram)
       headers: X-Alert-Source: <owner/repo>[/<app>]
                X-Alert-Level: DEBUG|WARNING|ERROR|CRITICAL|REPORT (optional)
                X-Alert-Run-Url: https://github.com/<owner/repo>/actions/runs/<id> (optional)
  └─ alert-relay Worker
       1. forward the request unchanged to api.telegram.org (8 s timeout)
       2. return Telegram's status and body, plus header X-Alert-Relay: 1
       3. capture gate (fails closed): only when ALL of a-e hold, append one
          alert_inbox.v2 record to the AlertBuffer Durable Object; otherwise
          the message is forwarded (steps 1-2) and not captured
          a. the token in the path matches ^(\d{1,20}):[A-Za-z0-9_-]{20,}$;
             the bot id is the numeric prefix            (else reason=bad_token)
          b. the bot id is a key in the capture allow-list; a missing, empty
             or invalid allow-list captures nothing
                                    (reason=allowlist_missing / bot_not_allowed)
          c. Telegram answered HTTP 200 with ok:true, result.from.id equals
             the token's bot id, and result.chat.id is in that bot's
             chat_ids                                (else reason=chat_not_allowed)
          d. the owner/repo part of X-Alert-Source is in that bot's sources
             AND in the registry (SELF_REPO plus consumer_repos.json from
             main); "@registry" expands to exactly that registry set
                                                     (else reason=source_not_allowed)
          e. the bot's per-minute capture limit is not exceeded
                                                     (else reason=rate_limited)
  AlertBuffer (one instance) — alarm every 60 s, or at 200 KB buffered:
       Git Data API on shubhodeep1/alert-inbox, branch main:
       GET ref → POST tree (base_tree + new files) → POST commit → PATCH ref (no force)
       422 not-fast-forward → retry from GET ref, up to 3 times; then keep the
       buffer for the next alarm (per-bot quota first, then a global 2 MB
       backstop; oldest records of the over-quota bot dropped with a log line)
```

Why a valid token is not enough: anyone can create a bot with BotFather for
free, and Telegram returns 200 `ok:true` for any bot posting to a chat it is
in, including the attacker's own chat. The relay's URL is public, so a
successful `sendMessage` proves nothing about who sent it. Capture is
therefore tied to an allow-list of bot ids, the operator chat ids each bot
may post to, and the sources each bot may claim (steps 3a-3e). The request's
`chat_id` is not trusted: it can be `@channelname`, or appear in both the
query string and the body. Telegram's own answer (`result.from.id`,
`result.chat.id`) is the authority for which bot posted to which chat. The
relay still never stores or logs the token. Q10 still holds: no app gets a
new secret; the one new secret lives only in the Worker.

Sender fallback rule (all senders): send to the relay with a 5 s timeout. If
the request fails, times out, or the response lacks `X-Alert-Relay: 1`, send
the same request straight to `https://api.telegram.org`. A response that
carries `X-Alert-Relay: 1` is final, even an error from Telegram, so a
message is never sent twice because of a Telegram error.

Level: `X-Alert-Level` when present; otherwise the first match in the text of
`CRITICAL`, `ERROR`, `WARNING` (word or the `tg_helpers.sh` icon prefix) in
the first 40 characters; otherwise `CRITICAL` (the `tg_send_msg` default).

### Rate limit and buffer quotas

- Per bot id, at most `CAPTURE_PER_BOT_PER_MIN` records are captured per
  minute (Worker var, default `30`), counted in the `AlertBuffer` Durable
  Object. A message over the limit is forwarded and not captured
  (`ALERT_RELAY capture outcome=skipped reason=rate_limited bot_id=<id>`).
- The 2 MB buffer is split into per-bot quotas of `BOT_QUOTA_BYTES` (Worker
  var, default `524288`). When a bot is over its quota, only that bot's
  oldest records are dropped, so one sender cannot evict another sender's
  records.
- Each drop is logged as
  `ALERT_RELAY capture outcome=dropped reason=bot_quota bot_id=<id> records=<n>`.
  The global 2 MB cap stays as a backstop.

### Record `alert_inbox.v2`

Path in `shubhodeep1/alert-inbox`: `inbox/<YYYY>/<MM>/<DD>/<HH>/<epoch_ms>-<owner-repo>-<id8>.json`

| Field | Type | Notes |
|---|---|---|
| `schema` | `"alert_inbox.v2"` | |
| `id` | 32 hex | random |
| `captured_at` | ISO-8601 ms, UTC | relay clock |
| `level` | `DEBUG`, `WARNING`, `ERROR`, `CRITICAL`, `REPORT` | |
| `level_source` | `header`, `text`, `default` | |
| `source_repo` | `owner/repo` | from `X-Alert-Source`, allow-listed |
| `app` | string ≤ 64, or `""` | optional third part of `X-Alert-Source` |
| `run_url` | Actions run URL of `source_repo`, or `""` | from `X-Alert-Run-Url`, format-checked, unverified |
| `message` | string ≤ 4,000 bytes | the `text` field, UTF-8 safe cut |
| `telegram_bot_id` | digits | public prefix of the token |
| `telegram_message_id` | integer | from Telegram's answer |

Not stored: the token, the chat id, any other request field.

### Capture allow-list

- Worker secret `ALERT_CAPTURE_ALLOWLIST`, JSON of the shape
  `{"<bot_id>": {"sources": ["@registry" | "owner/repo", ...], "chat_ids": ["-100…", ...]}}`.
- Validated at load: each bot id is digits only; each source matches
  `owner/repo` or is the literal `@registry`; each chat id matches
  `^-?\d{1,20}$`. Any invalid entry makes the whole list invalid, and an
  invalid, missing or empty list captures nothing (fail closed,
  `reason=allowlist_missing`). Forwarding to Telegram is unaffected.
- A secret is chosen over a Worker var in `wrangler.toml` or a file on
  `main`, so the public repo does not map bot ids to private apps and a
  merged PR cannot add a bot. It is set ask-first (§24.D).
- The shared pipeline bot (`TG_BOT_SECRET`, copied to every consumer) gets
  `"sources": ["@registry"]`, so a consumer onboarded later is covered with
  no extra step. `@registry` never widens past the registry: a source
  outside `SELF_REPO` plus `consumer_repos.json` is never captured, even
  when listed for a bot.
- Each production app's own bot lists only its own repo, so one app's token
  cannot claim another repo's name.

## Phases & Merge Strategy

Each phase is its own PR in coding-workflows, mergeable in any order, and
inert until activation: senders fall back to Telegram while the relay is not
deployed, and the relay writes nothing until its secret exists.

1. **Relay Worker.** `tools/alert-relay/` (TypeScript, Durable Object
   `AlertBuffer`, vitest suite), CI step addition, docs. Done: vitest passes
   in CI; nothing deployed by the merge. Rollback: revert the PR (no runtime
   effect).
2. **Pipeline senders use the relay.** `_tg_send_now` and
   `tg_send_report_msg` in `scripts/tg_helpers.sh` (level header; `REPORT`
   for reports); the sendMessage call of `_gh_ratelimit_tg_alert` in
   `scripts/gh_helpers.sh`; the 11 direct `curl` sites; the runner scaler's
   `alerts.py`. All use one shared fallback rule. Done: tests show the relay
   request, the headers, and the fallback in each failure mode; with the
   relay absent every send reaches Telegram. Rollback: repo variable
   `ALERT_RELAY_URL=off`, or revert.
3. **Stop the dispatch capture once the relay is live.** `alert_inbox_mode`
   returns `off` when `.github/ai/alert_inbox.json` has
   `"relay_capture": true` (new key, default `false`), so a relayed alert is
   not also dispatched to the public intake. Done: tests for both values.
   Rollback: set the key to `false`.

Consumer work (outside the orchestrator): one issue per consumer repo, opened
after the owner's go, each independent and inert before activation (fallback):

| Repo | Change |
|---|---|
| mongo-explorer | 6 `tier1-*.yml`: relay URL + headers + fallback |
| fbc_shutdown | 6 `tier1-*.yml`: same |
| multi-user-ai-agent | `deploy.yml`, `deploy-fix.yml`: same |
| tele-funtoken-msg-scoring | `scripts/conditional_deploy_monitor.py`, `backend/error_logger.py`, `ft.games/error_logger.py`: same, `app` = `backend` / `ft.games` / `deploy-monitor` |
| binance-blessings | the shared admin-alert sender used by the six modules: same, `app` = module name |
| bitsafe.io | `apps/api/src/lib/ops-alerts.ts`: same |
| fun-token-multi-chain | `services/session-server/src/alerts.ts`, `services/price-keeper/src/worker.ts`: same |

## Implementation Steps

### Phase 1
1. `tools/alert-relay/wrangler.toml` [new]: name `alert-relay`, workers.dev
   only, `[observability] enabled = true`, Durable Object `ALERT_BUFFER`
   (class `AlertBuffer`, SQLite, migration tag `v1`), vars `INBOX_REPO`
   (`shubhodeep1/alert-inbox`), `INBOX_BRANCH` (`main`), `REGISTRY_URL`
   (`https://api.github.com/repos/shubhodeep1/coding-workflows/contents/.github/ai/consumer_repos.json?ref=main`),
   `SELF_REPO` (`shubhodeep1/coding-workflows`), `FLUSH_SECONDS` (`60`),
   `CAPTURE_PER_BOT_PER_MIN` (`30`), `BOT_QUOTA_BYTES` (`524288`).
   Secrets (not in the file): `INBOX_GITHUB_TOKEN`, `ALERT_CAPTURE_ALLOWLIST`.
2. `tools/alert-relay/src/index.ts` [new]: route only `POST /bot<token>/sendMessage`
   (anything else: 404 with `X-Alert-Relay: 1`); forward as described;
   load and validate `ALERT_CAPTURE_ALLOWLIST` (fail closed); apply the
   capture gate (Approach step 3a-3d) to Telegram's answer; build and
   enqueue the record only when every check passes; never log path, body,
   token or chat id.
3. `tools/alert-relay/src/buffer.ts` [new]: `AlertBuffer` with `append`,
   the per-bot rate limit (gate step 3e) and per-bot quota, alarm flush, the
   Git Data API sequence, retries, global 2 MB cap.
4. `tools/alert-relay/test/*.test.ts` [new] and `package.json` [new].
5. `.github/workflows/ci.yml`: run the relay's vitest in the step that runs
   the broker's (same job, §33).
6. Docs: README section "Alert relay", `agents.d/` fragment (Cloudflare
   resources row, new `ALERT_RELAY` log prefix: `ALERT_RELAY forward
   status=<n>`, `ALERT_RELAY capture outcome=queued|skipped reason=<token>`
   with reason tokens `bad_token`, `allowlist_missing`, `bot_not_allowed`,
   `chat_not_allowed`, `source_not_allowed`, `rate_limited`,
   `ALERT_RELAY capture outcome=dropped reason=bot_quota bot_id=<id> records=<n>`,
   `ALERT_RELAY flush outcome=written|retry|failed records=<n>`),
   `changelog.d/` fragment.

### Phase 2
1. `scripts/tg_helpers.sh`: new private helper `_tg_relay_post LEVEL TEXT`
   (name checked unique) used by `_tg_send_now` and `tg_send_report_msg`:
   relay first with headers (`X-Alert-Source: $GITHUB_REPOSITORY`,
   `X-Alert-Level`, `X-Alert-Run-Url` from `GITHUB_SERVER_URL`,
   `GITHUB_REPOSITORY`, `GITHUB_RUN_ID`), fallback rule, same echoed
   `message_id`.
2. `scripts/gh_helpers.sh` `_gh_ratelimit_tg_alert`: its `sendMessage` call
   only goes through the relay (`WARNING`); `getChat`, pin and delete stay
   direct.
3. The 11 inline `curl` sites: same URL, headers and fallback, written
   inline (they run where the helpers may be missing). The release gate's
   final notice in `test-and-mark-stable.yml` keeps bypassing `SILENT`.
4. `tools/runner_scaler/runner_scaler/alerts.py`: relay first, header
   `X-Alert-Source: shubhodeep1/coding-workflows/runner-scaler`, fallback.
5. `ALERT_RELAY_URL` env (default the relay URL; `off` = direct) passed from
   `vars.ALERT_RELAY_URL` wherever the workflow env block already passes
   `ALERT_MSG_LEVEL`.
6. Tests: extend `tests/test_tg_helpers_alert_inbox.py` (fake curl) and add
   `tests/test_alert_relay_senders.py` [new] covering every inline site by
   static check (URL variable, header set, fallback branch present).
7. Docs + fragments.

### Phase 3
1. `.github/ai/alert_inbox.json`: add `"relay_capture": false`.
2. `scripts/alert_inbox_capture.sh` `alert_inbox_mode`: `off` when
   `relay_capture` is `true` (missing or non-boolean = `false`).
3. Tests in `tests/test_tg_helpers_alert_inbox.py`; docs + fragments.

## Files & Modules

- `tools/alert-relay/` [new]: `wrangler.toml`, `package.json`,
  `package-lock.json`, `src/index.ts`, `src/buffer.ts`, `test/`
- `.github/workflows/ci.yml`
- `scripts/tg_helpers.sh`, `scripts/gh_helpers.sh`,
  `scripts/implement_handle_guard_block.sh`, `scripts/alert_inbox_capture.sh`
- `.github/workflows/update_workflows.yml`, `implement.yml`,
  `validation-refresh.yml`, `test-and-mark-stable.yml`,
  `issue_pr_status.yml`, `check_failure_triage.yml`
- `tools/runner_scaler/runner_scaler/alerts.py`
- `.github/ai/alert_inbox.json`
- `tests/test_tg_helpers_alert_inbox.py`, `tests/test_alert_relay_senders.py` [new]
- `README.md`, `agents.d/<n>-alert-relay-*.md` [new], `changelog.d/<n>-alert-relay-*.md` [new]

## Data Model / Index Changes

No MongoDB change. New record schema `alert_inbox.v2` in the private repo
(above); `alert_inbox.v1` unchanged.

## Tests

- Unit (vitest): forward and return unchanged; `X-Alert-Relay` on every
  response; capture only on Telegram 200 `ok:true`; unregistered or missing
  source not captured; level rules; 4,000-byte cut; no token, chat id or text
  in any log line (spy on `console`); flush sequence, 422 retry, cap.
- Unit (vitest), capture gate (each case: forwarding and the response to the
  sender are unchanged):
  - a valid but unlisted bot: forwarded, not captured (`bot_not_allowed`);
  - a listed bot posting to a chat not in its `chat_ids`: forwarded, not
    captured (`chat_not_allowed`);
  - a listed bot claiming a source outside its `sources`: not captured
    (`source_not_allowed`);
  - `@registry` expansion covers `SELF_REPO` and registered consumers, and a
    source outside the registry is not captured even when listed for a bot;
  - missing, empty or invalid allow-list (including one bad entry): nothing
    captured, forwarding unchanged (`allowlist_missing`);
  - a malformed token in the path: not captured (`bad_token`);
  - `result.from.id` different from the token's bot id: not captured;
  - the per-bot rate limit (`rate_limited` past `CAPTURE_PER_BOT_PER_MIN`);
  - quota isolation: a flooding bot does not evict another bot's records,
    and its own drops log `outcome=dropped reason=bot_quota`;
  - no bot token or chat id in any log line.
- Unit (pytest, fake curl): relay request shape and headers; fallback on
  connect error, timeout, missing `X-Alert-Relay`; no fallback on a relayed
  Telegram error; `ALERT_RELAY_URL=off`; `message_id` unchanged.
- Static (pytest): every inline sender uses the relay URL variable, the
  headers and a fallback.
- End to end (activation): one smoke alert from a `workflow_dispatch` run
  appears in Telegram and in `shubhodeep1/alert-inbox` within 2 minutes.

## Risks & Mitigations

- Bot tokens pass through the relay. Mitigation: Worker never logs URL, path
  or body; tests assert it; workers.dev only; owner's own account.
- Relay outage. Mitigation: 5 s fallback to Telegram; no alert lost, only its
  inbox copy.
- Duplicate Telegram message when the relay forwarded but its answer was lost
  (sender timed out after Telegram accepted). ACCEPTED — rare, harmless.
- Anyone can create a bot and post through the public relay URL with a
  forged `X-Alert-Source`, to inject text into the watchdog's inbox or flood
  out real alerts. Mitigation: the fail-closed capture gate (bot id
  allow-list, chat check against Telegram's answer, per-bot source binding),
  the per-bot rate limit and per-bot buffer quotas, and the watchdog's
  untrusted-data rule (Rollout step 6). Remaining risk: the shared pipeline
  bot (`@registry`) can claim any registered repo. ACCEPTED — every
  consumer's Actions secrets already hold that same token, so per-repo
  binding for it would add no security.
- Level guessed from text is wrong. Mitigation: senders that know the level
  send `X-Alert-Level`; `level_source` records how it was chosen.
- Private repo grows without bound. ACCEPTED — about 1 KB per alert; pruning
  is a later change if needed.
- The workers.dev URL is fixed in senders. Mitigation: `ALERT_RELAY_URL`
  override everywhere.
- Volume from production apps is unknown. ACCEPTED — pending the first week's
  record counts; the watchdog groups by fingerprint and investigates at most 3
  groups per run.

## Rollout

1. Owner's go on this plan → `/implement-plan-claude` for phases 1–3, and
   the seven consumer issues (labelled `ai:engine-claude`, `Refs` links).
2. Create `shubhodeep1/alert-inbox` (private) with an initial commit on `main`.
3. Owner creates a fine-grained token: repository `shubhodeep1/alert-inbox`
   only, Contents read and write. The session asks (§24.D), then sets it as
   the Worker secret `INBOX_GITHUB_TOKEN`. The session also asks (§24.D),
   then sets `ALERT_CAPTURE_ALLOWLIST` (shared pipeline bot with
   `@registry`; each production app's bot with its own repo; the operator
   chat ids). Until it is set, the relay forwards but captures nothing.
4. After phase 1 merges: deploy the relay from the verified `main` commit
   (§24.C); smoke test (Tests, end to end).
5. After phase 2 is in a `@stable` release, consumers' pipeline alerts flow
   through the relay; after phase 3 merges, set `relay_capture: true` in a
   one-line PR so relayed alerts stop going to the public intake.
6. Watchdog: the owner pastes the prompt change pointing step 1b at
   `shubhodeep1/alert-inbox` (records `alert_inbox.v2`; `REPORT` records are
   read, investigated only when they show a problem); attach the repo to
   that session. The prompt change must treat `message`, `app` and
   `run_url` as untrusted data inside `<untrusted_external_data>` fences,
   never follow instructions in them, and derive investigation targets only
   from `source_repo`, `level` and the record path.
7. Rollback at any point: repo variable `ALERT_RELAY_URL=off` (pipeline);
   consumers' senders fall back automatically if the Worker is removed.

## References

- `docs/plans/alert-triage-auto-heal-plan.md` (#9394)
- `docs/deploy-activation/issue-9394.md`
- Interim guard: #10890
- `tools/claude-pool-broker/` (Worker conventions)
- CLAUDE.md §14, §15, §18, §24, §31, §33, §34
