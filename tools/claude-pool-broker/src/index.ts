/**
 * claude-pool-broker — hands the Claude account pool to trusted Actions jobs.
 *
 * docs/plans/replace-claude-sessions-with-cli-engine-plan.md, "Token broker".
 *
 * POST /v1/pool with `Authorization: Bearer <GitHub Actions OIDC token>`
 * (audience `coding-workflows-claude-pool`). The token must:
 *   - verify against GitHub's JWKS (RS256), with iss, aud, exp, nbf, and an
 *     iat at most 10 minutes old;
 *   - come from repository_owner `shubhodeep1`;
 *   - come from shubhodeep1/coding-workflows or a repository listed in its
 *     .github/ai/consumer_repos.json (fetched from main, cached 10 minutes,
 *     last good copy kept when a fetch fails);
 *   - name a job_workflow_ref under shubhodeep1/coding-workflows/.github/workflows/,
 *     i.e. a job of a coding-workflows reusable workflow, never a consumer's
 *     own workflow file;
 *   - name one of the exact workflow files in ALLOWED_WORKFLOW_FILES (the
 *     reusable workflows that use .github/actions/claude-pool-token), at
 *     refs/heads/main or at a 40-hex commit SHA that equals the signed
 *     job_workflow_sha and that GitHub's compare API reports as an ancestor
 *     of (or identical to) main or stable, or at refs/tags/stable (what a
 *     consumer's `uses: ...@stable` resolves to, since a tag wins over the
 *     branch of the same name) with a signed 40-hex job_workflow_sha that
 *     passes the same ancestry check. Tags can be moved, so the tag name
 *     alone never grants anything. For refs/tags/stable the signed SHA is
 *     peeled first (issue #11322): for an annotated tag it is the tag
 *     object's SHA, so GET git/tags/<sha> resolves it to the commit it points
 *     to; a 404 means it is already a commit (lightweight tag), a tag pointing
 *     to a non-commit is refused as workflow_sha_unverified, and a failed read
 *     as workflow_sha_unverifiable. The peeled commit must then pass the
 *     main/stable ancestry check. Any other ref, including a feature
 *     branch, another tag or refs/heads/stable given as a branch, is refused.
 *     A verification call that fails, times out or is rate limited is
 *     refused too (403 workflow_sha_unverifiable); nothing is granted on
 *     uncertainty (issue #6636). An unavailable compare against one branch
 *     no longer stops the check against the other; trust still needs a
 *     positive answer, and BROKER_SHA_CHECK_ALL_BRANCHES_ENABLED=false
 *     restores the old stop-at-first-unavailable behaviour (issue #10172).
 *   - or, for shubhodeep1/coding-workflows only, name refs/heads/promote-candidate
 *     (the branch its internal-*.yml wrappers call), with a signed 40-hex
 *     job_workflow_sha that passes the same main/stable ancestry check. The
 *     branch may be unprotected, so the ref alone never grants anything.
 *
 * Success: 200 `{"accounts":[{"name","token"}],"probe_model","gate"}`.
 * Refusal: 403 `{"error": <reason code>}`. Broker-side trouble (JWKS or
 * registry unreachable, pool secret missing): 503, which clients treat as
 * "Claude unavailable" and run codex (plan D1).
 *
 * The pool is the CLAUDE_POOL_TOKENS secret (a JSON array of {name, token}),
 * written only by claude-workers' key-sync workflow. Nothing here logs a
 * token or the OIDC JWT; log lines carry reason codes and the repository.
 *
 * ChatGPT account store (docs/plans/chatgpt-account-reviewer-trial-plan.md,
 * Phase 1): one ChatgptAccount Durable Object per account name, listed in the
 * "chatgpt-registry" instance of the same class.
 *   - POST /v1/chatgpt (the /v1/pool OIDC check, unchanged): the usable
 *     account with the lowest weekly usage, `{account, auth_json}` with
 *     tokens.refresh_token removed; 503 chatgpt_pool_empty when none.
 *   - GET /v1/chatgpt/status (same check): per-account metadata, no token.
 *   - GET / PUT /v1/chatgpt/refresh/<NAME> (writer OIDC token only: audience
 *     WRITER_AUDIENCE, CHATGPT_WRITER_REPOSITORY, CHATGPT_WRITER_WORKFLOW at
 *     refs/heads/main): the single writer, claude-workers'
 *     chatgpt-pool-refresh.yml, reads the full file and writes it back with a
 *     compare-and-swap on `generation`. The broker never refreshes a token.
 * Every refusal on these routes is 403 (400 for a malformed writer body, 404
 * for an unknown route or account), broker-side trouble is 503, never 500.
 * Log lines carry reason codes and account names only.
 *
 * Durable SHA cache (issue #9990): a SHA the GitHub compare API reported as
 * behind or identical to main or stable is also kept for
 * DURABLE_VERIFIED_SHA_TTL_MS in the WORKFLOW_SHA_CACHE_OBJECT instance of
 * the same Durable Object class (storage key "verified_shas", at most
 * VERIFIED_SHA_MAX entries), so it survives redeploys and new isolates.
 * Positive-only: untrusted and unavailable verdicts are never stored, and a
 * read failure is a miss that falls through to the API. Every compare call
 * logs `workflow_sha_compare` with its HTTP status and x-ratelimit-remaining.
 * Both caches are keyed by the signed job_workflow_sha (for refs/tags/stable
 * possibly a tag object SHA), so a cache hit also skips the git/tags peel.
 *
 * Read-only GitHub App token (issue #12445, Refs #12405,
 * docs/plans/github-app-read-allowance-plan.md Phase 1 steps 2-3):
 * POST /v1/github-read-token with `Authorization: Bearer <Actions OIDC JWT>`
 * whose audience is `coding-workflows-github-read` (GITHUB_READ_AUDIENCE; a
 * pool-audience token is refused, and this audience is refused on /v1/pool
 * and /v1/chatgpt). The token passes the same JWKS, owner, registry and
 * workflow-commit checks as /v1/pool, but the workflow file must be on
 * GITHUB_READ_WORKFLOW_FILES, a list kept separate from the pool list so a
 * Claude pool grant never implies a GitHub grant, and the reverse.
 * Optional JSON body `{"scope": "own" | "fleet"}`; an empty body or a missing
 * scope means "own". Repositories in the token:
 *   - own, consumer job: ["<consumer repo name>", "coding-workflows"];
 *   - own, coding-workflows job: ["coding-workflows"];
 *   - fleet: only coding-workflows jobs of GITHUB_READ_FLEET_WORKFLOW_FILES
 *     (orchestrate_poll.yml, workflow-failure-heal-intake.yml,
 *     workflow-log-analysis.yml); "coding-workflows" plus every registered
 *     shubhodeep1/* consumer from the cached consumer_repos.json, sorted.
 *     Any other caller asking for fleet gets 403 fleet_not_allowed.
 * Settings: Worker vars GH_READ_APP_ID and GH_READ_APP_INSTALLATION_ID, Worker
 * secret GH_READ_APP_PRIVATE_KEY (PKCS#8 PEM). The token is minted by
 * src/github_read_token.ts with explicit repositories and read-only
 * permissions; a GitHub answer granting anything but "read" is refused.
 * Response contract (read by the job-side helper):
 *   200 {"token": "<installation token>",
 *        "expires_at": "<ISO-8601 UTC, as GitHub returned it>",
 *        "repositories": ["<name>", ...]}
 *   400 {"error": "invalid_body" | "invalid_scope"}
 *   403 {"error": "<verify/authorize reason>" | "fleet_not_allowed"}
 *   405 {"error": "method_not_allowed"}
 *   503 {"error": "github_read_not_configured" | "github_read_write_permission"
 *        | "github_read_unavailable" | "registry_unavailable" | "jwks_unavailable"}
 * Clients treat any non-200 as "no App token" and fall back. The token's
 * format and length are not fixed. Exactly one log line per request:
 * `CLAUDE_POOL broker github_read_token repository=<repo|unknown>
 * scope=<own|fleet> outcome=<granted|refused|error> reason=<code>`; it never
 * holds a token, key or JWT. The body is read only after verify and authorize
 * pass, so `scope` stays `own` until it is parsed: a refusal before that, and
 * an invalid_body or invalid_scope refusal, logs `scope=own` whatever was sent.
 */

import { mintGithubReadToken, type GithubReadTokenResult } from "./github_read_token";

export interface Env {
	CLAUDE_POOL_TOKENS?: string;
	PROBE_MODEL?: string;
	GATE?: string;
	/** Optional read-only token for the GitHub compare calls; unauthenticated reads when unset. Never logged. */
	BROKER_GITHUB_READ_TOKEN?: string;
	/**
	 * Off switch for asking every ANCESTOR_BRANCHES branch after an unavailable
	 * compare (issue #10172). Unset, empty or `true` (any case) keeps it on;
	 * `false` (any case) restores the old stop-at-first-unavailable loop. A
	 * boolean `true`/`false` (wrangler.toml [vars]) is honoured silently. Any
	 * other value (an unrecognised string or another non-string type) also
	 * turns it off and logs a warning.
	 */
	BROKER_SHA_CHECK_ALL_BRANCHES_ENABLED?: string;
	/** ChatGPT usage gate in (0, 1]; DEFAULT_CHATGPT_GATE when unset or invalid. */
	CHATGPT_GATE?: string;
	/** The only repository whose workflow may write the ChatGPT store; an invalid value fails closed (503). */
	CHATGPT_WRITER_REPOSITORY?: string;
	/** The writer's workflow file name; an invalid value fails closed (503). */
	CHATGPT_WRITER_WORKFLOW?: string;
	/** Durable Object namespace of ChatgptAccount; missing means 503 chatgpt_store_unavailable. */
	CHATGPT_ACCOUNTS?: ChatgptNamespace;
	/** GitHub App ID for /v1/github-read-token; empty or invalid means 503 github_read_not_configured. */
	GH_READ_APP_ID?: string;
	/** GitHub App installation ID for /v1/github-read-token; empty or invalid means 503. */
	GH_READ_APP_INSTALLATION_ID?: string;
	/** Secret: the App's PKCS#8 PEM private key. Never logged; missing or PKCS#1 means 503. */
	GH_READ_APP_PRIVATE_KEY?: string;
}

/** The part of a Durable Object stub the broker uses. */
export interface ChatgptStub {
	fetch: (input: string, init?: RequestInit) => Promise<Response>;
}

/** The part of a Durable Object namespace the broker uses (no workers-types dependency). */
export interface ChatgptNamespace {
	idFromName: (name: string) => unknown;
	get: (id: unknown) => ChatgptStub;
}

/** The part of DurableObjectState that ChatgptAccount uses. */
export interface ChatgptStateLike {
	storage: {
		get: (key: string) => Promise<unknown>;
		put: (key: string, value: unknown) => Promise<void>;
	};
	blockConcurrencyWhile: <T>(callback: () => Promise<T>) => Promise<T>;
}

export interface Deps {
	fetch: (input: string, init?: RequestInit) => Promise<Response>;
	now: () => number;
	log: (line: string) => void;
}

export const ISSUER = "https://token.actions.githubusercontent.com";
export const JWKS_URL = `${ISSUER}/.well-known/jwks`;
export const AUDIENCE = "coding-workflows-claude-pool";
export const OWNER = "shubhodeep1";
export const SELF_REPO = "shubhodeep1/coding-workflows";
export const WORKFLOW_PREFIX = "shubhodeep1/coding-workflows/.github/workflows/";
export const REGISTRY_URL =
	"https://raw.githubusercontent.com/shubhodeep1/coding-workflows/main/.github/ai/consumer_repos.json";
export const MAX_TOKEN_AGE_SECONDS = 600;
export const CLOCK_SKEW_SECONDS = 60;
export const REGISTRY_TTL_MS = 10 * 60 * 1000;
export const JWKS_TTL_MS = 60 * 60 * 1000;
const JWKS_REFRESH_FLOOR_MS = 60 * 1000;
/**
 * Exact reusable workflow files that may receive the pool: the
 * .github/workflows/*.yml files that use .github/actions/claude-pool-token.
 * tests/test_claude_pool_token.py keeps this list equal to that set.
 */
export const ALLOWED_WORKFLOW_FILES: readonly string[] = Object.freeze([
	"alert-self-fix.yml",
	"alert-triage.yml",
	"check_failure_triage.yml",
	"clarify.yml",
	"claude-engine-smoke.yml",
	"cs_investigate.yml",
	"implement.yml",
	"issue_dedup_gate.yml",
	"issue_pr_status.yml",
	"memory_maintenance.yml",
	"orchestrate.yml",
	"orchestrate_clarify_respond.yml",
	"orchestrate_poll.yml",
	"plan.yml",
	"review_autofix.yml",
	"security-audit.yml",
	"test-and-mark-stable.yml",
	"tg_group_pool.yml",
	"unblock_judge.yml",
	"validate.yml",
	"validation-refresh.yml",
	"workflow-failure-heal-intake.yml",
	"workflow-log-analysis.yml",
]);
export const TRUSTED_BRANCH_REF = "refs/heads/main";
/** Route of the read-only GitHub App token (issue #12445). */
export const GITHUB_READ_ROUTE = "/v1/github-read-token";
/** OIDC audience of /v1/github-read-token; distinct from the pool's AUDIENCE. */
export const GITHUB_READ_AUDIENCE = "coding-workflows-github-read";
/**
 * Exact reusable workflow files that may receive a read-only GitHub App
 * token. Kept separate from the pool list above: a Claude pool grant never
 * implies a GitHub grant, and the reverse.
 */
export const GITHUB_READ_WORKFLOW_FILES: readonly string[] = Object.freeze([
	"clarify.yml",
	"implement.yml",
	"issue_pr_status.yml",
	"orchestrate_poll.yml",
	"plan.yml",
	"review_autofix.yml",
	"security-audit.yml",
	"validate.yml",
	"workflow-failure-heal-intake.yml",
	"workflow-log-analysis.yml",
]);
/** The only files whose coding-workflows jobs may ask for scope=fleet. */
export const GITHUB_READ_FLEET_WORKFLOW_FILES: readonly string[] = Object.freeze([
	"orchestrate_poll.yml",
	"workflow-failure-heal-intake.yml",
	"workflow-log-analysis.yml",
]);
export const GITHUB_READ_MAX_BODY_BYTES = 1024;
/**
 * The branch coding-workflows' internal-*.yml wrappers call
 * (docs/plans/pin-promote-cycle-to-candidate-plan.md, Phase 2). Accepted only
 * for SELF_REPO and only when the signed job_workflow_sha is an ancestor of
 * (or identical to) main or stable.
 */
export const CANDIDATE_BRANCH_REF = "refs/heads/promote-candidate";
/**
 * The tag a consumer's `uses: <workflow>@stable` resolves to (GitHub prefers
 * the tag over the `stable` branch). Accepted for any allowed repository, but
 * only when the signed job_workflow_sha is an ancestor of (or identical to)
 * main or stable: a tag can be moved, so the ref alone never grants anything.
 * refs/heads/stable stays refused. The signed SHA of an annotated tag is the
 * tag object's SHA, so it is peeled to its commit (git/tags) before the check.
 */
export const STABLE_TAG_REF = "refs/tags/stable";
/**
 * A SHA-pinned workflow is trusted when it is reachable from one of these
 * branches. Assumption: both are protected and never force-pushed; release
 * tags are cut on stable, so ancestry of stable covers "equals a release tag".
 */
export const ANCESTOR_BRANCHES: readonly string[] = Object.freeze(["main", "stable"]);
export const GITHUB_API = "https://api.github.com/repos/shubhodeep1/coding-workflows";
export const VERIFY_TIMEOUT_MS = 5000;
export const VERIFIED_SHA_TTL_MS = 6 * 60 * 60 * 1000;
export const VERIFIED_SHA_MAX = 256;
export const SHA_RE = /^[0-9a-f]{40}$/;
/**
 * Durable Object instance (class ChatgptAccount, namespace CHATGPT_ACCOUNTS)
 * that holds verified workflow SHAs. Lowercase with hyphens, so it never
 * equals a ChatGPT account name (^[A-Z0-9_]+$).
 */
export const WORKFLOW_SHA_CACHE_OBJECT = "workflow-sha-cache";
export const DURABLE_VERIFIED_SHA_TTL_MS = 7 * 24 * 60 * 60 * 1000;
/** Internal Durable Object path of the SHA cache; no public route forwards to it. */
export const WORKFLOW_SHA_CACHE_PATH = "/verified-shas";
const RATELIMIT_REMAINING_RE = /^[0-9]{1,6}$/;
/** Audience of the writer's OIDC token; reads keep AUDIENCE. */
export const WRITER_AUDIENCE = "coding-workflows-chatgpt-pool-writer";
export const DEFAULT_CHATGPT_WRITER_REPOSITORY = "shubhodeep1/claude-workers";
export const DEFAULT_CHATGPT_WRITER_WORKFLOW = "chatgpt-pool-refresh.yml";
export const DEFAULT_CHATGPT_GATE = 0.9;
/** An account whose auth.json was not written for this long drops out of /v1/chatgpt. */
export const CHATGPT_STALE_MS = 7 * 24 * 3600 * 1000;
export const CHATGPT_MAX_BODY_BYTES = 65536;
export const CHATGPT_MAX_ACCOUNTS = 32;
/** Lowercase, so it never equals an account name (^[A-Z0-9_]+$). */
export const CHATGPT_REGISTRY_OBJECT = "chatgpt-registry";
export const CHATGPT_OUTCOMES: readonly string[] = Object.freeze(["ok", "timeout", "auth_failed", "quota_exhausted", "run_failed"]);
const CHATGPT_WRITER_WORKFLOW_RE = /^[A-Za-z0-9_.-]{1,100}\.ya?ml$/;
const CHATGPT_CHECKED_AT_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|\+00:00)$/;
const SEED_SHA256_RE = /^[0-9a-f]{64}$/;
const CHATGPT_STORE_ORIGIN = "https://chatgpt-account.internal";
const DEFAULT_PROBE_MODEL = "claude-haiku-4-5-20251001";
const DEFAULT_GATE = 0.9;
const MAX_JWT_LENGTH = 8192;
const ACCOUNT_NAME_RE = /^[A-Z0-9_]{1,64}$/;
/** ChatGPT account names: the plan's wire contract `^[A-Z0-9_]+$`, no length cap (/v1/pool keeps ACCOUNT_NAME_RE). */
const CHATGPT_ACCOUNT_NAME_RE = /^[A-Z0-9_]+$/;
const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const MODEL_RE = /^[a-z0-9][a-z0-9.-]{0,79}$/;

interface Jwk {
	kid?: string;
	kty?: string;
	n?: string;
	e?: string;
	alg?: string;
	use?: string;
}

class Refusal extends Error
{
	constructor(
		public readonly status: number,
		public readonly reason: string,
	) {
		super(reason);
	}
}

function json(status: number, body: unknown): Response
{
	return new Response(JSON.stringify(body), {
		status,
		headers: { "content-type": "application/json", "cache-control": "no-store" },
	});
}

function base64UrlDecode(segment: string): Uint8Array
{
	if (!/^[A-Za-z0-9_-]*$/.test(segment)) {
		throw new Refusal(403, "malformed_token");
	}
	const padded = segment.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((segment.length + 3) % 4);
	let binary: string;
	try {
		binary = atob(padded);
	} catch {
		throw new Refusal(403, "malformed_token");
	}
	const bytes = new Uint8Array(binary.length);
	for (let i = 0; i < binary.length; i++) {
		bytes[i] = binary.charCodeAt(i);
	}
	return bytes;
}

function decodeJsonSegment(segment: string): Record<string, unknown>
{
	try {
		const value = JSON.parse(new TextDecoder().decode(base64UrlDecode(segment)));
		if (value && typeof value === "object" && !Array.isArray(value)) {
			return value as Record<string, unknown>;
		}
	} catch (error) {
		if (error instanceof Refusal) {
			throw error;
		}
	}
	throw new Refusal(403, "malformed_token");
}

function isNumber(value: unknown): value is number
{
	return typeof value === "number" && Number.isFinite(value);
}

/** Parse the CLAUDE_POOL_TOKENS secret; invalid entries are dropped, duplicates keep the first. */
export function parsePool(raw: string | undefined): { name: string; token: string }[]
{
	if (!raw) {
		return [];
	}
	let value: unknown;
	try {
		value = JSON.parse(raw);
	} catch {
		return [];
	}
	if (!Array.isArray(value)) {
		return [];
	}
	const seen = new Set<string>();
	const accounts: { name: string; token: string }[] = [];
	for (const entry of value) {
		if (!entry || typeof entry !== "object") {
			continue;
		}
		const { name, token } = entry as { name?: unknown; token?: unknown };
		if (typeof name !== "string" || !ACCOUNT_NAME_RE.test(name) || seen.has(name)) {
			continue;
		}
		if (typeof token !== "string" || token.length === 0 || /\s/.test(token)) {
			continue;
		}
		seen.add(name);
		accounts.push({ name, token });
	}
	return accounts.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
}

/**
 * Split a job_workflow_ref into its workflow file and ref. Returns null unless
 * the ref has exactly one `@`, its path is WORKFLOW_PREFIX (case-insensitive)
 * followed by a single file name segment.
 */
export function parseWorkflowRef(value: unknown): { file: string; ref: string } | null
{
	if (typeof value !== "string") {
		return null;
	}
	const parts = value.split("@");
	if (parts.length !== 2) {
		return null;
	}
	const [path, ref] = parts;
	if (path.length <= WORKFLOW_PREFIX.length || path.slice(0, WORKFLOW_PREFIX.length).toLowerCase() !== WORKFLOW_PREFIX) {
		return null;
	}
	const file = path.slice(WORKFLOW_PREFIX.length);
	if (file.includes("/") || file.includes("\\")) {
		return null;
	}
	return { file, ref };
}

export const SELF_REPO_NAME = SELF_REPO.split("/")[1];

/**
 * Repository names (no owner) for a read-only GitHub App token. A
 * coding-workflows caller gets ["coding-workflows"]; a consumer gets its own
 * name (as signed) plus "coding-workflows". fleet adds every registry entry of
 * OWNER, owner stripped, sorted; entries of other owners are dropped because
 * the installation lives on the owner account. Duplicates are removed
 * case-insensitively, the first spelling kept.
 */
export function githubReadRepositoryNames(callerRepository: string, scope: "own" | "fleet", registry: Iterable<string>): string[]
{
	const names: string[] = [];
	const seen = new Set<string>();
	const add = (name: string): void => {
		const key = name.toLowerCase();
		if (name !== "" && !seen.has(key)) {
			seen.add(key);
			names.push(name);
		}
	};
	if (callerRepository.toLowerCase() !== SELF_REPO.toLowerCase()) {
		add(callerRepository.slice(callerRepository.indexOf("/") + 1));
	}
	add(SELF_REPO_NAME);
	if (scope === "fleet") {
		const ownerPrefix = `${OWNER}/`;
		const extra: string[] = [];
		for (const entry of registry) {
			if (typeof entry === "string" && entry.toLowerCase().startsWith(ownerPrefix)) {
				extra.push(entry.slice(ownerPrefix.length));
			}
		}
		extra.sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
		for (const name of extra) {
			add(name);
		}
	}
	return names;
}

export type ChatgptOutcome = "ok" | "timeout" | "auth_failed" | "quota_exhausted" | "run_failed";
type ChatgptReset = number | string | null;

export interface ChatgptUsage {
	five_hour: number | null;
	weekly: number | null;
	resets: { five_hour: ChatgptReset; weekly: ChatgptReset };
}

/** One account's stored record (Durable Object key "record"). */
export interface ChatgptRecord {
	auth_json: Record<string, unknown>;
	seed_sha256: string;
	generation: number;
	last_refresh: string | null;
	last_outcome: ChatgptOutcome;
	forced_refresh: boolean;
	checked_at: string;
	usage: ChatgptUsage;
}

interface ChatgptWindow {
	used_percent: number | null;
	reset: ChatgptReset;
}

/** A validated PUT /v1/chatgpt/refresh/<NAME> body. */
export interface ChatgptWrite {
	seed_sha256: string;
	base_generation: number;
	reseed: boolean;
	outcome: ChatgptOutcome;
	forced_refresh: boolean;
	usage: { primary: ChatgptWindow | null; secondary: ChatgptWindow | null };
	checked_at: string;
	auth_json: Record<string, unknown> | null;
}

export interface ChatgptWriteResult {
	status: number;
	body: Record<string, unknown>;
	record?: ChatgptRecord;
}

function isPlainObject(value: unknown): value is Record<string, unknown>
{
	return !!value && typeof value === "object" && !Array.isArray(value);
}

function invalidBody(): never
{
	throw new Refusal(400, "invalid_body");
}

function parseReset(value: unknown): ChatgptReset
{
	if (value === undefined || value === null) {
		return null;
	}
	if (isNumber(value)) {
		return value;
	}
	if (typeof value === "string" && value.length <= 64) {
		return value;
	}
	return invalidBody();
}

function parseWindow(value: unknown): ChatgptWindow | null
{
	if (value === undefined || value === null) {
		return null;
	}
	if (!isPlainObject(value)) {
		return invalidBody();
	}
	let usedPercent: number | null = null;
	if (value.used_percent !== undefined && value.used_percent !== null) {
		if (!isNumber(value.used_percent) || value.used_percent < 0) {
			return invalidBody();
		}
		// Assumption: a reading above 100 is an exhausted window, not a reason
		// to drop the write (dropping it would lose a rotated auth.json).
		usedPercent = Math.min(value.used_percent, 100);
	}
	if (value.window_minutes !== undefined && value.window_minutes !== null && !isNumber(value.window_minutes)) {
		return invalidBody();
	}
	const resetsAt = parseReset(value.resets_at);
	const resetsIn = parseReset(value.resets_in_seconds);
	return { used_percent: usedPercent, reset: resetsAt ?? resetsIn };
}

/** Validate a writer PUT body (plan Phase 1 wire contract); throws 400 invalid_body. */
export function parseChatgptWrite(raw: unknown): ChatgptWrite
{
	if (!isPlainObject(raw)) {
		return invalidBody();
	}
	const { seed_sha256, base_generation, reseed, outcome, forced_refresh, usage, checked_at, auth_json } = raw;
	if (typeof seed_sha256 !== "string" || !SEED_SHA256_RE.test(seed_sha256)) {
		return invalidBody();
	}
	if (typeof base_generation !== "number" || !Number.isSafeInteger(base_generation) || base_generation < 0) {
		return invalidBody();
	}
	if (typeof reseed !== "boolean" || typeof forced_refresh !== "boolean") {
		return invalidBody();
	}
	if (typeof outcome !== "string" || !CHATGPT_OUTCOMES.includes(outcome)) {
		return invalidBody();
	}
	if (usage !== null && usage !== undefined && !isPlainObject(usage)) {
		return invalidBody();
	}
	const usageObject = isPlainObject(usage) ? usage : {};
	if (typeof checked_at !== "string" || checked_at.length > 40 || !CHATGPT_CHECKED_AT_RE.test(checked_at)) {
		return invalidBody();
	}
	let authJson: Record<string, unknown> | null = null;
	if (auth_json !== undefined && auth_json !== null) {
		if (!isPlainObject(auth_json) || !isPlainObject(auth_json.tokens)) {
			return invalidBody();
		}
		authJson = auth_json;
	}
	if (reseed && authJson === null) {
		return invalidBody();
	}
	return {
		seed_sha256,
		base_generation,
		reseed,
		outcome: outcome as ChatgptOutcome,
		forced_refresh,
		usage: { primary: parseWindow(usageObject.primary), secondary: parseWindow(usageObject.secondary) },
		checked_at,
		auth_json: authJson,
	};
}

/**
 * The compare-and-swap of one writer PUT. A reseed replaces the record and its
 * seed_sha256 but still checks base_generation (0 for a new account); any
 * other write needs an existing record and keeps its seed_sha256 and, when
 * auth_json is absent, the stored file. last_refresh is the broker's clock at
 * the last write that stored an auth_json.
 */
export function applyChatgptWrite(stored: ChatgptRecord | null, write: ChatgptWrite, nowIso: string): ChatgptWriteResult
{
	if (!stored && !write.reseed) {
		return { status: 404, body: { error: "not_seeded" } };
	}
	const current = stored ? stored.generation : 0;
	if (write.base_generation !== current) {
		return { status: 409, body: { error: "generation_conflict" } };
	}
	// A window the write does not report keeps its stored reading, so a run
	// that timed out cannot clear a known value at or above the gate. A reseed
	// replaces the record, so it never inherits the previous login's usage.
	const prior = !write.reseed && stored && isPlainObject(stored.usage) ? stored.usage : null;
	const primary = write.usage.primary?.used_percent == null ? null : write.usage.primary;
	const secondary = write.usage.secondary?.used_percent == null ? null : write.usage.secondary;
	const priorFive: unknown = prior ? prior.five_hour : null;
	const priorWeekly: unknown = prior ? prior.weekly : null;
	const priorResets = prior && isPlainObject(prior.resets) ? prior.resets : null;
	const priorReset = (value: unknown): ChatgptReset => (isNumber(value) || typeof value === "string" ? value : null);
	const usage: ChatgptUsage = {
		five_hour: primary ? (primary.used_percent as number) / 100 : isNumber(priorFive) ? priorFive : null,
		weekly: secondary ? (secondary.used_percent as number) / 100 : isNumber(priorWeekly) ? priorWeekly : null,
		resets: {
			five_hour: primary ? primary.reset : priorReset(priorResets?.five_hour),
			weekly: secondary ? secondary.reset : priorReset(priorResets?.weekly),
		},
	};
	const generation = current + 1;
	let record: ChatgptRecord;
	if (write.reseed || !stored) {
		record = {
			auth_json: write.auth_json as Record<string, unknown>,
			seed_sha256: write.seed_sha256,
			generation,
			last_refresh: nowIso,
			last_outcome: write.outcome,
			forced_refresh: write.forced_refresh,
			checked_at: write.checked_at,
			usage,
		};
	} else {
		record = {
			auth_json: write.auth_json ?? stored.auth_json,
			seed_sha256: stored.seed_sha256,
			generation,
			last_refresh: write.auth_json ? nowIso : stored.last_refresh,
			last_outcome: write.outcome,
			forced_refresh: write.forced_refresh,
			checked_at: write.checked_at,
			usage,
		};
	}
	return { status: 200, body: { generation }, record };
}

/**
 * Why an account cannot serve /v1/chatgpt, or null when it can: not_seeded,
 * auth_rejected (last outcome auth_failed), quota_exhausted, stale (no
 * auth.json written for CHATGPT_STALE_MS) or gated (a known window at or above
 * the gate).
 */
export function chatgptUsable(record: ChatgptRecord | null, gate: number, nowMs: number): string | null
{
	if (!record || !isPlainObject(record.auth_json)) {
		return "not_seeded";
	}
	if (record.last_outcome === "auth_failed") {
		return "auth_rejected";
	}
	if (record.last_outcome === "quota_exhausted") {
		return "quota_exhausted";
	}
	const refreshed = typeof record.last_refresh === "string" ? Date.parse(record.last_refresh) : Number.NaN;
	if (!Number.isFinite(refreshed) || nowMs - refreshed >= CHATGPT_STALE_MS) {
		return "stale";
	}
	const usage = record.usage;
	for (const value of [usage?.five_hour, usage?.weekly]) {
		if (isNumber(value) && value >= gate) {
			return "gated";
		}
	}
	return null;
}

/** A deep copy of auth_json without tokens.refresh_token. */
export function stripRefreshToken(authJson: Record<string, unknown>): Record<string, unknown>
{
	const copy = JSON.parse(JSON.stringify(authJson)) as Record<string, unknown>;
	if (isPlainObject(copy.tokens)) {
		delete copy.tokens.refresh_token;
	}
	return copy;
}

/** The stored verified-SHA map with only well-formed entries; any other shape is {}. */
function verifiedShaMap(stored: unknown): Record<string, number>
{
	const map: Record<string, number> = {};
	if (!isPlainObject(stored)) {
		return map;
	}
	for (const [sha, at] of Object.entries(stored)) {
		if (SHA_RE.test(sha) && isNumber(at)) {
			map[sha] = at;
		}
	}
	return map;
}

/**
 * One ChatGPT account (or, as the CHATGPT_REGISTRY_OBJECT instance, the list
 * of account names). A plain class with fetch(), so the vitest suite runs in
 * Node without cloudflare:workers. Reached only through the Worker's own
 * stub calls; its paths are not public routes. The WORKFLOW_SHA_CACHE_OBJECT
 * instance serves WORKFLOW_SHA_CACHE_PATH (the durable verified-SHA cache).
 */
export class ChatgptAccount
{
	constructor(
		private readonly state: ChatgptStateLike,
		_env?: unknown,
	) {}

	async fetch(request: Request): Promise<Response>
	{
		const url = new URL(request.url);
		const path = url.pathname;
		if (path === WORKFLOW_SHA_CACHE_PATH) {
			if (request.method === "GET") {
				const sha = url.searchParams.get("sha");
				if (typeof sha !== "string" || !SHA_RE.test(sha)) {
					return json(400, { error: "invalid_body" });
				}
				const map = verifiedShaMap(await this.state.storage.get("verified_shas"));
				return json(200, { verified_at: Object.prototype.hasOwnProperty.call(map, sha) ? map[sha] : null });
			}
			if (request.method === "POST") {
				let sha: unknown;
				let now: unknown;
				try {
					const body = (await request.json()) as { sha?: unknown; now?: unknown };
					sha = body.sha;
					now = body.now;
				} catch {
					return json(400, { error: "invalid_body" });
				}
				if (typeof sha !== "string" || !SHA_RE.test(sha) || !isNumber(now)) {
					return json(400, { error: "invalid_body" });
				}
				const verifiedSha = sha;
				const verifiedAt = now;
				return this.state.blockConcurrencyWhile(async () => {
					const map = verifiedShaMap(await this.state.storage.get("verified_shas"));
					map[verifiedSha] = verifiedAt;
					for (const [key, at] of Object.entries(map)) {
						if (verifiedAt - at >= DURABLE_VERIFIED_SHA_TTL_MS) {
							delete map[key];
						}
					}
					let keys = Object.keys(map);
					while (keys.length > VERIFIED_SHA_MAX) {
						let oldest = keys[0];
						for (const key of keys) {
							if (map[key] < map[oldest]) {
								oldest = key;
							}
						}
						delete map[oldest];
						keys = Object.keys(map);
					}
					await this.state.storage.put("verified_shas", map);
					return json(200, {});
				});
			}
			return json(405, { error: "method_not_allowed" });
		}
		if (path === "/record") {
			if (request.method === "GET") {
				const stored = await this.state.storage.get("record");
				return isPlainObject(stored) ? json(200, stored) : json(404, { error: "not_seeded" });
			}
			if (request.method === "PUT") {
				let write: ChatgptWrite;
				let now: unknown;
				try {
					const body = (await request.json()) as { write?: unknown; now?: unknown };
					write = parseChatgptWrite(body.write);
					now = body.now;
				} catch {
					return json(400, { error: "invalid_body" });
				}
				if (typeof now !== "string") {
					return json(400, { error: "invalid_body" });
				}
				const result = await this.state.blockConcurrencyWhile(async () => {
					const stored = await this.state.storage.get("record");
					const outcome = applyChatgptWrite(isPlainObject(stored) ? (stored as unknown as ChatgptRecord) : null, write, now as string);
					if (outcome.status === 200 && outcome.record) {
						await this.state.storage.put("record", outcome.record);
					}
					return outcome;
				});
				return json(result.status, result.body);
			}
			return json(405, { error: "method_not_allowed" });
		}
		if (path === "/names") {
			if (request.method === "GET") {
				const names = await this.state.storage.get("names");
				return json(200, { names: Array.isArray(names) ? names : [] });
			}
			if (request.method === "POST") {
				let name: unknown;
				try {
					name = ((await request.json()) as { name?: unknown }).name;
				} catch {
					return json(400, { error: "invalid_body" });
				}
				if (typeof name !== "string" || !CHATGPT_ACCOUNT_NAME_RE.test(name)) {
					return json(400, { error: "invalid_body" });
				}
				return this.state.blockConcurrencyWhile(async () => {
					const stored = await this.state.storage.get("names");
					const names = Array.isArray(stored) ? (stored as string[]).slice() : [];
					if (names.includes(name as string)) {
						return json(200, { names });
					}
					if (names.length >= CHATGPT_MAX_ACCOUNTS) {
						return json(507, { error: "chatgpt_registry_full" });
					}
					names.push(name as string);
					names.sort();
					await this.state.storage.put("names", names);
					return json(200, { names });
				});
			}
			return json(405, { error: "method_not_allowed" });
		}
		return json(404, { error: "not_found" });
	}
}

/**
 * Whether verifyTrustedSha asks every ANCESTOR_BRANCHES branch after an
 * unavailable compare. Unset (undefined/null), empty or `true` (any case,
 * string or boolean): on. `false` (any case, string or boolean): off,
 * silently. Anything else, including other non-string values such as a
 * number from wrangler.toml [vars]: off, with one fixed-shape warning that
 * never echoes the raw value.
 */
export function shaCheckAllBranchesEnabled(raw: unknown, log: (line: string) => void): boolean
{
	if (raw === undefined || raw === null) {
		return true;
	}
	if (typeof raw === "boolean") {
		return raw;
	}
	if (typeof raw !== "string") {
		log("CLAUDE_POOL broker workflow_sha_check_all_branches flag=invalid fallback=off");
		return false;
	}
	const value = raw.trim().toLowerCase();
	if (value === "" || value === "true") {
		return true;
	}
	if (value === "false") {
		return false;
	}
	log("CLAUDE_POOL broker workflow_sha_check_all_branches flag=invalid fallback=off");
	return false;
}

/** The bearer JWT of a request; 403 missing_token otherwise. */
function bearerToken(request: Request): string
{
	const authorization = request.headers.get("authorization") || "";
	const match = /^Bearer[ \t]+([A-Za-z0-9_.-]+)$/i.exec(authorization);
	if (!match) {
		throw new Refusal(403, "missing_token");
	}
	return match[1];
}

type ShaVerdict = "trusted" | "untrusted" | "unavailable";

export function createHandler(deps: Deps)
{
	let jwks: { keys: Jwk[]; fetchedAt: number } | null = null;
	let registry: { repos: Set<string>; fetchedAt: number } | null = null;
	// Positive-only cache: an ancestor of a protected branch stays one.
	const verifiedShas = new Map<string, number>();

	/** Headers of every GitHub read call (compare and git/tags); the read token is optional. */
	function githubReadHeaders(env: Env): Record<string, string>
	{
		const headers: Record<string, string> = {
			accept: "application/vnd.github+json",
			"x-github-api-version": "2022-11-28",
			"user-agent": "claude-pool-broker",
		};
		const readToken = env.BROKER_GITHUB_READ_TOKEN;
		if (typeof readToken === "string" && readToken.trim() !== "") {
			headers.authorization = `Bearer ${readToken.trim()}`;
		}
		return headers;
	}

	/**
	 * Resolve a refs/tags/stable signed SHA to a commit (issue #11322). An
	 * annotated tag's job_workflow_sha is the tag object's SHA, which the
	 * compare API cannot place. 200 with a commit target: peeled; 404: the SHA
	 * is already a commit; 200 with another target type: not_commit; anything
	 * else (network error, timeout, rate limit, other status, unreadable body):
	 * unavailable, which refuses (fail closed, #6636). One log line per call,
	 * never the token, URL or body.
	 */
	async function peelStableTagSha(sha: string, env: Env): Promise<{ result: "peeled" | "commit" | "not_commit" | "unavailable"; commitSha: string | null }>
	{
		const logPeel = (result: string, http: string): void => {
			deps.log(`CLAUDE_POOL broker workflow_sha_peel sha=${sha.slice(0, 12)} result=${result} http=${http}`);
		};
		let response: Response;
		try {
			response = await deps.fetch(`${GITHUB_API}/git/tags/${sha}`, {
				headers: githubReadHeaders(env),
				signal: AbortSignal.timeout(VERIFY_TIMEOUT_MS),
			});
		} catch {
			logPeel("unavailable", "000");
			return { result: "unavailable", commitSha: null };
		}
		const http = /^[0-9]{3}$/.test(String(response.status)) ? String(response.status) : "000";
		if (response.status === 404) {
			logPeel("commit", http);
			return { result: "commit", commitSha: sha };
		}
		if (response.status !== 200) {
			logPeel("unavailable", http);
			return { result: "unavailable", commitSha: null };
		}
		let body: unknown;
		try {
			body = await response.json();
		} catch {
			logPeel("unavailable", http);
			return { result: "unavailable", commitSha: null };
		}
		const target = isPlainObject(body) && isPlainObject(body.object) ? body.object : null;
		if (!target || typeof target.type !== "string") {
			logPeel("unavailable", http);
			return { result: "unavailable", commitSha: null };
		}
		if (target.type !== "commit") {
			logPeel("not_commit", http);
			return { result: "not_commit", commitSha: null };
		}
		if (typeof target.sha !== "string" || !SHA_RE.test(target.sha)) {
			logPeel("unavailable", http);
			return { result: "unavailable", commitSha: null };
		}
		logPeel("peeled", http);
		return { result: "peeled", commitSha: target.sha };
	}

	async function compareStatus(branch: string, sha: string, env: Env): Promise<"yes" | "no" | "unavailable">
	{
		const headers = githubReadHeaders(env);
		// One line per compare call; never the token, URL or body (issue #9990).
		const logCompare = (http: string, remaining: string, cause: string): void => {
			deps.log(`CLAUDE_POOL broker workflow_sha_compare branch=${branch} sha=${sha.slice(0, 12)} http=${http} ratelimit_remaining=${remaining} cause=${cause}`);
		};
		let response: Response;
		try {
			// `heads/<branch>`, never the bare name: a `stable` tag exists next to
			// the `stable` branch, and a bare name that resolved to the tag would
			// compare a refs/tags/stable job's SHA with itself ("identical").
			response = await deps.fetch(`${GITHUB_API}/compare/heads/${branch}...${sha}?per_page=1`, {
				headers,
				signal: AbortSignal.timeout(VERIFY_TIMEOUT_MS),
			});
		} catch {
			logCompare("000", "unknown", "network");
			return "unavailable";
		}
		const http = String(response.status);
		let remaining = "unknown";
		try {
			const header = response.headers.get("x-ratelimit-remaining");
			if (typeof header === "string" && RATELIMIT_REMAINING_RE.test(header)) {
				remaining = header;
			}
		} catch {
			remaining = "unknown";
		}
		if (response.status === 404 || response.status === 422) {
			logCompare(http, remaining, "not_found");
			return "no";
		}
		if (response.status !== 200) {
			logCompare(http, remaining, "http_error");
			return "unavailable";
		}
		let body: unknown;
		try {
			body = await response.json();
		} catch {
			logCompare(http, remaining, "bad_json");
			return "unavailable";
		}
		const status = body && typeof body === "object" ? (body as { status?: unknown }).status : undefined;
		if (status === "behind" || status === "identical") {
			logCompare(http, remaining, "ok");
			return "yes";
		}
		if (status === "ahead" || status === "diverged") {
			logCompare(http, remaining, "ok");
			return "no";
		}
		logCompare(http, remaining, "unexpected_status");
		return "unavailable";
	}

	function shaCacheStub(env: Env): ChatgptStub | null
	{
		const namespace = env.CHATGPT_ACCOUNTS;
		if (!namespace || typeof namespace.idFromName !== "function" || typeof namespace.get !== "function") {
			return null;
		}
		return namespace.get(namespace.idFromName(WORKFLOW_SHA_CACHE_OBJECT));
	}

	/**
	 * When the durable cache last verified `sha`, or null: no binding (silent),
	 * a missing, stale or future entry (silent), or a read failure (logged).
	 * Never throws and never grants on its own; the caller treats null as a miss.
	 */
	async function durableShaVerifiedAt(env: Env, sha: string, now: number): Promise<number | null>
	{
		let verifiedAt: unknown;
		try {
			const stub = shaCacheStub(env);
			if (!stub) {
				return null;
			}
			const response = await stub.fetch(`${CHATGPT_STORE_ORIGIN}${WORKFLOW_SHA_CACHE_PATH}?sha=${sha}`, { method: "GET" });
			if (response.status !== 200) {
				throw new Error("status");
			}
			const body: unknown = await response.json();
			if (!isPlainObject(body)) {
				throw new Error("body");
			}
			verifiedAt = body.verified_at;
			if (verifiedAt !== null && !isNumber(verifiedAt)) {
				throw new Error("verified_at");
			}
		} catch {
			deps.log(`CLAUDE_POOL broker workflow_sha_cache_read sha=${sha.slice(0, 12)} result=failed`);
			return null;
		}
		if (!isNumber(verifiedAt)) {
			return null;
		}
		const age = now - verifiedAt;
		if (age < 0 || age >= DURABLE_VERIFIED_SHA_TTL_MS) {
			return null;
		}
		return verifiedAt;
	}

	/** Store an API-verified SHA in the durable cache; true only on a 200. Never throws. */
	async function durableShaRecord(env: Env, sha: string, now: number): Promise<boolean>
	{
		try {
			const stub = shaCacheStub(env);
			if (!stub) {
				return false;
			}
			const response = await stub.fetch(`${CHATGPT_STORE_ORIGIN}${WORKFLOW_SHA_CACHE_PATH}`, {
				method: "POST",
				body: JSON.stringify({ sha, now }),
				headers: { "content-type": "application/json" },
			});
			return response.status === 200;
		} catch {
			return false;
		}
	}

	/**
	 * `sha` is the signed job_workflow_sha and the key of both caches. With
	 * peelTag (refs/tags/stable only) a cache miss peels it to a commit before
	 * the ancestry check; the caches still store the signed SHA.
	 */
	async function verifyTrustedSha(sha: string, env: Env, peelTag: boolean = false): Promise<ShaVerdict>
	{
		const now = deps.now();
		const rememberVerifiedSha = (verified: string, at: number): void => {
			verifiedShas.set(verified, at);
			while (verifiedShas.size > VERIFIED_SHA_MAX) {
				const oldest = verifiedShas.keys().next().value;
				if (oldest === undefined) {
					break;
				}
				verifiedShas.delete(oldest);
			}
		};
		const cachedAt = verifiedShas.get(sha);
		if (cachedAt !== undefined) {
			if (now - cachedAt < VERIFIED_SHA_TTL_MS) {
				deps.log(`CLAUDE_POOL broker workflow_sha_check sha=${sha.slice(0, 12)} result=trusted source=cache`);
				return "trusted";
			}
			verifiedShas.delete(sha);
		}
		// Durable cache (issue #9990): survives redeploys; a hit makes no GitHub call.
		const durableAt = await durableShaVerifiedAt(env, sha, now);
		if (durableAt !== null) {
			// The memory entry must expire no later than the durable one, so the
			// total trust window stays within DURABLE_VERIFIED_SHA_TTL_MS.
			rememberVerifiedSha(sha, Math.min(now, durableAt + DURABLE_VERIFIED_SHA_TTL_MS - VERIFIED_SHA_TTL_MS));
			deps.log(`CLAUDE_POOL broker workflow_sha_check sha=${sha.slice(0, 12)} result=trusted source=durable`);
			return "trusted";
		}
		let verdict: ShaVerdict = "untrusted";
		let compareSha: string | null = sha;
		if (peelTag) {
			const peel = await peelStableTagSha(sha, env);
			if (peel.result === "unavailable") {
				verdict = "unavailable";
				compareSha = null;
			} else if (peel.result === "not_commit" || peel.commitSha === null) {
				verdict = "untrusted";
				compareSha = null;
			} else {
				compareSha = peel.commitSha;
			}
		}
		if (compareSha === null) {
			// The peel decided the verdict; no compare call.
		} else if (shaCheckAllBranchesEnabled(env.BROKER_SHA_CHECK_ALL_BRANCHES_ENABLED, deps.log)) {
			// Issue #10172: an unavailable compare moves on to the next branch;
			// only a "yes" (HTTP 200 behind/identical) grants trust.
			let sawUnavailable = false;
			for (const branch of ANCESTOR_BRANCHES) {
				const result = await compareStatus(branch, compareSha, env);
				if (result === "yes") {
					verdict = "trusted";
					break;
				}
				if (result === "unavailable") {
					sawUnavailable = true;
				}
			}
			if (verdict !== "trusted" && sawUnavailable) {
				verdict = "unavailable";
			}
		} else {
			for (const branch of ANCESTOR_BRANCHES) {
				const result = await compareStatus(branch, compareSha, env);
				if (result === "unavailable") {
					verdict = "unavailable";
					break;
				}
				if (result === "yes") {
					verdict = "trusted";
					break;
				}
			}
		}
		if (verdict === "trusted") {
			rememberVerifiedSha(sha, now);
			// Positive-only: only an API `trusted` verdict is written; a failed
			// write is logged and never changes the verdict.
			if (env.CHATGPT_ACCOUNTS && !(await durableShaRecord(env, sha, now))) {
				deps.log(`CLAUDE_POOL broker workflow_sha_cache_write sha=${sha.slice(0, 12)} result=failed`);
			}
		}
		deps.log(`CLAUDE_POOL broker workflow_sha_check sha=${sha.slice(0, 12)} result=${verdict} source=api`);
		return verdict;
	}

	async function loadJwks(force: boolean): Promise<Jwk[]>
	{
		const now = deps.now();
		if (jwks && !force && now - jwks.fetchedAt < JWKS_TTL_MS) {
			return jwks.keys;
		}
		if (jwks && force && now - jwks.fetchedAt < JWKS_REFRESH_FLOOR_MS) {
			return jwks.keys;
		}
		try {
			const response = await deps.fetch(JWKS_URL, { headers: { accept: "application/json" } });
			if (!response.ok) {
				throw new Error(`status ${response.status}`);
			}
			const body = (await response.json()) as { keys?: unknown };
			if (!Array.isArray(body.keys)) {
				throw new Error("no keys");
			}
			jwks = { keys: body.keys as Jwk[], fetchedAt: now };
			return jwks.keys;
		} catch {
			if (jwks) {
				return jwks.keys;
			}
			throw new Refusal(503, "jwks_unavailable");
		}
	}

	async function loadRegistry(): Promise<Set<string>>
	{
		const now = deps.now();
		if (registry && now - registry.fetchedAt < REGISTRY_TTL_MS) {
			return registry.repos;
		}
		try {
			const response = await deps.fetch(REGISTRY_URL, { headers: { accept: "application/json" } });
			if (!response.ok) {
				throw new Error(`status ${response.status}`);
			}
			const body: unknown = await response.json();
			if (!Array.isArray(body) || !body.every((item) => typeof item === "string")) {
				throw new Error("registry is not a list of repositories");
			}
			const repos = new Set<string>([SELF_REPO.toLowerCase()]);
			for (const item of body as string[]) {
				if (REPO_RE.test(item)) {
					repos.add(item.toLowerCase());
				}
			}
			registry = { repos, fetchedAt: now };
			return repos;
		} catch {
			if (registry) {
				deps.log("CLAUDE_POOL broker registry_fetch_failed using=last_good");
				return registry.repos;
			}
			throw new Refusal(503, "registry_unavailable");
		}
	}

	async function verify(jwt: string, audienceRequired: string = AUDIENCE): Promise<Record<string, unknown>>
	{
		if (jwt.length > MAX_JWT_LENGTH) {
			throw new Refusal(403, "malformed_token");
		}
		const parts = jwt.split(".");
		if (parts.length !== 3) {
			throw new Refusal(403, "malformed_token");
		}
		const header = decodeJsonSegment(parts[0]);
		const claims = decodeJsonSegment(parts[1]);
		const signature = base64UrlDecode(parts[2]);
		if (header.alg !== "RS256" || typeof header.kid !== "string") {
			throw new Refusal(403, "bad_algorithm");
		}
		let key = (await loadJwks(false)).find((candidate) => candidate.kid === header.kid);
		if (!key) {
			key = (await loadJwks(true)).find((candidate) => candidate.kid === header.kid);
		}
		if (!key || key.kty !== "RSA" || typeof key.n !== "string" || typeof key.e !== "string") {
			throw new Refusal(403, "unknown_key");
		}
		let valid = false;
		try {
			const cryptoKey = await crypto.subtle.importKey(
				"jwk",
				{ kty: "RSA", n: key.n, e: key.e, alg: "RS256", ext: true },
				{ name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
				false,
				["verify"],
			);
			valid = await crypto.subtle.verify(
				"RSASSA-PKCS1-v1_5",
				cryptoKey,
				signature,
				new TextEncoder().encode(`${parts[0]}.${parts[1]}`),
			);
		} catch {
			valid = false;
		}
		if (!valid) {
			throw new Refusal(403, "bad_signature");
		}
		const now = Math.floor(deps.now() / 1000);
		if (claims.iss !== ISSUER) {
			throw new Refusal(403, "bad_issuer");
		}
		const audience = claims.aud;
		if (!(audience === audienceRequired || (Array.isArray(audience) && audience.includes(audienceRequired)))) {
			throw new Refusal(403, "bad_audience");
		}
		if (!isNumber(claims.exp) || claims.exp <= now - CLOCK_SKEW_SECONDS) {
			throw new Refusal(403, "expired");
		}
		if (claims.nbf !== undefined && (!isNumber(claims.nbf) || claims.nbf > now + CLOCK_SKEW_SECONDS)) {
			throw new Refusal(403, "not_yet_valid");
		}
		if (!isNumber(claims.iat) || claims.iat > now + CLOCK_SKEW_SECONDS) {
			throw new Refusal(403, "not_yet_valid");
		}
		if (now - claims.iat > MAX_TOKEN_AGE_SECONDS) {
			throw new Refusal(403, "too_old");
		}
		return claims;
	}

	async function authorize(claims: Record<string, unknown>, env: Env, allowedFiles: readonly string[] = ALLOWED_WORKFLOW_FILES): Promise<string>
	{
		if (typeof claims.repository_owner !== "string" || claims.repository_owner.toLowerCase() !== OWNER) {
			throw new Refusal(403, "wrong_owner");
		}
		const repository = claims.repository;
		if (typeof repository !== "string" || !REPO_RE.test(repository)) {
			throw new Refusal(403, "repo_not_allowed");
		}
		if (!repository.toLowerCase().startsWith(`${OWNER}/`)) {
			throw new Refusal(403, "wrong_owner");
		}
		if (repository.toLowerCase() !== SELF_REPO.toLowerCase()) {
			const repos = await loadRegistry();
			if (!repos.has(repository.toLowerCase())) {
				throw new Refusal(403, "repo_not_allowed");
			}
		}
		const workflow = parseWorkflowRef(claims.job_workflow_ref);
		if (!workflow) {
			throw new Refusal(403, "wrong_workflow");
		}
		if (!allowedFiles.includes(workflow.file)) {
			throw new Refusal(403, "workflow_not_allowed");
		}
		if (workflow.ref === TRUSTED_BRANCH_REF) {
			return repository;
		}
		if (workflow.ref === STABLE_TAG_REF || (workflow.ref === CANDIDATE_BRANCH_REF && repository.toLowerCase() === SELF_REPO.toLowerCase())) {
			const signedSha = claims.job_workflow_sha;
			if (typeof signedSha !== "string" || !SHA_RE.test(signedSha)) {
				throw new Refusal(403, "workflow_sha_mismatch");
			}
			// Only the stable tag is peeled (issue #11322); promote-candidate is a branch.
			const verdict = await verifyTrustedSha(signedSha, env, workflow.ref === STABLE_TAG_REF);
			if (verdict === "trusted") {
				return repository;
			}
			throw new Refusal(403, verdict === "untrusted" ? "workflow_sha_unverified" : "workflow_sha_unverifiable");
		}
		if (SHA_RE.test(workflow.ref)) {
			const signedSha = claims.job_workflow_sha;
			if (typeof signedSha !== "string" || signedSha !== workflow.ref) {
				throw new Refusal(403, "workflow_sha_mismatch");
			}
			const verdict = await verifyTrustedSha(workflow.ref, env);
			if (verdict === "trusted") {
				return repository;
			}
			throw new Refusal(403, verdict === "untrusted" ? "workflow_sha_unverified" : "workflow_sha_unverifiable");
		}
		throw new Refusal(403, "workflow_ref_not_allowed");
	}

	function writerConfig(env: Env): { repository: string; workflow: string }
	{
		const repository = env.CHATGPT_WRITER_REPOSITORY ?? DEFAULT_CHATGPT_WRITER_REPOSITORY;
		const workflow = env.CHATGPT_WRITER_WORKFLOW ?? DEFAULT_CHATGPT_WRITER_WORKFLOW;
		if (typeof repository !== "string" || !REPO_RE.test(repository)) {
			throw new Refusal(503, "writer_config_invalid");
		}
		if (typeof workflow !== "string" || !CHATGPT_WRITER_WORKFLOW_RE.test(workflow)) {
			throw new Refusal(503, "writer_config_invalid");
		}
		return { repository, workflow };
	}

	function checkWriterWorkflowRef(value: unknown, config: { repository: string; workflow: string }): void
	{
		if (typeof value !== "string") {
			throw new Refusal(403, "workflow_not_allowed");
		}
		const parts = value.split("@");
		if (parts.length !== 2) {
			throw new Refusal(403, "workflow_not_allowed");
		}
		const [path, ref] = parts;
		const prefix = `${config.repository}/.github/workflows/`.toLowerCase();
		if (path.length <= prefix.length || path.slice(0, prefix.length).toLowerCase() !== prefix) {
			throw new Refusal(403, "workflow_not_allowed");
		}
		if (path.slice(prefix.length) !== config.workflow) {
			throw new Refusal(403, "workflow_not_allowed");
		}
		if (ref !== TRUSTED_BRANCH_REF) {
			throw new Refusal(403, "workflow_ref_not_allowed");
		}
	}

	/**
	 * The ChatGPT writer: CHATGPT_WRITER_REPOSITORY's CHATGPT_WRITER_WORKFLOW
	 * on refs/heads/main, as a top-level workflow (workflow_ref and
	 * job_workflow_ref both name it), so the token is never handed to a
	 * reusable workflow elsewhere. No registry fetch, no compare call.
	 */
	function authorizeWriter(claims: Record<string, unknown>, env: Env): string
	{
		const config = writerConfig(env);
		const repository = claims.repository;
		if (typeof repository !== "string" || repository.toLowerCase() !== config.repository.toLowerCase()) {
			throw new Refusal(403, "repo_not_allowed");
		}
		checkWriterWorkflowRef(claims.workflow_ref, config);
		checkWriterWorkflowRef(claims.job_workflow_ref, config);
		if (claims.ref !== TRUSTED_BRANCH_REF) {
			throw new Refusal(403, "workflow_ref_not_allowed");
		}
		return repository;
	}

	function chatgptGate(env: Env): number
	{
		const gate = Number(env.CHATGPT_GATE ?? DEFAULT_CHATGPT_GATE);
		return Number.isFinite(gate) && gate > 0 && gate <= 1 ? gate : DEFAULT_CHATGPT_GATE;
	}

	async function storeCall(env: Env, objectName: string, method: string, path: string, body?: unknown): Promise<{ status: number; body: Record<string, unknown> }>
	{
		const namespace = env.CHATGPT_ACCOUNTS;
		if (!namespace || typeof namespace.idFromName !== "function" || typeof namespace.get !== "function") {
			throw new Refusal(503, "chatgpt_store_unavailable");
		}
		let response: Response;
		try {
			const stub = namespace.get(namespace.idFromName(objectName));
			const init: RequestInit = { method };
			if (body !== undefined) {
				init.body = JSON.stringify(body);
				init.headers = { "content-type": "application/json" };
			}
			response = await stub.fetch(`${CHATGPT_STORE_ORIGIN}${path}`, init);
		} catch {
			throw new Refusal(503, "chatgpt_store_unavailable");
		}
		let parsed: unknown;
		try {
			parsed = await response.json();
		} catch {
			throw new Refusal(503, "chatgpt_store_unavailable");
		}
		if (!isPlainObject(parsed)) {
			throw new Refusal(503, "chatgpt_store_unavailable");
		}
		return { status: response.status, body: parsed };
	}

	async function loadChatgptAccounts(env: Env): Promise<{ name: string; record: ChatgptRecord | null }[]>
	{
		const listed = await storeCall(env, CHATGPT_REGISTRY_OBJECT, "GET", "/names");
		const names = listed.body.names;
		if (listed.status !== 200 || !Array.isArray(names)) {
			throw new Refusal(503, "chatgpt_store_unavailable");
		}
		const valid = [...new Set(names.filter((name): name is string => typeof name === "string" && CHATGPT_ACCOUNT_NAME_RE.test(name)))].sort();
		return Promise.all(
			valid.map(async (name) => {
				const stored = await storeCall(env, name, "GET", "/record");
				if (stored.status === 404) {
					return { name, record: null };
				}
				if (stored.status !== 200) {
					throw new Refusal(503, "chatgpt_store_unavailable");
				}
				return { name, record: stored.body as unknown as ChatgptRecord };
			}),
		);
	}

	function statusUsage(record: ChatgptRecord | null): ChatgptUsage
	{
		const usage = record && isPlainObject(record.usage) ? record.usage : null;
		const resets = usage && isPlainObject(usage.resets) ? usage.resets : null;
		const reset = (value: unknown): ChatgptReset => (isNumber(value) || typeof value === "string" ? value : null);
		return {
			five_hour: usage && isNumber(usage.five_hour) ? usage.five_hour : null,
			weekly: usage && isNumber(usage.weekly) ? usage.weekly : null,
			resets: { five_hour: reset(resets?.five_hour), weekly: reset(resets?.weekly) },
		};
	}

	async function readBody(request: Request): Promise<unknown>
	{
		const declared = Number(request.headers.get("content-length") ?? "0");
		if (Number.isFinite(declared) && declared > CHATGPT_MAX_BODY_BYTES) {
			throw new Refusal(400, "invalid_body");
		}
		let text: string;
		try {
			text = await request.text();
		} catch {
			throw new Refusal(400, "invalid_body");
		}
		if (new TextEncoder().encode(text).length > CHATGPT_MAX_BODY_BYTES) {
			throw new Refusal(400, "invalid_body");
		}
		try {
			return JSON.parse(text);
		} catch {
			throw new Refusal(400, "invalid_body");
		}
	}

	async function handleChatgpt(request: Request, env: Env, url: URL): Promise<Response>
	{
		const path = url.pathname;
		let route: "read" | "status" | "writer";
		let writerName = "";
		if (path === "/v1/chatgpt") {
			route = "read";
			if (request.method !== "POST") {
				return json(405, { error: "method_not_allowed" });
			}
		} else if (path === "/v1/chatgpt/status") {
			route = "status";
			if (request.method !== "GET") {
				return json(405, { error: "method_not_allowed" });
			}
		} else if (path.startsWith("/v1/chatgpt/refresh/")) {
			route = "writer";
			writerName = path.slice("/v1/chatgpt/refresh/".length);
			if (request.method !== "GET" && request.method !== "PUT") {
				return json(405, { error: "method_not_allowed" });
			}
		} else {
			return json(404, { error: "not_found" });
		}
		try {
			const jwt = bearerToken(request);
			if (route === "writer") {
				authorizeWriter(await verify(jwt, WRITER_AUDIENCE), env);
				if (!CHATGPT_ACCOUNT_NAME_RE.test(writerName)) {
					throw new Refusal(404, "not_found");
				}
				if (request.method === "GET") {
					const stored = await storeCall(env, writerName, "GET", "/record");
					if (stored.status === 404) {
						deps.log(`CHATGPT_POOL broker refresh_read account=${writerName} result=not_seeded`);
						return json(404, { error: "not_seeded" });
					}
					const record = stored.body as unknown as ChatgptRecord;
					if (stored.status !== 200 || !isPlainObject(record.auth_json) || !Number.isSafeInteger(record.generation) || typeof record.seed_sha256 !== "string") {
						throw new Refusal(503, "chatgpt_store_unavailable");
					}
					deps.log(`CHATGPT_POOL broker refresh_read account=${writerName} result=found generation=${record.generation}`);
					return json(200, { auth_json: record.auth_json, generation: record.generation, seed_sha256: record.seed_sha256 });
				}
				// The account object re-validates the raw body itself.
				const rawWrite = await readBody(request);
				const write = parseChatgptWrite(rawWrite);
				if (write.reseed) {
					// Idempotent; a failed account write below leaves a listed but
					// unseeded name, which the read routes skip.
					const added = await storeCall(env, CHATGPT_REGISTRY_OBJECT, "POST", "/names", { name: writerName });
					if (added.status === 507) {
						throw new Refusal(503, "chatgpt_registry_full");
					}
					if (added.status !== 200) {
						throw new Refusal(503, "chatgpt_store_unavailable");
					}
				}
				const result = await storeCall(env, writerName, "PUT", "/record", { write: rawWrite, now: new Date(deps.now()).toISOString() });
				if (result.status === 200 && Number.isSafeInteger(result.body.generation)) {
					deps.log(`CHATGPT_POOL broker refresh account=${writerName} outcome=${write.outcome} generation=${result.body.generation} reseed=${write.reseed}`);
					return json(200, { generation: result.body.generation });
				}
				if (result.status === 404 || result.status === 409) {
					const reason = result.status === 404 ? "not_seeded" : "generation_conflict";
					deps.log(`CHATGPT_POOL broker refused route=writer reason=${reason} status=${result.status} account=${writerName}`);
					return json(result.status, { error: reason });
				}
				throw new Refusal(503, "chatgpt_store_unavailable");
			}
			const repository = await authorize(await verify(jwt), env);
			const gate = chatgptGate(env);
			const nowMs = deps.now();
			const accounts = await loadChatgptAccounts(env);
			if (route === "status") {
				deps.log(`CHATGPT_POOL broker status accounts=${accounts.length}`);
				return json(200, {
					accounts: accounts.map(({ name, record }) => {
						const reason = chatgptUsable(record, gate, nowMs);
						return {
							account: name,
							generation: record && Number.isSafeInteger(record.generation) ? record.generation : 0,
							last_refresh: record && typeof record.last_refresh === "string" ? record.last_refresh : null,
							last_outcome: record && typeof record.last_outcome === "string" ? record.last_outcome : null,
							usage: statusUsage(record),
							usable: reason === null,
							reason,
						};
					}),
					gate,
				});
			}
			const usable = accounts.filter(({ record }) => chatgptUsable(record, gate, nowMs) === null);
			usable.sort((a, b) => {
				const wa = isNumber(a.record?.usage?.weekly) ? (a.record?.usage?.weekly as number) : Number.POSITIVE_INFINITY;
				const wb = isNumber(b.record?.usage?.weekly) ? (b.record?.usage?.weekly as number) : Number.POSITIVE_INFINITY;
				if (wa !== wb) {
					return wa < wb ? -1 : 1;
				}
				return a.name < b.name ? -1 : a.name > b.name ? 1 : 0;
			});
			const chosen = usable[0];
			if (!chosen || !chosen.record) {
				throw new Refusal(503, "chatgpt_pool_empty");
			}
			deps.log(`CHATGPT_POOL broker granted repository=${repository} account=${chosen.name}`);
			return json(200, { account: chosen.name, auth_json: stripRefreshToken(chosen.record.auth_json) });
		} catch (error) {
			if (error instanceof Refusal) {
				deps.log(`CHATGPT_POOL broker refused route=${route} reason=${error.reason} status=${error.status}`);
				return json(error.status, { error: error.reason });
			}
			deps.log(`CHATGPT_POOL broker error route=${route} reason=internal`);
			return json(503, { error: "chatgpt_store_unavailable" });
		}
	}

	/** The scope of a /v1/github-read-token body; empty or no scope is "own". */
	async function readGithubReadScope(request: Request): Promise<"own" | "fleet">
	{
		const declared = Number(request.headers.get("content-length") ?? "0");
		if (Number.isFinite(declared) && declared > GITHUB_READ_MAX_BODY_BYTES) {
			throw new Refusal(400, "invalid_body");
		}
		// Read the stream with a running byte count, so a body without
		// Content-Length (chunked) is refused before it is buffered past the cap.
		let text = "";
		try {
			const reader = request.body?.getReader();
			const decoder = new TextDecoder();
			let total = 0;
			while (reader) {
				const chunk = await reader.read();
				if (chunk.done) {
					break;
				}
				total += chunk.value.byteLength;
				if (total > GITHUB_READ_MAX_BODY_BYTES) {
					await reader.cancel();
					throw new Refusal(400, "invalid_body");
				}
				text += decoder.decode(chunk.value, { stream: true });
			}
			text += decoder.decode();
		} catch {
			throw new Refusal(400, "invalid_body");
		}
		if (new TextEncoder().encode(text).length > GITHUB_READ_MAX_BODY_BYTES) {
			throw new Refusal(400, "invalid_body");
		}
		if (text.trim() === "") {
			return "own";
		}
		let parsed: unknown;
		try {
			parsed = JSON.parse(text);
		} catch {
			throw new Refusal(400, "invalid_body");
		}
		if (!isPlainObject(parsed)) {
			throw new Refusal(400, "invalid_body");
		}
		const scope = parsed.scope;
		if (scope === undefined || scope === "own") {
			return "own";
		}
		if (scope === "fleet") {
			return "fleet";
		}
		throw new Refusal(400, "invalid_scope");
	}

	function githubReadSetting(value: unknown): string
	{
		return typeof value === "string" || typeof value === "number" ? String(value).trim() : "";
	}

	/**
	 * POST /v1/github-read-token (issue #12445). Exactly one github_read_token
	 * log line per request, from the finally below; its fields are fixed codes
	 * and an authorize-validated repository, never a token, key or JWT.
	 */
	async function handleGithubRead(request: Request, env: Env): Promise<Response>
	{
		let repository = "unknown";
		let scope: "own" | "fleet" = "own";
		let outcome: "granted" | "refused" | "error" = "error";
		let reason = "internal";
		try {
			if (request.method !== "POST") {
				outcome = "refused";
				reason = "method_not_allowed";
				return json(405, { error: "method_not_allowed" });
			}
			const claims = await verify(bearerToken(request), GITHUB_READ_AUDIENCE);
			repository = await authorize(claims, env, GITHUB_READ_WORKFLOW_FILES);
			const workflow = parseWorkflowRef(claims.job_workflow_ref);
			if (!workflow) {
				throw new Refusal(403, "wrong_workflow");
			}
			scope = await readGithubReadScope(request);
			const selfCaller = repository.toLowerCase() === SELF_REPO.toLowerCase();
			if (scope === "fleet" && (!selfCaller || !GITHUB_READ_FLEET_WORKFLOW_FILES.includes(workflow.file))) {
				throw new Refusal(403, "fleet_not_allowed");
			}
			const registryRepos: Iterable<string> = scope === "fleet" ? await loadRegistry() : [];
			const names = githubReadRepositoryNames(repository, scope, registryRepos);
			const result: GithubReadTokenResult = await mintGithubReadToken(
				{
					appId: githubReadSetting(env.GH_READ_APP_ID),
					installationId: githubReadSetting(env.GH_READ_APP_INSTALLATION_ID),
					privateKeyPem: typeof env.GH_READ_APP_PRIVATE_KEY === "string" ? env.GH_READ_APP_PRIVATE_KEY : "",
				},
				names,
				{ fetch: deps.fetch, now: deps.now },
			);
			if (result.ok) {
				outcome = "granted";
				reason = "ok";
				return json(200, { token: result.token, expires_at: result.expires_at, repositories: names });
			}
			reason = result.reason;
			if (result.kind === "not_configured") {
				outcome = "error";
				return json(503, { error: "github_read_not_configured" });
			}
			if (result.kind === "refused") {
				outcome = "refused";
				return json(503, { error: "github_read_write_permission" });
			}
			outcome = "error";
			return json(503, { error: "github_read_unavailable" });
		} catch (error) {
			if (error instanceof Refusal) {
				outcome = error.status < 500 ? "refused" : "error";
				reason = error.reason;
				return json(error.status, { error: error.reason });
			}
			outcome = "error";
			reason = "internal";
			return json(503, { error: "github_read_unavailable" });
		} finally {
			deps.log(`CLAUDE_POOL broker github_read_token repository=${repository} scope=${scope} outcome=${outcome} reason=${reason}`);
		}
	}

	return async function handle(request: Request, env: Env): Promise<Response>
	{
		const url = new URL(request.url);
		if (url.pathname === GITHUB_READ_ROUTE) {
			return handleGithubRead(request, env);
		}
		if (url.pathname === "/v1/chatgpt" || url.pathname.startsWith("/v1/chatgpt/")) {
			return handleChatgpt(request, env, url);
		}
		if (url.pathname !== "/v1/pool") {
			return json(404, { error: "not_found" });
		}
		if (request.method !== "POST") {
			return json(405, { error: "method_not_allowed" });
		}
		let repository = "";
		try {
			repository = await authorize(await verify(bearerToken(request)), env);
			const accounts = parsePool(env.CLAUDE_POOL_TOKENS);
			if (accounts.length === 0) {
				throw new Refusal(503, "pool_empty");
			}
			const gate = Number(env.GATE ?? DEFAULT_GATE);
			const probeModel = env.PROBE_MODEL && MODEL_RE.test(env.PROBE_MODEL) ? env.PROBE_MODEL : DEFAULT_PROBE_MODEL;
			deps.log(`CLAUDE_POOL broker granted repository=${repository} accounts=${accounts.length}`);
			return json(200, {
				accounts,
				probe_model: probeModel,
				gate: Number.isFinite(gate) && gate > 0 && gate <= 1 ? gate : DEFAULT_GATE,
			});
		} catch (error) {
			if (error instanceof Refusal) {
				deps.log(`CLAUDE_POOL broker refused reason=${error.reason} status=${error.status} repository=${repository || "unknown"}`);
				return json(error.status, { error: error.reason });
			}
			deps.log("CLAUDE_POOL broker error reason=internal");
			return json(500, { error: "internal" });
		}
	};
}

const handler = createHandler({
	fetch: (input, init) => fetch(input, init),
	now: () => Date.now(),
	log: (line) => console.log(line),
});

export default {
	fetch(request: Request, env: Env): Promise<Response>
	{
		return handler(request, env);
	},
};
