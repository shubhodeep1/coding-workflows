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
	RATE_PREFIX,
	RECORD_PREFIX,
	botQuotaBytes,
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
