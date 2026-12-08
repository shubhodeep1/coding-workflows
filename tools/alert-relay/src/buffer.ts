/**
 * AlertBuffer: the single Durable Object instance (name "inbox") that buffers
 * alert_inbox.v2 records and writes them to the private inbox repository
 * (docs/plans/telegram-alert-relay-private-inbox-plan.md, Phase 1; #10896).
 *
 * A plain class with fetch() and alarm(), like ChatgptAccount in
 * tools/claude-pool-broker, so the vitest suite runs in Node without
 * cloudflare:workers. It is reached only through the Worker's ALERT_BUFFER
 * binding stub; its path is not a public route.
 *
 * Storage layout (SQLite-backed):
 * - `rec:<epoch_ms zero-padded to 15>:<id>` -> {path, content, bytes}, one key
 *   per record, so every value stays far below the per-value limit and a record
 *   appended while a flush awaits GitHub is never overwritten.
 * - `buffered_bytes` -> running total of buffered content bytes.
 *
 * Flush (at most 4 GitHub calls per attempt): GET branch (commit SHA and its
 * tree SHA in one call; the ref endpoint does not return the tree, see plan
 * D3), POST git/trees with base_tree, POST git/commits, PATCH git/refs without
 * force. A 422 on the PATCH (not fast-forward) restarts from the GET, up to 3
 * retries. Paths are fixed per record, so a retried flush rewrites the same
 * files (idempotent). After a failure the records stay buffered, the alarm is
 * set again and the buffer is capped at MAX_BUFFER_BYTES (oldest dropped).
 *
 * Per-bot limits (#10943): `/append` counts captures per bot id per minute in
 * `rate:<bot_id>` -> {minute, count} and answers 429 past
 * CAPTURE_PER_BOT_PER_MIN (default 30) without storing the record. Each
 * buffered record keeps its bot id, and when one bot holds more than
 * BOT_QUOTA_BYTES (default 512 KiB) only that bot's oldest records are dropped,
 * so a flooding bot cannot evict another bot's alerts. The global
 * MAX_BUFFER_BYTES cap stays as a backstop.
 *
 * Log lines carry fixed tokens, bot ids and counts only: never a path, record
 * content, token or GitHub response body.
 */

export const GITHUB_API = "https://api.github.com";
export const DEFAULT_INBOX_REPO = "shubhodeep1/alert-inbox";
export const DEFAULT_INBOX_BRANCH = "main";
export const DEFAULT_FLUSH_SECONDS = 60;
export const FLUSH_BYTES = 200 * 1024;
export const MAX_BUFFER_BYTES = 2 * 1024 * 1024;
/**
 * Largest accepted record (JSON plus newline). The message is cut to 4,000
 * UTF-8 bytes, but JSON escaping can grow control characters to six bytes
 * each, so the cap leaves room for that worst case instead of 8 KiB.
 */
export const MAX_RECORD_BYTES = 32 * 1024;
export const MAX_FLUSH_RETRIES = 3;
export const GITHUB_TIMEOUT_MS = 15000;
export const RECORD_PREFIX = "rec:";
export const BUFFERED_BYTES_KEY = "buffered_bytes";
/** Epoch ms until which a failed flush backs off; the 200 KB trigger waits for it. */
export const FLUSH_BACKOFF_UNTIL_KEY = "flush_backoff_until";
export const APPEND_PATH = "/append";
export const DEFAULT_CAPTURE_PER_BOT_PER_MIN = 30;
export const DEFAULT_BOT_QUOTA_BYTES = 524288;
/** Per-bot minute counters; not under RECORD_PREFIX, so a flush never reads them. */
export const RATE_PREFIX = "rate:";
const RATE_WINDOW_MS = 60 * 1000;
/** Durable Object storage deletes at most 128 keys per call. */
const DELETE_CHUNK = 128;

const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const BRANCH_RE = /^[A-Za-z0-9._\/-]{1,200}$/;
const SHA_RE = /^[0-9a-f]{40}$/;
const ID_RE = /^[0-9a-f]{32}$/;
const BOT_ID_RE = /^[0-9]{1,20}$/;
const PATH_RE = /^inbox\/[0-9]{4}\/[0-9]{2}\/[0-9]{2}\/[0-9]{2}\/[0-9]{1,15}-[a-z0-9_.-]{1,100}-[a-z0-9_.-]{1,100}-[0-9a-f]{8}\.json$/;

/** The part of DurableObjectStorage that AlertBuffer uses. */
export interface AlertBufferStorageLike {
	get: (key: string) => Promise<unknown>;
	put: (key: string, value: unknown) => Promise<void>;
	delete: (keys: string[]) => Promise<unknown>;
	list: (options: { prefix: string; limit?: number }) => Promise<Map<string, unknown>>;
	setAlarm: (scheduledTime: number) => Promise<void>;
	getAlarm: () => Promise<number | null>;
}

/** The part of DurableObjectState that AlertBuffer uses. */
export interface AlertBufferStateLike {
	storage: AlertBufferStorageLike;
}

export interface AlertBufferEnv {
	/** Fine-grained token, contents read/write on INBOX_REPO only. Unset: nothing is written. Never logged. */
	INBOX_GITHUB_TOKEN?: string;
	INBOX_REPO?: string;
	INBOX_BRANCH?: string;
	FLUSH_SECONDS?: string;
	/** Captures accepted per bot id per minute; invalid values fall back to the default. */
	CAPTURE_PER_BOT_PER_MIN?: string;
	/** Buffered bytes one bot may hold; invalid values (or below MAX_RECORD_BYTES) fall back to the default. */
	BOT_QUOTA_BYTES?: string;
}

export interface AlertBufferDeps {
	fetch: (input: string, init?: RequestInit) => Promise<Response>;
	now: () => number;
	log: (line: string) => void;
}

interface BufferedRecord {
	path: string;
	content: string;
	bytes: number;
	/** The record's telegram_bot_id; "" for a record stored without one. */
	bot_id: string;
}

type FlushResult = { ok: true } | { ok: false; reason: string };

const encoder = new TextEncoder();

function isPlainObject(value: unknown): value is Record<string, unknown>
{
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asBufferedRecord(value: unknown): BufferedRecord | null
{
	if (!isPlainObject(value)) {
		return null;
	}
	const { path, content, bytes } = value;
	if (typeof path !== "string" || typeof content !== "string" || typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) {
		return null;
	}
	const botId = typeof value.bot_id === "string" && BOT_ID_RE.test(value.bot_id) ? value.bot_id : "";
	return { path, content, bytes, bot_id: botId };
}

function recordBytes(value: unknown): number
{
	const record = asBufferedRecord(value);
	return record ? record.bytes : 0;
}

/** FLUSH_SECONDS as a positive integer; DEFAULT_FLUSH_SECONDS when unset or invalid. */
export function flushSeconds(raw: unknown): number
{
	if (typeof raw === "string" && /^[0-9]{1,6}$/.test(raw.trim())) {
		const value = Number.parseInt(raw.trim(), 10);
		if (value > 0) {
			return value;
		}
	}
	return DEFAULT_FLUSH_SECONDS;
}

/** CAPTURE_PER_BOT_PER_MIN as a positive integer; DEFAULT_CAPTURE_PER_BOT_PER_MIN when unset or invalid. */
export function capturePerBotPerMin(raw: unknown): number
{
	if (typeof raw === "string" && /^[0-9]{1,6}$/.test(raw.trim())) {
		const value = Number.parseInt(raw.trim(), 10);
		if (value > 0) {
			return value;
		}
	}
	return DEFAULT_CAPTURE_PER_BOT_PER_MIN;
}

/**
 * BOT_QUOTA_BYTES as an integer of at least MAX_RECORD_BYTES (so a bot's own
 * quota never drops the record it just appended); DEFAULT_BOT_QUOTA_BYTES when
 * unset or invalid.
 */
export function botQuotaBytes(raw: unknown): number
{
	if (typeof raw === "string" && /^[0-9]{1,9}$/.test(raw.trim())) {
		const value = Number.parseInt(raw.trim(), 10);
		if (value >= MAX_RECORD_BYTES) {
			return value;
		}
	}
	return DEFAULT_BOT_QUOTA_BYTES;
}

/** Encode each path segment, keeping the separators (branch names may hold `/`). */
function encodeSegments(value: string): string
{
	return value.split("/").map((part) => encodeURIComponent(part)).join("/");
}

function json(status: number, body: unknown): Response
{
	return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

export class AlertBuffer
{
	private flushing = false;
	private readonly deps: AlertBufferDeps;

	constructor(
		private readonly state: AlertBufferStateLike,
		private readonly env: AlertBufferEnv = {},
		deps?: Partial<AlertBufferDeps>,
	)
	{
		this.deps = {
			fetch: deps?.fetch ?? ((input, init) => fetch(input, init)),
			now: deps?.now ?? (() => Date.now()),
			log: deps?.log ?? ((line) => console.log(line)),
		};
	}

	async fetch(request: Request): Promise<Response>
	{
		const url = new URL(request.url);
		if (request.method !== "POST" || url.pathname !== APPEND_PATH) {
			return json(404, { error: "not_found" });
		}
		let body: unknown;
		try {
			body = await request.json();
		} catch {
			return json(400, { error: "invalid_body" });
		}
		if (!isPlainObject(body) || !isPlainObject(body.record)) {
			return json(400, { error: "invalid_body" });
		}
		const { path, record } = body as { path: unknown; record: Record<string, unknown> };
		if (record.schema !== "alert_inbox.v2" || typeof record.id !== "string" || !ID_RE.test(record.id)) {
			return json(400, { error: "invalid_body" });
		}
		if (typeof path !== "string" || !PATH_RE.test(path)) {
			return json(400, { error: "invalid_body" });
		}
		const botId = record.telegram_bot_id;
		if (typeof botId !== "string" || !BOT_ID_RE.test(botId)) {
			return json(400, { error: "invalid_body" });
		}
		const content = `${JSON.stringify(record)}\n`;
		const bytes = encoder.encode(content).length;
		if (bytes > MAX_RECORD_BYTES) {
			return json(400, { error: "invalid_body" });
		}
		if (!(await this.checkRate(botId))) {
			return json(429, { error: "rate_limited" });
		}
		await this.append({ path, content, bytes, bot_id: botId }, record.id);
		return json(202, { ok: true });
	}

	async alarm(): Promise<void>
	{
		// Throws only when no replacement alarm could be set: the runtime
		// retries a throwing alarm with no backoff of ours, so other failures
		// are logged and the alarm is set again instead.
		try {
			await this.flush();
		} catch {
			this.deps.log("ALERT_RELAY flush outcome=failed records=0 reason=error");
			const retryAt = this.deps.now() + flushSeconds(this.env.FLUSH_SECONDS) * 1000;
			try {
				// The alarm first: a failed marker write must not leave the buffer unscheduled.
				await this.state.storage.setAlarm(retryAt);
			} catch {
				// No alarm is armed, so hand the retry to the runtime. Fixed text only.
				throw new Error("alert_relay_reschedule_failed");
			}
			try {
				await this.state.storage.put(FLUSH_BACKOFF_UNTIL_KEY, retryAt);
			} catch {
				// The marker only spaces out the 200 KB trigger; the alarm is set.
			}
		}
	}

	/**
	 * Count one capture for botId in the current fixed one-minute window.
	 * Returns false (and writes nothing) when the bot is already at its limit.
	 * The single instance serialises storage operations, like buffered_bytes.
	 */
	private async checkRate(botId: string): Promise<boolean>
	{
		const storage = this.state.storage;
		const key = `${RATE_PREFIX}${botId}`;
		const minute = Math.floor(this.deps.now() / RATE_WINDOW_MS);
		const stored = await storage.get(key);
		let count = 0;
		if (isPlainObject(stored) && stored.minute === minute && typeof stored.count === "number" && Number.isFinite(stored.count) && stored.count > 0) {
			count = stored.count;
		}
		if (count >= capturePerBotPerMin(this.env.CAPTURE_PER_BOT_PER_MIN)) {
			return false;
		}
		await storage.put(key, { minute, count: count + 1 });
		return true;
	}

	private async bufferedBytes(): Promise<number>
	{
		const value = await this.state.storage.get(BUFFERED_BYTES_KEY);
		return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : 0;
	}

	private async append(entry: BufferedRecord, id: string): Promise<void>
	{
		const storage = this.state.storage;
		const now = this.deps.now();
		const key = `${RECORD_PREFIX}${String(Math.max(0, Math.floor(now))).padStart(15, "0")}:${id}`;
		await storage.put(key, entry);
		const total = (await this.bufferedBytes()) + entry.bytes;
		await storage.put(BUFFERED_BYTES_KEY, total);
		await this.enforceBotQuota(entry.bot_id);
		await this.enforceCap();
		if (total >= FLUSH_BYTES) {
			// Flush at once through an immediate alarm, so this append (and the
			// sender's Telegram reply waiting on it) never waits on GitHub. An
			// alarm set while a flush runs fires after that flush ends. While the
			// backoff after a failed flush runs, the retry alarm it set is kept,
			// so a failing flush is not retried once per incoming alert.
			const backoffUntil = await storage.get(FLUSH_BACKOFF_UNTIL_KEY);
			if (typeof backoffUntil !== "number" || now >= backoffUntil) {
				await storage.setAlarm(now);
				return;
			}
			if ((await storage.getAlarm()) === null) {
				await storage.setAlarm(backoffUntil);
			}
			return;
		}
		if ((await storage.getAlarm()) === null) {
			await storage.setAlarm(now + flushSeconds(this.env.FLUSH_SECONDS) * 1000);
		}
	}

	/** Drop botId's oldest records while that bot holds more than BOT_QUOTA_BYTES; other bots' records are kept. */
	private async enforceBotQuota(botId: string): Promise<void>
	{
		if (botId === "") {
			return;
		}
		const quota = botQuotaBytes(this.env.BOT_QUOTA_BYTES);
		// A bot cannot be over its quota unless the whole buffer is. Above that
		// point every append lists the buffer; the cost is bounded by the 2 MB
		// MAX_BUFFER_BYTES cap and by CAPTURE_PER_BOT_PER_MIN per allow-listed bot.
		if ((await this.bufferedBytes()) <= quota) {
			return;
		}
		const storage = this.state.storage;
		const all = await storage.list({ prefix: RECORD_PREFIX });
		let total = 0;
		let botTotal = 0;
		for (const value of all.values()) {
			const record = asBufferedRecord(value);
			const bytes = record ? record.bytes : 0;
			total += bytes;
			if (record && record.bot_id === botId) {
				botTotal += bytes;
			}
		}
		const drop: string[] = [];
		for (const [key, value] of all) {
			if (botTotal <= quota) {
				break;
			}
			const record = asBufferedRecord(value);
			if (!record || record.bot_id !== botId) {
				continue;
			}
			drop.push(key);
			botTotal -= record.bytes;
			total -= record.bytes;
		}
		await this.deleteKeys(drop);
		await storage.put(BUFFERED_BYTES_KEY, Math.max(0, total));
		if (drop.length > 0) {
			this.deps.log(`ALERT_RELAY capture outcome=dropped reason=bot_quota bot_id=${botId} records=${drop.length}`);
		}
	}

	/** Drop the oldest records while the buffer is over MAX_BUFFER_BYTES; recomputes the total from storage. */
	private async enforceCap(): Promise<void>
	{
		const storage = this.state.storage;
		if ((await this.bufferedBytes()) <= MAX_BUFFER_BYTES) {
			return;
		}
		const all = await storage.list({ prefix: RECORD_PREFIX });
		let total = 0;
		for (const value of all.values()) {
			total += recordBytes(value);
		}
		const drop: string[] = [];
		for (const [key, value] of all) {
			if (total <= MAX_BUFFER_BYTES) {
				break;
			}
			drop.push(key);
			total -= recordBytes(value);
		}
		await this.deleteKeys(drop);
		await storage.put(BUFFERED_BYTES_KEY, Math.max(0, total));
		if (drop.length > 0) {
			this.deps.log(`ALERT_RELAY buffer outcome=dropped records=${drop.length} reason=over_cap`);
		}
	}

	private async deleteKeys(keys: string[]): Promise<void>
	{
		for (let start = 0; start < keys.length; start += DELETE_CHUNK) {
			await this.state.storage.delete(keys.slice(start, start + DELETE_CHUNK));
		}
	}

	async flush(): Promise<void>
	{
		if (this.flushing) {
			return;
		}
		this.flushing = true;
		try {
			await this.flushOnce();
		} finally {
			this.flushing = false;
		}
	}

	private async rescheduleFailed(): Promise<void>
	{
		// The alarm first, so a later storage failure cannot leave the records unscheduled.
		const retryAt = this.deps.now() + flushSeconds(this.env.FLUSH_SECONDS) * 1000;
		await this.state.storage.setAlarm(retryAt);
		try {
			await this.state.storage.put(FLUSH_BACKOFF_UNTIL_KEY, retryAt);
		} catch {
			// The marker only spaces out the 200 KB trigger; the alarm is set.
			// Swallowed so alarm() does not log a second, misleading failure.
		}
		await this.enforceCap();
	}

	private async flushOnce(): Promise<void>
	{
		const token = this.env.INBOX_GITHUB_TOKEN;
		if (typeof token !== "string" || token.trim() === "") {
			// No secret: write nothing and make no GitHub call.
			return;
		}
		const storage = this.state.storage;
		const snapshot: Array<[string, BufferedRecord]> = [];
		const invalid: string[] = [];
		for (const [key, value] of await storage.list({ prefix: RECORD_PREFIX })) {
			const record = asBufferedRecord(value);
			if (record && PATH_RE.test(record.path)) {
				snapshot.push([key, record]);
			} else {
				invalid.push(key);
			}
		}
		await this.deleteKeys(invalid);
		if (snapshot.length === 0) {
			return;
		}
		const count = snapshot.length;
		const repo = this.env.INBOX_REPO ?? DEFAULT_INBOX_REPO;
		const branch = this.env.INBOX_BRANCH ?? DEFAULT_INBOX_BRANCH;
		if (!REPO_RE.test(repo) || !BRANCH_RE.test(branch) || branch.split("/").some((part) => part === "" || part === "." || part === "..")) {
			this.deps.log(`ALERT_RELAY flush outcome=failed records=${count} reason=config_invalid`);
			await this.rescheduleFailed();
			return;
		}
		let result: FlushResult;
		try {
			result = await this.writeCommit(token.trim(), repo, branch, snapshot.map(([, record]) => record), count);
		} catch {
			// Never log the error message: it can carry URLs or response text.
			result = { ok: false, reason: "error" };
		}
		if (!result.ok) {
			this.deps.log(`ALERT_RELAY flush outcome=failed records=${count} reason=${result.reason}`);
			await this.rescheduleFailed();
			return;
		}
		await this.deleteKeys([...snapshot.map(([key]) => key), FLUSH_BACKOFF_UNTIL_KEY]);
		const remaining = await storage.list({ prefix: RECORD_PREFIX });
		let total = 0;
		for (const value of remaining.values()) {
			total += recordBytes(value);
		}
		await storage.put(BUFFERED_BYTES_KEY, total);
		this.deps.log(`ALERT_RELAY flush outcome=written records=${count}`);
		if (remaining.size > 0 && (await storage.getAlarm()) === null) {
			await storage.setAlarm(this.deps.now() + flushSeconds(this.env.FLUSH_SECONDS) * 1000);
		}
	}

	private async github(token: string, method: string, path: string, body?: unknown): Promise<Response>
	{
		const headers: Record<string, string> = {
			authorization: `Bearer ${token}`,
			accept: "application/vnd.github+json",
			"user-agent": "alert-relay",
			"x-github-api-version": "2022-11-28",
		};
		// redirect "manual": a 3xx fails as http_<status>, so the token is never
		// sent on to a redirect target.
		const init: RequestInit = { method, headers, redirect: "manual", signal: AbortSignal.timeout(GITHUB_TIMEOUT_MS) };
		if (body !== undefined) {
			headers["content-type"] = "application/json";
			init.body = JSON.stringify(body);
		}
		return this.deps.fetch(`${GITHUB_API}${path}`, init);
	}

	private async writeCommit(token: string, repo: string, branch: string, records: BufferedRecord[], count: number): Promise<FlushResult>
	{
		const repoPath = `/repos/${encodeSegments(repo)}`;
		const branchPath = encodeSegments(branch);
		for (let attempt = 0; attempt <= MAX_FLUSH_RETRIES; attempt++) {
			const head = await this.github(token, "GET", `${repoPath}/branches/${branchPath}`);
			if (!head.ok) {
				return { ok: false, reason: `http_${head.status}` };
			}
			const headBody = (await head.json()) as { commit?: { sha?: unknown; commit?: { tree?: { sha?: unknown } } } };
			const parentSha = headBody?.commit?.sha;
			const baseTree = headBody?.commit?.commit?.tree?.sha;
			if (typeof parentSha !== "string" || !SHA_RE.test(parentSha) || typeof baseTree !== "string" || !SHA_RE.test(baseTree)) {
				return { ok: false, reason: "invalid_response" };
			}
			const tree = await this.github(token, "POST", `${repoPath}/git/trees`, {
				base_tree: baseTree,
				tree: records.map((record) => ({ path: record.path, mode: "100644", type: "blob", content: record.content })),
			});
			if (!tree.ok) {
				return { ok: false, reason: `http_${tree.status}` };
			}
			const treeSha = ((await tree.json()) as { sha?: unknown })?.sha;
			if (typeof treeSha !== "string" || !SHA_RE.test(treeSha)) {
				return { ok: false, reason: "invalid_response" };
			}
			const commit = await this.github(token, "POST", `${repoPath}/git/commits`, {
				message: `alert-inbox: ${count} records`,
				tree: treeSha,
				parents: [parentSha],
			});
			if (!commit.ok) {
				return { ok: false, reason: `http_${commit.status}` };
			}
			const commitSha = ((await commit.json()) as { sha?: unknown })?.sha;
			if (typeof commitSha !== "string" || !SHA_RE.test(commitSha)) {
				return { ok: false, reason: "invalid_response" };
			}
			const update = await this.github(token, "PATCH", `${repoPath}/git/refs/heads/${branchPath}`, { sha: commitSha, force: false });
			if (update.ok) {
				return { ok: true };
			}
			if (update.status !== 422) {
				return { ok: false, reason: `http_${update.status}` };
			}
			// Only a branch-head conflict is retried; any other 422 (validation,
			// abuse limit) fails at once. The message is matched, never logged.
			let updateMessage: unknown = null;
			try {
				updateMessage = ((await update.json()) as { message?: unknown })?.message;
			} catch {
				updateMessage = null;
			}
			if (typeof updateMessage !== "string" || !/fast[ -]forward/i.test(updateMessage)) {
				return { ok: false, reason: "http_422" };
			}
			if (attempt < MAX_FLUSH_RETRIES) {
				this.deps.log(`ALERT_RELAY flush outcome=retry records=${count}`);
			}
		}
		return { ok: false, reason: "not_fast_forward" };
	}
}
