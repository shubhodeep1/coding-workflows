# A second GitHub request allowance for pipeline reads, through a read-only GitHub App

**Status: waiting for the owner's go. Do not start this plan before it.** The owner asked for the plan only (Q240 A, 2026-12-28).

> **Refresh (plan autopilot audit, 2026-12-31).** The build half of this plan
> has shipped (Refs #12405). The "waiting for the owner's go" line above now
> covers only the Rollout steps 2-6. Goals, scope and phases are unchanged.
> - **Phase 1 is done.** The broker route `POST /v1/github-read-token` lives in
>   `tools/claude-pool-broker/src/github_read_token.ts` and `src/index.ts`, with
>   tests in `test/github_read_token.test.ts` and `test/github_read_route.test.ts`.
>   `scripts/gh_app_read_token.sh` and `tests/test_gh_app_read_token.py` exist.
>   The App step and its latch are in `gh_read` (`scripts/gh_helpers.sh`) and in
>   `scripts/comprehensive_test_and_release_gh_api.sh`, and the `app` token kind
>   is in `scripts/gh_call_counter/gh` and `gh-call-counter-summary`. The
>   registry entry for `scripts/gh_app_read_token.sh` is in
>   `docs/scripts-pending-removal.md`.
> - **Phase 2 is done.** `GH_RETRY_READ_ROUTING_ENABLED` routing is in
>   `gh_retry` (`scripts/gh_helpers.sh`).
> - **Phase 3 is done.** All ten workflows in Files & Modules run
>   `gh_app_read_token.sh` fetch and cleanup steps. `README.md` documents both
>   switches in the Variables table and in "Read-only GitHub App token".
> - **Still open:** Rollout steps 2-6 (create the App, set the Worker secret,
>   deploy the broker, turn on the switches, which each need the owner's go)
>   and Goal 6, which can be measured only after 7 days with the switch on.
>   There is no code work left for an orchestrator project.

## Summary

The pipelines in all 8 repositories share one allowance of 5,000 GitHub requests an hour, and normal work now uses all of it. This plan gives pipeline **reads** their own allowance of at least 5,000 an hour through a read-only GitHub App. Writes stay on `GH_PAT`. Every switch is off until the owner turns it on.

## Context

- On 2026-12-28 the allowance ran out in four hours in a row (02:00Z to 05:00Z). Logged effects: a review gate stopped (run 52226649287, 04:47Z, `GH_API_RETRY outcome=gave_up kind=primary`), an implement run failed (52219061532, 03:44Z), the hourly environment check failed after waiting (52226326076), and a review run (52226574063, 05:53Z to 05:55Z) and a security audit (52234568105, 05:56Z) finished with refused reads.
- GitHub counts all personal tokens of one user together: 5,000 an hour. An App installation token has its own limit: 5,000 an hour, plus 50 for each repository above 20, at most 12,500. The job's `GITHUB_TOKEN` has 1,000 an hour per repository.
- No single job causes the problem. Sampled counts: a review run makes about 25 to 115 calls and there are about 40 an hour; one coding-workflows poller run makes about 150 to 265; the hourly environment check made 318 in its latest measured run. These counts include some job-token reads (issue #9887, PR #12356), so they are upper bounds for `GH_PAT`.
- Earlier work saved calls and moved some polling loops to the job token (#5504, #9887, #9888, #11106). `gh_read` in `scripts/gh_helpers.sh` already does "another token first, then `GH_PAT`", refuses writes and logs `GH_READ_FALLBACK`. This plan extends it.
- `tools/claude-pool-broker` already gives credentials only to trusted jobs: it checks the job's signed GitHub identity (OIDC), the calling repository, the workflow file and the workflow commit. Most callers already have `id-token: write`.

## Goals

1. With the feature on, reads that go through `gh_read` use the App's allowance first.
2. The App's private key exists in one place, the broker Worker. No repository holds it.
3. The App token cannot write anything.
4. A missing App, broker or token never fails a job. The read falls back to today's path.
5. The logs show, per job, how many calls each of the three tokens made.
6. After 7 days with the switch on in all repositories, no hour has a refused `GH_PAT` call caused by the primary limit.

## Non-goals

- Moving any write (comments, labels, merges, pushes, dispatches). A comment or label must keep coming from the owner's account, and a write made with another token can fail to start workflows.
- Replacing or removing `GH_PAT`, `GH_READ_TOKEN` or `GITHUB_TOKEN`.
- Using the runner launcher's existing App. It may administer repositories, so its key must not serve pipeline jobs.
- Caching or removing calls. That stays with #12355 and later work.

## Constraints

- §1: the key and tokens are secrets. Security comes before savings.
- §4, §6: new names only, with defaults; `GH_READ_TOKEN_ENABLED` and the current fallback order keep their meaning.
- §15: at most two extra requests per job, both to the broker, not to the GitHub REST allowance of `GH_PAT`.
- §24.D: setting the Worker secret needs the owner's go and a typed confirmation.
- §27: `.github/workflows/review_autofix.yml` is about 401,000 bytes; new step bodies go into `scripts/`.
- §33: no new job and no new workflow. Jobs per event stay the same.

### Automation summary (§18.E)

- **Scripts:** one new helper, `scripts/gh_app_read_token.sh`, called by workflow steps only. It extends the existing `gh_read` path.
- **Entry points:** existing jobs of the workflows named below, on their present triggers.
- **Supervisor:** none.
- **Database:** none.
- **Registry:** `docs/scripts-pending-removal.md` gets `scripts/gh_app_read_token.sh`, type `long-running`, removal trigger "permanent, review annually", with the check "no workflow references the script".

## Approach

### The App

- Name: chosen at creation. Owner: the account that owns the 8 repositories. Private, no webhook, no user sign-in.
- Repository permissions, all **read**: Metadata, Contents, Issues, Pull requests, Actions, Checks, Commit statuses. No other permission.
- Installed on the 8 pipeline repositories only.

### The broker route

- New route `POST /v1/github-read-token` in `tools/claude-pool-broker`. It reuses `verify` and `authorize`, with its own audience `coding-workflows-github-read` and its own list of allowed workflow files, so a Claude pool grant never implies a GitHub grant, or the reverse.
- The Worker signs a short App JWT and mints an installation token. It always sends an explicit `permissions` object with the read permissions above, and an explicit `repositories` list:
  - a consumer's job gets its own repository and coding-workflows;
  - a coding-workflows job gets coding-workflows only;
  - three coding-workflows files that read consumers today (`orchestrate_poll.yml`, `workflow-failure-heal-intake.yml`, `workflow-log-analysis.yml`) may ask for `scope=fleet`, which adds the registered consumers.
- It refuses to hand out a token when GitHub's answer lists any `write` permission. This catches an App that was given too much by mistake.
- Settings: Worker variables `GH_READ_APP_ID` and `GH_READ_APP_INSTALLATION_ID`, Worker secret `GH_READ_APP_PRIVATE_KEY`. GitHub issues PKCS#1 keys and WebCrypto needs PKCS#8, so the key is converted when it is set. With any of them missing the route answers 503 `github_read_not_configured`.
- Logs: `broker github_read_token repository=<repo> scope=<own|fleet> outcome=<granted|refused|error> reason=<code>`. Never a token, key or JWT.

### The job side

- `scripts/gh_app_read_token.sh fetch` gets the job's identity token, calls the broker, masks the answer and writes it to a 0600 file in a 0700 folder under `RUNNER_TEMP`, with its expiry. It always exits 0.
- Tokens live one hour and some jobs run longer. `gh_read` fetches a new one when fewer than 5 minutes are left, at most once every 5 minutes, under a lock.
- A job's token folder is never mounted into the isolated agent, reviewer or test containers. The new names join every list that already drops `GH_PAT` and `GH_READ_TOKEN` from a child environment. `cleanup` deletes the folder at the end of the job.
- Code must not assume a token length or format: GitHub is changing the format of installation tokens.

### Order of tokens in `gh_read`

App token, then job token (`GH_READ_TOKEN`), then `GH_PAT`.

- A 401 or a permission 403 on the App token turns it off for the rest of the job. A rate limit turns it off until its reset. A 404 or another error tries the next token for that call only.
- `gh_read` keeps refusing everything that is not a read. `gh api user`, repository variables and secrets, and GraphQL stay on `GH_PAT`.
- Fallback lines keep their format. A new key `token=app` tells which token failed.

### Switches (repository variables)

| Name | Default | Meaning |
| --- | --- | --- |
| `GH_APP_READ_ENABLED` | `false` | Jobs fetch the App token and `gh_read` uses it first |
| `GH_RETRY_READ_ROUTING_ENABLED` | `false` | `gh_retry` sends calls that are plainly reads through `gh_read` |

### Alternatives considered

- **Private key as a secret in all 8 repositories** (`actions/create-github-app-token`): simpler, but any workflow that can read secrets could then mint tokens for all repositories, and a key change touches 8 places.
- **Move more reads to `GITHUB_TOKEN`:** 1,000 an hour per repository is too small for coding-workflows, and it cannot read the private consumers.
- **A second user account:** its limit is separate, but it needs its own seat, sign-in and long-lived token.

## Phases & Merge Strategy

Three phases, one PR each. Each is safe to merge in any order because its switch is off and missing parts are skipped.

### Phase 1: issue the token

Broker route, `scripts/gh_app_read_token.sh`, the App step in `gh_read`, the call counter's third kind.
**Done when** tests pass, and with no App configured every job behaves as before. **Rollback:** revert the PR.

### Phase 2: route the reads

`gh_retry` classifies `gh api` GET calls and the read subcommands and sends them through `gh_read`, which today means job token, then `GH_PAT`. It needs nothing from Phase 1.
**Done when** the switch-off path is byte-for-byte today's command, shown by tests. **Rollback:** `GH_RETRY_READ_ROUTING_ENABLED=false` or revert.

### Phase 3: fetch the token in the busy jobs

A fetch step and a cleanup step in the poller, review, implement, plan, clarify, validate, security audit, issue status and heal-intake jobs. The step is skipped with a notice when the helper is absent on the script ref.
**Done when** each job has both steps and no job has a new permission beyond `id-token: write`. **Rollback:** `GH_APP_READ_ENABLED=false` or revert.

## Implementation Steps

### Phase 1

1. `tools/claude-pool-broker/src/github_read_token.ts` [new]: App JWT with WebCrypto, installation token request with explicit repositories and permissions, write-permission check, 5-second timeouts.
2. `tools/claude-pool-broker/src/index.ts`: route, audience, allowed-file list, `scope=fleet` rule. Do not change `/v1/pool` or `/v1/chatgpt`.
3. `tools/claude-pool-broker/wrangler.toml`: the two variables, empty, with a comment on the secret.
4. `scripts/gh_app_read_token.sh` [new]: `fetch`, `cleanup`. The broker address comes from `.github/ai/claude_engine.json`, as in `scripts/claude_pool_token.sh`.
5. `scripts/gh_helpers.sh`: token order, refresh, per-token latch. `scripts/comprehensive_test_and_release_gh_api.sh`: the same order in its twin.
6. `scripts/gh_call_counter/gh`, `scripts/gh_call_counter/gh-call-counter-summary` and their embedded copies in `scripts/gh_helpers.sh`: kind `app`, appended to `calls_by_token`. Update every reader of that field, including `scripts/collect_workflow_logs.py`.
7. Add the new names to each list that strips `GH_PAT` or `GH_READ_TOKEN` from child environments. Find them with `git grep`; a test pins the result.

### Phase 2

8. `scripts/gh_helpers.sh`: routing in `gh_retry`, using `_gh_read_args_are_read`. A call that names another token itself is left alone. The `gh_retry` waits and the core breaker must judge the token that was refused, so a used-up App or job token never opens the `GH_PAT` breaker.

### Phase 3

9. The workflow files listed below: fetch step after the trusted scripts are in place, cleanup step with `if: always()`.
10. Caller wrappers in `workflow-templates/` that lack `id-token: write` for these jobs.
11. `README.md`: the two switches. Agents and changelog fragments in each phase's PR.

## Files & Modules

- `tools/claude-pool-broker/src/github_read_token.ts` [new], `tools/claude-pool-broker/src/index.ts`, `tools/claude-pool-broker/wrangler.toml`, `tools/claude-pool-broker/test/github_read_token.test.ts` [new]
- `scripts/gh_app_read_token.sh` [new], `scripts/gh_helpers.sh`, `scripts/comprehensive_test_and_release_gh_api.sh`, `scripts/gh_call_counter/gh`, `scripts/gh_call_counter/gh-call-counter-summary`, `scripts/collect_workflow_logs.py`
- `.github/workflows/orchestrate_poll.yml`, `review_autofix.yml`, `implement.yml`, `plan.yml`, `clarify.yml`, `validate.yml`, `security-audit.yml`, `issue_pr_status.yml`, `workflow-failure-heal-intake.yml`, `workflow-log-analysis.yml`
- `workflow-templates/` wrappers of those workflows, only where the permission is missing
- `tests/test_gh_app_read_token.py` [new], `tests/test_gh_read.py`, `tests/test_gh_call_counter.py`, `tests/test_claude_pool_token.py`
- `README.md`, `docs/INVENTORY.md`, `docs/scripts-pending-removal.md`

## Tests

- **Broker (vitest):** refuses a wrong audience, repository, workflow file and untrusted commit; `scope=fleet` only for the three named files in coding-workflows; the request to GitHub always has both lists; an answer with a write permission is refused; no log line holds a token, key or JWT.
- **`gh_read`:** order of the three tokens; each failure kind; refresh near expiry; parallel callers fetch once; writes refused; nothing printed under `set -x`; plain behaviour with the switch off.
- **`gh_retry`:** table of read and write commands; switch off gives the same command and token as today; a rate limit on another token does not open the `GH_PAT` breaker.
- **Isolation:** a container and a stripped child environment contain neither the token nor its folder.
- **After activation:** `calls_by_token` in the poller and review jobs shows `app` calls, and the headers of a normal `GH_PAT` call show lower use at the same hour.

## Risks & Mitigations

- **The key leaks from the Worker.** It gives read access to the 8 repositories, private ones included, and no write access. Revoking the key in the App's settings ends it at once.
- **A job leaks its token.** It is read-only, limited to one or two repositories (except the three fleet jobs) and expires within an hour. Pull requests from forks get no identity token, so they never receive one.
- **The broker is down.** Reads fall back to today's tokens. The Claude pool route is a separate path in the same Worker; its tests must pass unchanged.
- **The App's allowance also runs out.** Reads fall back to the job token, then `GH_PAT`. The counters show it before it becomes a problem.
- **GitHub's secondary limits** (100 requests at once, 900 points a minute) apply to the App too. Existing retry waits already handle them.
- **Exact savings are not known yet.** ACCEPTED, pending 24 hours of `calls_by_token` data after PR #12356 is released.

## Rollout

1. Merge the three phases. Nothing changes.
2. With the owner's go, the App is created and installed in the owner's browser (GitHub offers no other way). A Claude session prepares every step.
3. With the owner's typed confirmation, a session sets the Worker secret and variables and deploys the broker from the default branch (§24.C and §24.D).
4. `GH_APP_READ_ENABLED=true` in coding-workflows. Watch for 24 hours: `GH_READ_FALLBACK` lines, refused calls, `calls_by_token`.
5. `GH_RETRY_READ_ROUTING_ENABLED=true` in coding-workflows. Watch for another 24 hours.
6. After the next stable release, both switches in the 7 consumers.

Undo at any point: set the switch to `false`. Each variable change needs the owner's go.

## References

- #12355, #12356, #11866, #11106, #9888, #9887, #5504
- `docs/completed/digitalocean-runners-for-consumer-pipelines-plan.md` (the launcher's App)
- [Rate limits for the REST API](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api)
- [Generating an installation access token](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app)
