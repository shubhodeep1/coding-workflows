/**
 * alert-relay: forwards every Telegram sendMessage unchanged and copies alerts
 * from registered sources into the private inbox repository
 * (docs/plans/telegram-alert-relay-private-inbox-plan.md, Phase 1; #10896).
 *
 * Sender contract: `POST <relay>/bot<token>/sendMessage` with the same body as
 * a Telegram call, plus
 * - `X-Alert-Source: <owner/repo>[/<app>]`
 * - `X-Alert-Level: DEBUG|WARNING|ERROR|CRITICAL|REPORT` (optional)
 * - `X-Alert-Run-Url: https://github.com/<owner/repo>/actions/runs/<id>` (optional)
 *
 * Every response carries `X-Alert-Relay: 1` except the relay's own 502/504
 * replies sent before Telegram answered (request body unreadable, fetch
 * rejected, forward timeout): those are left unmarked so the sender falls back
 * to its direct api.telegram.org call instead of losing the alert. Anything
 * other than the one route is a 404. The request is forwarded to
 * api.telegram.org (4 s timeout) and Telegram's status and body are returned
 * as they are. Forwarding never depends on the capture gate below.
 *
 * Capture gate (fail closed, #10943 / security finding #10898). One
 * alert_inbox.v2 record is appended to the AlertBuffer Durable Object, which
 * commits it to INBOX_REPO, only when all of these hold:
 * a. the path token matches `^(\d{1,20}):[A-Za-z0-9_-]{20,}$` (bad_token);
 * b. the bot id is a key of the ALERT_CAPTURE_ALLOWLIST secret, a JSON object
 *    `{"<bot_id>": {"sources": ["@registry" | "owner/repo", ...],
 *    "chat_ids": ["-100...", ...]}}`; a missing, empty or invalid list (one bad
 *    entry is enough) captures nothing (allowlist_missing / bot_not_allowed);
 * c. Telegram answered 200 with `ok:true`, `result.from.id` is the token's bot
 *    id and `result.chat.id` is in that bot's `chat_ids` (telegram_not_ok /
 *    chat_not_allowed); the request's own chat_id is never trusted;
 * d. the owner/repo of `X-Alert-Source` is in that bot's `sources` (where
 *    `@registry` means the registry; source_not_allowed) and in the registry:
 *    SELF_REPO plus `.github/ai/consumer_repos.json` (REGISTRY_URL, cached 10
 *    minutes; registry_unavailable / source_unregistered);
 * e. the bot is under CAPTURE_PER_BOT_PER_MIN captures this minute, counted in
 *    the Durable Object (rate_limited).
 * The INBOX_GITHUB_TOKEN secret must also be set (inbox_unconfigured).
 *
 * Skip records (#11335): when the gate skips a message after the bot passed
 * gate b, for a reason in SKIP_RECORD_REASONS, one alert_inbox.skip.v1 record
 * `{schema, id, captured_at, reason, telegram_bot_id, telegram_message_id,
 * level, source_repo}` goes through the same buffer to
 * `skips/<YYYY>/<MM>/<DD>/<HH>/<epoch_ms>-<bot_id>-<id8>.json`. source_repo is
 * the lower-cased owner/repo only when it is SELF_REPO or registered, else
 * "unlisted"; never the raw header, the text, the chat id or the token.
 * Nothing is written before gate b, without the buffer binding or the inbox
 * secret, or for a buffer failure. Logs
 * `ALERT_RELAY skip_record outcome=queued|rate_limited|failed reason=<r> bot_id=<id>`.
 *
 * Telegram reader routes (#11431): `POST /reader/capture`,
 * `GET /reader/cursor?bot=<id>` and `POST /reader/cursor`, authenticated with
 * `Authorization: Bearer <ALERT_READER_TOKEN>` (compared in constant time; an
 * unset token refuses every request with 503). A capture builds an
 * alert_inbox.v2 record with `seen_by: "reader"`; the AlertBuffer matches it
 * on (telegram_bot_id, sha256("<date>\n<text>")) against the relay's own
 * captures, whose dedup key comes from Telegram's answer (`result.date`,
 * `result.text`). A miss logs `ALERT_RELAY outcome=reader_only bot=<id>`.
 * Reader responses are JSON and never carry X-Alert-Relay.
 *
 * Privacy: the bot token, URL path, chat id, request and message bodies are
 * never logged, and the record is built from an explicit allow-list of fields
 * (never the token or chat id). Log lines carry fixed tokens, the bot id and
 * the source repo of registered records only. Catch blocks never log an
 * error message, because a fetch error can hold the URL and so the token.
 */

import { AlertBuffer, SKIP_RECORD_REASONS, SKIP_RECORD_SCHEMA } from "./buffer";

export { AlertBuffer, SKIP_RECORD_REASONS, SKIP_RECORD_SCHEMA };

export interface AlertBufferStub {
	fetch: (input: string, init?: RequestInit) => Promise<Response>;
}

/** The part of a Durable Object namespace the relay uses (no workers-types dependency). */
export interface AlertBufferNamespace {
	idFromName: (name: string) => unknown;
	get: (id: unknown) => AlertBufferStub;
}

export interface Env {
	/** Fine-grained token for INBOX_REPO; unset means nothing is captured. Never logged. */
	INBOX_GITHUB_TOKEN?: string;
	/** Secret JSON allow-list of bots, their chats and sources; unset or invalid means nothing is captured. Never logged. */
	ALERT_CAPTURE_ALLOWLIST?: string;
	/** Read by the AlertBuffer Durable Object (per-bot captures per minute). */
	CAPTURE_PER_BOT_PER_MIN?: string;
	/** Read by the AlertBuffer Durable Object (per-bot buffer quota in bytes). */
	BOT_QUOTA_BYTES?: string;
	INBOX_REPO?: string;
	INBOX_BRANCH?: string;
	REGISTRY_URL?: string;
	SELF_REPO?: string;
	FLUSH_SECONDS?: string;
	/** Shared secret of the /reader/* routes; unset means they refuse every request (503). Never logged. */
	ALERT_READER_TOKEN?: string;
	/** Read by the AlertBuffer Durable Object (reader captures per bot per minute, default 120). */
	READER_CAPTURE_PER_BOT_PER_MIN?: string;
	/** Read by the AlertBuffer Durable Object (dedup retention in hours, default 72, at least 61). */
	READER_DEDUP_RETENTION_HOURS?: string;
	ALERT_BUFFER?: AlertBufferNamespace;
}

export interface Deps {
	fetch: (input: string, init?: RequestInit) => Promise<Response>;
	now: () => number;
	log: (line: string) => void;
}

export const TELEGRAM_API = "https://api.telegram.org";
export const DEFAULT_REGISTRY_URL = "https://api.github.com/repos/shubhodeep1/coding-workflows/contents/.github/ai/consumer_repos.json?ref=main";
export const DEFAULT_SELF_REPO = "shubhodeep1/coding-workflows";
export const REGISTRY_TTL_MS = 10 * 60 * 1000;
export const REGISTRY_TIMEOUT_MS = 5000;
/**
 * Must stay below every sender's 5 s relay timeout (`--max-time 5` in
 * scripts/tg_helpers.sh, scripts/gh_helpers.sh,
 * scripts/implement_handle_guard_block.sh and the inline workflow senders;
 * RELAY_TIMEOUT in tools/runner_scaler/runner_scaler/alerts.py), so Telegram's
 * marked answer reaches the sender before it gives up and sends direct (else
 * the alert is delivered twice). The relay's own 504 on this timeout is
 * unmarked, so the sender then sends direct: a late Telegram delivery can
 * duplicate the alert, which is preferred over losing it.
 */
export const FORWARD_TIMEOUT_MS = 4000;
export const MESSAGE_MAX_BYTES = 4000;
export const MAX_PARSE_BYTES = 256 * 1024;
export const APP_MAX_LENGTH = 64;
export const RUN_URL_MAX_LENGTH = 512;
export const BUFFER_OBJECT = "inbox";
export const BUFFER_APPEND_URL = "https://alert-buffer/append";
export const RELAY_HEADER = "X-Alert-Relay";
export const LEVELS = ["DEBUG", "WARNING", "ERROR", "CRITICAL", "REPORT"] as const;
/** The allow-list source that stands for the registry (SELF_REPO plus consumer_repos.json). */
export const REGISTRY_SOURCE = "@registry";
export const TOKEN_RE = /^(\d{1,20}):[A-Za-z0-9_-]{20,}$/;
export const BOT_ID_RE = /^\d{1,20}$/;
/**
 * Canonical decimal chat id (no leading zeros, no "-0"): telegramId() yields
 * String(Number), so a padded id could never match and would silently narrow
 * the list; rejecting it invalidates the whole list instead.
 */
export const CHAT_ID_RE = /^(0|-?[1-9]\d{0,19})$/;
/** The Durable Object answers 429 when the bot is over its per-minute capture limit. */
export const BUFFER_RATE_LIMITED_STATUS = 429;
/** The `app` of reader-only records; their `source_repo` is "" (the reader cannot know it). */
export const READER_SOURCE_APP = "telegram-reader";
export const READER_ROUTE_PREFIX = "/reader/";
export const READER_CAPTURE_ROUTE = "/reader/capture";
export const READER_CURSOR_ROUTE = "/reader/cursor";
export const READER_MAX_BODY_BYTES = 64 * 1024;
/** Telegram caps a message at 4,096 characters, at most 16 KiB of UTF-8. */
export const READER_MAX_TEXT_BYTES = 16 * 1024;
/** Oldest accepted message date (seconds before now) and largest clock skew ahead. */
export const READER_MAX_AGE_SECONDS = 30 * 24 * 3600;
export const READER_MAX_SKEW_SECONDS = 300;
export const BUFFER_READER_CAPTURE_URL = "https://alert-buffer/reader/capture";
export const BUFFER_READER_CURSOR_URL = "https://alert-buffer/reader/cursor";

export type Level = (typeof LEVELS)[number];
export type LevelSource = "header" | "text" | "default";
/** Who saw the alert: the relay on send, the reader in the owner's chat, or both. A missing field (older records) means relay. */
export type SeenBy = "relay" | "reader" | "relay+reader";

const ROUTE_RE = /^\/bot([0-9]{1,20}):[A-Za-z0-9_-]{20,128}\/sendMessage$/;
const SOURCE_RE = /^([A-Za-z0-9_.-]{1,100})\/([A-Za-z0-9_.-]{1,100})(?:\/([A-Za-z0-9_.-]{1,64}))?$/;
const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const RUN_URL_RE = /^https:\/\/github\.com\/([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+)\/actions\/runs\/[0-9]{1,20}(?:\/attempts\/[0-9]{1,5})?$/;
/** The level words (upper case, whole words) and the tg_helpers.sh `_tg_level_icon` prefixes. */
const LEVEL_TEXT_RE = /(\bCRITICAL\b|\u{1F6A8})|(\bERROR\b|❌)|(\bWARNING\b|⚠)/u;
const NULL_BODY_STATUSES = new Set([101, 204, 205, 304]);

const encoder = new TextEncoder();

export interface AlertRecord {
	schema: "alert_inbox.v2";
	id: string;
	captured_at: string;
	level: Level;
	level_source: LevelSource;
	source_repo: string;
	app: string;
	run_url: string;
	message: string;
	telegram_bot_id: string;
	telegram_message_id: number | null;
	seen_by: SeenBy;
}

export type SkipReason = (typeof SKIP_RECORD_REASONS)[number];

/** One alert_inbox.skip.v1 record (#11335): why the relay forwarded a message but captured no alert. */
export interface SkipRecord {
	schema: "alert_inbox.skip.v1";
	id: string;
	captured_at: string;
	reason: SkipReason;
	telegram_bot_id: string;
	telegram_message_id: number | null;
	level: Level;
	source_repo: string;
}

export interface SkipRecordInput {
	id: string;
	nowMs: number;
	reason: SkipReason;
	botId: string;
	messageId: unknown;
	level: Level;
	/** A lower-cased registered owner/repo, or "unlisted". */
	sourceRepo: string;
}

/** Built from an explicit allow-list of fields; never the text, the chat id, the token or a raw header. */
export function buildSkipRecord(input: SkipRecordInput): SkipRecord
{
	return {
		schema: SKIP_RECORD_SCHEMA,
		id: input.id,
		captured_at: new Date(input.nowMs).toISOString(),
		reason: input.reason,
		telegram_bot_id: input.botId,
		telegram_message_id: Number.isSafeInteger(input.messageId) ? (input.messageId as number) : null,
		level: input.level,
		source_repo: input.sourceRepo === "unlisted" || REPO_RE.test(input.sourceRepo) ? input.sourceRepo : "unlisted",
	};
}

/** `skips/<YYYY>/<MM>/<DD>/<HH>/<epoch_ms>-<bot_id>-<id8>.json` (UTC); matches the buffer's SKIP_PATH_RE. */
export function skipRecordPath(nowMs: number, botId: string, id: string): string
{
	const date = new Date(nowMs);
	const pad = (value: number, width: number = 2) => String(value).padStart(width, "0");
	return `skips/${pad(date.getUTCFullYear(), 4)}/${pad(date.getUTCMonth() + 1)}/${pad(date.getUTCDate())}/${pad(date.getUTCHours())}/${nowMs}-${botId}-${id.slice(0, 8)}.json`;
}

/** Skip reasons whose source is never written: it is missing, malformed or unverifiable. */
const SKIP_UNLISTED_REASONS: ReadonlySet<string> = new Set(["source_missing", "source_invalid", "registry_unavailable", "source_unregistered"]);

export interface AlertSource {
	repo: string;
	app: string;
}

export interface CaptureAllowEntry {
	/** Explicitly listed owner/repo values, lower-cased. */
	repos: Set<string>;
	/** True when `sources` holds `@registry`. */
	registry: boolean;
	chatIds: Set<string>;
}

function relayResponse(status: number, body: BodyInit | null, contentType: string | null, final: boolean = true): Response
{
	const headers = new Headers();
	if (contentType) {
		headers.set("content-type", contentType);
	}
	// Unmarked (final=false) only for the relay's own failures before Telegram
	// answered, so the sender runs its direct fallback.
	if (final) {
		headers.set(RELAY_HEADER, "1");
	}
	return new Response(NULL_BODY_STATUSES.has(status) ? null : body, { status, headers });
}

function relayError(status: number, description: string, final: boolean = true): Response
{
	return relayResponse(status, JSON.stringify({ ok: false, error_code: status, description }), "application/json", final);
}

function isPlainObject(value: unknown): value is Record<string, unknown>
{
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The level from the header when valid, else from the first 40 code points of the text, else CRITICAL. */
export function parseLevel(header: string | null | undefined, text: string | null | undefined): { level: Level; level_source: LevelSource }
{
	if (typeof header === "string") {
		const value = header.trim().toUpperCase();
		if ((LEVELS as readonly string[]).includes(value)) {
			return { level: value as Level, level_source: "header" };
		}
	}
	if (typeof text === "string" && text !== "") {
		const chars = Array.from(text);
		const head = chars.slice(0, 40).join("");
		const match = LEVEL_TEXT_RE.exec(head);
		// The 40-code-point cut is not a word boundary: a word that ends at the
		// cut but continues in the text (ERROR|S) is not a whole-word match.
		const cutWord = match !== null && match.index + match[0].length === head.length && /[A-Z]$/.test(match[0]) && /^[A-Za-z0-9_]/.test(chars[40] ?? "");
		if (match && !cutWord) {
			const level: Level = match[1] !== undefined ? "CRITICAL" : match[2] !== undefined ? "ERROR" : "WARNING";
			return { level, level_source: "text" };
		}
	}
	return { level: "CRITICAL", level_source: "default" };
}

/** Cut to at most maxBytes UTF-8 bytes without splitting a character. */
export function truncateUtf8(text: string, maxBytes: number = MESSAGE_MAX_BYTES): string
{
	const bytes = encoder.encode(text);
	if (bytes.length <= maxBytes) {
		return text;
	}
	let end = Math.max(0, maxBytes);
	while (end > 0 && (bytes[end] & 0xc0) === 0x80) {
		end--;
	}
	return new TextDecoder().decode(bytes.subarray(0, end));
}

/** `<owner/repo>[/<app>]`, or null when the value does not match. */
export function parseSource(header: string | null | undefined): AlertSource | null
{
	if (typeof header !== "string") {
		return null;
	}
	const match = SOURCE_RE.exec(header.trim());
	if (!match) {
		return null;
	}
	return { repo: `${match[1]}/${match[2]}`, app: match[3] ?? "" };
}

/** The URL when it is an Actions run URL of repo (owner and repo compared case-insensitively), else "". */
export function validRunUrl(url: string | null | undefined, repo: string): string
{
	if (typeof url !== "string") {
		return "";
	}
	const value = url.trim();
	if (value.length > RUN_URL_MAX_LENGTH) {
		return "";
	}
	const match = RUN_URL_RE.exec(value);
	if (!match || `${match[1]}/${match[2]}`.toLowerCase() !== repo.toLowerCase()) {
		return "";
	}
	return value;
}

/** The `text` field of a form-encoded or JSON sendMessage body, else null. */
export function extractText(contentType: string | null | undefined, bytes: Uint8Array): string | null
{
	if (bytes.length > MAX_PARSE_BYTES || typeof contentType !== "string") {
		return null;
	}
	const mediaType = contentType.split(";")[0].trim().toLowerCase();
	try {
		const body = new TextDecoder().decode(bytes);
		if (mediaType === "application/x-www-form-urlencoded") {
			return new URLSearchParams(body).get("text");
		}
		if (mediaType === "application/json") {
			const parsed: unknown = JSON.parse(body);
			return isPlainObject(parsed) && typeof parsed.text === "string" ? parsed.text : null;
		}
	} catch {
		return null;
	}
	return null;
}

/** The `text` field of a multipart/form-data sendMessage body, else null. */
export async function extractMultipartText(contentType: string | null | undefined, bytes: Uint8Array): Promise<string | null>
{
	if (bytes.length > MAX_PARSE_BYTES || typeof contentType !== "string") {
		return null;
	}
	if (contentType.split(";")[0].trim().toLowerCase() !== "multipart/form-data") {
		return null;
	}
	try {
		const form = await new Response(bytes, { headers: { "content-type": contentType } }).formData();
		const value = form.get("text");
		return typeof value === "string" ? value : null;
	} catch {
		return null;
	}
}

/** The numeric bot id of a Telegram bot token, or null when the token is malformed. */
export function parseBotId(token: string | null | undefined): string | null
{
	if (typeof token !== "string") {
		return null;
	}
	const match = TOKEN_RE.exec(token);
	return match ? match[1] : null;
}

/**
 * Parse the ALERT_CAPTURE_ALLOWLIST secret. Any invalid part makes the whole
 * list invalid (null), so an operator typo captures nothing instead of
 * silently widening or narrowing the list.
 */
export function parseCaptureAllowlist(raw: string | null | undefined): Map<string, CaptureAllowEntry> | null
{
	if (typeof raw !== "string" || raw.trim() === "") {
		return null;
	}
	let parsed: unknown;
	try {
		parsed = JSON.parse(raw);
	} catch {
		return null;
	}
	if (!isPlainObject(parsed)) {
		return null;
	}
	const entries = Object.entries(parsed);
	if (entries.length === 0) {
		return null;
	}
	const list = new Map<string, CaptureAllowEntry>();
	for (const [botId, value] of entries) {
		if (!BOT_ID_RE.test(botId) || !isPlainObject(value)) {
			return null;
		}
		const keys = Object.keys(value).sort();
		if (keys.length !== 2 || keys[0] !== "chat_ids" || keys[1] !== "sources") {
			return null;
		}
		const { sources, chat_ids: chatIds } = value;
		if (!Array.isArray(sources) || sources.length === 0 || !Array.isArray(chatIds) || chatIds.length === 0) {
			return null;
		}
		const entry: CaptureAllowEntry = { repos: new Set(), registry: false, chatIds: new Set() };
		for (const source of sources) {
			if (source === REGISTRY_SOURCE) {
				entry.registry = true;
			} else if (typeof source === "string" && REPO_RE.test(source)) {
				entry.repos.add(source.toLowerCase());
			} else {
				return null;
			}
		}
		for (const chatId of chatIds) {
			// telegramId() only yields safe integers, so a longer id could never
			// match; reject the whole list instead of silently narrowing it.
			if (typeof chatId !== "string" || !CHAT_ID_RE.test(chatId) || !Number.isSafeInteger(Number(chatId))) {
				return null;
			}
			entry.chatIds.add(chatId);
		}
		list.set(botId, entry);
	}
	return list;
}

/** The id field of a Telegram User/Chat object as a decimal string, or null when not a safe integer. */
function telegramId(value: unknown): string | null
{
	if (!isPlainObject(value) || !Number.isSafeInteger(value.id)) {
		return null;
	}
	return String(value.id);
}

export function randomId(): string
{
	const bytes = new Uint8Array(16);
	crypto.getRandomValues(bytes);
	return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export interface RecordInput {
	id: string;
	nowMs: number;
	level: Level;
	levelSource: LevelSource;
	source: AlertSource;
	runUrl: string;
	text: string;
	botId: string;
	messageId: unknown;
	/** Defaults to "relay". */
	seenBy?: SeenBy;
}

/** Built from an explicit allow-list of fields; never the token, the chat id or any other request field. */
export function buildRecord(input: RecordInput): AlertRecord
{
	return {
		schema: "alert_inbox.v2",
		id: input.id,
		captured_at: new Date(input.nowMs).toISOString(),
		level: input.level,
		level_source: input.levelSource,
		source_repo: input.source.repo,
		app: input.source.app.slice(0, APP_MAX_LENGTH),
		run_url: validRunUrl(input.runUrl, input.source.repo),
		message: truncateUtf8(input.text, MESSAGE_MAX_BYTES),
		telegram_bot_id: input.botId,
		telegram_message_id: Number.isSafeInteger(input.messageId) ? (input.messageId as number) : null,
		seen_by: input.seenBy ?? "relay",
	};
}

function toHex(buffer: ArrayBuffer): string
{
	return Array.from(new Uint8Array(buffer), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/** Lower-case hex SHA-256 of "<dateUnix>\n<text>": the dedup key shared by the relay and reader paths. */
export async function dedupKey(dateUnix: number, text: string): Promise<string>
{
	return toHex(await crypto.subtle.digest("SHA-256", encoder.encode(`${dateUnix}\n${text}`)));
}

/** `inbox/<YYYY>/<MM>/<DD>/<HH>/<epoch_ms>-reader-<bot_id>-<id8>.json` (UTC); matches the buffer's PATH_RE. */
export function readerRecordPath(nowMs: number, botId: string, id: string): string
{
	return recordPath(nowMs, `reader/${botId}`, id);
}

/**
 * Constant-time token check: the SHA-256 digests of both values are compared
 * over all 32 bytes, so timing depends on neither the position of the first
 * difference nor the token lengths. An unset or empty expected token never
 * matches (fail closed).
 */
export async function readerTokenMatches(expected: string | null | undefined, presented: string | null | undefined): Promise<boolean>
{
	if (typeof expected !== "string" || expected === "" || typeof presented !== "string") {
		return false;
	}
	const [left, right] = await Promise.all([
		crypto.subtle.digest("SHA-256", encoder.encode(expected)),
		crypto.subtle.digest("SHA-256", encoder.encode(presented)),
	]);
	const a = new Uint8Array(left);
	const b = new Uint8Array(right);
	let diff = 0;
	for (let index = 0; index < 32; index++) {
		diff |= a[index] ^ b[index];
	}
	return diff === 0;
}

/** `inbox/<YYYY>/<MM>/<DD>/<HH>/<epoch_ms>-<owner>-<repo>-<id8>.json` (UTC, owner/repo lower-cased). */
export function recordPath(nowMs: number, repo: string, id: string): string
{
	const date = new Date(nowMs);
	const pad = (value: number, width: number = 2) => String(value).padStart(width, "0");
	const [owner, name] = repo.toLowerCase().split("/");
	return `inbox/${pad(date.getUTCFullYear(), 4)}/${pad(date.getUTCMonth() + 1)}/${pad(date.getUTCDate())}/${pad(date.getUTCHours())}/${nowMs}-${owner}-${name}-${id.slice(0, 8)}.json`;
}

function decodeRegistry(body: unknown): string[] | null
{
	let value = body;
	if (isPlainObject(value) && value.encoding === "base64" && typeof value.content === "string") {
		const binary = atob(value.content.replace(/\s+/g, ""));
		const bytes = Uint8Array.from(binary, (char) => char.charCodeAt(0));
		value = JSON.parse(new TextDecoder().decode(bytes));
	}
	if (!Array.isArray(value) || !value.every((item) => typeof item === "string")) {
		return null;
	}
	return value as string[];
}

/** The part of the Worker ExecutionContext the relay uses. */
export interface RelayContext {
	waitUntil: (promise: Promise<unknown>) => void;
}

export function createHandler(deps: Deps): (request: Request, env: Env, ctx?: RelayContext) => Promise<Response>
{
	let registry: { repos: Set<string>; fetchedAt: number } | null = null;
	// Parsed allow-list, keyed by the raw secret string so a changed secret is re-parsed.
	let allowlistCache: { raw: string; list: Map<string, CaptureAllowEntry> | null } | null = null;

	function loadAllowlist(env: Env): Map<string, CaptureAllowEntry> | null
	{
		const raw = env.ALERT_CAPTURE_ALLOWLIST;
		if (typeof raw !== "string") {
			return null;
		}
		if (allowlistCache === null || allowlistCache.raw !== raw) {
			allowlistCache = { raw, list: parseCaptureAllowlist(raw) };
		}
		return allowlistCache.list;
	}

	async function loadRegistry(env: Env): Promise<Set<string> | null>
	{
		const now = deps.now();
		if (registry && now - registry.fetchedAt < REGISTRY_TTL_MS) {
			return registry.repos;
		}
		try {
			const url = new URL(env.REGISTRY_URL ?? DEFAULT_REGISTRY_URL);
			if (url.protocol !== "https:") {
				throw new Error("registry url");
			}
			const headers: Record<string, string> = {
				accept: "application/vnd.github.raw+json",
				"user-agent": "alert-relay",
				"x-github-api-version": "2022-11-28",
			};
			// The token goes only to api.github.com (unauthenticated calls share
			// 60 per hour per Cloudflare egress IP); never to any other host.
			const token = env.INBOX_GITHUB_TOKEN;
			if (url.origin === "https://api.github.com" && typeof token === "string" && token.trim() !== "") {
				headers.authorization = `Bearer ${token.trim()}`;
			}
			// redirect "manual": a 3xx fails as a non-ok status, so the token is
			// never sent on to a redirect target.
			const response = await deps.fetch(url.toString(), { headers, redirect: "manual", signal: AbortSignal.timeout(REGISTRY_TIMEOUT_MS) });
			if (!response.ok) {
				throw new Error("registry status");
			}
			const list = decodeRegistry(await response.json());
			if (!list) {
				throw new Error("registry shape");
			}
			const repos = new Set<string>();
			for (const item of list) {
				if (REPO_RE.test(item)) {
					repos.add(item.toLowerCase());
				}
			}
			registry = { repos, fetchedAt: now };
			return repos;
		} catch {
			return registry ? registry.repos : null;
		}
	}

	/**
	 * Buffer one alert_inbox.skip.v1 record (#11335). Called only after gate b
	 * for a SKIP_RECORD_REASONS reason; writes nothing without the buffer
	 * binding or the inbox secret. Never throws and never logs an error message.
	 */
	async function recordSkip(env: Env, request: Request, reason: SkipReason, botId: string, result: Record<string, unknown> | null): Promise<void>
	{
		const namespace = env.ALERT_BUFFER;
		const token = env.INBOX_GITHUB_TOKEN;
		if (!namespace || typeof token !== "string" || token.trim() === "" || !BOT_ID_RE.test(botId)) {
			return;
		}
		let outcome = "failed";
		try {
			let sourceRepo = "unlisted";
			if (!SKIP_UNLISTED_REASONS.has(reason)) {
				const source = parseSource(request.headers.get("X-Alert-Source"));
				if (source) {
					const repoKey = source.repo.toLowerCase();
					if (repoKey === (env.SELF_REPO ?? DEFAULT_SELF_REPO).toLowerCase()) {
						sourceRepo = repoKey;
					} else {
						const repos = await loadRegistry(env);
						if (repos && repos.has(repoKey)) {
							sourceRepo = repoKey;
						}
					}
				}
			}
			const nowMs = deps.now();
			const id = randomId();
			const record = buildSkipRecord({
				id,
				nowMs,
				reason,
				botId,
				messageId: result?.message_id,
				level: parseLevel(request.headers.get("X-Alert-Level"), null).level,
				sourceRepo,
			});
			const stub = namespace.get(namespace.idFromName(BUFFER_OBJECT));
			const response = await stub.fetch(BUFFER_APPEND_URL, {
				method: "POST",
				headers: { "content-type": "application/json" },
				body: JSON.stringify({ path: skipRecordPath(nowMs, botId, id), record }),
			});
			outcome = response.ok ? "queued" : response.status === BUFFER_RATE_LIMITED_STATUS ? "rate_limited" : "failed";
		} catch {
			outcome = "failed";
		}
		deps.log(`ALERT_RELAY skip_record outcome=${outcome} reason=${reason} bot_id=${botId}`);
	}

	async function capture(
		env: Env,
		request: Request,
		pathname: string,
		status: number,
		telegramBytes: Uint8Array,
		requestBytes: Uint8Array,
	): Promise<void>
	{
		const skip = (reason: string) => deps.log(`ALERT_RELAY capture outcome=skipped reason=${reason}`);
		// After gate b only (#11335): log the skip, then leave one skip record.
		let recordBotId = "";
		let recordResult: Record<string, unknown> | null = null;
		const skipRecorded = async (reason: SkipReason) => {
			skip(reason);
			await recordSkip(env, request, reason, recordBotId, recordResult);
		};
		let telegram: unknown = null;
		if (status === 200 && telegramBytes.length <= MAX_PARSE_BYTES) {
			try {
				telegram = JSON.parse(new TextDecoder().decode(telegramBytes));
			} catch {
				telegram = null;
			}
		}
		if (!isPlainObject(telegram) || telegram.ok !== true) {
			skip("telegram_not_ok");
			return;
		}
		// Gate a: the token between /bot and /sendMessage. ROUTE_RE already
		// matched, so this is defence in depth; the token is never logged.
		const botId = parseBotId(pathname.slice("/bot".length, pathname.length - "/sendMessage".length));
		if (botId === null) {
			skip("bad_token");
			return;
		}
		// Gate b: the bot must be in the secret allow-list.
		const allowlist = loadAllowlist(env);
		if (allowlist === null) {
			skip("allowlist_missing");
			return;
		}
		const allowEntry = allowlist.get(botId);
		if (!allowEntry) {
			skip("bot_not_allowed");
			return;
		}
		// Gate c: Telegram's answer, not the request, names the bot and the chat.
		// A missing result.from (channel posts) fails closed.
		const result = isPlainObject(telegram.result) ? telegram.result : null;
		recordBotId = botId;
		recordResult = result;
		const fromId = result ? telegramId(result.from) : null;
		const chatId = result ? telegramId(result.chat) : null;
		if (fromId === null || fromId !== botId || chatId === null || !allowEntry.chatIds.has(chatId)) {
			await skipRecorded("chat_not_allowed");
			return;
		}
		const sourceHeader = request.headers.get("X-Alert-Source");
		if (sourceHeader === null || sourceHeader.trim() === "") {
			await skipRecorded("source_missing");
			return;
		}
		const source = parseSource(sourceHeader);
		if (!source) {
			await skipRecorded("source_invalid");
			return;
		}
		const token = env.INBOX_GITHUB_TOKEN;
		if (typeof token !== "string" || token.trim() === "") {
			skip("inbox_unconfigured");
			return;
		}
		const repoKey = source.repo.toLowerCase();
		// Gate d, part 1: the source must be one the bot may claim.
		if (!allowEntry.repos.has(repoKey) && !allowEntry.registry) {
			await skipRecorded("source_not_allowed");
			return;
		}
		// Gate d, part 2: the source must also be in the registry. SELF_REPO is
		// part of the registry by definition, so it never waits on the fetch.
		const selfRepo = (env.SELF_REPO ?? DEFAULT_SELF_REPO).toLowerCase();
		if (repoKey !== selfRepo) {
			const repos = await loadRegistry(env);
			if (!repos) {
				await skipRecorded("registry_unavailable");
				return;
			}
			if (!repos.has(repoKey)) {
				await skipRecorded("source_unregistered");
				return;
			}
		}
		const requestContentType = request.headers.get("content-type");
		// Telegram also accepts sendMessage parameters in the query string, which
		// handle() forwards unchanged, so fall back to it when the body has no text.
		const text =
			extractText(requestContentType, requestBytes) ??
			(await extractMultipartText(requestContentType, requestBytes)) ??
			new URL(request.url).searchParams.get("text");
		if (typeof text !== "string" || text === "") {
			await skipRecorded("text_missing");
			return;
		}
		const namespace = env.ALERT_BUFFER;
		if (!namespace) {
			skip("buffer_unavailable");
			return;
		}
		const nowMs = deps.now();
		const id = randomId();
		const { level, level_source } = parseLevel(request.headers.get("X-Alert-Level"), text);
		const record = buildRecord({
			id,
			nowMs,
			level,
			levelSource: level_source,
			source,
			runUrl: request.headers.get("X-Alert-Run-Url") ?? "",
			text,
			botId,
			messageId: result?.message_id,
		});
		const path = recordPath(nowMs, source.repo, id);
		// Dedup key for the Telegram reader (#11431), from Telegram's answer so
		// both paths hash the same rendered text; the request text only when
		// the answer has none.
		let captureDedupKey: string | undefined;
		if (Number.isSafeInteger(result?.date)) {
			captureDedupKey = await dedupKey(result?.date as number, typeof result?.text === "string" ? result.text : text);
		}
		let queued = false;
		let rateLimited = false;
		try {
			const stub = namespace.get(namespace.idFromName(BUFFER_OBJECT));
			const response = await stub.fetch(BUFFER_APPEND_URL, {
				method: "POST",
				headers: { "content-type": "application/json" },
				body: JSON.stringify(captureDedupKey === undefined ? { path, record } : { path, record, dedup_key: captureDedupKey }),
			});
			queued = response.ok;
			rateLimited = response.status === BUFFER_RATE_LIMITED_STATUS;
		} catch {
			queued = false;
		}
		if (rateLimited) {
			// Gate e: the Durable Object counts captures per bot per minute.
			await skipRecorded("rate_limited");
			return;
		}
		if (!queued) {
			skip("buffer_error");
			return;
		}
		deps.log(`ALERT_RELAY capture outcome=queued reason=none source=${repoKey} bot_id=${botId}`);
	}

	async function readBounded(request: Request): Promise<Uint8Array | null>
	{
		const declared = request.headers.get("content-length");
		if (declared !== null && /^[0-9]+$/.test(declared.trim()) && Number(declared.trim()) > READER_MAX_BODY_BYTES) {
			return null;
		}
		const bytes = new Uint8Array(await request.arrayBuffer());
		return bytes.length > READER_MAX_BODY_BYTES ? null : bytes;
	}

	async function readJson(request: Request): Promise<{ status: number; body: Record<string, unknown> | null }>
	{
		let bytes: Uint8Array | null;
		try {
			bytes = await readBounded(request);
		} catch {
			return { status: 400, body: null };
		}
		if (bytes === null) {
			return { status: 413, body: null };
		}
		try {
			const parsed: unknown = JSON.parse(new TextDecoder().decode(bytes));
			return isPlainObject(parsed) ? { status: 200, body: parsed } : { status: 400, body: null };
		} catch {
			return { status: 400, body: null };
		}
	}

	/** The `/reader/*` routes of the Telegram reader (#11431). Never logs text, the token or the record. */
	async function handleReader(request: Request, env: Env, url: URL): Promise<Response>
	{
		const reply = (status: number, body: unknown) => relayResponse(status, JSON.stringify(body), "application/json", false);
		const refuse = (status: number, reason: string, botId?: string) => {
			deps.log(`ALERT_RELAY reader outcome=refused reason=${reason}${botId === undefined ? "" : ` bot=${botId}`}`);
			return reply(status, { ok: false, error: reason });
		};
		const isCapture = url.pathname === READER_CAPTURE_ROUTE && request.method === "POST";
		const isCursor = url.pathname === READER_CURSOR_ROUTE && (request.method === "GET" || request.method === "POST");
		if (!isCapture && !isCursor) {
			return reply(404, { ok: false, error: "not_found" });
		}
		const expected = typeof env.ALERT_READER_TOKEN === "string" ? env.ALERT_READER_TOKEN.trim() : "";
		if (expected === "") {
			return refuse(503, "reader_unconfigured");
		}
		const authorization = request.headers.get("authorization") ?? "";
		const bearer = /^Bearer[ ]+(\S+)\s*$/.exec(authorization);
		if (!(await readerTokenMatches(expected, bearer ? bearer[1] : ""))) {
			return refuse(401, "unauthorized");
		}
		const inboxToken = env.INBOX_GITHUB_TOKEN;
		if (typeof inboxToken !== "string" || inboxToken.trim() === "") {
			return refuse(503, "inbox_unconfigured");
		}
		const namespace = env.ALERT_BUFFER;
		if (!namespace) {
			return refuse(503, "buffer_unavailable");
		}
		const stub = namespace.get(namespace.idFromName(BUFFER_OBJECT));
		const callBuffer = async (target: string, init: RequestInit): Promise<{ status: number; body: Record<string, unknown> | null } | null> => {
			try {
				const response = await stub.fetch(target, init);
				let body: unknown = null;
				try {
					body = await response.json();
				} catch {
					body = null;
				}
				return { status: response.status, body: isPlainObject(body) ? body : null };
			} catch {
				return null;
			}
		};
		if (isCursor) {
			let answer: { status: number; body: Record<string, unknown> | null } | null;
			if (request.method === "GET") {
				const botId = url.searchParams.get("bot");
				if (botId === null || !BOT_ID_RE.test(botId)) {
					return refuse(400, "invalid_body");
				}
				answer = await callBuffer(`${BUFFER_READER_CURSOR_URL}?bot=${botId}`, { method: "GET" });
			} else {
				const { status, body } = await readJson(request);
				if (body === null) {
					return refuse(status, status === 413 ? "too_large" : "invalid_body");
				}
				const { bot_id: botId, message_id: messageId } = body;
				if (typeof botId !== "string" || !BOT_ID_RE.test(botId) || typeof messageId !== "number" || !Number.isSafeInteger(messageId) || messageId <= 0) {
					return refuse(400, "invalid_body");
				}
				answer = await callBuffer(BUFFER_READER_CURSOR_URL, {
					method: "POST",
					headers: { "content-type": "application/json" },
					body: JSON.stringify({ bot_id: botId, message_id: messageId }),
				});
			}
			if (answer === null || answer.status !== 200 || answer.body === null || !Number.isSafeInteger(answer.body.cursor)) {
				return refuse(502, "buffer_error");
			}
			return reply(200, { ok: true, cursor: answer.body.cursor });
		}
		const { status, body } = await readJson(request);
		if (body === null) {
			return refuse(status, status === 413 ? "too_large" : "invalid_body");
		}
		const { bot_id: botId, message_id: messageId, date, text } = body;
		const nowMs = deps.now();
		const nowSeconds = Math.floor(nowMs / 1000);
		if (
			typeof botId !== "string" ||
			!BOT_ID_RE.test(botId) ||
			typeof messageId !== "number" ||
			!Number.isSafeInteger(messageId) ||
			messageId <= 0 ||
			typeof date !== "number" ||
			!Number.isSafeInteger(date) ||
			date < nowSeconds - READER_MAX_AGE_SECONDS ||
			date > nowSeconds + READER_MAX_SKEW_SECONDS ||
			typeof text !== "string" ||
			text === "" ||
			encoder.encode(text).length > READER_MAX_TEXT_BYTES
		) {
			return refuse(400, "invalid_body");
		}
		const id = randomId();
		const { level, level_source } = parseLevel(null, text);
		// The reader's MTProto message id is not the bot-side id the watchdog's
		// gap check reads, so telegram_message_id stays null.
		const record = buildRecord({
			id,
			nowMs,
			level,
			levelSource: level_source,
			source: { repo: "", app: READER_SOURCE_APP },
			runUrl: "",
			text,
			botId,
			messageId: null,
			seenBy: "reader",
		});
		const answer = await callBuffer(BUFFER_READER_CAPTURE_URL, {
			method: "POST",
			headers: { "content-type": "application/json" },
			body: JSON.stringify({ dedup_key: await dedupKey(date, text), path: readerRecordPath(nowMs, botId, id), record }),
		});
		if (answer !== null && answer.status === BUFFER_RATE_LIMITED_STATUS) {
			return refuse(429, "rate_limited", botId);
		}
		const outcome = answer !== null && answer.body !== null ? answer.body.outcome : undefined;
		if (answer !== null && answer.status === 202 && outcome === "reader_only") {
			// The miss signal: only the reader saw this alert.
			deps.log(`ALERT_RELAY outcome=reader_only bot=${botId}`);
			return reply(202, { ok: true, outcome: "reader_only" });
		}
		if (answer !== null && answer.status === 200 && outcome === "duplicate") {
			deps.log(`ALERT_RELAY reader outcome=duplicate bot=${botId}`);
			return reply(200, { ok: true, outcome: "duplicate" });
		}
		return refuse(502, "buffer_error", botId);
	}

	return async function handle(request: Request, env: Env, ctx?: RelayContext): Promise<Response>
	{
		let url: URL;
		try {
			url = new URL(request.url);
		} catch {
			return relayError(404, "Not Found");
		}
		if (url.pathname.startsWith(READER_ROUTE_PREFIX)) {
			return handleReader(request, env, url);
		}
		const route = request.method === "POST" ? ROUTE_RE.exec(url.pathname) : null;
		if (!route) {
			// Nothing is logged: the path may hold a token.
			return relayError(404, "Not Found");
		}
		let requestBytes: Uint8Array;
		try {
			requestBytes = new Uint8Array(await request.arrayBuffer());
		} catch {
			deps.log("ALERT_RELAY forward status=502");
			// Nothing was forwarded: unmarked, so the sender sends direct.
			return relayError(502, "Bad Gateway", false);
		}
		const forwardHeaders: Record<string, string> = {};
		const contentType = request.headers.get("content-type");
		if (contentType) {
			forwardHeaders["content-type"] = contentType;
		}
		let upstream: Response;
		let telegramBytes: Uint8Array;
		try {
			upstream = await deps.fetch(`${TELEGRAM_API}${url.pathname}${url.search}`, {
				method: "POST",
				headers: forwardHeaders,
				body: requestBytes,
				signal: AbortSignal.timeout(FORWARD_TIMEOUT_MS),
			});
			telegramBytes = new Uint8Array(await upstream.arrayBuffer());
		} catch (error) {
			const name = isPlainObject(error) || error instanceof Error ? (error as { name?: unknown }).name : undefined;
			const status = name === "TimeoutError" || name === "AbortError" ? 504 : 502;
			deps.log(`ALERT_RELAY forward status=${status}`);
			// Unmarked: Telegram gave no answer, so the sender sends direct.
			return status === 504 ? relayError(504, "Gateway Timeout", false) : relayError(502, "Bad Gateway", false);
		}
		const status = upstream.status;
		let response: Response;
		try {
			response = relayResponse(status, telegramBytes, upstream.headers.get("content-type"));
		} catch {
			deps.log("ALERT_RELAY forward status=502");
			return relayError(502, "Bad Gateway");
		}
		deps.log(`ALERT_RELAY forward status=${status}`);
		const captured = capture(env, request, url.pathname, status, telegramBytes, requestBytes).catch(() => {
			deps.log("ALERT_RELAY capture outcome=skipped reason=error");
		});
		if (ctx) {
			// Return Telegram's answer at once; waitUntil keeps the capture (and
			// its Durable Object append) alive after the response is sent.
			ctx.waitUntil(captured);
		} else {
			await captured;
		}
		return response;
	};
}

const handler = createHandler({
	fetch: (input, init) => fetch(input, init),
	now: () => Date.now(),
	log: (line) => console.log(line),
});

export default {
	fetch(request: Request, env: Env, ctx?: RelayContext): Promise<Response>
	{
		return handler(request, env, ctx);
	},
};
