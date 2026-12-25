import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
	BUFFER_APPEND_URL,
	BUFFER_READER_CAPTURE_URL,
	BUFFER_READER_CURSOR_URL,
	DEFAULT_REGISTRY_URL,
	READER_MAX_BODY_BYTES,
	dedupKey,
	readerRecordPath,
	readerTokenMatches,
	FORWARD_TIMEOUT_MS,
	REGISTRY_TTL_MS,
	TELEGRAM_API,
	buildRecord,
	createHandler,
	extractText,
	parseBotId,
	parseCaptureAllowlist,
	parseLevel,
	parseSource,
	recordPath,
	SKIP_RECORD_REASONS,
	buildSkipRecord,
	skipRecordPath,
	truncateUtf8,
	validRunUrl,
	type AlertBufferNamespace,
	type Deps,
	type Env,
	type RelayContext,
} from "../src/index";
import worker from "../src/index";

const NOW_MS = Date.UTC(2026, 11, 8, 3, 4, 5, 678);
const BOT_ID = "123456789";
const SECRET_PART = "AAHsecretTokenPart_abcdefghijklmnop-XYZ";
const TOKEN = `${BOT_ID}:${SECRET_PART}`;
const CHAT_ID = "-1009876543210";
const INBOX_TOKEN = "github_pat_inbox_secret_value";
const TEXT = "🚨 *CRITICAL* deploy failed in workflow ci.yml";
const SELF = "shubhodeep1/coding-workflows";
const CONSUMER = "acme/widgets";
const RELAY = "https://alert-relay.example.workers.dev";
const SEND_PATH = `/bot${TOKEN}/sendMessage`;
const ALLOWLIST = JSON.stringify({ [BOT_ID]: { sources: ["@registry"], chat_ids: [CHAT_ID] } });

function allowlist(entry: Record<string, unknown>, botId: string = BOT_ID): string
{
	return JSON.stringify({ [botId]: entry });
}

function telegramAnswer(result: Record<string, unknown> = {}): string
{
	return JSON.stringify({ ok: true, result: { message_id: 42, from: { id: Number(BOT_ID), is_bot: true }, chat: { id: Number(CHAT_ID) }, text: TEXT, ...result } });
}

interface Appended {
	url: string;
	body: { path: string; record: Record<string, unknown> };
}

function fakeNamespace(status = 202): AlertBufferNamespace & { appended: Appended[]; names: string[] }
{
	const appended: Appended[] = [];
	const names: string[] = [];
	return {
		appended,
		names,
		idFromName: (name: string) => {
			names.push(name);
			return { name };
		},
		get: () => ({
			fetch: async (input: string, init?: RequestInit) => {
				appended.push({ url: input, body: JSON.parse(String(init?.body)) });
				return new Response("{}", { status });
			},
		}),
	};
}

/** Appended alert_inbox.v2 records only (skip records, #11335, are counted apart). */
function alertAppends(namespace: { appended: Appended[] }): Appended[]
{
	return namespace.appended.filter((entry) => entry.body.record.schema === "alert_inbox.v2");
}

function skipAppends(namespace: { appended: Appended[] }): Appended[]
{
	return namespace.appended.filter((entry) => entry.body.record.schema === "alert_inbox.skip.v1");
}

interface Harness {
	handler: (request: Request, env: Env, ctx?: RelayContext) => Promise<Response>;
	calls: Array<{ url: string; init?: RequestInit }>;
	logs: string[];
	clock: { now: number };
	setTelegram: (response: () => Response | Promise<Response>) => void;
	setRegistry: (response: () => Response | Promise<Response>) => void;
}

function harness(): Harness
{
	const calls: Array<{ url: string; init?: RequestInit }> = [];
	const logs: string[] = [];
	const clock = { now: NOW_MS };
	let telegram: () => Response | Promise<Response> = () =>
		new Response(telegramAnswer(), {
			status: 200,
			headers: { "content-type": "application/json" },
		});
	let registryResponse: () => Response | Promise<Response> = () => new Response(JSON.stringify([CONSUMER, "Other/Repo"]), { status: 200 });
	const deps: Deps = {
		fetch: async (input: string, init?: RequestInit) => {
			calls.push({ url: input, init });
			if (input.startsWith(TELEGRAM_API)) {
				return telegram();
			}
			return registryResponse();
		},
		now: () => clock.now,
		log: (line: string) => {
			logs.push(line);
		},
	};
	return {
		handler: createHandler(deps),
		calls,
		logs,
		clock,
		setTelegram: (response) => {
			telegram = response;
		},
		setRegistry: (response) => {
			registryResponse = response;
		},
	};
}

function env(namespace?: AlertBufferNamespace, overrides: Partial<Env> = {}): Env
{
	return {
		INBOX_GITHUB_TOKEN: INBOX_TOKEN,
		INBOX_REPO: "shubhodeep1/alert-inbox",
		INBOX_BRANCH: "main",
		REGISTRY_URL: DEFAULT_REGISTRY_URL,
		SELF_REPO: SELF,
		FLUSH_SECONDS: "60",
		ALERT_CAPTURE_ALLOWLIST: ALLOWLIST,
		ALERT_BUFFER: namespace,
		...overrides,
	};
}

function formBody(text: string = TEXT): string
{
	const params = new URLSearchParams();
	params.set("chat_id", CHAT_ID);
	params.set("disable_web_page_preview", "true");
	params.set("text", text);
	return params.toString();
}

function sendRequest(headers: Record<string, string> = {}, body: string = formBody(), path: string = SEND_PATH, method = "POST"): Request
{
	return new Request(`${RELAY}${path}`, {
		method,
		headers: { "content-type": "application/x-www-form-urlencoded", ...headers },
		body: method === "GET" ? undefined : body,
	});
}

describe("forwarding", () => {
	it("forwards path, query, body and content-type unchanged and returns Telegram's answer with X-Alert-Relay", async () => {
		const h = harness();
		const telegramBody = JSON.stringify({ ok: true, result: { message_id: 7 } });
		h.setTelegram(() => new Response(telegramBody, { status: 200, headers: { "content-type": "application/json" } }));
		const body = formBody();
		const response = await h.handler(sendRequest({ "X-Alert-Source": "nobody/unregistered" }, body, `${SEND_PATH}?parse_mode=Markdown`), env(fakeNamespace()));
		expect(response.status).toBe(200);
		expect(await response.text()).toBe(telegramBody);
		expect(response.headers.get("X-Alert-Relay")).toBe("1");
		expect(response.headers.get("content-type")).toBe("application/json");
		const forward = h.calls.find((call) => call.url.startsWith(TELEGRAM_API));
		expect(forward?.url).toBe(`${TELEGRAM_API}${SEND_PATH}?parse_mode=Markdown`);
		expect(forward?.init?.method).toBe("POST");
		expect((forward?.init?.headers as Record<string, string>)["content-type"]).toBe("application/x-www-form-urlencoded");
		expect(new TextDecoder().decode(forward?.init?.body as Uint8Array)).toBe(body);
		expect(Object.keys(forward?.init?.headers as Record<string, string>)).toEqual(["content-type"]);
		expect(forward?.init?.signal).toBeDefined();
		expect(h.logs).toContain("ALERT_RELAY forward status=200");
	});

	it.each([400, 403, 429, 500])("passes Telegram status %i through unchanged", async (status) => {
		const h = harness();
		const body = JSON.stringify({ ok: false, error_code: status, description: "nope" });
		h.setTelegram(() => new Response(body, { status, headers: { "content-type": "application/json" } }));
		const namespace = fakeNamespace();
		const response = await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(namespace));
		expect(response.status).toBe(status);
		expect(await response.text()).toBe(body);
		expect(response.headers.get("X-Alert-Relay")).toBe("1");
		expect(namespace.appended).toHaveLength(0);
		expect(h.logs).toContain(`ALERT_RELAY forward status=${status}`);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=telegram_not_ok");
	});

	it.each([
		["GET on sendMessage", SEND_PATH, "GET"],
		["wrong path", "/foo", "POST"],
		["root", "/", "POST"],
		["getUpdates", `/bot${TOKEN}/getUpdates`, "POST"],
		["non-numeric bot id", `/botabc:${SECRET_PART}/sendMessage`, "POST"],
		["short secret", `/bot${BOT_ID}:short/sendMessage`, "POST"],
		["trailing path", `${SEND_PATH}/x`, "POST"],
	])("returns 404 with X-Alert-Relay for %s and never forwards", async (_label, path, method) => {
		const h = harness();
		const response = await h.handler(sendRequest({}, formBody(), path, method), env(fakeNamespace()));
		expect(response.status).toBe(404);
		expect(response.headers.get("X-Alert-Relay")).toBe("1");
		expect(await response.json()).toEqual({ ok: false, error_code: 404, description: "Not Found" });
		expect(h.calls).toHaveLength(0);
		expect(h.logs).toHaveLength(0);
	});

	it("keeps the Telegram forward timeout below the senders' 5 s relay timeout", () => {
		// Senders give up on the relay after 5 s and send direct; a longer
		// forward wait would let one alert be delivered twice.
		expect(FORWARD_TIMEOUT_MS).toBeLessThanOrEqual(4000);
		expect(FORWARD_TIMEOUT_MS).toBeGreaterThan(0);
	});

	it("returns an unmarked 504 on a Telegram timeout so the sender falls back", async () => {
		const h = harness();
		h.setTelegram(() => {
			throw new DOMException(`timed out ${TELEGRAM_API}${SEND_PATH}`, "TimeoutError");
		});
		const namespace = fakeNamespace();
		const response = await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(namespace));
		expect(response.status).toBe(504);
		expect(response.headers.get("X-Alert-Relay")).toBeNull();
		expect(h.logs).toEqual(["ALERT_RELAY forward status=504"]);
		expect(namespace.appended).toHaveLength(0);
	});

	it("returns an unmarked 502 on a network error and does not log the error message", async () => {
		const h = harness();
		h.setTelegram(() => {
			throw new TypeError(`fetch failed for ${TELEGRAM_API}${SEND_PATH}`);
		});
		const response = await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(fakeNamespace()));
		expect(response.status).toBe(502);
		expect(response.headers.get("X-Alert-Relay")).toBeNull();
		expect(h.logs).toEqual(["ALERT_RELAY forward status=502"]);
	});

	it("returns an unmarked 502 and never forwards when the request body cannot be read", async () => {
		const h = harness();
		const request = sendRequest({ "X-Alert-Source": SELF });
		Object.defineProperty(request, "arrayBuffer", {
			value: () => Promise.reject(new TypeError("body read failed")),
		});
		const response = await h.handler(request, env(fakeNamespace()));
		expect(response.status).toBe(502);
		expect(response.headers.get("X-Alert-Relay")).toBeNull();
		expect(h.calls).toHaveLength(0);
		expect(h.logs).toEqual(["ALERT_RELAY forward status=502"]);
	});
});

describe("capture", () => {
	it("queues one record for SELF_REPO on 200 ok:true without SELF_REPO in the registry", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		const response = await h.handler(
			sendRequest({ "X-Alert-Source": `${SELF}/poller`, "X-Alert-Run-Url": `https://github.com/${SELF}/actions/runs/123` }),
			env(namespace),
		);
		expect(response.status).toBe(200);
		expect(namespace.appended).toHaveLength(1);
		expect(namespace.names).toEqual(["inbox"]);
		const { url, body } = namespace.appended[0];
		expect(url).toBe(BUFFER_APPEND_URL);
		const record = body.record;
		expect(Object.keys(record)).toEqual([
			"schema",
			"id",
			"captured_at",
			"level",
			"level_source",
			"source_repo",
			"app",
			"run_url",
			"message",
			"telegram_bot_id",
			"telegram_message_id",
			"seen_by",
		]);
		expect(record.schema).toBe("alert_inbox.v2");
		expect(record.id).toMatch(/^[0-9a-f]{32}$/);
		expect(record.captured_at).toBe("2026-12-08T03:04:05.678Z");
		expect(record.level).toBe("CRITICAL");
		expect(record.level_source).toBe("text");
		expect(record.source_repo).toBe(SELF);
		expect(record.app).toBe("poller");
		expect(record.run_url).toBe(`https://github.com/${SELF}/actions/runs/123`);
		expect(record.message).toBe(TEXT);
		expect(record.telegram_bot_id).toBe(BOT_ID);
		expect(record.telegram_message_id).toBe(42);
		expect(record.seen_by).toBe("relay");
		expect(body.path).toBe(`inbox/2026/12/08/03/${NOW_MS}-shubhodeep1-coding-workflows-${String(record.id).slice(0, 8)}.json`);
		const serialized = JSON.stringify(body);
		expect(serialized).not.toContain(CHAT_ID);
		expect(serialized).not.toContain(SECRET_PART);
		expect(serialized).not.toContain("chat_id");
		expect(h.logs).toContain(`ALERT_RELAY capture outcome=queued reason=none source=${SELF} bot_id=${BOT_ID}`);
	});

	it("captures a registered consumer (case-insensitive) and sends the inbox token only to api.github.com", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": "ACME/Widgets" }), env(namespace));
		expect(namespace.appended).toHaveLength(1);
		const registryCall = h.calls.find((call) => call.url.startsWith("https://api.github.com/"));
		const headers = registryCall?.init?.headers as Record<string, string>;
		expect(headers.authorization).toBe(`Bearer ${INBOX_TOKEN}`);
		expect(headers.accept).toBe("application/vnd.github.raw+json");
	});

	it("never sends the inbox token to a registry outside api.github.com", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": CONSUMER }), env(namespace, { REGISTRY_URL: "https://registry.example.com/list.json" }));
		const registryCall = h.calls.find((call) => call.url.startsWith("https://registry.example.com/"));
		expect((registryCall?.init?.headers as Record<string, string>).authorization).toBeUndefined();
		expect(namespace.appended).toHaveLength(1);
	});

	it("accepts the base64 contents-API envelope", async () => {
		const h = harness();
		h.setRegistry(() => new Response(JSON.stringify({ encoding: "base64", content: `${btoa(JSON.stringify([CONSUMER])).replace(/(.{8})/g, "$1\n")}` }), { status: 200 }));
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": CONSUMER }), env(namespace));
		expect(namespace.appended).toHaveLength(1);
	});

	it("caches the registry for 10 minutes and refetches after the TTL", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		const registryCalls = () => h.calls.filter((call) => !call.url.startsWith(TELEGRAM_API)).length;
		await h.handler(sendRequest({ "X-Alert-Source": CONSUMER }), env(namespace));
		h.clock.now += 60_000;
		await h.handler(sendRequest({ "X-Alert-Source": CONSUMER }), env(namespace));
		expect(registryCalls()).toBe(1);
		h.clock.now += REGISTRY_TTL_MS;
		await h.handler(sendRequest({ "X-Alert-Source": CONSUMER }), env(namespace));
		expect(registryCalls()).toBe(2);
		expect(namespace.appended).toHaveLength(3);
	});

	it("keeps the last good registry when a refetch fails", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": CONSUMER }), env(namespace));
		h.clock.now += REGISTRY_TTL_MS + 1;
		h.setRegistry(() => new Response("oops", { status: 500 }));
		await h.handler(sendRequest({ "X-Alert-Source": CONSUMER }), env(namespace));
		expect(namespace.appended).toHaveLength(2);
	});

	it.each([
		["telegram 200 ok:false", { "X-Alert-Source": SELF }, "telegram_not_ok", () => new Response(JSON.stringify({ ok: false }), { status: 200 })],
		["telegram 403", { "X-Alert-Source": SELF }, "telegram_not_ok", () => new Response(JSON.stringify({ ok: true }), { status: 403 })],
		["missing source", {}, "source_missing", null],
		["malformed source", { "X-Alert-Source": "not a repo" }, "source_invalid", null],
		["source with traversal", { "X-Alert-Source": "a/b/c/d" }, "source_invalid", null],
		["unregistered source", { "X-Alert-Source": "nobody/unregistered" }, "source_unregistered", null],
	])("skips %s without capturing an alert", async (_label, headers, reason, telegram) => {
		const h = harness();
		if (telegram) {
			h.setTelegram(telegram);
		}
		const namespace = fakeNamespace();
		const response = await h.handler(sendRequest(headers as Record<string, string>), env(namespace));
		expect(response.headers.get("X-Alert-Relay")).toBe("1");
		expect(alertAppends(namespace)).toHaveLength(0);
		expect(h.logs).toContain(`ALERT_RELAY capture outcome=skipped reason=${reason}`);
		// A skip after the allow-list leaves one skip record (#11335); a
		// telegram_not_ok skip happens before it and writes nothing.
		expect(namespace.appended).toHaveLength(reason === "telegram_not_ok" ? 0 : 1);
	});

	it("skips when the inbox secret is unset and makes no registry call", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(namespace, { INBOX_GITHUB_TOKEN: undefined }));
		expect(alertAppends(namespace)).toHaveLength(0);
		expect(h.calls.filter((call) => !call.url.startsWith(TELEGRAM_API))).toHaveLength(0);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=inbox_unconfigured");
	});

	it("skips when the registry fails with no cached copy", async () => {
		const h = harness();
		h.setRegistry(() => {
			throw new TypeError("network");
		});
		const namespace = fakeNamespace();
		const response = await h.handler(sendRequest({ "X-Alert-Source": CONSUMER }), env(namespace));
		expect(response.status).toBe(200);
		expect(alertAppends(namespace)).toHaveLength(0);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=registry_unavailable");
	});

	it("captures SELF_REPO without reading the registry", async () => {
		const h = harness();
		h.setRegistry(() => {
			throw new TypeError("network");
		});
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(namespace));
		expect(namespace.appended).toHaveLength(1);
		expect(h.calls.filter((call) => !call.url.startsWith(TELEGRAM_API))).toHaveLength(0);
	});

	it("captures a multipart/form-data body", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		const form = new FormData();
		form.set("chat_id", CHAT_ID);
		form.set("text", "multipart text");
		const encoded = new Response(form);
		const contentType = encoded.headers.get("content-type") ?? "";
		expect(contentType.startsWith("multipart/form-data")).toBe(true);
		await h.handler(sendRequest({ "X-Alert-Source": SELF, "content-type": contentType }, await encoded.text()), env(namespace));
		expect(namespace.appended).toHaveLength(1);
		expect(namespace.appended[0].body.record.message).toBe("multipart text");
	});

	it("captures text sent as a query parameter when the body has none", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": SELF }, `chat_id=${CHAT_ID}`, `${SEND_PATH}?text=${encodeURIComponent("query text")}`), env(namespace));
		expect(namespace.appended).toHaveLength(1);
		expect(namespace.appended[0].body.record.message).toBe("query text");
	});

	it("returns Telegram's answer before capture when an execution context is given", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		const pending: Array<Promise<unknown>> = [];
		const response = await h.handler(sendRequest({ "X-Alert-Source": CONSUMER }), env(namespace), { waitUntil: (promise) => pending.push(promise) });
		expect(response.status).toBe(200);
		expect(pending).toHaveLength(1);
		await Promise.all(pending);
		expect(namespace.appended).toHaveLength(1);
	});

	it("skips when the registry is not a list of strings", async () => {
		const h = harness();
		h.setRegistry(() => new Response(JSON.stringify({ repos: [CONSUMER] }), { status: 200 }));
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": CONSUMER }), env(namespace));
		expect(alertAppends(namespace)).toHaveLength(0);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=registry_unavailable");
	});

	it("skips with text_missing for an empty text and buffer_unavailable without a binding", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": SELF }, "chat_id=1"), env(namespace));
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=text_missing");
		await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(undefined));
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=buffer_unavailable");
		expect(alertAppends(namespace)).toHaveLength(0);
	});

	it("logs buffer_error when the buffer refuses and still returns Telegram's answer", async () => {
		const h = harness();
		const response = await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(fakeNamespace(500)));
		expect(response.status).toBe(200);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=buffer_error");
	});

	it("captures a JSON body", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		await h.handler(
			sendRequest({ "X-Alert-Source": SELF, "content-type": "application/json; charset=utf-8", "X-Alert-Level": "warning" }, JSON.stringify({ chat_id: CHAT_ID, text: "plain text" })),
			env(namespace),
		);
		expect(namespace.appended).toHaveLength(1);
		expect(namespace.appended[0].body.record.message).toBe("plain text");
		expect(namespace.appended[0].body.record.level).toBe("WARNING");
		expect(namespace.appended[0].body.record.level_source).toBe("header");
	});

	it("drops a run URL of another repository", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": SELF, "X-Alert-Run-Url": `https://github.com/${CONSUMER}/actions/runs/123` }), env(namespace));
		expect(namespace.appended[0].body.record.run_url).toBe("");
	});
});

describe("capture gate", () => {
	const ANSWER_HEADERS = { "content-type": "application/json" };

	async function gateCase(
		headers: Record<string, string>,
		overrides: Partial<Env>,
		answer: string = telegramAnswer(),
		namespace = fakeNamespace(),
	): Promise<{ h: Harness; namespace: ReturnType<typeof fakeNamespace> }>
	{
		const h = harness();
		h.setTelegram(() => new Response(answer, { status: 200, headers: ANSWER_HEADERS }));
		const body = formBody();
		const response = await h.handler(sendRequest(headers, body), env(namespace, overrides));
		// Forwarding and the answer to the sender never depend on the gate.
		const forward = h.calls.find((call) => call.url.startsWith(TELEGRAM_API));
		expect(forward?.url).toBe(`${TELEGRAM_API}${SEND_PATH}`);
		expect(new TextDecoder().decode(forward?.init?.body as Uint8Array)).toBe(body);
		expect(response.status).toBe(200);
		expect(await response.text()).toBe(answer);
		expect(response.headers.get("X-Alert-Relay")).toBe("1");
		return { h, namespace };
	}

	const registryCalls = (h: Harness) => h.calls.filter((call) => !call.url.startsWith(TELEGRAM_API)).length;

	it("does not capture a valid but unlisted bot", async () => {
		const { h, namespace } = await gateCase({ "X-Alert-Source": SELF }, { ALERT_CAPTURE_ALLOWLIST: allowlist({ sources: ["@registry"], chat_ids: [CHAT_ID] }, "987654321") });
		expect(alertAppends(namespace)).toHaveLength(0);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=bot_not_allowed");
	});

	it("does not capture a listed bot posting to a chat outside its chat_ids, even when the request chat_id is listed", async () => {
		const { h, namespace } = await gateCase({ "X-Alert-Source": SELF }, {}, telegramAnswer({ chat: { id: -100111 } }));
		expect(alertAppends(namespace)).toHaveLength(0);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=chat_not_allowed");
	});

	it.each([
		["a different bot", { from: { id: 555, is_bot: true } }],
		["no from", { from: undefined }],
		["a string id", { from: { id: BOT_ID } }],
		["a string chat id", { chat: { id: CHAT_ID } }],
	])("does not capture when Telegram's answer names %s", async (_label, result) => {
		const { h, namespace } = await gateCase({ "X-Alert-Source": SELF }, {}, telegramAnswer(result));
		expect(alertAppends(namespace)).toHaveLength(0);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=chat_not_allowed");
	});

	it("does not capture a source outside the bot's sources and makes no registry call", async () => {
		const { h, namespace } = await gateCase({ "X-Alert-Source": "Other/Repo" }, { ALERT_CAPTURE_ALLOWLIST: allowlist({ sources: [CONSUMER], chat_ids: [CHAT_ID] }) });
		expect(alertAppends(namespace)).toHaveLength(0);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=source_not_allowed");
		// The gate makes no registry call; the one call checks whether the skip
		// record may name the source (#11335).
		expect(registryCalls(h)).toBe(1);
		expect(skipAppends(namespace).map((entry) => entry.body.record.source_repo)).toEqual(["other/repo"]);
	});

	it("requires an allow-list entry for SELF_REPO too", async () => {
		const { h, namespace } = await gateCase({ "X-Alert-Source": SELF }, { ALERT_CAPTURE_ALLOWLIST: allowlist({ sources: [CONSUMER], chat_ids: [CHAT_ID] }) });
		expect(alertAppends(namespace)).toHaveLength(0);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=source_not_allowed");
	});

	it("expands @registry to SELF_REPO (no fetch) and registered consumers", async () => {
		const self = await gateCase({ "X-Alert-Source": SELF }, {});
		expect(self.namespace.appended).toHaveLength(1);
		expect(registryCalls(self.h)).toBe(0);
		const consumer = await gateCase({ "X-Alert-Source": CONSUMER }, {});
		expect(consumer.namespace.appended).toHaveLength(1);
		expect(registryCalls(consumer.h)).toBe(1);
		const outside = await gateCase({ "X-Alert-Source": "nobody/unregistered" }, {});
		expect(alertAppends(outside.namespace)).toHaveLength(0);
		expect(outside.h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=source_unregistered");
	});

	it("captures an explicitly listed registered source", async () => {
		const { namespace } = await gateCase({ "X-Alert-Source": `${CONSUMER}/app` }, { ALERT_CAPTURE_ALLOWLIST: allowlist({ sources: [CONSUMER.toUpperCase()], chat_ids: [CHAT_ID] }) });
		expect(namespace.appended).toHaveLength(1);
	});

	it("does not capture a listed source that is not in the registry", async () => {
		const { h, namespace } = await gateCase({ "X-Alert-Source": "nobody/unregistered" }, { ALERT_CAPTURE_ALLOWLIST: allowlist({ sources: ["nobody/unregistered"], chat_ids: [CHAT_ID] }) });
		expect(alertAppends(namespace)).toHaveLength(0);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=source_unregistered");
	});

	it.each([
		["unset", undefined],
		["empty", ""],
		["an empty object", "{}"],
		["invalid JSON", "{nope"],
		["a list", JSON.stringify([BOT_ID])],
		["a non-digit key", JSON.stringify({ bot1: { sources: ["@registry"], chat_ids: [CHAT_ID] } })],
		["one bad source", JSON.stringify({ [BOT_ID]: { sources: ["@registry"], chat_ids: [CHAT_ID] }, "42": { sources: ["a/b/c"], chat_ids: ["1"] } })],
		["a bad chat id", allowlist({ sources: ["@registry"], chat_ids: ["chat"] })],
		["a numeric chat id", allowlist({ sources: ["@registry"], chat_ids: [Number(CHAT_ID)] })],
		["a zero-padded chat id", allowlist({ sources: ["@registry"], chat_ids: ["-0100123"] })],
		["a minus-zero chat id", allowlist({ sources: ["@registry"], chat_ids: ["-0"] })],
		["empty sources", allowlist({ sources: [], chat_ids: [CHAT_ID] })],
		["empty chat_ids", allowlist({ sources: ["@registry"], chat_ids: [] })],
		["an extra key", allowlist({ sources: ["@registry"], chat_ids: [CHAT_ID], note: "x" })],
		["a missing key", allowlist({ sources: ["@registry"] })],
		["a chat id beyond the safe-integer range", allowlist({ sources: ["@registry"], chat_ids: ["-10098765432101234"] })],
	])("captures nothing with an allow-list that is %s", async (_label, raw) => {
		const { h, namespace } = await gateCase({ "X-Alert-Source": SELF }, { ALERT_CAPTURE_ALLOWLIST: raw });
		expect(alertAppends(namespace)).toHaveLength(0);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=allowlist_missing");
	});

	it("re-parses the allow-list when the secret changes", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(namespace, { ALERT_CAPTURE_ALLOWLIST: "{}" }));
		expect(alertAppends(namespace)).toHaveLength(0);
		await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(namespace));
		expect(namespace.appended).toHaveLength(1);
	});

	it("logs rate_limited when the buffer answers 429 and still returns Telegram's answer", async () => {
		const { h, namespace } = await gateCase({ "X-Alert-Source": SELF }, {}, telegramAnswer(), fakeNamespace(429));
		expect(alertAppends(namespace)).toHaveLength(1);
		expect(skipAppends(namespace)).toHaveLength(1);
		expect(h.logs).toContain(`ALERT_RELAY skip_record outcome=rate_limited reason=rate_limited bot_id=${BOT_ID}`);
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=rate_limited");
		expect(h.logs.some((line) => line.includes("outcome=queued"))).toBe(false);
	});

	it("returns 404 for a malformed token and neither forwards nor captures", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		const response = await h.handler(sendRequest({ "X-Alert-Source": SELF }, formBody(), `/bot${BOT_ID}:short!secret_part_long_enough/sendMessage`), env(namespace));
		expect(response.status).toBe(404);
		expect(h.calls).toHaveLength(0);
		expect(alertAppends(namespace)).toHaveLength(0);
	});

	it("parses the bot id from a well-formed token only", () => {
		expect(parseBotId(TOKEN)).toBe(BOT_ID);
		expect(parseBotId(`${BOT_ID}${SECRET_PART}`)).toBeNull();
		expect(parseBotId(`${BOT_ID}:${"a".repeat(19)}`)).toBeNull();
		expect(parseBotId(`${BOT_ID}:${"a".repeat(19)}!`)).toBeNull();
		expect(parseBotId(`${"1".repeat(21)}:${SECRET_PART}`)).toBeNull();
		expect(parseBotId(`abc:${SECRET_PART}`)).toBeNull();
		expect(parseBotId(null)).toBeNull();
	});

	it("parses a valid allow-list", () => {
		const list = parseCaptureAllowlist(JSON.stringify({ [BOT_ID]: { sources: ["@registry", "Acme/Widgets"], chat_ids: [CHAT_ID, "42"] } }));
		const entry = list?.get(BOT_ID);
		expect(entry?.registry).toBe(true);
		expect([...(entry?.repos ?? [])]).toEqual(["acme/widgets"]);
		expect([...(entry?.chatIds ?? [])]).toEqual([CHAT_ID, "42"]);
		expect(parseCaptureAllowlist(undefined)).toBeNull();
	});
});

describe("capture gate log privacy (default export)", () => {
	afterEach(() => {
		vi.unstubAllGlobals();
		vi.restoreAllMocks();
	});

	it("never logs the token, its secret part, the chat id or the text", async () => {
		const lines: string[] = [];
		for (const method of ["log", "info", "warn", "error", "debug"] as const) {
			vi.spyOn(console, method).mockImplementation((...args: unknown[]) => {
				lines.push(args.map(String).join(" "));
			});
		}
		let answer = telegramAnswer();
		vi.stubGlobal("fetch", async (input: string) => {
			if (String(input).startsWith(TELEGRAM_API)) {
				return new Response(answer, { status: 200, headers: { "content-type": "application/json" } });
			}
			return new Response(JSON.stringify([CONSUMER]), { status: 200 });
		});
		const cases: Array<[Record<string, string>, Partial<Env>, string]> = [
			[{ "X-Alert-Source": SELF }, {}, telegramAnswer()],
			[{ "X-Alert-Source": SELF }, { ALERT_CAPTURE_ALLOWLIST: allowlist({ sources: ["@registry"], chat_ids: [CHAT_ID] }, "1") }, telegramAnswer()],
			[{ "X-Alert-Source": SELF }, { ALERT_CAPTURE_ALLOWLIST: "{bad" }, telegramAnswer()],
			[{ "X-Alert-Source": SELF }, {}, telegramAnswer({ chat: { id: -100111 } })],
			[{ "X-Alert-Source": SELF }, {}, telegramAnswer({ from: { id: 1 } })],
			[{ "X-Alert-Source": "nobody/x" }, { ALERT_CAPTURE_ALLOWLIST: allowlist({ sources: [CONSUMER], chat_ids: [CHAT_ID] }) }, telegramAnswer()],
			[{ "X-Alert-Source": CONSUMER }, {}, telegramAnswer()],
		];
		for (const [headers, overrides, telegram] of cases) {
			answer = telegram;
			await worker.fetch(sendRequest(headers), env(fakeNamespace(), overrides));
			await worker.fetch(sendRequest(headers), env(fakeNamespace(429), overrides));
		}
		expect(lines.length).toBeGreaterThan(0);
		for (const line of lines) {
			expect(line.startsWith("ALERT_RELAY ")).toBe(true);
			expect(line).not.toContain(TOKEN);
			expect(line).not.toContain(SECRET_PART);
			expect(line).not.toContain(CHAT_ID);
			expect(line).not.toContain("deploy failed");
			expect(line).not.toContain("/bot");
			expect(line).not.toContain(INBOX_TOKEN);
		}
		for (const reason of ["bot_not_allowed", "allowlist_missing", "chat_not_allowed", "source_not_allowed", "rate_limited"]) {
			expect(lines).toContain(`ALERT_RELAY capture outcome=skipped reason=${reason}`);
		}
	});
});

describe("log privacy", () => {
	let consoleSpies: Array<ReturnType<typeof vi.spyOn>> = [];

	beforeEach(() => {
		consoleSpies = (["log", "info", "warn", "error", "debug"] as const).map((method) => vi.spyOn(console, method).mockImplementation(() => undefined));
	});

	afterEach(() => {
		for (const spy of consoleSpies) {
			spy.mockRestore();
		}
	});

	it("never logs the token, its secret part, the chat id, the text or the path", async () => {
		const scenarios: Array<() => Response> = [
			() => new Response(JSON.stringify({ ok: true, result: { message_id: 1 } }), { status: 200 }),
			() => new Response(JSON.stringify({ ok: false, description: `chat ${CHAT_ID}` }), { status: 400 }),
			() => {
				throw new TypeError(`fetch failed ${TELEGRAM_API}${SEND_PATH}`);
			},
		];
		const allLines: string[] = [];
		for (const telegram of scenarios) {
			for (const headers of [{ "X-Alert-Source": SELF }, { "X-Alert-Source": CONSUMER }, { "X-Alert-Source": "nobody/x" }, {}]) {
				const h = harness();
				h.setTelegram(telegram);
				await h.handler(sendRequest(headers), env(fakeNamespace()));
				await h.handler(sendRequest(headers, formBody(), `/bot${TOKEN}/getUpdates`), env(fakeNamespace()));
				allLines.push(...h.logs);
			}
		}
		for (const spy of consoleSpies) {
			for (const call of spy.mock.calls) {
				allLines.push(call.map(String).join(" "));
			}
		}
		expect(allLines.length).toBeGreaterThan(0);
		for (const line of allLines) {
			expect(line.startsWith("ALERT_RELAY ")).toBe(true);
			expect(line).not.toContain(TOKEN);
			expect(line).not.toContain(SECRET_PART);
			expect(line).not.toContain(CHAT_ID);
			expect(line).not.toContain("deploy failed");
			expect(line).not.toContain("/bot");
			expect(line).not.toContain(INBOX_TOKEN);
		}
	});
});

describe("parseLevel", () => {
	it("uses a valid header and falls through on an invalid one", () => {
		expect(parseLevel("report", "ERROR in text")).toEqual({ level: "REPORT", level_source: "header" });
		expect(parseLevel(" Debug ", "x")).toEqual({ level: "DEBUG", level_source: "header" });
		expect(parseLevel("SEVERE", "ERROR in text")).toEqual({ level: "ERROR", level_source: "text" });
	});

	it.each([
		["CRITICAL: down", "CRITICAL"],
		["🚨 down", "CRITICAL"],
		["ERROR: down", "ERROR"],
		["❌ down", "ERROR"],
		["WARNING: slow", "WARNING"],
		["⚠️ slow", "WARNING"],
		["⚠ slow", "WARNING"],
	])("reads %s from the text", (text, level) => {
		expect(parseLevel(null, text)).toEqual({ level, level_source: "text" });
	});

	it("takes the earliest match", () => {
		expect(parseLevel(null, "⚠️ WARNING then ERROR and CRITICAL")).toEqual({ level: "WARNING", level_source: "text" });
		expect(parseLevel(null, "ERROR before 🚨")).toEqual({ level: "ERROR", level_source: "text" });
	});

	it("matches upper-case whole words only", () => {
		expect(parseLevel(null, "error and Warning")).toEqual({ level: "CRITICAL", level_source: "default" });
		expect(parseLevel(null, "ERRORS and XWARNING")).toEqual({ level: "CRITICAL", level_source: "default" });
	});

	it("ignores a match beyond the first 40 code points", () => {
		const prefix = "🔍".repeat(40);
		expect(parseLevel(null, `${prefix}ERROR`)).toEqual({ level: "CRITICAL", level_source: "default" });
		expect(parseLevel(null, `${"x".repeat(34)} ERROR`)).toEqual({ level: "ERROR", level_source: "text" });
		expect(parseLevel(null, `${"x".repeat(36)} ERROR`)).toEqual({ level: "CRITICAL", level_source: "default" });
		expect(parseLevel(null, `${"x".repeat(34)} ERRORS`)).toEqual({ level: "CRITICAL", level_source: "default" });
	});

	it("defaults to CRITICAL", () => {
		expect(parseLevel(undefined, "all good")).toEqual({ level: "CRITICAL", level_source: "default" });
		expect(parseLevel("", "")).toEqual({ level: "CRITICAL", level_source: "default" });
	});
});

describe("truncateUtf8", () => {
	const byteLength = (text: string) => new TextEncoder().encode(text).length;

	it("keeps short text and cuts ASCII at 4000 bytes", () => {
		expect(truncateUtf8("short")).toBe("short");
		const cut = truncateUtf8("a".repeat(5000));
		expect(cut).toBe("a".repeat(4000));
	});

	it("never splits a multibyte character at the boundary", () => {
		const text = `${"a".repeat(3999)}é${"b".repeat(10)}`;
		const cut = truncateUtf8(text);
		expect(cut).toBe("a".repeat(3999));
		expect(byteLength(cut)).toBeLessThanOrEqual(4000);
		expect(cut).not.toContain("�");
	});

	it("never splits an emoji", () => {
		const text = `${"a".repeat(3998)}🚨🚨`;
		const cut = truncateUtf8(text);
		expect(cut).toBe("a".repeat(3998));
		const exact = truncateUtf8(`${"a".repeat(3996)}🚨🚨`);
		expect(exact).toBe(`${"a".repeat(3996)}🚨`);
		expect(byteLength(exact)).toBe(4000);
		expect(truncateUtf8("€".repeat(2000))).toBe("€".repeat(1333));
	});
});

describe("helpers", () => {
	it("parses sources", () => {
		expect(parseSource("owner/repo")).toEqual({ repo: "owner/repo", app: "" });
		expect(parseSource("owner/repo/app-1")).toEqual({ repo: "owner/repo", app: "app-1" });
		expect(parseSource(`owner/repo/${"a".repeat(65)}`)).toBeNull();
		expect(parseSource("owner")).toBeNull();
		expect(parseSource(null)).toBeNull();
	});

	it("validates run URLs against the source repo", () => {
		expect(validRunUrl("https://github.com/Acme/Widgets/actions/runs/1", "acme/widgets")).toBe("https://github.com/Acme/Widgets/actions/runs/1");
		expect(validRunUrl("https://github.com/acme/widgets/actions/runs/1/attempts/2", "acme/widgets")).toBe("https://github.com/acme/widgets/actions/runs/1/attempts/2");
		expect(validRunUrl("https://github.com/other/widgets/actions/runs/1", "acme/widgets")).toBe("");
		expect(validRunUrl("https://evil.example/acme/widgets/actions/runs/1", "acme/widgets")).toBe("");
		expect(validRunUrl("http://github.com/acme/widgets/actions/runs/1", "acme/widgets")).toBe("");
		expect(validRunUrl(`https://github.com/acme/widgets/actions/runs/1?x=${"a".repeat(600)}`, "acme/widgets")).toBe("");
	});

	it("extracts text from form and JSON bodies only", () => {
		const encode = (text: string) => new TextEncoder().encode(text);
		expect(extractText("application/x-www-form-urlencoded", encode("chat_id=1&text=hi%20there"))).toBe("hi there");
		expect(extractText("application/json", encode('{"text":"hello"}'))).toBe("hello");
		expect(extractText("application/json", encode("{bad"))).toBeNull();
		expect(extractText("text/plain", encode("text=hi"))).toBeNull();
		expect(extractText(null, encode("text=hi"))).toBeNull();
		expect(extractText("application/x-www-form-urlencoded", encode(`text=${"a".repeat(300 * 1024)}`))).toBeNull();
	});

	it("builds records and paths from the allow-list", () => {
		const record = buildRecord({
			id: "0123456789abcdef0123456789abcdef",
			nowMs: NOW_MS,
			level: "ERROR",
			levelSource: "text",
			source: { repo: CONSUMER, app: "a".repeat(80) },
			runUrl: "",
			text: "x".repeat(5000),
			botId: BOT_ID,
			messageId: "12",
		});
		expect((record.app as string).length).toBe(64);
		expect(new TextEncoder().encode(record.message).length).toBe(4000);
		expect(record.telegram_message_id).toBeNull();
		expect(recordPath(NOW_MS, "Acme/Widgets", record.id)).toBe(`inbox/2026/12/08/03/${NOW_MS}-acme-widgets-01234567.json`);
	});
});

describe("Telegram reader routes (#11431)", () => {
	const READER_TOKEN = "reader-shared-secret-value-0123456789";
	const READER_BOT = "777000111";
	const READER_TEXT = "❌ ERROR price-keeper stalled: very private detail";
	const DATE = Math.floor(NOW_MS / 1000) - 120;

	interface BufferCall {
		url: string;
		method: string;
		body: Record<string, unknown> | null;
	}

	function readerNamespace(answer: (call: BufferCall) => Response = () => Response.json({ outcome: "reader_only" }, { status: 202 }))
	{
		const calls: BufferCall[] = [];
		const namespace: AlertBufferNamespace = {
			idFromName: (name: string) => ({ name }),
			get: () => ({
				fetch: async (input: string, init?: RequestInit) => {
					const call = { url: input, method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : null };
					calls.push(call);
					return answer(call);
				},
			}),
		};
		return { namespace, calls };
	}

	function readerRequest(path: string, body: unknown, token: string | null = READER_TOKEN, method = "POST"): Request
	{
		const headers: Record<string, string> = { "content-type": "application/json" };
		if (token !== null) {
			headers.authorization = `Bearer ${token}`;
		}
		return new Request(`${RELAY}${path}`, { method, headers, body: method === "GET" ? undefined : typeof body === "string" ? body : JSON.stringify(body) });
	}

	const captureBody = (overrides: Record<string, unknown> = {}) => ({ bot_id: READER_BOT, message_id: 9001, date: DATE, text: READER_TEXT, ...overrides });

	it("refuses every route with 503 when ALERT_READER_TOKEN is unset, and never calls the buffer", async () => {
		const h = harness();
		const { namespace, calls } = readerNamespace();
		for (const [path, method] of [["/reader/capture", "POST"], ["/reader/cursor?bot=1", "GET"], ["/reader/cursor", "POST"]]) {
			const response = await h.handler(readerRequest(path, captureBody(), READER_TOKEN, method), env(namespace));
			expect(response.status).toBe(503);
			expect(response.headers.get("X-Alert-Relay")).toBeNull();
		}
		expect(calls).toHaveLength(0);
		expect(h.calls).toHaveLength(0);
		expect(h.logs).toContain("ALERT_RELAY reader outcome=refused reason=reader_unconfigured");
	});

	it.each([
		["a wrong token", "not-the-token"],
		["a prefix of the token", READER_TOKEN.slice(0, 10)],
		["no header", null],
	])("answers 401 for %s", async (_label, token) => {
		const h = harness();
		const { namespace, calls } = readerNamespace();
		const response = await h.handler(readerRequest("/reader/capture", captureBody(), token), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
		expect(response.status).toBe(401);
		expect(calls).toHaveLength(0);
		expect(h.logs).toEqual(["ALERT_RELAY reader outcome=refused reason=unauthorized"]);
	});

	it("refuses with 503 when the inbox token or the buffer binding is missing", async () => {
		const h = harness();
		const missingInbox = await h.handler(readerRequest("/reader/capture", captureBody()), env(readerNamespace().namespace, { ALERT_READER_TOKEN: READER_TOKEN, INBOX_GITHUB_TOKEN: undefined }));
		expect(missingInbox.status).toBe(503);
		const missingBuffer = await h.handler(readerRequest("/reader/capture", captureBody()), env(undefined, { ALERT_READER_TOKEN: READER_TOKEN }));
		expect(missingBuffer.status).toBe(503);
		expect(h.logs).toEqual(["ALERT_RELAY reader outcome=refused reason=inbox_unconfigured", "ALERT_RELAY reader outcome=refused reason=buffer_unavailable"]);
	});

	it("answers 404 for unknown reader paths and methods", async () => {
		const h = harness();
		const { namespace } = readerNamespace();
		const unknown = await h.handler(readerRequest("/reader/other", {}), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
		expect(unknown.status).toBe(404);
		const wrongMethod = await h.handler(readerRequest("/reader/capture", {}, READER_TOKEN, "GET"), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
		expect(wrongMethod.status).toBe(404);
	});

	it.each([
		["a non-digit bot id", { bot_id: "bot" }],
		["a zero message id", { message_id: 0 }],
		["a string message id", { message_id: "5" }],
		["a date older than 30 days", { date: DATE - 31 * 24 * 3600 }],
		["a date in the future", { date: Math.floor(NOW_MS / 1000) + 600 }],
		["an empty text", { text: "" }],
		["a text over 16 KiB", { text: "a".repeat(16 * 1024 + 1) }],
	])("answers 400 for %s", async (_label, overrides) => {
		const h = harness();
		const { namespace, calls } = readerNamespace();
		const response = await h.handler(readerRequest("/reader/capture", captureBody(overrides)), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
		expect(response.status).toBe(400);
		expect(calls).toHaveLength(0);
		expect(h.logs).toEqual(["ALERT_RELAY reader outcome=refused reason=invalid_body"]);
	});

	it("answers 400 for invalid JSON and 413 for an oversize body", async () => {
		const h = harness();
		const { namespace } = readerNamespace();
		const bad = await h.handler(readerRequest("/reader/capture", "{nope"), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
		expect(bad.status).toBe(400);
		const big = await h.handler(readerRequest("/reader/capture", JSON.stringify({ pad: "x".repeat(READER_MAX_BODY_BYTES) })), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
		expect(big.status).toBe(413);
	});

	it("stores a reader_only record and logs the miss signal", async () => {
		const h = harness();
		const { namespace, calls } = readerNamespace();
		const response = await h.handler(readerRequest("/reader/capture", captureBody()), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
		expect(response.status).toBe(202);
		expect(await response.json()).toEqual({ ok: true, outcome: "reader_only" });
		expect(response.headers.get("X-Alert-Relay")).toBeNull();
		expect(h.logs).toEqual([`ALERT_RELAY outcome=reader_only bot=${READER_BOT}`]);
		expect(calls).toHaveLength(1);
		expect(calls[0].url).toBe(BUFFER_READER_CAPTURE_URL);
		const body = calls[0].body as { dedup_key: string; path: string; record: Record<string, unknown> };
		expect(body.dedup_key).toBe(await dedupKey(DATE, READER_TEXT));
		const record = body.record;
		expect(record.seen_by).toBe("reader");
		expect(record.telegram_message_id).toBeNull();
		expect(record.telegram_bot_id).toBe(READER_BOT);
		expect(record.source_repo).toBe("");
		expect(record.app).toBe("telegram-reader");
		expect(record.level).toBe("ERROR");
		expect(record.level_source).toBe("text");
		expect(record.message).toBe(READER_TEXT);
		expect(body.path).toBe(`inbox/2026/12/08/03/${NOW_MS}-reader-${READER_BOT}-${String(record.id).slice(0, 8)}.json`);
		expect(h.calls).toHaveLength(0);
	});

	it("maps the buffer's duplicate, 429 and error answers", async () => {
		const cases: Array<[() => Response, number, string]> = [
			[() => Response.json({ outcome: "duplicate" }, { status: 200 }), 200, `ALERT_RELAY reader outcome=duplicate bot=${READER_BOT}`],
			[() => Response.json({ error: "rate_limited" }, { status: 429 }), 429, `ALERT_RELAY reader outcome=refused reason=rate_limited bot=${READER_BOT}`],
			[() => Response.json({ error: "x" }, { status: 500 }), 502, `ALERT_RELAY reader outcome=refused reason=buffer_error bot=${READER_BOT}`],
			[() => {
				throw new TypeError("boom");
			}, 502, `ALERT_RELAY reader outcome=refused reason=buffer_error bot=${READER_BOT}`],
		];
		for (const [answer, status, line] of cases) {
			const h = harness();
			const { namespace } = readerNamespace(answer);
			const response = await h.handler(readerRequest("/reader/capture", captureBody()), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
			expect(response.status).toBe(status);
			expect(h.logs).toEqual([line]);
		}
	});

	it("passes the cursor GET and POST through to the buffer", async () => {
		const h = harness();
		const { namespace, calls } = readerNamespace((call) => Response.json({ cursor: call.method === "GET" ? 41 : 42 }));
		const get = await h.handler(readerRequest(`/reader/cursor?bot=${READER_BOT}`, null, READER_TOKEN, "GET"), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
		expect(get.status).toBe(200);
		expect(await get.json()).toEqual({ ok: true, cursor: 41 });
		expect(calls[0].url).toBe(`${BUFFER_READER_CURSOR_URL}?bot=${READER_BOT}`);
		const post = await h.handler(readerRequest("/reader/cursor", { bot_id: READER_BOT, message_id: 42 }), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
		expect(post.status).toBe(200);
		expect(await post.json()).toEqual({ ok: true, cursor: 42 });
		expect(calls[1]).toEqual({ url: BUFFER_READER_CURSOR_URL, method: "POST", body: { bot_id: READER_BOT, message_id: 42 } });
		const bad = await h.handler(readerRequest("/reader/cursor?bot=abc", null, READER_TOKEN, "GET"), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
		expect(bad.status).toBe(400);
		const lower = await h.handler(readerRequest("/reader/cursor", { bot_id: READER_BOT, message_id: -1 }), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
		expect(lower.status).toBe(400);
		expect(calls).toHaveLength(2);
	});

	it("sends a dedup key from Telegram's date and text on the relay send path", async () => {
		const h = harness();
		h.setTelegram(() => new Response(telegramAnswer({ date: DATE, text: "rendered text" }), { status: 200, headers: { "content-type": "application/json" } }));
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(namespace));
		expect(namespace.appended[0].body).toHaveProperty("dedup_key", await dedupKey(DATE, "rendered text"));
	});

	it("falls back to the request text for the dedup key when the answer has none, and omits it without a date", async () => {
		const h = harness();
		h.setTelegram(() => new Response(telegramAnswer({ date: DATE, text: undefined }), { status: 200, headers: { "content-type": "application/json" } }));
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(namespace));
		expect(namespace.appended[0].body).toHaveProperty("dedup_key", await dedupKey(DATE, TEXT));
		const h2 = harness();
		const plain = fakeNamespace();
		await h2.handler(sendRequest({ "X-Alert-Source": SELF }), env(plain));
		expect(plain.appended[0].body).not.toHaveProperty("dedup_key");
	});

	it("computes the dedup key and reader path helpers", async () => {
		const known = await dedupKey(1700000000, "hello");
		expect(known).toMatch(/^[0-9a-f]{64}$/);
		const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode("1700000000\nhello")));
		expect(known).toBe(Array.from(digest, (byte) => byte.toString(16).padStart(2, "0")).join(""));
		expect(await dedupKey(1700000000, "hello!")).not.toBe(known);
		expect(await dedupKey(1700000001, "hello")).not.toBe(known);
		expect(readerRecordPath(NOW_MS, "42", "abcdef0123456789abcdef0123456789")).toBe(`inbox/2026/12/08/03/${NOW_MS}-reader-42-abcdef01.json`);
	});

	it("compares reader tokens in constant time and fails closed", async () => {
		expect(await readerTokenMatches(READER_TOKEN, READER_TOKEN)).toBe(true);
		expect(await readerTokenMatches(READER_TOKEN, `${READER_TOKEN}x`)).toBe(false);
		expect(await readerTokenMatches(READER_TOKEN, "short")).toBe(false);
		expect(await readerTokenMatches(READER_TOKEN, "")).toBe(false);
		expect(await readerTokenMatches("", "")).toBe(false);
		expect(await readerTokenMatches(undefined, READER_TOKEN)).toBe(false);
		expect(await readerTokenMatches(READER_TOKEN, null)).toBe(false);
	});

	it("never logs the reader token, the text or the record", async () => {
		const lines: string[] = [];
		for (const answer of [
			() => Response.json({ outcome: "reader_only" }, { status: 202 }),
			() => Response.json({ outcome: "duplicate" }, { status: 200 }),
			() => Response.json({}, { status: 429 }),
		]) {
			const h = harness();
			const { namespace } = readerNamespace(answer);
			await h.handler(readerRequest("/reader/capture", captureBody()), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
			await h.handler(readerRequest("/reader/capture", captureBody(), "wrong-token"), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
			await h.handler(readerRequest("/reader/capture", captureBody({ text: "" })), env(namespace, { ALERT_READER_TOKEN: READER_TOKEN }));
			lines.push(...h.logs);
		}
		expect(lines.length).toBeGreaterThan(0);
		for (const line of lines) {
			expect(line.startsWith("ALERT_RELAY ")).toBe(true);
			expect(line).not.toContain(READER_TOKEN);
			expect(line).not.toContain("wrong-token");
			expect(line).not.toContain("private detail");
			expect(line).not.toContain("inbox/");
			expect(line).not.toContain(INBOX_TOKEN);
		}
	});
});

describe("skip records (#11335)", () => {
	const SKIP_KEYS = ["captured_at", "id", "level", "reason", "schema", "source_repo", "telegram_bot_id", "telegram_message_id"];

	function rateLimitedNamespace(): ReturnType<typeof fakeNamespace>
	{
		// The alert append is refused (429), the skip record is accepted.
		const namespace = fakeNamespace();
		const get = namespace.get;
		namespace.get = (id) => {
			const stub = get(id);
			return {
				fetch: async (input: string, init?: RequestInit) => {
					const response = await stub.fetch(input, init);
					const body = JSON.parse(String(init?.body));
					return body.record.schema === "alert_inbox.v2" ? new Response("{}", { status: 429 }) : response;
				},
			};
		};
		return namespace;
	}

	const CASES: Array<[string, Record<string, string>, Partial<Env>, string | null, string, string, () => ReturnType<typeof fakeNamespace>]> = [
		["chat_not_allowed", { "X-Alert-Source": CONSUMER }, {}, telegramAnswer({ chat: { id: -100111 } }), formBody(), CONSUMER, fakeNamespace],
		["source_missing", {}, {}, null, formBody(), "unlisted", fakeNamespace],
		["source_invalid", { "X-Alert-Source": "not a repo" }, {}, null, formBody(), "unlisted", fakeNamespace],
		["source_not_allowed", { "X-Alert-Source": `${CONSUMER.toUpperCase()}/app` }, { ALERT_CAPTURE_ALLOWLIST: allowlist({ sources: [SELF], chat_ids: [CHAT_ID] }) }, null, formBody(), CONSUMER, fakeNamespace],
		["source_unregistered", { "X-Alert-Source": "nobody/unregistered" }, {}, null, formBody(), "unlisted", fakeNamespace],
		["text_missing", { "X-Alert-Source": SELF }, {}, null, `chat_id=${CHAT_ID}`, SELF, fakeNamespace],
		["rate_limited", { "X-Alert-Source": SELF, "X-Alert-Level": "warning" }, {}, null, formBody(), SELF, rateLimitedNamespace],
	];

	it.each(CASES)("writes one skip record for %s with exactly the allowed fields", async (reason, headers, overrides, answer, body, sourceRepo, makeNamespace) => {
		const h = harness();
		if (answer !== null) {
			h.setTelegram(() => new Response(answer, { status: 200, headers: { "content-type": "application/json" } }));
		}
		const namespace = makeNamespace();
		const response = await h.handler(sendRequest(headers, body), env(namespace, overrides));
		expect(response.status).toBe(200);
		expect(response.headers.get("X-Alert-Relay")).toBe("1");
		const skips = skipAppends(namespace);
		expect(skips).toHaveLength(1);
		const { path, record } = skips[0].body;
		expect(Object.keys(record).sort()).toEqual(SKIP_KEYS);
		expect(record).toEqual({
			schema: "alert_inbox.skip.v1",
			id: record.id,
			captured_at: new Date(NOW_MS).toISOString(),
			reason,
			telegram_bot_id: BOT_ID,
			telegram_message_id: 42,
			level: reason === "rate_limited" ? "WARNING" : "CRITICAL",
			source_repo: sourceRepo,
		});
		expect(record.id).toMatch(/^[0-9a-f]{32}$/);
		expect(path).toBe(`skips/2026/12/08/03/${NOW_MS}-${BOT_ID}-${String(record.id).slice(0, 8)}.json`);
		const serialized = JSON.stringify(skips[0].body);
		for (const secret of [TOKEN, SECRET_PART, CHAT_ID, "deploy failed", INBOX_TOKEN, "/bot", "not a repo", "/app"]) {
			expect(serialized).not.toContain(secret);
		}
		expect(h.logs).toContain(`ALERT_RELAY capture outcome=skipped reason=${reason}`);
		expect(h.logs.filter((line) => line.startsWith("ALERT_RELAY skip_record"))).toEqual([
			`ALERT_RELAY skip_record outcome=queued reason=${reason} bot_id=${BOT_ID}`,
		]);
	});

	it("writes a registry_unavailable skip record as unlisted without a second registry call", async () => {
		const h = harness();
		h.setRegistry(() => {
			throw new TypeError("network");
		});
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": CONSUMER }), env(namespace));
		expect(skipAppends(namespace).map((entry) => [entry.body.record.reason, entry.body.record.source_repo])).toEqual([["registry_unavailable", "unlisted"]]);
		expect(h.calls.filter((call) => !call.url.startsWith(TELEGRAM_API))).toHaveLength(1);
	});

	it("writes unlisted for an unregistered source the bot was not allowed to claim", async () => {
		const h = harness();
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": "evil/forged" }), env(namespace, { ALERT_CAPTURE_ALLOWLIST: allowlist({ sources: [SELF], chat_ids: [CHAT_ID] }) }));
		expect(skipAppends(namespace).map((entry) => [entry.body.record.reason, entry.body.record.source_repo])).toEqual([["source_not_allowed", "unlisted"]]);
	});

	it("writes a null message id when Telegram's answer has none", async () => {
		const h = harness();
		h.setTelegram(() => new Response(telegramAnswer({ message_id: "x", chat: { id: -100111 } }), { status: 200 }));
		const namespace = fakeNamespace();
		await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(namespace));
		expect(skipAppends(namespace)[0].body.record.telegram_message_id).toBeNull();
	});

	it.each([
		["telegram_not_ok", {}, () => new Response(JSON.stringify({ ok: false }), { status: 200 })],
		["bad_token", {}, null],
		["allowlist_missing", { ALERT_CAPTURE_ALLOWLIST: undefined }, null],
		["bot_not_allowed", { ALERT_CAPTURE_ALLOWLIST: allowlist({ sources: ["@registry"], chat_ids: [CHAT_ID] }, "987654321") }, null],
		["inbox_unconfigured", { INBOX_GITHUB_TOKEN: undefined }, null],
		["buffer_error", {}, null],
	])("writes no skip record for %s", async (reason, overrides, telegram) => {
		const h = harness();
		if (telegram) {
			h.setTelegram(telegram);
		}
		const namespace = fakeNamespace(reason === "buffer_error" ? 500 : 202);
		if (reason === "bad_token") {
			// ROUTE_RE refuses a malformed token before capture runs at all.
			const response = await h.handler(sendRequest({ "X-Alert-Source": SELF }, formBody(), `/bot${BOT_ID}:short/sendMessage`), env(namespace));
			expect(response.status).toBe(404);
		} else {
			await h.handler(sendRequest({ "X-Alert-Source": SELF }), env(namespace, overrides as Partial<Env>));
			expect(h.logs).toContain(`ALERT_RELAY capture outcome=skipped reason=${reason}`);
		}
		expect(skipAppends(namespace)).toHaveLength(0);
		expect(h.logs.some((line) => line.startsWith("ALERT_RELAY skip_record"))).toBe(false);
	});

	it("writes no skip record without the buffer binding or the inbox secret", async () => {
		const h = harness();
		await h.handler(sendRequest({}), env(undefined));
		expect(h.logs).toContain("ALERT_RELAY capture outcome=skipped reason=source_missing");
		const namespace = fakeNamespace();
		await h.handler(sendRequest({}), env(namespace, { INBOX_GITHUB_TOKEN: " " }));
		expect(namespace.appended).toHaveLength(0);
		expect(h.logs.some((line) => line.startsWith("ALERT_RELAY skip_record"))).toBe(false);
	});

	it("logs failed and rate_limited buffer answers without throwing", async () => {
		const h = harness();
		await h.handler(sendRequest({}), env(fakeNamespace(500)));
		await h.handler(sendRequest({}), env(fakeNamespace(429)));
		expect(h.logs).toContain(`ALERT_RELAY skip_record outcome=failed reason=source_missing bot_id=${BOT_ID}`);
		expect(h.logs).toContain(`ALERT_RELAY skip_record outcome=rate_limited reason=source_missing bot_id=${BOT_ID}`);
	});

	it("builds skip records and paths from the allow-list", () => {
		expect(SKIP_RECORD_REASONS).toEqual(["chat_not_allowed", "source_missing", "source_invalid", "source_not_allowed", "registry_unavailable", "source_unregistered", "text_missing", "rate_limited"]);
		const record = buildSkipRecord({ id: "ab".repeat(16), nowMs: NOW_MS, reason: "text_missing", botId: BOT_ID, messageId: 1.5, level: "ERROR", sourceRepo: "not a repo" });
		expect(record.telegram_message_id).toBeNull();
		expect(record.source_repo).toBe("unlisted");
		expect(skipRecordPath(NOW_MS, BOT_ID, "ab".repeat(16))).toBe(`skips/2026/12/08/03/${NOW_MS}-${BOT_ID}-abababab.json`);
	});
});
