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
 * Telegram reader (#11431). The Worker's token-checked `/reader/*` routes
 * reach three more paths here:
 * - `/append` takes an optional `dedup_key` (sha256 hex of "<date>\n<text>")
 *   and stores `cap:<bot_id>:<key>` -> {path, content, rec_key, seen_by,
 *   expires_at}, plus the expiry index `capexp:<expires_at padded>:<bot_id>:<key>`.
 *   An existing live entry is kept (a repeated send keeps the first record).
 * - `POST /reader/capture` looks the key up: a `relay` entry is rewritten as
 *   `seen_by: "relay+reader"` at its stored path (in place while still
 *   buffered, else as a new buffered record) and answers `duplicate`; a
 *   `reader` or `relay+reader` entry answers `duplicate` with no write; no
 *   entry stores a `seen_by: "reader"` record and answers `reader_only`.
 *   Reader writes have their own per-bot limit (`reader_rate:<bot_id>`,
 *   READER_CAPTURE_PER_BOT_PER_MIN, default 120), so a backfill is not throttled
 *   by the relay's 30 per minute and relay captures are not affected by it.
 * - `GET|POST /reader/cursor` keeps the reader's last message id per bot in
 *   `reader_cursor:<bot_id>`; a POST only moves it forward.
 * alarm() prunes expired dedup entries (bounded) before each flush. None of
 * the new prefixes is listed by a flush.
 *
 * Skip records (#11335). `/append` also takes an `alert_inbox.skip.v1`
 * record at `skips/<YYYY>/<MM>/<DD>/<HH>/<epoch_ms>-<bot_id>-<id8>.json`: the
 * Worker writes one when its capture gate skips a message after the bot passed
 * the allow-list. The record must hold exactly the 8 skip keys, a listed
 * reason, and a path whose bot segment and id prefix match the record. A
 * `rate_limited` skip record uses its own allowance (`rate_skip:<bot_id>`, at
 * most one per bot per minute, not counted on `rate:`); every other skip
 * record counts on `rate:<bot_id>`. All of them are stored with their bot id,
 * so BOT_QUOTA_BYTES and MAX_BUFFER_BYTES apply, and a flush writes them like
 * alert records.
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
export const READER_CAPTURE_PATH = "/reader/capture";
export const READER_CURSOR_PATH = "/reader/cursor";
/** Dedup entries; not under RECORD_PREFIX or RATE_PREFIX, so a flush never reads them. */
export const CAP_PREFIX = "cap:";
/** Expiry index of the dedup entries, sorted by expiry (zero-padded epoch ms). */
export const CAP_EXPIRY_PREFIX = "capexp:";
export const READER_CURSOR_PREFIX = "reader_cursor:";
export const READER_RATE_PREFIX = "reader_rate:";
/** Per-bot minute marker for `rate_limited` skip records (#11335); not under RECORD_PREFIX. */
export const SKIP_RATE_PREFIX = "rate_skip:";
export const SKIP_RECORD_SCHEMA = "alert_inbox.skip.v1";
/** Skip reasons the Worker records (after the bot passed the allow-list). */
export const SKIP_RECORD_REASONS = [
	"chat_not_allowed",
	"source_missing",
	"source_invalid",
	"source_not_allowed",
	"registry_unavailable",
	"source_unregistered",
	"text_missing",
	"rate_limited",
] as const;
export const DEFAULT_READER_CAPTURE_PER_BOT_PER_MIN = 120;
export const DEFAULT_READER_DEDUP_RETENTION_HOURS = 72;
/** Above the reader's 60 h backfill clamp, so a backfilled message still finds the relay's entry. */
export const MIN_READER_DEDUP_RETENTION_HOURS = 61;
/** At most this many chunks of DELETE_CHUNK expiry-index keys are pruned per alarm. */
export const PRUNE_MAX_CHUNKS = 8;
export type SeenByValue = "relay" | "reader" | "relay+reader";
const DEDUP_KEY_RE = /^[0-9a-f]{64}$/;
const CAP_EXPIRY_KEY_RE = /^capexp:([0-9]{15}):([0-9]{1,20}):([0-9a-f]{64})$/;

const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const BRANCH_RE = /^[A-Za-z0-9._\/-]{1,200}$/;
const SHA_RE = /^[0-9a-f]{40}$/;
const ID_RE = /^[0-9a-f]{32}$/;
const BOT_ID_RE = /^[0-9]{1,20}$/;
const SKIP_PATH_RE = /^skips\/[0-9]{4}\/[0-9]{2}\/[0-9]{2}\/[0-9]{2}\/[0-9]{1,15}-([0-9]{1,20})-([0-9a-f]{8})\.json$/;
const SKIP_KEYS = ["captured_at", "id", "level", "reason", "schema", "source_repo", "telegram_bot_id", "telegram_message_id"];
const SKIP_LEVEL_RE = /^[A-Z]{1,8}$/;
const ISO_TIME_RE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$/;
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
	/** Reader captures accepted per bot id per minute; invalid values fall back to the default. */
	READER_CAPTURE_PER_BOT_PER_MIN?: string;
	/** Hours a dedup entry is kept; invalid values (or below MIN_READER_DEDUP_RETENTION_HOURS) fall back to the default. */
	READER_DEDUP_RETENTION_HOURS?: string;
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

/** READER_CAPTURE_PER_BOT_PER_MIN as a positive integer; DEFAULT_READER_CAPTURE_PER_BOT_PER_MIN when unset or invalid. */
export function readerCapturePerBotPerMin(raw: unknown): number
{
	if (typeof raw === "string" && /^[0-9]{1,6}$/.test(raw.trim())) {
		const value = Number.parseInt(raw.trim(), 10);
		if (value > 0) {
			return value;
		}
	}
	return DEFAULT_READER_CAPTURE_PER_BOT_PER_MIN;
}

/**
 * READER_DEDUP_RETENTION_HOURS as an integer of at least
 * MIN_READER_DEDUP_RETENTION_HOURS; DEFAULT_READER_DEDUP_RETENTION_HOURS when
 * unset or invalid.
 */
export function readerDedupRetentionHours(raw: unknown): number
{
	if (typeof raw === "string" && /^[0-9]{1,5}$/.test(raw.trim())) {
		const value = Number.parseInt(raw.trim(), 10);
		if (value >= MIN_READER_DEDUP_RETENTION_HOURS) {
			return value;
		}
	}
	return DEFAULT_READER_DEDUP_RETENTION_HOURS;
}

/** One dedup entry, `cap:<bot_id>:<dedup_key>`. */
export interface CapEntry {
	path: string;
	content: string;
	/** The `rec:` key the record was last buffered under (it may since have been flushed). */
	rec_key: string;
	seen_by: SeenByValue;
	expires_at: number;
}

function asCapEntry(value: unknown): CapEntry | null
{
	if (!isPlainObject(value)) {
		return null;
	}
	const { path, content, rec_key: recKey, seen_by: seenBy, expires_at: expiresAt } = value;
	if (typeof path !== "string" || typeof content !== "string" || typeof recKey !== "string" || typeof expiresAt !== "number" || !Number.isFinite(expiresAt)) {
		return null;
	}
	if (seenBy !== "relay" && seenBy !== "reader" && seenBy !== "relay+reader") {
		return null;
	}
	return { path, content, rec_key: recKey, seen_by: seenBy, expires_at: expiresAt };
}

interface ParsedAppend {
	path: string;
	record: Record<string, unknown>;
	botId: string;
	content: string;
	bytes: number;
	dedupKey: string | null;
	/** The reason of an alert_inbox.skip.v1 record; null for an alert record. */
	skipReason: string | null;
}

/** True for a path a flush may write: an alert record or a skip record. */
function isFlushPath(path: string): boolean
{
	return PATH_RE.test(path) || SKIP_PATH_RE.test(path);
}

/** Validate an alert_inbox.skip.v1 record and its path (#11335); null when invalid. */
function parseSkipAppend(path: unknown, record: Record<string, unknown>): ParsedAppend | null
{
	if (Object.keys(record).sort().join(",") !== SKIP_KEYS.join(",")) {
		return null;
	}
	const { id, captured_at: capturedAt, reason, telegram_bot_id: botId, telegram_message_id: messageId, level, source_repo: sourceRepo } = record;
	if (typeof id !== "string" || !ID_RE.test(id)) {
		return null;
	}
	if (typeof reason !== "string" || !(SKIP_RECORD_REASONS as readonly string[]).includes(reason)) {
		return null;
	}
	if (typeof botId !== "string" || !BOT_ID_RE.test(botId)) {
		return null;
	}
	if (messageId !== null && !(typeof messageId === "number" && Number.isSafeInteger(messageId))) {
		return null;
	}
	if (typeof level !== "string" || !SKIP_LEVEL_RE.test(level)) {
		return null;
	}
	if (typeof sourceRepo !== "string" || (sourceRepo !== "unlisted" && !REPO_RE.test(sourceRepo))) {
		return null;
	}
	if (typeof capturedAt !== "string" || !ISO_TIME_RE.test(capturedAt) || Number.isNaN(Date.parse(capturedAt))) {
		return null;
	}
	const match = typeof path === "string" ? SKIP_PATH_RE.exec(path) : null;
	if (match === null || match[1] !== botId || match[2] !== id.slice(0, 8)) {
		return null;
	}
	const content = `${JSON.stringify(record)}\n`;
	const bytes = encoder.encode(content).length;
	if (bytes > MAX_RECORD_BYTES) {
		return null;
	}
	return { path: path as string, record, botId, content, bytes, dedupKey: null, skipReason: reason };
}

/** Validate an `{path, record[, dedup_key]}` body; null when invalid. An invalid dedup_key is ignored (null). */
function parseAppendBody(body: unknown): ParsedAppend | null
{
	if (!isPlainObject(body) || !isPlainObject(body.record)) {
		return null;
	}
	const { path, record } = body as { path: unknown; record: Record<string, unknown> };
	if (record.schema === SKIP_RECORD_SCHEMA) {
		return parseSkipAppend(path, record);
	}
	if (record.schema !== "alert_inbox.v2" || typeof record.id !== "string" || !ID_RE.test(record.id)) {
		return null;
	}
	if (typeof path !== "string" || !PATH_RE.test(path)) {
		return null;
	}
	const botId = record.telegram_bot_id;
	if (typeof botId !== "string" || !BOT_ID_RE.test(botId)) {
		return null;
	}
	const content = `${JSON.stringify(record)}\n`;
	const bytes = encoder.encode(content).length;
	if (bytes > MAX_RECORD_BYTES) {
		return null;
	}
	const dedupKey = typeof body.dedup_key === "string" && DEDUP_KEY_RE.test(body.dedup_key) ? body.dedup_key : null;
	return { path, record, botId, content, bytes, dedupKey, skipReason: null };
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
		if (request.method === "POST" && url.pathname === APPEND_PATH) {
			return this.handleAppend(request);
		}
		if (request.method === "POST" && url.pathname === READER_CAPTURE_PATH) {
			return this.handleReaderCapture(request);
		}
		if ((request.method === "GET" || request.method === "POST") && url.pathname === READER_CURSOR_PATH) {
			return this.handleReaderCursor(request, url);
		}
		return json(404, { error: "not_found" });
	}

	private async handleAppend(request: Request): Promise<Response>
	{
		let body: unknown;
		try {
			body = await request.json();
		} catch {
			return json(400, { error: "invalid_body" });
		}
		const parsed = parseAppendBody(body);
		if (parsed === null) {
			return json(400, { error: "invalid_body" });
		}
		const { path, record, botId, content, bytes, dedupKey, skipReason } = parsed;
		// A rate_limited skip record has its own allowance of one per bot per
		// minute (#11335): the bot's `rate:` counter is already exhausted.
		const allowed = skipReason === "rate_limited"
			? await this.checkRate(botId, SKIP_RATE_PREFIX, 1)
			: await this.checkRate(botId);
		if (!allowed) {
			return json(429, { error: "rate_limited" });
		}
		const recKey = await this.append({ path, content, bytes, bot_id: botId }, record.id as string);
		if (dedupKey !== null && (await this.getCapEntry(botId, dedupKey)) === null) {
			await this.putCapEntry(botId, dedupKey, { path, content, rec_key: recKey, seen_by: "relay" });
		}
		return json(202, { ok: true });
	}

	private async handleReaderCapture(request: Request): Promise<Response>
	{
		let body: unknown;
		try {
			body = await request.json();
		} catch {
			return json(400, { error: "invalid_body" });
		}
		const parsed = parseAppendBody(body);
		if (parsed === null || parsed.dedupKey === null || parsed.record.seen_by !== "reader") {
			return json(400, { error: "invalid_body" });
		}
		const { path, record, botId, content, bytes, dedupKey } = parsed;
		const existing = await this.getCapEntry(botId, dedupKey);
		if (existing !== null && existing.seen_by !== "relay") {
			// Already seen by the reader: a re-sent message writes nothing.
			return json(200, { outcome: "duplicate" });
		}
		if (!(await this.checkRate(botId, READER_RATE_PREFIX, readerCapturePerBotPerMin(this.env.READER_CAPTURE_PER_BOT_PER_MIN)))) {
			return json(429, { error: "rate_limited" });
		}
		if (existing !== null) {
			await this.markRelayAndReader(botId, dedupKey, existing);
			return json(200, { outcome: "duplicate" });
		}
		const recKey = await this.append({ path, content, bytes, bot_id: botId }, record.id as string);
		await this.putCapEntry(botId, dedupKey, { path, content, rec_key: recKey, seen_by: "reader" });
		return json(202, { outcome: "reader_only" });
	}

	private async handleReaderCursor(request: Request, url: URL): Promise<Response>
	{
		const storage = this.state.storage;
		if (request.method === "GET") {
			const botId = url.searchParams.get("bot");
			if (botId === null || !BOT_ID_RE.test(botId)) {
				return json(400, { error: "invalid_body" });
			}
			return json(200, { cursor: await this.readCursor(botId) });
		}
		let body: unknown;
		try {
			body = await request.json();
		} catch {
			return json(400, { error: "invalid_body" });
		}
		if (!isPlainObject(body)) {
			return json(400, { error: "invalid_body" });
		}
		const { bot_id: botId, message_id: messageId } = body;
		if (typeof botId !== "string" || !BOT_ID_RE.test(botId) || typeof messageId !== "number" || !Number.isSafeInteger(messageId) || messageId <= 0) {
			return json(400, { error: "invalid_body" });
		}
		const stored = await this.readCursor(botId);
		// Only forward: a lower id (a late or replayed advance) is ignored.
		if (messageId > stored) {
			await storage.put(`${READER_CURSOR_PREFIX}${botId}`, messageId);
			return json(200, { cursor: messageId });
		}
		return json(200, { cursor: stored });
	}

	private async readCursor(botId: string): Promise<number>
	{
		const value = await this.state.storage.get(`${READER_CURSOR_PREFIX}${botId}`);
		return typeof value === "number" && Number.isSafeInteger(value) && value > 0 ? value : 0;
	}

	/** The live dedup entry, or null when it is missing, malformed or expired. */
	private async getCapEntry(botId: string, dedupKey: string): Promise<CapEntry | null>
	{
		const entry = asCapEntry(await this.state.storage.get(`${CAP_PREFIX}${botId}:${dedupKey}`));
		if (entry === null || entry.expires_at <= this.deps.now()) {
			return null;
		}
		return entry;
	}

	private async putCapEntry(botId: string, dedupKey: string, entry: Omit<CapEntry, "expires_at">): Promise<void>
	{
		const expiresAt = Math.max(0, Math.floor(this.deps.now())) + readerDedupRetentionHours(this.env.READER_DEDUP_RETENTION_HOURS) * 3600 * 1000;
		await this.state.storage.put(`${CAP_PREFIX}${botId}:${dedupKey}`, { ...entry, expires_at: expiresAt });
		await this.state.storage.put(`${CAP_EXPIRY_PREFIX}${String(expiresAt).padStart(15, "0")}:${botId}:${dedupKey}`, 1);
	}

	/**
	 * Rewrite a relay-captured record as `seen_by: "relay+reader"` at its stored
	 * path: in place while it is still buffered, else as a new buffered record
	 * (the flush writes fixed paths, so the inbox file is replaced).
	 */
	private async markRelayAndReader(botId: string, dedupKey: string, existing: CapEntry): Promise<void>
	{
		const storage = this.state.storage;
		let parsed: unknown = null;
		try {
			parsed = JSON.parse(existing.content);
		} catch {
			parsed = null;
		}
		let content = existing.content;
		let recKey = existing.rec_key;
		if (isPlainObject(parsed)) {
			parsed.seen_by = "relay+reader";
			content = `${JSON.stringify(parsed)}\n`;
			const bytes = encoder.encode(content).length;
			const buffered = existing.rec_key.startsWith(RECORD_PREFIX) ? asBufferedRecord(await storage.get(existing.rec_key)) : null;
			// Never in place during a flush: the flush's snapshot still holds the
			// old content and deletes this key after its commit, which would lose
			// the mark. Re-appending under a new key lets the next flush write it.
			if (buffered !== null && buffered.path === existing.path && !this.flushing) {
				await storage.put(existing.rec_key, { ...buffered, content, bytes });
				await storage.put(BUFFERED_BYTES_KEY, Math.max(0, (await this.bufferedBytes()) + bytes - buffered.bytes));
			} else if (PATH_RE.test(existing.path) && bytes <= MAX_RECORD_BYTES) {
				const id = typeof parsed.id === "string" && ID_RE.test(parsed.id) ? parsed.id : "0".repeat(32);
				recKey = await this.append({ path: existing.path, content, bytes, bot_id: botId }, id);
			}
		}
		await storage.put(`${CAP_PREFIX}${botId}:${dedupKey}`, { ...existing, content, rec_key: recKey, seen_by: "relay+reader" });
	}

	/**
	 * Delete expired dedup entries, oldest expiry first, in at most
	 * PRUNE_MAX_CHUNKS chunks of DELETE_CHUNK index keys. A `cap:` entry is
	 * deleted only when it is itself expired, so an entry stored again after
	 * expiry (with a newer index key) survives its old index key.
	 */
	async pruneCaps(): Promise<number>
	{
		const storage = this.state.storage;
		const now = this.deps.now();
		let pruned = 0;
		for (let chunk = 0; chunk < PRUNE_MAX_CHUNKS; chunk++) {
			const page = await storage.list({ prefix: CAP_EXPIRY_PREFIX, limit: DELETE_CHUNK });
			const indexKeys: string[] = [];
			const capKeys: string[] = [];
			let reachedLive = false;
			for (const key of page.keys()) {
				const match = CAP_EXPIRY_KEY_RE.exec(key);
				if (match === null) {
					indexKeys.push(key);
					continue;
				}
				if (Number(match[1]) > now) {
					reachedLive = true;
					break;
				}
				indexKeys.push(key);
				const capKey = `${CAP_PREFIX}${match[2]}:${match[3]}`;
				const entry = asCapEntry(await storage.get(capKey));
				if (entry === null || entry.expires_at <= now) {
					capKeys.push(capKey);
				}
			}
			await this.deleteKeys(capKeys);
			await this.deleteKeys(indexKeys);
			pruned += capKeys.length;
			if (reachedLive || indexKeys.length === 0 || page.size < DELETE_CHUNK) {
				break;
			}
		}
		if (pruned > 0) {
			this.deps.log(`ALERT_RELAY dedup outcome=pruned entries=${pruned}`);
		}
		return pruned;
	}

	async alarm(): Promise<void>
	{
		try {
			await this.pruneCaps();
		} catch {
			// Pruning never blocks a flush; lookups ignore expired entries anyway.
			this.deps.log("ALERT_RELAY dedup outcome=failed reason=error");
		}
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
	private async checkRate(botId: string, prefix: string = RATE_PREFIX, limit: number = capturePerBotPerMin(this.env.CAPTURE_PER_BOT_PER_MIN)): Promise<boolean>
	{
		const storage = this.state.storage;
		const key = `${prefix}${botId}`;
		const minute = Math.floor(this.deps.now() / RATE_WINDOW_MS);
		const stored = await storage.get(key);
		let count = 0;
		if (isPlainObject(stored) && stored.minute === minute && typeof stored.count === "number" && Number.isFinite(stored.count) && stored.count > 0) {
			count = stored.count;
		}
		if (count >= limit) {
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

	/** Buffer one record; returns the `rec:` key it was stored under. */
	private async append(entry: BufferedRecord, id: string): Promise<string>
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
				return key;
			}
			if ((await storage.getAlarm()) === null) {
				await storage.setAlarm(backoffUntil);
			}
			return key;
		}
		if ((await storage.getAlarm()) === null) {
			await storage.setAlarm(now + flushSeconds(this.env.FLUSH_SECONDS) * 1000);
		}
		return key;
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
			if (record && isFlushPath(record.path)) {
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
		// Two buffered records can share a path (a relay record rewritten as
		// relay+reader after its first copy was buffered again): a tree must not
		// list a path twice, so the later rec: key wins; both keys are deleted
		// after a successful write.
		const byPath = new Map<string, BufferedRecord>();
		for (const [, record] of snapshot) {
			byPath.set(record.path, record);
		}
		let result: FlushResult;
		try {
			result = await this.writeCommit(token.trim(), repo, branch, [...byPath.values()], count);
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
