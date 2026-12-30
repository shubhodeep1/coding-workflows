import { describe, expect, it } from "vitest";
import {
	AlertBuffer,
	BUFFERED_BYTES_KEY,
	DEFAULT_BOT_QUOTA_BYTES,
	DEFAULT_CAPTURE_PER_BOT_PER_MIN,
	FLUSH_BACKOFF_UNTIL_KEY,
	FLUSH_BYTES,
	GITHUB_API,
	MAX_BUFFER_BYTES,
	MAX_RECORD_BYTES,
	CAP_EXPIRY_PREFIX,
	CAP_PREFIX,
	DEFAULT_READER_CAPTURE_PER_BOT_PER_MIN,
	DEFAULT_READER_DEDUP_RETENTION_HOURS,
	RATE_PREFIX,
	READER_CURSOR_PREFIX,
	READER_RATE_PREFIX,
	RECORD_PREFIX,
	SKIP_RATE_PREFIX,
	SKIP_RECORD_REASONS,
	botQuotaBytes,
	readerCapturePerBotPerMin,
	readerDedupRetentionHours,
	capturePerBotPerMin,
	flushSeconds,
	type AlertBufferEnv,
	type AlertBufferStorageLike,
} from "../src/buffer";

const NOW_MS = Date.UTC(2026, 11, 8, 3, 4, 5, 678);
const TOKEN = "github_pat_inbox_secret_value";
const PARENT_SHA = "a".repeat(40);
const BASE_TREE = "b".repeat(40);
const TREE_SHA = "c".repeat(40);
const COMMIT_SHA = "d".repeat(40);
const ENV: AlertBufferEnv = { INBOX_GITHUB_TOKEN: TOKEN, INBOX_REPO: "shubhodeep1/alert-inbox", INBOX_BRANCH: "main", FLUSH_SECONDS: "60" };
/** Many appends from one bot in one minute: lift the per-bot rate limit. */
const BULK_ENV: AlertBufferEnv = { ...ENV, CAPTURE_PER_BOT_PER_MIN: "100000" };

class FakeStorage implements AlertBufferStorageLike
{
	data = new Map<string, unknown>();
	alarm: number | null = null;
	alarmSets: number[] = [];

	async get(key: string): Promise<unknown>
	{
		return this.data.get(key);
	}

	async put(key: string, value: unknown): Promise<void>
	{
		this.data.set(key, structuredClone(value));
	}

	async delete(keys: string[]): Promise<number>
	{
		expect(keys.length).toBeLessThanOrEqual(128);
		let count = 0;
		for (const key of keys) {
			count += this.data.delete(key) ? 1 : 0;
		}
		return count;
	}

	async list(options: { prefix: string; limit?: number }): Promise<Map<string, unknown>>
	{
		const keys = [...this.data.keys()].filter((key) => key.startsWith(options.prefix)).sort();
		return new Map(keys.slice(0, options.limit ?? keys.length).map((key) => [key, structuredClone(this.data.get(key))]));
	}

	async setAlarm(scheduledTime: number): Promise<void>
	{
		this.alarm = scheduledTime;
		this.alarmSets.push(scheduledTime);
	}

	async getAlarm(): Promise<number | null>
	{
		return this.alarm;
	}

	recordKeys(): string[]
	{
		return [...this.data.keys()].filter((key) => key.startsWith(RECORD_PREFIX)).sort();
	}
}

interface Call {
	url: string;
	method: string;
	headers: Record<string, string>;
	body: Record<string, unknown> | null;
}

type Responder = (call: Call, index: number) => Response | Promise<Response>;

function githubOk(call: Call): Response
{
	if (call.method === "GET") {
		return Response.json({ commit: { sha: PARENT_SHA, commit: { tree: { sha: BASE_TREE } } } });
	}
	if (call.url.endsWith("/git/trees")) {
		return Response.json({ sha: TREE_SHA }, { status: 201 });
	}
	if (call.url.endsWith("/git/commits")) {
		return Response.json({ sha: COMMIT_SHA }, { status: 201 });
	}
	return Response.json({ ref: "refs/heads/main", object: { sha: COMMIT_SHA } });
}

function setup(env: AlertBufferEnv = ENV, responder: Responder = githubOk)
{
	const storage = new FakeStorage();
	const calls: Call[] = [];
	const logs: string[] = [];
	const clock = { now: NOW_MS };
	let current = responder;
	const buffer = new AlertBuffer({ storage }, env, {
		fetch: async (input: string, init?: RequestInit) => {
			const call: Call = {
				url: input,
				method: init?.method ?? "GET",
				headers: init?.headers as Record<string, string>,
				body: init?.body ? JSON.parse(String(init.body)) : null,
			};
			calls.push(call);
			return current(call, calls.length - 1);
		},
		now: () => clock.now,
		log: (line: string) => {
			logs.push(line);
		},
	});
	return {
		storage,
		calls,
		logs,
		clock,
		buffer,
		setResponder: (next: Responder) => {
			current = next;
		},
	};
}

let counter = 0;

function makeRecord(message = "hello", repo = "acme/widgets", botId = "123")
{
	counter += 1;
	const id = `${counter.toString(16).padStart(8, "0")}${"0".repeat(24)}`;
	const [owner, name] = repo.split("/");
	const path = `inbox/2026/12/08/03/${NOW_MS}-${owner}-${name}-${id.slice(0, 8)}.json`;
	const record = {
		schema: "alert_inbox.v2",
		id,
		captured_at: new Date(NOW_MS).toISOString(),
		level: "ERROR",
		level_source: "text",
		source_repo: repo,
		app: "",
		run_url: "",
		message,
		telegram_bot_id: botId,
		telegram_message_id: 1,
	};
	return { path, record };
}

async function append(buffer: AlertBuffer, entry = makeRecord()): Promise<Response>
{
	return buffer.fetch(new Request("https://alert-buffer/append", { method: "POST", body: JSON.stringify(entry) }));
}

describe("append", () => {
	it("stores the record, sets the alarm once and does not reset it", async () => {
		const t = setup();
		const first = makeRecord();
		expect((await append(t.buffer, first)).status).toBe(202);
		expect(t.storage.alarm).toBe(NOW_MS + 60_000);
		t.clock.now += 5_000;
		expect((await append(t.buffer)).status).toBe(202);
		expect(t.storage.alarmSets).toEqual([NOW_MS + 60_000]);
		const keys = t.storage.recordKeys();
		expect(keys).toHaveLength(2);
		expect(keys[0]).toBe(`rec:${String(NOW_MS).padStart(15, "0")}:${first.record.id}`);
		const stored = t.storage.data.get(keys[0]) as { path: string; content: string; bytes: number };
		expect(stored.path).toBe(first.path);
		expect(stored.content).toBe(`${JSON.stringify(first.record)}\n`);
		expect(t.storage.data.get(BUFFERED_BYTES_KEY)).toBe(stored.bytes * 2);
		expect(t.calls).toHaveLength(0);
	});

	it("honours FLUSH_SECONDS and defaults invalid values to 60", async () => {
		expect(flushSeconds("5")).toBe(5);
		expect(flushSeconds("0")).toBe(60);
		expect(flushSeconds("abc")).toBe(60);
		expect(flushSeconds(undefined)).toBe(60);
		const t = setup({ ...ENV, FLUSH_SECONDS: "5" });
		await append(t.buffer);
		expect(t.storage.alarm).toBe(NOW_MS + 5_000);
	});

	it("flushes at once (immediate alarm) when 200 KB is buffered", async () => {
		const t = setup(BULK_ENV);
		const message = "m".repeat(3900);
		let appended = 0;
		while (appended * 4000 < FLUSH_BYTES + 8000) {
			await append(t.buffer, makeRecord(message));
			appended += 1;
		}
		expect(t.storage.alarm).toBe(NOW_MS);
		await t.buffer.alarm();
		expect(t.calls.map((call) => call.method)).toEqual(["GET", "POST", "POST", "PATCH"]);
		expect(t.storage.recordKeys()).toHaveLength(0);
	});

	it("keeps the failed-flush backoff when appends pass 200 KB", async () => {
		const t = setup(BULK_ENV);
		const message = "m".repeat(3900);
		let appended = 0;
		while (appended * 4000 < FLUSH_BYTES + 8000) {
			await append(t.buffer, makeRecord(message));
			appended += 1;
		}
		t.setResponder((call) => (call.method === "GET" ? Response.json({}, { status: 500 }) : githubOk(call)));
		await t.buffer.alarm();
		expect(t.storage.alarm).toBe(NOW_MS + 60_000);
		t.clock.now += 1_000;
		await append(t.buffer, makeRecord(message));
		expect(t.storage.alarm).toBe(NOW_MS + 60_000);
		t.clock.now = NOW_MS + 60_001;
		t.setResponder(githubOk);
		await append(t.buffer, makeRecord(message));
		expect(t.storage.alarm).toBe(NOW_MS + 60_001);
		await t.buffer.alarm();
		expect(t.storage.recordKeys()).toHaveLength(0);
		t.storage.alarm = null;
		t.clock.now += 1;
		await append(t.buffer, makeRecord(message));
		expect(t.storage.alarm).toBe(t.clock.now + 60_000);
	});

	it.each([
		["wrong schema", { ...makeRecord(), record: { ...makeRecord().record, schema: "alert_inbox.v1" } }],
		["path outside inbox", { ...makeRecord(), path: "../etc/passwd" }],
		["path traversal", { ...makeRecord(), path: "inbox/../../x.json" }],
		["bad id", { ...makeRecord(), record: { ...makeRecord().record, id: "zz" } }],
		["oversized record", makeRecord("x".repeat(40 * 1024))],
		["missing bot id", { ...makeRecord(), record: { ...makeRecord().record, telegram_bot_id: undefined } }],
		["non-digit bot id", { ...makeRecord(), record: { ...makeRecord().record, telegram_bot_id: "12a" } }],
		["numeric bot id", { ...makeRecord(), record: { ...makeRecord().record, telegram_bot_id: 123 } }],
	])("rejects %s", async (_label, entry) => {
		const t = setup();
		expect((await append(t.buffer, entry as ReturnType<typeof makeRecord>)).status).toBe(400);
		expect(t.storage.recordKeys()).toHaveLength(0);
	});

	it("answers 404 for anything but POST /append", async () => {
		const t = setup();
		expect((await t.buffer.fetch(new Request("https://alert-buffer/append"))).status).toBe(404);
		expect((await t.buffer.fetch(new Request("https://alert-buffer/flush", { method: "POST", body: "{}" }))).status).toBe(404);
	});
});

describe("flush", () => {
	it("runs GET branch, POST tree, POST commit, PATCH ref without force", async () => {
		const t = setup();
		const a = makeRecord("one");
		const b = makeRecord("two", "shubhodeep1/coding-workflows");
		await append(t.buffer, a);
		await append(t.buffer, b);
		await t.buffer.alarm();
		const repo = `${GITHUB_API}/repos/shubhodeep1/alert-inbox`;
		expect(t.calls.map((call) => `${call.method} ${call.url}`)).toEqual([
			`GET ${repo}/branches/main`,
			`POST ${repo}/git/trees`,
			`POST ${repo}/git/commits`,
			`PATCH ${repo}/git/refs/heads/main`,
		]);
		const tree = t.calls[1].body as { base_tree: string; tree: Array<Record<string, string>> };
		expect(tree.base_tree).toBe(BASE_TREE);
		expect(tree.tree.map((entry) => entry.path)).toEqual([a.path, b.path]);
		expect(tree.tree[0]).toEqual({ path: a.path, mode: "100644", type: "blob", content: `${JSON.stringify(a.record)}\n` });
		expect(t.calls[2].body).toEqual({ message: "alert-inbox: 2 records", tree: TREE_SHA, parents: [PARENT_SHA] });
		expect(t.calls[3].body).toEqual({ sha: COMMIT_SHA, force: false });
		for (const call of t.calls) {
			expect(call.headers.authorization).toBe(`Bearer ${TOKEN}`);
			expect(call.headers["user-agent"]).toBe("alert-relay");
			expect(call.headers["x-github-api-version"]).toBe("2022-11-28");
		}
		expect(t.logs).toEqual(["ALERT_RELAY flush outcome=written records=2"]);
		expect(t.storage.recordKeys()).toHaveLength(0);
		expect(t.storage.data.get(BUFFERED_BYTES_KEY)).toBe(0);
	});

	it("retries from GET branch after a 422 and rewrites the same paths", async () => {
		const t = setup();
		const entry = makeRecord();
		await append(t.buffer, entry);
		let patches = 0;
		t.setResponder((call) => {
			if (call.method === "PATCH") {
				patches += 1;
				if (patches === 1) {
					return Response.json({ message: "Update is not a fast forward" }, { status: 422 });
				}
			}
			return githubOk(call);
		});
		await t.buffer.alarm();
		expect(t.calls).toHaveLength(8);
		expect(t.calls[4].method).toBe("GET");
		const trees = t.calls.filter((call) => call.url.endsWith("/git/trees")).map((call) => (call.body as { tree: Array<{ path: string }> }).tree.map((item) => item.path));
		expect(trees).toEqual([[entry.path], [entry.path]]);
		expect(t.logs).toEqual(["ALERT_RELAY flush outcome=retry records=1", "ALERT_RELAY flush outcome=written records=1"]);
		expect(t.storage.recordKeys()).toHaveLength(0);
	});

	it("gives up after three retries, keeps the records and sets the alarm again", async () => {
		const t = setup();
		await append(t.buffer);
		t.storage.alarm = null;
		t.setResponder((call) => (call.method === "PATCH" ? Response.json({ message: "Update is not a fast forward" }, { status: 422 }) : githubOk(call)));
		t.clock.now += 60_000;
		await t.buffer.alarm();
		expect(t.calls).toHaveLength(16);
		expect(t.logs).toEqual([
			"ALERT_RELAY flush outcome=retry records=1",
			"ALERT_RELAY flush outcome=retry records=1",
			"ALERT_RELAY flush outcome=retry records=1",
			"ALERT_RELAY flush outcome=failed records=1 reason=not_fast_forward",
		]);
		expect(t.storage.recordKeys()).toHaveLength(1);
		expect(t.storage.alarm).toBe(t.clock.now + 60_000);
	});

	it("fails at once with http_422 on a 422 that is not a fast-forward conflict", async () => {
		const t = setup();
		await append(t.buffer);
		t.setResponder((call) => (call.method === "PATCH" ? Response.json({ message: "Validation Failed" }, { status: 422 }) : githubOk(call)));
		await t.buffer.alarm();
		expect(t.calls).toHaveLength(4);
		expect(t.logs).toEqual(["ALERT_RELAY flush outcome=failed records=1 reason=http_422"]);
		expect(t.storage.recordKeys()).toHaveLength(1);
	});

	it.each([
		[404, "GET"],
		[409, "GET"],
		[500, "POST"],
		[403, "PATCH"],
	])("fails with http_%i and keeps the records", async (status, method) => {
		const t = setup();
		await append(t.buffer);
		t.setResponder((call) => (call.method === method ? Response.json({ message: "secret detail" }, { status }) : githubOk(call)));
		await t.buffer.alarm();
		expect(t.logs).toEqual([`ALERT_RELAY flush outcome=failed records=1 reason=http_${status}`]);
		expect(t.storage.recordKeys()).toHaveLength(1);
	});

	it("never throws from alarm() and logs a fixed reason on an exception", async () => {
		const t = setup();
		await append(t.buffer);
		t.setResponder(() => {
			throw new TypeError(`fetch failed ${GITHUB_API} ${TOKEN}`);
		});
		await expect(t.buffer.alarm()).resolves.toBeUndefined();
		expect(t.logs).toEqual(["ALERT_RELAY flush outcome=failed records=1 reason=error"]);
		expect(t.storage.recordKeys()).toHaveLength(1);
	});

	it("still sets the retry alarm when the backoff marker write fails", async () => {
		const t = setup();
		await append(t.buffer);
		t.storage.alarm = null;
		const put = t.storage.put.bind(t.storage);
		t.storage.put = async (key: string, value: unknown) => {
			if (key === FLUSH_BACKOFF_UNTIL_KEY) {
				throw new Error("storage unavailable");
			}
			return put(key, value);
		};
		t.setResponder((call) => (call.method === "GET" ? Response.json({}, { status: 500 }) : githubOk(call)));
		await expect(t.buffer.alarm()).resolves.toBeUndefined();
		expect(t.storage.alarm).toBe(NOW_MS + 60_000);
		expect(t.storage.recordKeys()).toHaveLength(1);
		expect(t.logs).toEqual(["ALERT_RELAY flush outcome=failed records=1 reason=http_500"]);
	});

	it("rejects with a fixed error when no retry alarm can be set", async () => {
		const t = setup();
		await append(t.buffer);
		t.storage.setAlarm = async () => {
			throw new Error(`storage ${TOKEN}`);
		};
		t.setResponder((call) => (call.method === "GET" ? Response.json({}, { status: 500 }) : githubOk(call)));
		await expect(t.buffer.alarm()).rejects.toThrow(/^alert_relay_reschedule_failed$/);
		expect(t.storage.recordKeys()).toHaveLength(1);
		for (const line of t.logs) {
			expect(line).not.toContain(TOKEN);
		}
	});

	it("makes no GitHub call without the secret", async () => {
		const t = setup({ ...ENV, INBOX_GITHUB_TOKEN: undefined });
		await append(t.buffer);
		await t.buffer.alarm();
		expect(t.calls).toHaveLength(0);
		expect(t.storage.recordKeys()).toHaveLength(1);
	});

	it("keeps a record appended while a flush awaits GitHub", async () => {
		const t = setup();
		await append(t.buffer);
		const late = makeRecord("late");
		let injected = false;
		t.setResponder(async (call) => {
			if (call.method === "PATCH" && !injected) {
				injected = true;
				t.clock.now += 1;
				await append(t.buffer, late);
			}
			return githubOk(call);
		});
		t.storage.alarm = null;
		await t.buffer.alarm();
		const keys = t.storage.recordKeys();
		expect(keys).toHaveLength(1);
		expect(keys[0].endsWith(late.record.id)).toBe(true);
		const stored = t.storage.data.get(keys[0]) as { bytes: number };
		expect(t.storage.data.get(BUFFERED_BYTES_KEY)).toBe(stored.bytes);
		expect(t.storage.alarm).not.toBeNull();
		const flushedTree = t.calls[1].body as { tree: Array<{ path: string }> };
		expect(flushedTree.tree.map((item) => item.path)).not.toContain(late.path);
	});

	it("does nothing with an empty buffer", async () => {
		const t = setup();
		await t.buffer.alarm();
		expect(t.calls).toHaveLength(0);
		expect(t.logs).toHaveLength(0);
	});
});

describe("cap", () => {
	it("drops the oldest records over 2 MB with a log line", async () => {
		// One bot: lift its rate limit and quota so the global backstop is what drops.
		const t = setup({ ...BULK_ENV, INBOX_GITHUB_TOKEN: undefined, BOT_QUOTA_BYTES: String(4 * MAX_BUFFER_BYTES) });
		const message = "m".repeat(3900);
		const first = makeRecord(message);
		await append(t.buffer, first);
		let count = 1;
		while (count * 4000 < MAX_BUFFER_BYTES + 12_000) {
			t.clock.now += 1;
			await append(t.buffer, makeRecord(message));
			count += 1;
		}
		const keys = t.storage.recordKeys();
		expect(keys.length).toBeLessThan(count);
		expect(keys.some((key) => key.endsWith(first.record.id))).toBe(false);
		const total = t.storage.data.get(BUFFERED_BYTES_KEY) as number;
		expect(total).toBeLessThanOrEqual(MAX_BUFFER_BYTES);
		const dropped = t.logs.filter((line) => line.startsWith("ALERT_RELAY buffer outcome=dropped"));
		expect(dropped.length).toBeGreaterThan(0);
		for (const line of dropped) {
			expect(line).toMatch(/^ALERT_RELAY buffer outcome=dropped records=[0-9]+ reason=over_cap$/);
		}
	});
});

describe("per-bot rate limit", () => {
	it("accepts 30 captures per bot per minute, refuses the 31st without storing it and resets next minute", async () => {
		const t = setup();
		for (let i = 0; i < DEFAULT_CAPTURE_PER_BOT_PER_MIN; i++) {
			expect((await append(t.buffer, makeRecord("a", "acme/widgets", "111"))).status).toBe(202);
		}
		const refused = await append(t.buffer, makeRecord("a", "acme/widgets", "111"));
		expect(refused.status).toBe(429);
		expect(await refused.json()).toEqual({ error: "rate_limited" });
		expect(t.storage.recordKeys()).toHaveLength(DEFAULT_CAPTURE_PER_BOT_PER_MIN);
		// Another bot is unaffected.
		expect((await append(t.buffer, makeRecord("b", "acme/widgets", "222"))).status).toBe(202);
		// The next minute is accepted again.
		t.clock.now = (Math.floor(NOW_MS / 60_000) + 1) * 60_000;
		expect((await append(t.buffer, makeRecord("a", "acme/widgets", "111"))).status).toBe(202);
		expect(t.storage.recordKeys()).toHaveLength(DEFAULT_CAPTURE_PER_BOT_PER_MIN + 2);
		expect(t.storage.data.get(`${RATE_PREFIX}111`)).toEqual({ minute: Math.floor(NOW_MS / 60_000) + 1, count: 1 });
	});

	it("honours CAPTURE_PER_BOT_PER_MIN", async () => {
		const t = setup({ ...ENV, CAPTURE_PER_BOT_PER_MIN: "2" });
		expect((await append(t.buffer)).status).toBe(202);
		expect((await append(t.buffer)).status).toBe(202);
		expect((await append(t.buffer)).status).toBe(429);
	});

	it("never flushes the rate counters", async () => {
		const t = setup();
		await append(t.buffer);
		await t.buffer.alarm();
		const tree = t.calls[1].body as { tree: Array<{ path: string }> };
		expect(tree.tree).toHaveLength(1);
		expect(t.storage.data.has(`${RATE_PREFIX}123`)).toBe(true);
	});

	it("falls back to the defaults for invalid vars", () => {
		expect(capturePerBotPerMin("5")).toBe(5);
		expect(capturePerBotPerMin("0")).toBe(DEFAULT_CAPTURE_PER_BOT_PER_MIN);
		expect(capturePerBotPerMin("-3")).toBe(DEFAULT_CAPTURE_PER_BOT_PER_MIN);
		expect(capturePerBotPerMin("ten")).toBe(DEFAULT_CAPTURE_PER_BOT_PER_MIN);
		expect(capturePerBotPerMin(undefined)).toBe(DEFAULT_CAPTURE_PER_BOT_PER_MIN);
		expect(botQuotaBytes(String(MAX_RECORD_BYTES))).toBe(MAX_RECORD_BYTES);
		expect(botQuotaBytes("1048576")).toBe(1048576);
		expect(botQuotaBytes(String(MAX_RECORD_BYTES - 1))).toBe(DEFAULT_BOT_QUOTA_BYTES);
		expect(botQuotaBytes("0")).toBe(DEFAULT_BOT_QUOTA_BYTES);
		expect(botQuotaBytes("1e6")).toBe(DEFAULT_BOT_QUOTA_BYTES);
		expect(botQuotaBytes(undefined)).toBe(DEFAULT_BOT_QUOTA_BYTES);
	});
});

describe("per-bot quota", () => {
	it("drops only the flooding bot's oldest records and logs bot_quota", async () => {
		const t = setup({ ...BULK_ENV, INBOX_GITHUB_TOKEN: undefined, BOT_QUOTA_BYTES: String(64 * 1024) });
		const message = "m".repeat(3900);
		const victim: string[] = [];
		for (let i = 0; i < 10; i++) {
			const entry = makeRecord(message, "acme/widgets", "222");
			victim.push(entry.record.id);
			await append(t.buffer, entry);
			t.clock.now += 1;
		}
		const firstFlood = makeRecord(message, "acme/widgets", "111");
		await append(t.buffer, firstFlood);
		for (let i = 0; i < 40; i++) {
			t.clock.now += 1;
			await append(t.buffer, makeRecord(message, "acme/widgets", "111"));
		}
		const keys = t.storage.recordKeys();
		for (const id of victim) {
			expect(keys.some((key) => key.endsWith(id))).toBe(true);
		}
		expect(keys.some((key) => key.endsWith(firstFlood.record.id))).toBe(false);
		let floodBytes = 0;
		let total = 0;
		for (const key of keys) {
			const stored = t.storage.data.get(key) as { bytes: number; bot_id: string };
			total += stored.bytes;
			if (stored.bot_id === "111") {
				floodBytes += stored.bytes;
			}
		}
		expect(floodBytes).toBeLessThanOrEqual(64 * 1024);
		expect(t.storage.data.get(BUFFERED_BYTES_KEY)).toBe(total);
		const dropped = t.logs.filter((line) => line.startsWith("ALERT_RELAY capture outcome=dropped"));
		expect(dropped.length).toBeGreaterThan(0);
		for (const line of dropped) {
			expect(line).toMatch(/^ALERT_RELAY capture outcome=dropped reason=bot_quota bot_id=111 records=[0-9]+$/);
		}
		expect(t.logs.some((line) => line.includes("over_cap"))).toBe(false);
	});

	it("does not drop anything while the whole buffer is under the quota", async () => {
		const t = setup({ ...ENV, INBOX_GITHUB_TOKEN: undefined });
		await append(t.buffer);
		await append(t.buffer);
		expect(t.storage.recordKeys()).toHaveLength(2);
		expect(t.logs).toHaveLength(0);
	});
});

describe("log privacy", () => {
	it("never logs the token, a path or record content", async () => {
		const t = setup();
		const entry = makeRecord("very private message body");
		await append(t.buffer, entry);
		t.setResponder((call) => (call.method === "PATCH" ? Response.json({ message: entry.path }, { status: 422 }) : githubOk(call)));
		await t.buffer.alarm();
		t.setResponder(() => {
			throw new Error(`${TOKEN} ${entry.path}`);
		});
		await t.buffer.alarm();
		expect(t.logs.length).toBeGreaterThan(0);
		for (const line of t.logs) {
			expect(line.startsWith("ALERT_RELAY ")).toBe(true);
			expect(line).not.toContain(TOKEN);
			expect(line).not.toContain("inbox/");
			expect(line).not.toContain("private");
		}
	});
});

describe("Telegram reader (#11431)", () => {
	const BOT = "777";
	const KEY = "e".repeat(64);
	const OTHER_KEY = "f".repeat(64);
	const HOUR_MS = 3600 * 1000;

	function readerRecord(message = "reader text", botId = BOT)
	{
		counter += 1;
		const id = `${counter.toString(16).padStart(8, "0")}${"1".repeat(24)}`;
		const path = `inbox/2026/12/08/03/${NOW_MS}-reader-${botId}-${id.slice(0, 8)}.json`;
		const record = { ...makeRecord(message, "acme/widgets", botId).record, id, source_repo: "", app: "telegram-reader", telegram_message_id: null, seen_by: "reader" };
		return { path, record };
	}

	async function readerCapture(buffer: AlertBuffer, entry = readerRecord(), dedupKey = KEY): Promise<Response>
	{
		return buffer.fetch(new Request("https://alert-buffer/reader/capture", { method: "POST", body: JSON.stringify({ ...entry, dedup_key: dedupKey }) }));
	}

	async function relayAppend(buffer: AlertBuffer, dedupKey = KEY, message = "reader text")
	{
		const entry = makeRecord(message, "acme/widgets", BOT);
		const relayEntry = { ...entry, record: { ...entry.record, seen_by: "relay" } };
		const response = await buffer.fetch(new Request("https://alert-buffer/append", { method: "POST", body: JSON.stringify({ ...relayEntry, dedup_key: dedupKey }) }));
		expect(response.status).toBe(202);
		return relayEntry;
	}

	async function cursor(buffer: AlertBuffer, method: "GET" | "POST", messageId?: number, botId = BOT): Promise<Response>
	{
		if (method === "GET") {
			return buffer.fetch(new Request(`https://alert-buffer/reader/cursor?bot=${botId}`));
		}
		return buffer.fetch(new Request("https://alert-buffer/reader/cursor", { method: "POST", body: JSON.stringify({ bot_id: botId, message_id: messageId }) }));
	}

	it("stores a dedup entry for a relay append with a dedup key", async () => {
		const t = setup();
		const entry = await relayAppend(t.buffer);
		const cap = t.storage.data.get(`${CAP_PREFIX}${BOT}:${KEY}`) as Record<string, unknown>;
		expect(cap.seen_by).toBe("relay");
		expect(cap.path).toBe(entry.path);
		expect(cap.rec_key).toBe(t.storage.recordKeys()[0]);
		expect(cap.expires_at).toBe(NOW_MS + DEFAULT_READER_DEDUP_RETENTION_HOURS * HOUR_MS);
		expect(t.storage.data.has(`${CAP_EXPIRY_PREFIX}${String(NOW_MS + 72 * HOUR_MS).padStart(15, "0")}:${BOT}:${KEY}`)).toBe(true);
	});

	it("rewrites a buffered relay record in place as relay+reader and adjusts buffered_bytes", async () => {
		const t = setup();
		await relayAppend(t.buffer);
		const [recKey] = t.storage.recordKeys();
		const before = t.storage.data.get(recKey) as { bytes: number };
		const response = await readerCapture(t.buffer);
		expect(response.status).toBe(200);
		expect(await response.json()).toEqual({ outcome: "duplicate" });
		expect(t.storage.recordKeys()).toEqual([recKey]);
		const after = t.storage.data.get(recKey) as { content: string; bytes: number };
		expect(JSON.parse(after.content).seen_by).toBe("relay+reader");
		expect(t.storage.data.get(BUFFERED_BYTES_KEY)).toBe(after.bytes);
		expect(after.bytes).toBeGreaterThan(before.bytes);
		expect((t.storage.data.get(`${CAP_PREFIX}${BOT}:${KEY}`) as { seen_by: string }).seen_by).toBe("relay+reader");
	});

	it("re-buffers a flushed relay record at its stored path as relay+reader", async () => {
		const t = setup();
		const entry = await relayAppend(t.buffer);
		await t.buffer.alarm();
		expect(t.storage.recordKeys()).toHaveLength(0);
		t.clock.now += 1000;
		expect((await readerCapture(t.buffer)).status).toBe(200);
		const keys = t.storage.recordKeys();
		expect(keys).toHaveLength(1);
		const stored = t.storage.data.get(keys[0]) as { path: string; content: string };
		expect(stored.path).toBe(entry.path);
		expect(JSON.parse(stored.content)).toEqual({ ...entry.record, seen_by: "relay+reader" });
		// A second reader send of the same message writes nothing more.
		expect((await readerCapture(t.buffer)).status).toBe(200);
		expect(t.storage.recordKeys()).toHaveLength(1);
	});

	it("re-appends instead of rewriting in place while a flush runs", async () => {
		const t = setup();
		const entry = await relayAppend(t.buffer);
		const [oldKey] = t.storage.recordKeys();
		t.clock.now += 1;
		(t.buffer as unknown as { flushing: boolean }).flushing = true;
		expect((await readerCapture(t.buffer)).status).toBe(200);
		(t.buffer as unknown as { flushing: boolean }).flushing = false;
		const keys = t.storage.recordKeys();
		expect(keys).toHaveLength(2);
		const newKey = keys.find((key) => key !== oldKey) as string;
		expect((t.storage.data.get(oldKey) as { path: string }).path).toBe(entry.path);
		const fresh = t.storage.data.get(newKey) as { path: string; content: string };
		expect(fresh.path).toBe(entry.path);
		expect(JSON.parse(fresh.content).seen_by).toBe("relay+reader");
		expect((t.storage.data.get(`${CAP_PREFIX}${BOT}:${KEY}`) as { rec_key: string }).rec_key).toBe(newKey);
	});

	it("stores a reader-only record once and answers duplicate for a repeated reader message", async () => {
		const t = setup();
		const first = await readerCapture(t.buffer);
		expect(first.status).toBe(202);
		expect(await first.json()).toEqual({ outcome: "reader_only" });
		expect(t.storage.recordKeys()).toHaveLength(1);
		const again = await readerCapture(t.buffer, readerRecord());
		expect(again.status).toBe(200);
		expect(await again.json()).toEqual({ outcome: "duplicate" });
		expect(t.storage.recordKeys()).toHaveLength(1);
		expect((t.storage.data.get(`${CAP_PREFIX}${BOT}:${KEY}`) as { seen_by: string }).seen_by).toBe("reader");
	});

	it("treats an expired dedup entry as absent", async () => {
		const t = setup();
		await relayAppend(t.buffer);
		await t.buffer.alarm();
		t.clock.now += DEFAULT_READER_DEDUP_RETENTION_HOURS * HOUR_MS;
		const response = await readerCapture(t.buffer);
		expect(response.status).toBe(202);
		expect(await response.json()).toEqual({ outcome: "reader_only" });
	});

	it("rejects reader captures without a dedup key or a reader record", async () => {
		const t = setup();
		const entry = readerRecord();
		const noKey = await t.buffer.fetch(new Request("https://alert-buffer/reader/capture", { method: "POST", body: JSON.stringify(entry) }));
		expect(noKey.status).toBe(400);
		const relayRecord = await readerCapture(t.buffer, { ...entry, record: { ...entry.record, seen_by: "relay" } });
		expect(relayRecord.status).toBe(400);
		expect(t.storage.recordKeys()).toHaveLength(0);
	});

	it("prunes expired dedup entries in chunks of at most 128 and keeps live ones", async () => {
		const t = setup({ ...ENV, INBOX_GITHUB_TOKEN: undefined });
		const expiresOld = NOW_MS - 1;
		for (let i = 0; i < 300; i++) {
			const key = i.toString(16).padStart(64, "0");
			await t.storage.put(`${CAP_PREFIX}${BOT}:${key}`, { path: "p", content: "c", rec_key: "rec:x", seen_by: "relay", expires_at: expiresOld });
			await t.storage.put(`${CAP_EXPIRY_PREFIX}${String(expiresOld).padStart(15, "0")}:${BOT}:${key}`, 1);
		}
		await relayAppend(t.buffer, OTHER_KEY);
		// A key stored again after expiry survives its old index key.
		await t.storage.put(`${CAP_EXPIRY_PREFIX}${String(expiresOld).padStart(15, "0")}:${BOT}:${OTHER_KEY}`, 1);
		const pruned = await t.buffer.pruneCaps();
		expect(pruned).toBe(300);
		expect([...t.storage.data.keys()].filter((key) => key.startsWith(CAP_PREFIX))).toEqual([`${CAP_PREFIX}${BOT}:${OTHER_KEY}`]);
		expect([...t.storage.data.keys()].filter((key) => key.startsWith(CAP_EXPIRY_PREFIX))).toHaveLength(1);
		expect(t.logs).toContain("ALERT_RELAY dedup outcome=pruned entries=300");
	});

	it("prunes from alarm() and still flushes when pruning fails", async () => {
		const t = setup();
		await relayAppend(t.buffer);
		t.clock.now += DEFAULT_READER_DEDUP_RETENTION_HOURS * HOUR_MS;
		await append(t.buffer);
		await t.buffer.alarm();
		expect(t.storage.data.has(`${CAP_PREFIX}${BOT}:${KEY}`)).toBe(false);
		expect(t.logs).toContain("ALERT_RELAY dedup outcome=pruned entries=1");
		const failing = setup();
		await append(failing.buffer);
		const list = failing.storage.list.bind(failing.storage);
		failing.storage.list = async (options) => {
			if (options.prefix === CAP_EXPIRY_PREFIX) {
				throw new Error("storage unavailable");
			}
			return list(options);
		};
		await failing.buffer.alarm();
		expect(failing.logs).toEqual(["ALERT_RELAY dedup outcome=failed reason=error", "ALERT_RELAY flush outcome=written records=1"]);
	});

	it("moves the cursor only forward", async () => {
		const t = setup();
		expect(await (await cursor(t.buffer, "GET")).json()).toEqual({ cursor: 0 });
		expect(await (await cursor(t.buffer, "POST", 50)).json()).toEqual({ cursor: 50 });
		expect(await (await cursor(t.buffer, "POST", 20)).json()).toEqual({ cursor: 50 });
		expect(await (await cursor(t.buffer, "GET")).json()).toEqual({ cursor: 50 });
		expect(t.storage.data.get(`${READER_CURSOR_PREFIX}${BOT}`)).toBe(50);
		expect((await cursor(t.buffer, "POST", 0)).status).toBe(400);
		expect((await cursor(t.buffer, "GET", undefined, "x1")).status).toBe(400);
	});

	it("limits reader captures per bot per minute independently of the relay limit", async () => {
		const t = setup({ ...ENV, CAPTURE_PER_BOT_PER_MIN: "1", READER_CAPTURE_PER_BOT_PER_MIN: "2" });
		expect((await append(t.buffer, makeRecord("a", "acme/widgets", BOT))).status).toBe(202);
		expect((await append(t.buffer, makeRecord("a", "acme/widgets", BOT))).status).toBe(429);
		expect((await readerCapture(t.buffer, readerRecord(), "1".repeat(64))).status).toBe(202);
		expect((await readerCapture(t.buffer, readerRecord(), "2".repeat(64))).status).toBe(202);
		const refused = await readerCapture(t.buffer, readerRecord(), "3".repeat(64));
		expect(refused.status).toBe(429);
		expect(t.storage.data.get(`${READER_RATE_PREFIX}${BOT}`)).toEqual({ minute: Math.floor(NOW_MS / 60_000), count: 2 });
		expect(t.storage.data.get(`${RATE_PREFIX}${BOT}`)).toEqual({ minute: Math.floor(NOW_MS / 60_000), count: 1 });
	});

	it("writes each path once when two buffered records share it", async () => {
		const t = setup();
		const entry = await relayAppend(t.buffer);
		const [recKey] = t.storage.recordKeys();
		const stored = t.storage.data.get(recKey) as Record<string, unknown>;
		await t.storage.put(`${RECORD_PREFIX}${String(NOW_MS + 1).padStart(15, "0")}:${"9".repeat(32)}`, { ...stored, content: "later\n" });
		await t.buffer.alarm();
		const tree = t.calls[1].body as { tree: Array<{ path: string; content: string }> };
		expect(tree.tree).toEqual([{ path: entry.path, mode: "100644", type: "blob", content: "later\n" }]);
		expect(t.storage.recordKeys()).toHaveLength(0);
	});

	it("falls back to the defaults for invalid reader vars", () => {
		expect(readerCapturePerBotPerMin("7")).toBe(7);
		expect(readerCapturePerBotPerMin("0")).toBe(DEFAULT_READER_CAPTURE_PER_BOT_PER_MIN);
		expect(readerCapturePerBotPerMin(undefined)).toBe(DEFAULT_READER_CAPTURE_PER_BOT_PER_MIN);
		expect(readerDedupRetentionHours("96")).toBe(96);
		expect(readerDedupRetentionHours("61")).toBe(61);
		expect(readerDedupRetentionHours("60")).toBe(DEFAULT_READER_DEDUP_RETENTION_HOURS);
		expect(readerDedupRetentionHours("x")).toBe(DEFAULT_READER_DEDUP_RETENTION_HOURS);
		expect(readerDedupRetentionHours(undefined)).toBe(DEFAULT_READER_DEDUP_RETENTION_HOURS);
	});
});

describe("skip records (#11335)", () => {
	function makeSkip(reason = "source_unregistered", botId = "123", overrides: Record<string, unknown> = {}, pathOverride?: string)
	{
		counter += 1;
		const id = `${counter.toString(16).padStart(8, "0")}${"f".repeat(24)}`;
		const path = pathOverride ?? `skips/2026/12/08/03/${NOW_MS}-${botId}-${id.slice(0, 8)}.json`;
		const record: Record<string, unknown> = {
			schema: "alert_inbox.skip.v1",
			id,
			captured_at: new Date(NOW_MS).toISOString(),
			reason,
			telegram_bot_id: botId,
			telegram_message_id: 42,
			level: "WARNING",
			source_repo: "unlisted",
			...overrides,
		};
		return { path, record };
	}

	it.each(SKIP_RECORD_REASONS.map((reason) => [reason]))("accepts a %s skip record and stores it with its bot id", async (reason) => {
		const t = setup();
		const entry = makeSkip(reason);
		expect((await append(t.buffer, entry)).status).toBe(202);
		const keys = t.storage.recordKeys();
		expect(keys).toHaveLength(1);
		const stored = t.storage.data.get(keys[0]) as { path: string; content: string; bot_id: string };
		expect(stored.path).toBe(entry.path);
		expect(stored.bot_id).toBe("123");
		expect(stored.content).toBe(`${JSON.stringify(entry.record)}\n`);
	});

	it("accepts a null message id and a registered source repo", async () => {
		const t = setup();
		expect((await append(t.buffer, makeSkip("text_missing", "123", { telegram_message_id: null, source_repo: "acme/widgets" }))).status).toBe(202);
	});

	it.each([
		["an unknown reason", () => makeSkip("bot_not_allowed")],
		["a pre-allow-list reason", () => makeSkip("telegram_not_ok")],
		["an extra key", () => makeSkip("source_missing", "123", { message: "secret text" })],
		["a missing key", () => { const entry = makeSkip(); delete entry.record.level; return entry; }],
		["a bad bot id", () => makeSkip("source_missing", "12a")],
		["a string message id", () => makeSkip("source_missing", "123", { telegram_message_id: "42" })],
		["a lower-case level", () => makeSkip("source_missing", "123", { level: "warning" })],
		["a raw source", () => makeSkip("source_missing", "123", { source_repo: "not a repo" })],
		["a bad captured_at", () => makeSkip("source_missing", "123", { captured_at: "yesterday" })],
		["an inbox path", () => makeSkip("source_missing", "123", {}, `inbox/2026/12/08/03/${NOW_MS}-acme-widgets-00000000.json`)],
		["another bot's path", () => makeSkip("source_missing", "123", {}, `skips/2026/12/08/03/${NOW_MS}-456-00000000.json`)],
		["a path with another id", () => makeSkip("source_missing", "123", {}, `skips/2026/12/08/03/${NOW_MS}-123-00000000.json`)],
	])("rejects a skip record with %s", async (_label, build) => {
		const t = setup();
		const response = await append(t.buffer, build());
		expect(response.status).toBe(400);
		expect(t.storage.recordKeys()).toHaveLength(0);
	});

	it("counts non-rate_limited skip records on the bot's rate counter", async () => {
		const t = setup({ ...ENV, CAPTURE_PER_BOT_PER_MIN: "2" });
		expect((await append(t.buffer, makeRecord("a", "acme/widgets", "123"))).status).toBe(202);
		expect((await append(t.buffer, makeSkip("source_missing"))).status).toBe(202);
		expect((await append(t.buffer, makeSkip("chat_not_allowed"))).status).toBe(429);
		expect(t.storage.data.get(`${RATE_PREFIX}123`)).toEqual({ minute: Math.floor(NOW_MS / 60_000), count: 2 });
	});

	it("writes at most one rate_limited skip record per bot per minute, outside the rate counter", async () => {
		const t = setup({ ...ENV, CAPTURE_PER_BOT_PER_MIN: "1" });
		expect((await append(t.buffer, makeRecord("a", "acme/widgets", "123"))).status).toBe(202);
		expect((await append(t.buffer, makeRecord("a", "acme/widgets", "123"))).status).toBe(429);
		expect((await append(t.buffer, makeSkip("rate_limited"))).status).toBe(202);
		expect((await append(t.buffer, makeSkip("rate_limited"))).status).toBe(429);
		// Another bot has its own allowance.
		expect((await append(t.buffer, makeSkip("rate_limited", "456"))).status).toBe(202);
		expect(t.storage.data.get(`${RATE_PREFIX}123`)).toEqual({ minute: Math.floor(NOW_MS / 60_000), count: 1 });
		expect(t.storage.data.get(`${SKIP_RATE_PREFIX}123`)).toEqual({ minute: Math.floor(NOW_MS / 60_000), count: 1 });
		t.clock.now = (Math.floor(NOW_MS / 60_000) + 1) * 60_000;
		expect((await append(t.buffer, makeSkip("rate_limited"))).status).toBe(202);
		expect(t.storage.recordKeys()).toHaveLength(4);
	});

	it("drops a flooding bot's oldest skip records under the per-bot quota", async () => {
		// The smallest quota accepted is MAX_RECORD_BYTES; ~230-byte skip records overrun it.
		const t = setup({ ...BULK_ENV, INBOX_GITHUB_TOKEN: undefined, BOT_QUOTA_BYTES: String(MAX_RECORD_BYTES) });
		const first = makeSkip("source_missing", "111");
		await append(t.buffer, first);
		for (let i = 0; i < 200; i++) {
			t.clock.now += 1;
			await append(t.buffer, makeSkip("source_missing", "111"));
		}
		const keys = t.storage.recordKeys();
		expect(keys.some((key) => key.endsWith(first.record.id as string))).toBe(false);
		expect(t.logs.some((line) => line.startsWith("ALERT_RELAY capture outcome=dropped reason=bot_quota bot_id=111"))).toBe(true);
	});

	it("flushes skip records to their skips/ paths next to alert records", async () => {
		const t = setup();
		const alert = makeRecord("one");
		const skipped = makeSkip("source_unregistered");
		await append(t.buffer, alert);
		await append(t.buffer, skipped);
		await t.buffer.alarm();
		const tree = t.calls[1].body as { tree: Array<Record<string, string>> };
		expect(tree.tree.map((entry) => entry.path).sort()).toEqual([alert.path, skipped.path].sort());
		expect(t.logs).toEqual(["ALERT_RELAY flush outcome=written records=2"]);
		expect(t.storage.recordKeys()).toHaveLength(0);
	});
});
