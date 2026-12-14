# Agent web access with a self-learning allowlist

## Summary

Give the pipeline's Claude agents and OpenCode reviewers the ability to fetch web
pages through an allowlisted, byte-capped egress proxy. A daily, deterministic
review adds domains automatically, but only after an agent was blocked on them and
they pass fixed safety checks. The agent containers keep `--network none`, and no
credential enters them.

## Context

- Every AI agent runs in a credential-free Docker container with `--network none`
  (README "Isolated Codex agents"). It reaches the model only through a host-side
  broker that holds the key.
- **The engines that do the work.** A sample of 26 successful runs on 2026-12-06
  showed:
  - Claude ran every role in every run.
  - The OpenCode panel (`z-ai/glm-5.3-flash`, `openai/gpt-6.2-astra`) reviewed
    every sampled PR.
  - The Codex fallback never fired; capacity shortfalls defer the run instead.

  This plan therefore targets Claude and OpenCode. Codex is untouched.
- **What agents can reach today.**
  - Claude has provider-side `WebSearch` (`.github/ai/claude_engine.json`
    `web_search: true`) but no `WebFetch`, and the relay refuses `web_fetch`.
  - OpenCode reviewers have `webfetch: deny` and `websearch: deny`
    (`scripts/write_opencode_config.sh:153-185`). OpenCode writers have `allow`,
    but the container has no network.
  - The only egress path today is `scripts/dependency_registry_proxy.py`: a host
    broker, a container bridge, a host allowlist and global-address vetting. It
    serves the dependency install step only, and it logs every refusal as
    `DEPENDENCY_PROXY outcome=refused host=… reason=…`.
- **Claude Code `WebFetch` behaviour.** Before each fetch it sends the hostname to
  `api.anthropic.com` for a safety blocklist check
  (https://code.claude.com/docs/en/data-usage). `skipWebFetchPreflight` disables
  that check.
- **OpenCode search is out of scope.** OpenRouter's `web` plugin searches on every
  request, not when the model chooses to, and sends text from the prompt to Exa for
  non-native models. OpenCode's own `websearch` needs a search-provider API key
  inside the container. Both were rejected (answer Q12 A).
- `workflow-log-analysis.yml` `collect-logs` runs daily at 06:00 UTC and already
  sends Telegram messages and pushes to the default branch.

### Decisions recorded in the clarification rounds

| Q | Decision |
| --- | --- |
| Q1 C | Add web access for Claude and for the OpenCode reviewers |
| Q3 C | Fully automatic allowlist additions, with safeguards 1–8 (below) |
| Q4 A | One central allowlist in coding-workflows, shipped via `@stable`; blocks collected from all consumers in `.github/ai/consumer_repos.json` |
| Q5 A | Start from a list of official documentation sites (§ "Seed allowlist") |
| Q6 A | Every role gets fetch except `SECURITY_JUDGE`, `SECURITY_AUDIT` and `ALERT_BREAK_GLASS_REVIEWER` |
| Q8 A | Upload cap on every fetch: 64 KiB per connection for curated domains, 16 KiB for probation domains |
| Q9 C | Looser demand threshold (2 runs, 1 repo, 1 issue/PR, 1 day); Tranco top 100,000; every threshold is a repo variable with a default |
| Q10 A | Keep the Claude `WebFetch` preflight; `api.anthropic.com` becomes a pinned proxy host |
| Q11 A | List files under `.github/ai/`, staged from the pinned coding-workflows copy |
| Q12 A | OpenCode gets page fetching only, no search |
| Q13 A | Each AI job uploads a small blocked-domain artifact; the daily review lists artifacts per repo |
| Q14 A | At most 3 automatic additions per day; above that, add none and alert |
| Q15 A | The daily job commits additions straight to the default branch |
| Q16 A | Five independently mergeable phases |

## Goals

- **G1.** Claude agents, except the three security roles, can use `WebFetch`. OpenCode
  reviewers and writers can use `webfetch`. All fetches go through the host broker,
  and the container keeps `--network none`.
- **G2.** The broker allows only `CONNECT host:443` to hosts on the allowlist. Every
  resolved address must be global, which is the check that exists today.
- **G3.** Every connection has a client-to-server byte cap and a per-run connection
  cap, with values by tier:

  | Tier | Upload bytes per connection | Connections per run |
  | --- | --- | --- |
  | curated | 65,536 | 40 |
  | probation | 16,384 | 10 |
  | pinned | 16,384 | 200 |

  Every run also has a 100-connection cap across all hosts. A connection that hits
  its cap is closed and logged.
- **G4.** Every refusal and every allowed connection is written as a structured
  record. The record names the host, tier, outcome, reason, role and repo, and is
  shipped as a job artifact when the run had any web egress.
- **G5.** A daily, code-only review in `collect-logs` adds a host to the probation
  list only when all of these hold:
  - it is not on the denylist;
  - it is an exact hostname, not an IP, not punycode and not a wildcard;
  - its registrable domain ranks in the Tranco top `WEB_EGRESS_TRANCO_MAX_RANK`;
  - RDAP shows the domain was registered at least `WEB_EGRESS_MIN_DOMAIN_AGE_DAYS`
    days ago;
  - it meets the demand threshold;
  - adding it stays within the daily cap.
- **G6.** Every addition is a commit with evidence plus a Telegram alert. Probation
  entries unused for `WEB_EGRESS_PROBATION_EXPIRY_DAYS` days are removed.
- **G7.** Kill switches, each a repo variable defaulting to `true`:
  `WEB_EGRESS_FETCH_ENABLED` for agent fetch and
  `WEB_EGRESS_AUTO_ALLOWLIST_ENABLED` for automatic additions.

## Non-goals

- No web search for OpenCode (Q12 A). Claude's existing `WebSearch` is unchanged.
- No change to Codex: its config, `--web-search` flags and fallback path stay as they
  are.
- No direct network for any container, and no inspection of URL paths or HTTP methods.
  The proxy works on CONNECT and sees only the domain.
- No AI involvement in any allowlist decision.
- No change to the dependency-install use of `dependency_registry_proxy.py`. Its
  `broker` and `bridge` modes, its `DEPENDENCY_PROXY` log lines and
  `DEPENDENCY_PROXY_ALLOWED_HOSTS` keep their current behaviour.

## Constraints

- **§1 Security first.** Credentials never enter a container. A fail-closed path at any
  step means no egress, never more egress.
- **§4 / §6.** New env vars and repo variables get defaults. Existing identifiers are
  untouched: proxy modes `broker` and `bridge`, the `DEPENDENCY_PROXY` prefix,
  `AI_ENGINE_CLAUDE_WEB_SEARCH_NOTE`, `AI_ENGINE_CLAUDE_NO_WEB_NOTE`,
  `PROFILE_TOOLS`, and `reviewer_permission` keys. New behaviour is added alongside
  under new names.
- **§6 uniqueness.** New names are all prefixed `WEB_EGRESS` (env, log prefix,
  repo variables) or `web_egress` (files, functions). Before adding each one, the
  implementer greps the repo to confirm no collision.
- **§9.** Tabs in `.py` and `.sh` files; 2-space indentation in YAML.
- **§10.** No MongoDB involvement.
- **§14 / Q4.** The list files ship to all 7 consumers through the existing support
  staging (`ai_engine_stage_support`) and the review sandbox staging. No
  consumer-side file is added.
- **§15.** Phase 5 adds one paged `GET /repos/{r}/actions/artifacts?per_page=100` per
  registry repo, stopping at the first artifact older than 7 days, plus one zip
  download per matching artifact. That is about 8 list calls plus K downloads a day,
  where K is the number of runs with web egress. Full log downloads were rejected
  under Q13.
- **§18.** No manual script. Phase 5 runs from the existing 06:00 cron, and no
  supervisor is added. There are no single-use or long-running scripts, so §18.F
  has no registry entry.
- **§19.** PR bodies use `Refs` only.
- **§20 / §30.** Each phase ships a `changelog.d/` fragment and, where it documents
  behaviour, an `agents.d/` fragment. New log prefixes are registered under
  "Stable log prefixes (contractual)".
- **§27.** `review_autofix.yml` is 398,557 bytes. Phase 4 adds the upload as a
  composite action (~6 lines per job), so the file stays under 480,000 bytes.
  `tests/test_workflow_file_size_limit.py` must pass.
- **§33.** No new jobs or workflows; every change is a step in an existing job.
  Jobs per triggering event are the same before and after.

## Approach

### Egress path (Phases 1–3)

`dependency_registry_proxy.py` gains a new host mode,
`web-broker <socket> <config.json> <records.jsonl>`. The container side reuses the
existing `bridge` mode unchanged.

**Config.** The launcher builds the config file on the host from three tier lists,
plus a `limits` block that holds the G3 numbers:

| Tier | Source |
| --- | --- |
| `pinned` | `api.anthropic.com` |
| `curated` | `.github/ai/web_egress_allowlist.json` |
| `probation` | `.github/ai/web_egress_probation.json` |

`.github/ai/web_egress_denylist.json` is applied on top of all three: a host matching
a denylist rule is dropped from every tier at load time, with a log line. A curated
entry therefore cannot accidentally re-allow a denylisted suffix.

**Per connection.** The broker counts client-to-server bytes in the splice loop and
closes the tunnel when the tier cap is reached. Connection counts per host and per
run are held in memory: one broker process serves one agent run.

**Records.** Each broker writes one JSON line per decision, with fields
`v, ts, host, tier, outcome, reason, bytes_up`. It also prints a stable log line:

```
WEB_EGRESS outcome=allowed|refused|capped host=<host> tier=<tier|none> reason=<reason> bytes_up=<n>
```

Hosts that fail `HOST_RE` are logged as `host=invalid` and never recorded as
candidates.

**Launch scripts.** Each launcher starts a `web-broker` beside the model broker,
mounts its socket, starts `bridge` on `127.0.0.1:3129` inside the container, and sets
`HTTPS_PROXY`, `https_proxy`, `HTTP_PROXY` and `http_proxy` to
`http://127.0.0.1:3129` with an empty `NO_PROXY`. The model bridge stays on loopback,
so model traffic never goes through the web proxy. The launchers are:

- `scripts/codex_isolated_exec.sh` (`--engine claude` path only);
- `scripts/clarify_isolated_run.sh`;
- `scripts/review_untrusted_sandbox.sh` (Claude and OpenCode).

After the run, the launcher appends the role, engine, repo, run id, workflow, job and
subject (issue or PR number when the caller exports one) to every record. It then
copies them to `${RUNNER_TEMP}/web-egress/records-<container>.jsonl`.

**Fail-closed rules.** Web egress is skipped, and the agent runs exactly as today, in
any of these cases:

- `WEB_EGRESS_FETCH_ENABLED` is not `true`;
- the role is one of the three security roles;
- the proxy does not support `web-broker`;
- the list files are missing or invalid;
- the broker fails to start.

Each case logs `WEB_EGRESS outcome=skipped reason=<…> role=<…>`.

**Tools.**

- Claude:
  - `claude_engine.py` gains `CLAUDE_WEB_FETCH_TOOL = "WebFetch"` and
    `WEB_FETCH_DENIED_ROLES`.
  - The `settings` command gains `--web-fetch`, which adds a `WebFetch` allow rule to
    the `read` profile; the `write` profile is already `bypassPermissions`.
  - `ai_engine.sh` adds `,WebFetch` to the tool list when fetch is on.
  - A new note, `AI_ENGINE_CLAUDE_WEB_FETCH_NOTE`, tells the model that `WebFetch`
    works only for allowlisted domains and that a refusal is expected and logged.
    The two existing notes stay as they are.
- OpenCode:
  - `write_opencode_config.sh` gains `--web-fetch on|off`, default `off`. With
    `on`, `webfetch` becomes `allow` and `True` in the reviewer maps. The writer map
    is unchanged.
  - `websearch` stays `deny` / `False`.

### Collection (Phase 4)

A new composite action, `.github/actions/upload-web-egress-records`, uploads
`${RUNNER_TEMP}/web-egress/` as artifact
`web-egress-${{ github.run_id }}-${{ github.job }}-${{ github.run_attempt }}`, with
`retention-days: 7`. It runs with `if: always()`, and does nothing when the directory
is missing or empty. It is added as the last step of every job that runs a Claude or
OpenCode agent, in the reusable workflows listed in "Files & Modules". Consumers call
those reusable workflows, so they need no change.

### Daily review (Phase 5)

A new script, `scripts/web_egress_allowlist_review.py`, runs as a step in
`workflow-log-analysis.yml` `collect-logs`, only on the `0 6 * * *` event. Its inputs:

- Artifacts from the last 7 days, for this repo and each `consumer_repos.json` repo.
  It uses the PAT the job already holds for consumer reads; a repo it cannot read is
  skipped with a log line.
- The current list files.
- The Tranco top-1M list (`https://tranco-list.eu/top-1m.csv.zip`).
- The Public Suffix List (`https://publicsuffix.org/list/public_suffix_list.dat`).
- RDAP (`https://rdap.org/domain/<registrable>`).

All of these are fetched from the runner, never from an agent container.

The steps:

1. **Parse and revalidate.** Read every record and validate it against a strict JSON
   schema. Revalidate each host with `HOST_RE`, reject IPs, `xn--` labels and
   anything outside `[a-z0-9.-]`, and drop malformed records with a count.
2. **Demand.** For each refused host not already in any tier, count distinct runs,
   repos, subjects and UTC days over the 7-day window. Keep hosts meeting
   `WEB_EGRESS_AUTO_MIN_RUNS` (2), `WEB_EGRESS_AUTO_MIN_REPOS` (1),
   `WEB_EGRESS_AUTO_MIN_SUBJECTS` (1) and `WEB_EGRESS_AUTO_MIN_DAYS` (1).
3. **Gates**, in order, with the first failure recorded as the reason:
   - denylist (`denylist`);
   - registrable domain computed from the PSL (`no_registrable`);
   - Tranco rank of the registrable domain ≤ `WEB_EGRESS_TRANCO_MAX_RANK`
     (100000), else `tranco_rank`;
   - RDAP registration date ≥ `WEB_EGRESS_MIN_DOMAIN_AGE_DAYS` (365) ago, else
     `domain_age`.

   An RDAP or Tranco fetch failure rejects the host with `lookup_failed` (fail
   closed).
4. **Cap.** If more than `WEB_EGRESS_AUTO_MAX_PER_DAY` (3) hosts pass, add none.
   Log `WEB_EGRESS_REVIEW outcome=circuit_open qualified=<n>` and send a Telegram
   alert listing the hosts.
5. **Add.** Otherwise append each host to `web_egress_probation.json` with
   `added_at`, `last_seen_at` and an `evidence` object: run URLs (max 10), repos,
   subjects, Tranco rank, registration date and the gate versions.
6. **Expire.** Use the records' `outcome=allowed tier=probation` rows to refresh
   `last_seen_at`, writing only when the stored value is more than 7 days older.
   Remove entries unused for `WEB_EGRESS_PROBATION_EXPIRY_DAYS` (90).
7. **Commit and alert.** When the file changed, commit
   `chore(web-egress): probation +<added> -<expired>` with the evidence in the body.
   Push it with the job's existing default-branch push path, then send one Telegram
   message.

Every decision logs `WEB_EGRESS_REVIEW host=<h> outcome=added|rejected|expired reason=<r>`.
The script never runs an AI and never executes downloaded content.
`WEB_EGRESS_AUTO_ALLOWLIST_ENABLED=false` keeps steps 1–3 (reporting) and skips 4–7.

### Seed allowlist (Q5 A, curated tier)

Exact hosts, for review in this PR:

- `docs.python.org`, `peps.python.org`, `packaging.python.org`, `pypi.org`
- `nodejs.org`, `docs.npmjs.com`, `www.npmjs.com`, `www.typescriptlang.org`
- `developer.mozilla.org`
- `docs.github.com`
- `docs.docker.com`
- `docs.pytest.org`
- `www.mongodb.com`
- `docs.digitalocean.com`
- `developers.cloudflare.com`
- `docs.soliditylang.org`, `hardhat.org`
- `code.claude.com`, `docs.claude.com`
- `openrouter.ai`
- `opencode.ai`

### Denylist (permanent, Q3 safeguard 3)

`.github/ai/web_egress_denylist.json` holds two lists: `suffixes`, which match the
host or any parent, and `hosts`, which match exactly. They cover:

| Category | Entries |
| --- | --- |
| Paste sites | `pastebin.com`, `paste.ee`, `hastebin.com`, `ghostbin.com`, `dpaste.org`, `rentry.co`, `gist.github.com`, `gist.githubusercontent.com` |
| Request catchers | `webhook.site`, `requestbin.com`, `pipedream.net`, `beeceptor.com`, `interact.sh`, `oast.fun`, `oast.pro`, `oast.live`, `burpcollaborator.net`, `canarytokens.com` |
| Tunnels | `ngrok.io`, `ngrok-free.app`, `ngrok.app`, `trycloudflare.com`, `loca.lt`, `localtunnel.me`, `serveo.net`, `localhost.run` |
| Shorteners | `bit.ly`, `tinyurl.com`, `t.co`, `is.gd`, `cutt.ly`, `rebrand.ly` |
| Dynamic DNS | `duckdns.org`, `no-ip.com`, `ddns.net`, `dynu.com`, `freedns.afraid.org` |
| User hosting | `github.io`, `githubusercontent.com`, `vercel.app`, `netlify.app`, `pages.dev`, `workers.dev`, `herokuapp.com`, `glitch.me`, `replit.dev`, `repl.co`, `onrender.com`, `fly.dev`, `firebaseapp.com`, `web.app`, `azurewebsites.net`, `blogspot.com` |
| Cloud storage | `s3.amazonaws.com`, `amazonaws.com`, `storage.googleapis.com`, `blob.core.windows.net`, `r2.dev`, `digitaloceanspaces.com` |
| File drops | `transfer.sh`, `file.io`, `0x0.st`, `anonfiles.com` |
| Multi-tenant code host (exact hosts) | `github.com`, `www.github.com`, `api.github.com`, `codeload.github.com`, `raw.github.com` |

Every category except the last is a `suffixes` entry. The multi-tenant code host row
is exact `hosts` entries (Refs #11267), so the curated `docs.github.com` stays allowed.

The review also refuses any host that is an IP, contains `xn--`, or contains `*`.

## Phases & Merge Strategy

Each phase is one PR, mergeable in any order. A phase whose dependency is missing
detects that at runtime and logs a skip: no egress, no failure.

1. **Proxy web mode and list files.**
   - Scope: `web-broker` mode, tiers, caps, records, `WEB_EGRESS` log lines, and the
     three list files with the seed and denylist.
   - Done: the unit tests pass and no launcher uses the new mode yet, so production
     behaviour is unchanged.
   - Rollback: revert the PR.
2. **Claude fetch wiring.**
   - Scope: the three launchers (Claude path), `claude_engine.py`, `ai_engine.sh`, the
     new note, `WEB_EGRESS_FETCH_ENABLED`, and the security-role exclusion.
   - Done: the tests pass. In a `claude-engine-smoke.yml` run:
     - with Phase 1 merged, a `WebFetch` of `docs.python.org` succeeds and one of
       `example.org` is refused and recorded;
     - without Phase 1, the log shows `WEB_EGRESS outcome=skipped reason=proxy_unsupported`
       and the run is unchanged.
   - Rollback: set `WEB_EGRESS_FETCH_ENABLED=false`, or revert.
3. **OpenCode fetch wiring.**
   - Scope: `review_untrusted_sandbox.sh` (OpenCode path), `write_opencode_config.sh
     --web-fetch`, and `review_run_reviewers.sh` passing the flag.
   - Done: the tests pass. In an `opencode-live-smoke.yml` run a reviewer
     `webfetch` of an allowlisted host succeeds, or the log shows the skip reason when
     Phase 1 is absent.
   - Rollback: the same kill switch, or revert.
4. **Record collection.**
   - Scope: the composite action, plus its step in each agent job.
   - Done: CI and the workflow-integrity tests pass, and a job with no records
     uploads nothing.
   - Rollback: revert; the artifact is purely additive.
5. **Daily review.**
   - Scope: `web_egress_allowlist_review.py`, its step in `collect-logs`, and the
     threshold repo variables.
   - Done: the tests pass. A `workflow_dispatch` dry run (`WEB_EGRESS_REVIEW_DRY_RUN=true`
     input default `false`) logs its decisions without committing, and with no
     artifacts the step logs `outcome=no_records`.
   - Rollback: set `WEB_EGRESS_AUTO_ALLOWLIST_ENABLED=false`, or revert. Reverting a
     bad automatic addition is a one-line removal in `web_egress_probation.json`.

## Implementation Steps

### Phase 1

1. `scripts/dependency_registry_proxy.py`: add `web-broker` to `main()` without
   changing the argv contract of `broker` and `bridge`. Load the config JSON and
   apply denylist filtering at load time.
2. Add a `WebBrokerHandler` that reuses `handle_tunnel` parsing, `resolve_global` and
   `connect_global`. It adds:
   - a tier lookup;
   - per-host and per-run connection counters, guarded by a lock;
   - an upload-capped splice (a new function `splice_capped`; `splice` is unchanged);
   - JSONL record writing (append, `O_NOFOLLOW`, 0600, 5 MiB cap per run, then
     `reason=records_full`);
   - `WEB_EGRESS` log lines.
3. Add `.github/ai/web_egress_allowlist.json` with `{"version": 1, "hosts": [...seed]}`
   and a `limits` block holding the G3 values.
4. Add `.github/ai/web_egress_probation.json` with `{"version": 1, "hosts": []}`.
5. Add `.github/ai/web_egress_denylist.json` with the lists above.
6. Add `scripts/web_egress_config.py`, a small library with two subcommands:
   `build`, which writes the broker config from the three files, and `validate`. It is
   used by the launchers and by Phase 5, so parsing lives in one place.
7. Add `web_egress_config.py` and the three JSON files to `_AI_ENGINE_SUPPORT_OPTIONAL`
   in `scripts/ai_engine.sh`, and to the staged-script lists in workflows that copy
   support files (`for f in …` loops in clarify, plan, implement, orchestrate,
   orchestrate_poll, orchestrate_clarify_respond and review_autofix). They are
   optional, so a missing file means skip.
8. Tests, a `changelog.d` fragment, and an `agents.d` fragment registering the
   `WEB_EGRESS` prefix.

### Phase 2

1. `scripts/claude_engine.py`:
   - add `CLAUDE_WEB_FETCH_TOOL`;
   - add `WEB_FETCH_DENIED_ROLES = ("SECURITY_JUDGE", "SECURITY_AUDIT", "ALERT_BREAK_GLASS_REVIEWER")`;
   - add the `settings --web-fetch` flag, which adds a `WebFetch` allow rule for the
     `read` profile;
   - add a `web-fetch-allowed --role` subcommand that prints `true` or `false`.
2. `scripts/ai_engine.sh` `claude_run`:
   - decide `claude_web_fetch` from `WEB_EGRESS_FETCH_ENABLED` (default `true`), the
     role check, and whether the staged `web_egress_config.py` exists;
   - when on, pass `--web-fetch` to settings, append `,WebFetch` to the tools, pass
     `--claude-web-fetch` to the launcher, and use `AI_ENGINE_CLAUDE_WEB_FETCH_NOTE`.
3. `scripts/codex_isolated_exec.sh`:
   - add `--claude-web-fetch`. When set, build the config, start `web-broker` on
     `${root}/socket/web.sock`, mount it, and start the bridge on 3129 plus the proxy
     env in the inner script;
   - on any failure, log the skip and remove `WebFetch` from the run by exporting
     `CLAUDE_DISALLOWED_TOOLS`, or by re-writing the settings through
     `claude_engine.py settings` without `--web-fetch`, whichever the existing code
     path supports;
   - copy the records out after the run.
4. `scripts/clarify_isolated_run.sh` and `scripts/review_untrusted_sandbox.sh`
   (Claude path): make the same changes, reusing the helper by sourcing a new
   `scripts/web_egress_launch.sh` with `web_egress_start`, `web_egress_docker_args`
   and `web_egress_collect`.
5. Pass `WEB_EGRESS_FETCH_ENABLED: ${{ vars.WEB_EGRESS_FETCH_ENABLED || 'true' }}`
   in the env of the steps that call these launchers.
6. Tests, a changelog fragment, and an agents.d fragment ("Isolated Codex agents").

### Phase 3

1. `scripts/write_opencode_config.sh`: add `--web-fetch on|off` (default `off`). With
   `on`, set `reviewer_permission["webfetch"]="allow"` and
   `reviewer_tools["webfetch"]=True`. Leave `websearch` unchanged.
2. `scripts/review_untrusted_sandbox.sh` (OpenCode path): use the
   `web_egress_launch.sh` helper and pass `--web-fetch on` when enabled and the
   role is allowed.
3. `scripts/review_run_reviewers.sh`: forward the decision.
4. Tests, a changelog fragment, and an agents.d fragment.

### Phase 4

1. Add `.github/actions/upload-web-egress-records/action.yml`, using
   `actions/upload-artifact` at the version pinned elsewhere in the repo, with
   `if-no-files-found: ignore` and `retention-days: 7`.
2. Add `- if: always()` `uses: ./.github/actions/upload-web-egress-records` as the
   last step of each agent job in the workflows listed under "Files & Modules". Where
   a job runs from a `.codex-workflow-src` checkout, use that path's action instead.
3. Update `tests/test_workflow_integrity*` (or the nearest registry test) to require
   the step in those jobs. Run `tests/test_workflow_file_size_limit.py`.
4. Add a changelog fragment.

### Phase 5

1. Add `scripts/web_egress_allowlist_review.py` implementing steps 1–7 of the daily
   review. It uses only the Python standard library. Tranco, PSL and RDAP fetches
   have 30 s timeouts. Network results are never written into the repo, except the
   evidence fields.
2. `workflow-log-analysis.yml` `collect-logs`: add a step
   `Web egress allowlist review` after log collection and before delivery, gated on
   the `0 6 * * *` schedule or `workflow_dispatch`. It passes the threshold repo
   variables with defaults, the kill switch and the dry-run input, plus the job's
   existing PAT, Telegram env and push helper.
3. Raise the job's `timeout-minutes` by 5 (100 → 105) and update the comment that
   explains the budget.
4. Tests, a changelog fragment, an agents.d fragment registering `WEB_EGRESS_REVIEW`,
   and a README section "Agent web access".

## Files & Modules

- `scripts/dependency_registry_proxy.py` (P1)
- `scripts/web_egress_config.py` [new] (P1)
- `.github/ai/web_egress_allowlist.json` [new] (P1)
- `.github/ai/web_egress_probation.json` [new] (P1)
- `.github/ai/web_egress_denylist.json` [new] (P1)
- `scripts/ai_engine.sh` (P1 staging list, P2)
- `scripts/claude_engine.py` (P2)
- `scripts/web_egress_launch.sh` [new] (P2)
- `scripts/codex_isolated_exec.sh` (P2)
- `scripts/clarify_isolated_run.sh` (P2)
- `scripts/review_untrusted_sandbox.sh` (P2, P3)
- `scripts/write_opencode_config.sh` (P3)
- `scripts/review_run_reviewers.sh` (P3)
- `.github/actions/upload-web-egress-records/action.yml` [new] (P4)
- `.github/workflows/` (P1 staging lists, P2 env, P4 upload step):
  - `alert-self-fix.yml`, `alert-triage.yml`, `check_failure_triage.yml`
  - `clarify.yml`, `cs_investigate.yml`, `implement.yml`
  - `issue_dedup_gate.yml`, `issue_pr_status.yml`, `memory_maintenance.yml`
  - `orchestrate.yml`, `orchestrate_clarify_respond.yml`, `orchestrate_poll.yml`
  - `plan.yml`, `review_autofix.yml`, `security-audit.yml`
  - `sync-claude-live-copies.yml`, `unblock_judge.yml`, `validate.yml`
  - `validation-refresh.yml`, `workflow-failure-heal-intake.yml`, `workflow-log-analysis.yml`
- `scripts/web_egress_allowlist_review.py` [new] (P5)
- Tests:
  - `tests/test_dependency_registry_proxy.py`, `tests/test_web_egress_config.py` [new]
  - `tests/test_claude_engine.py`, `tests/test_codex_isolated_exec_claude_contract.py`
  - `tests/test_write_opencode_config.py`
  - `tests/test_web_egress_allowlist_review.py` [new]
  - workflow-integrity tests
- `README.md` (P5 section)
- `changelog.d/*-web-egress-*.md` [new, one per phase]
- `agents.d/*-web-egress-*.md` [new, P1, P2, P3, P5]

## Tests

- **Unit, proxy (P1):**
  - each tier allows only its hosts;
  - a denylisted curated entry is dropped;
  - the upload cap closes the tunnel at exactly the cap;
  - the per-host and per-run connection caps refuse with the right `reason`;
  - non-443 ports and non-global addresses are still refused;
  - records are valid JSONL, capped at 5 MiB, and never follow symlinks;
  - the `broker` and `bridge` argv contracts and their `DEPENDENCY_PROXY` output
    are unchanged.
- **Unit, config (P1):** malformed list files make `validate` fail; the seed and
  denylist pass validation; no seed host matches the denylist.
- **Unit, Claude (P2):**
  - the security roles never get `WebFetch`;
  - `settings --web-fetch` adds the allow rule only to `read`;
  - the tool list and note switch;
  - the launcher contract tests assert the extra mount, the env and `--network none`
    still present.
- **Unit, OpenCode (P3):** `--web-fetch on` flips only `webfetch` in the reviewer
  maps; `websearch` stays `deny`.
- **Unit, review (P5):**
  - fixtures for demand counting;
  - each gate failure;
  - RDAP and Tranco failures fail closed;
  - circuit-open when 4 hosts qualify;
  - expiry;
  - a host string carrying injection-like text is rejected by validation;
  - the dry run does not commit;
  - the kill switch skips additions.

  Network calls are mocked.
- **Integration:**
  - P2: `claude-engine-smoke.yml`; P3: `opencode-live-smoke.yml` (both manual
    dispatch, existing workflows);
  - `tests/test_codex_isolated_exec_docker_e2e.py` extended to run a `curl`
    through the bridge to an allowlisted host and a refused one.
- **Static:** `tests/test_workflow_file_size_limit.py`;
  `python3 scripts/assemble_agents.py check --repo-root .`.

## Risks & Mitigations

| Risk | Mitigation |
| --- | --- |
| **Prompt-injection exfiltration** via an allowed host | Container has no credentials; egress only to allowlisted hosts; upload caps of 16 / 64 KiB per connection and 10 / 40 connections per run; denylist removes attacker-readable categories. ACCEPTED — data up to the caps can still reach a compromised but highly ranked domain. |
| **Allowlist poisoning** under the looser threshold (one poisoned issue can produce 2 refused runs) | Tranco top 100k, domain age over 1 year, denylist, cap of 3 per day with circuit breaker, Telegram alert, probation caps, 90-day expiry. ACCEPTED by the user under Q9 C. |
| **Hostile content** on an allowed page | Same containment as issue text and `WebSearch` results today (no credentials, filtered write-back, review pipeline); security roles get no fetch (Q6 A). |
| **Domain fronting / shared CDNs**: an allowed host on a CDN whose TLS SNI differs from the Host header | The broker connects to the vetted IP for the allowed name only, and the client's SNI is not inspected. ACCEPTED — the upload caps bound the impact. |
| **Claude Code `WebFetch` may not honour `HTTPS_PROXY`**, or its page-processing model call may be refused by the relay's model allowlist | P2's done condition requires the smoke run to show a successful fetch. Otherwise the phase ships with the tool removed and `reason=fetch_unsupported`. ACCEPTED — pending the P2 smoke result. |
| **OpenCode `webfetch` may not honour the proxy env** | Same treatment in P3. ACCEPTED — pending the P3 smoke result. |
| **The default-branch push from `collect-logs`** may be refused by branch protection for a non-report file | P5 reuses the job's existing push path. If it is refused, the step logs `WEB_EGRESS_REVIEW outcome=push_refused` and sends a Telegram alert, and the additions wait for the next day. ACCEPTED — pending the first live run. |
| **Tranco, PSL or RDAP unavailable** | Fail closed: no additions that day, logged. |
| **Consumers lag**: additions reach consumers only on the next `@stable` release | Expected under Q15 A. |
| **Cost** | No new model calls; page processing uses the existing Claude account pool. |

## Rollout

- Each phase ships on merge, and each phase is inert until its dependencies exist.
- The kill switches are repo variables, `WEB_EGRESS_FETCH_ENABLED` and
  `WEB_EGRESS_AUTO_ALLOWLIST_ENABLED`, both defaulting to `true`. Setting either to
  `false` in this repo or any consumer turns the feature off there without a release.
- Consumers receive Phases 1–5 through the normal `@stable` sync. No consumer file is
  added, and the list files are read from the staged coding-workflows copy.
- Recommended first week: after Phase 5 merges, run one `workflow_dispatch` with the
  dry-run input set to `true` and read the `WEB_EGRESS_REVIEW` lines before the first
  live 06:00 run.

## References

- README "Isolated Codex agents" (README.md:2088)
- `agents.md` "Isolated Codex agents", Claude provider web search (agents.md:3772)
- `scripts/dependency_registry_proxy.py`, `scripts/codex_isolated_exec.sh`,
  `scripts/ai_engine.sh`, `scripts/claude_engine.py`,
  `scripts/write_opencode_config.sh`, `scripts/review_untrusted_sandbox.sh`
- `.github/workflows/workflow-log-analysis.yml` (`collect-logs`)
- https://code.claude.com/docs/en/data-usage (WebFetch preflight)
- https://openrouter.ai/docs/features/web-search (web plugin behaviour and pricing)
- https://opencode.ai/docs/websearch/ (OpenCode search providers)
- https://tranco-list.eu/ , https://publicsuffix.org/ , https://rdap.org/
