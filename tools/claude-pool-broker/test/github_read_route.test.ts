import { afterEach, beforeAll, describe, expect, it } from "vitest";
import {
	ALLOWED_WORKFLOW_FILES,
	AUDIENCE,
	GITHUB_API,
	GITHUB_READ_AUDIENCE,
	GITHUB_READ_FLEET_WORKFLOW_FILES,
	GITHUB_READ_ROUTE,
	GITHUB_READ_WORKFLOW_FILES,
	ISSUER,
	JWKS_URL,
	REGISTRY_URL,
	createHandler,
	githubReadRepositoryNames,
	type Deps,
	type Env,
} from "../src/index";
import { GITHUB_API_ROOT, READ_PERMISSIONS } from "../src/github_read_token";

// Route tests for POST /v1/github-read-token (issue #12445).

const NOW_MS = Date.UTC(2026, 11, 28, 12, 0, 0);
const NOW = Math.floor(NOW_MS / 1000);
const MINT_URL = `${GITHUB_API_ROOT}/app/installations/456/access_tokens`;
const ISSUED_TOKEN = "ghs_issuedReadOnlyToken0123456789";
const EXPIRES_AT = "2026-12-28T13:00:00Z";
const SELF = "shubhodeep1/coding-workflows";
const PREFIX = "shubhodeep1/coding-workflows/.github/workflows/";

let signingKey: CryptoKeyPair;
let publicJwk: JsonWebKey;
let appPem: string;
let pkcs1Pem: string;

function b64(bytes: Uint8Array): string
{
	let binary = "";
	for (const byte of bytes) {
		binary += String.fromCharCode(byte);
	}
	return btoa(binary);
}

function b64url(bytes: Uint8Array): string
{
	return b64(bytes).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function b64urlJson(value: unknown): string
{
	return b64url(new TextEncoder().encode(JSON.stringify(value)));
}

function claims(overrides: Record<string, unknown> = {}): Record<string, unknown>
{
	return {
		iss: ISSUER,
		aud: GITHUB_READ_AUDIENCE,
		iat: NOW - 30,
		nbf: NOW - 30,
		exp: NOW + 300,
		repository: "shubhodeep1/digital_pa",
		repository_owner: "shubhodeep1",
		job_workflow_ref: `${PREFIX}clarify.yml@refs/heads/main`,
		...overrides,
	};
}

function selfClaims(file: string, overrides: Record<string, unknown> = {}): Record<string, unknown>
{
	return claims({ repository: SELF, job_workflow_ref: `${PREFIX}${file}@refs/heads/main`, ...overrides });
}

async function sign(payload: Record<string, unknown>): Promise<string>
{
	const header = b64urlJson({ alg: "RS256", kid: "key-1", typ: "JWT" });
	const body = b64urlJson(payload);
	const signature = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", signingKey.privateKey, new TextEncoder().encode(`${header}.${body}`));
	return `${header}.${body}.${b64url(new Uint8Array(signature))}`;
}

interface MintCall
{
	body: Record<string, unknown>;
	authorization: string;
}

interface Stub
{
	deps: Deps;
	calls: string[];
	logs: string[];
	mints: MintCall[];
	jwts: string[];
	mintAnswer: { status: number; body: unknown };
	compare: Record<string, { status: number; body?: unknown }>;
}

function stub(): Stub
{
	const calls: string[] = [];
	const logs: string[] = [];
	const mints: MintCall[] = [];
	const compare: Stub["compare"] = {};
	const s: Stub = {
		calls,
		logs,
		mints,
		jwts: [],
		compare,
		mintAnswer: { status: 201, body: { token: ISSUED_TOKEN, expires_at: EXPIRES_AT, permissions: { ...READ_PERMISSIONS } } },
		deps: {
			now: () => NOW_MS,
			log: (line) => logs.push(line),
			fetch: async (input, init) => {
				calls.push(input);
				if (input === JWKS_URL) {
					return Response.json({ keys: [{ ...publicJwk, kid: "key-1", alg: "RS256", use: "sig" }] });
				}
				if (input === REGISTRY_URL) {
					return Response.json(["shubhodeep1/digital_pa", "shubhodeep1/btc_sweeper", "other/x"]);
				}
				if (input.startsWith(`${GITHUB_API}/compare/heads/`)) {
					const key = input.slice(`${GITHUB_API}/compare/heads/`.length).replace(/\?per_page=1$/, "");
					const answer = compare[key] ?? { status: 404, body: { message: "Not Found" } };
					return Response.json(answer.body ?? {}, { status: answer.status });
				}
				if (input.startsWith(`${GITHUB_API}/git/tags/`)) {
					return Response.json({ message: "Not Found" }, { status: 404 });
				}
				if (input === MINT_URL) {
					const headers = (init?.headers ?? {}) as Record<string, string>;
					mints.push({ body: JSON.parse(String(init?.body)) as Record<string, unknown>, authorization: headers.authorization ?? "" });
					return Response.json(s.mintAnswer.body, { status: s.mintAnswer.status });
				}
				return new Response("unexpected", { status: 599 });
			},
		},
	};
	return s;
}

function env(overrides: Partial<Env> = {}): Env
{
	return { GH_READ_APP_ID: "123", GH_READ_APP_INSTALLATION_ID: "456", GH_READ_APP_PRIVATE_KEY: appPem, ...overrides };
}

const stubs: Stub[] = [];

async function call(
	payload: Record<string, unknown>,
	options: { body?: string; env?: Env; method?: string; path?: string; s?: Stub } = {},
): Promise<{ s: Stub; status: number; body: Record<string, unknown> }>
{
	const s = options.s ?? stub();
	stubs.push(s);
	const jwt = await sign(payload);
	s.jwts.push(jwt);
	const method = options.method ?? "POST";
	const init: RequestInit = { method, headers: { authorization: `Bearer ${jwt}` } };
	if (options.body !== undefined && method !== "GET") {
		init.body = options.body;
	}
	const request = new Request(`https://claude-pool-broker.example.workers.dev${options.path ?? GITHUB_READ_ROUTE}`, init);
	const response = await createHandler(s.deps)(request, options.env ?? env());
	expect(response.headers.get("cache-control")).toBe("no-store");
	return { s, status: response.status, body: (await response.json()) as Record<string, unknown> };
}

function routeLines(s: Stub): string[]
{
	return s.logs.filter((line) => line.includes("github_read_token"));
}

beforeAll(async () => {
	const params = { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" };
	signingKey = (await crypto.subtle.generateKey(params, true, ["sign", "verify"])) as CryptoKeyPair;
	publicJwk = await crypto.subtle.exportKey("jwk", signingKey.publicKey);
	const appKey = (await crypto.subtle.generateKey(params, true, ["sign", "verify"])) as CryptoKeyPair;
	const der = new Uint8Array((await crypto.subtle.exportKey("pkcs8", appKey.privateKey)) as ArrayBuffer);
	const lines = b64(der).match(/.{1,64}/g) ?? [];
	appPem = `-----BEGIN PRIVATE KEY-----\n${lines.join("\n")}\n-----END PRIVATE KEY-----\n`;
	pkcs1Pem = `-----BEGIN RSA PRIVATE KEY-----\n${lines.join("\n")}\n-----END RSA PRIVATE KEY-----\n`;
});

afterEach(() => {
	// No log line ever holds the issued token, any line of a PEM, the OIDC JWT
	// or the App JWT the broker signed for GitHub.
	const pemLines = [...appPem.split("\n"), ...pkcs1Pem.split("\n")].filter((line) => line.length > 0 && !line.startsWith("-----"));
	for (const s of stubs) {
		const secrets = [ISSUED_TOKEN, ...pemLines, ...s.jwts, ...s.mints.map((mint) => mint.authorization.replace(/^Bearer /, ""))];
		for (const line of s.logs) {
			for (const secret of secrets) {
				if (secret.length > 0) {
					expect(line).not.toContain(secret);
				}
			}
		}
		for (const mint of s.mints) {
			const repositories = mint.body.repositories;
			expect(Array.isArray(repositories) && repositories.length > 0).toBe(true);
			expect(mint.body.permissions).toEqual({ ...READ_PERMISSIONS });
		}
		expect(routeLines(s)).toHaveLength(1);
	}
	stubs.length = 0;
});

describe("lists", () => {
	it("keeps the GitHub-read list separate from the pool list", () => {
		expect(GITHUB_READ_AUDIENCE).toBe("coding-workflows-github-read");
		expect(GITHUB_READ_AUDIENCE).not.toBe(AUDIENCE);
		expect([...GITHUB_READ_WORKFLOW_FILES]).toEqual([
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
		expect([...GITHUB_READ_FLEET_WORKFLOW_FILES]).toEqual(["orchestrate_poll.yml", "workflow-failure-heal-intake.yml", "workflow-log-analysis.yml"]);
		expect(GITHUB_READ_WORKFLOW_FILES).not.toBe(ALLOWED_WORKFLOW_FILES);
	});

	it("builds repository names for own and fleet", () => {
		expect(githubReadRepositoryNames("shubhodeep1/digital_pa", "own", [])).toEqual(["digital_pa", "coding-workflows"]);
		expect(githubReadRepositoryNames(SELF, "own", [])).toEqual(["coding-workflows"]);
		expect(githubReadRepositoryNames(SELF, "fleet", [SELF, "shubhodeep1/zeta", "shubhodeep1/alpha", "other/x"])).toEqual(["coding-workflows", "alpha", "zeta"]);
	});
});

describe("granted", () => {
	it("gives a consumer job its own repository plus coding-workflows", async () => {
		const { s, status, body } = await call(claims());
		expect(status).toBe(200);
		expect(body).toEqual({ token: ISSUED_TOKEN, expires_at: EXPIRES_AT, repositories: ["digital_pa", "coding-workflows"] });
		expect(s.mints).toHaveLength(1);
		expect(s.mints[0].body.repositories).toEqual(["digital_pa", "coding-workflows"]);
		expect(routeLines(s)).toEqual(["CLAUDE_POOL broker github_read_token repository=shubhodeep1/digital_pa scope=own outcome=granted reason=ok"]);
	});

	it("gives a coding-workflows job coding-workflows only", async () => {
		const { s, status, body } = await call(selfClaims("review_autofix.yml"));
		expect(status).toBe(200);
		expect(body.repositories).toEqual(["coding-workflows"]);
		expect(s.mints[0].body.repositories).toEqual(["coding-workflows"]);
		expect(s.calls).not.toContain(REGISTRY_URL);
	});

	it.each(["", "  ", "{}", '{"scope":"own"}', '{"scope":"own","other":1}'])("treats body %j as own scope", async (text) => {
		const { status, body } = await call(claims(), { body: text });
		expect(status).toBe(200);
		expect(body.repositories).toEqual(["digital_pa", "coding-workflows"]);
	});

	it("trusts a stable-tag job whose signed SHA is an ancestor of main", async () => {
		const sha = "a".repeat(40);
		const s = stub();
		s.compare[`main...${sha}`] = { status: 200, body: { status: "behind" } };
		const { status } = await call(claims({ job_workflow_ref: `${PREFIX}plan.yml@refs/tags/stable`, job_workflow_sha: sha }), { s });
		expect(status).toBe(200);
	});
});

describe("refused", () => {
	it("refuses a wrong audience", async () => {
		const { s, status, body } = await call(claims({ aud: "something-else" }));
		expect([status, body]).toEqual([403, { error: "bad_audience" }]);
		expect(s.mints).toHaveLength(0);
		expect(routeLines(s)).toEqual(["CLAUDE_POOL broker github_read_token repository=unknown scope=own outcome=refused reason=bad_audience"]);
	});

	it("refuses a pool-audience token", async () => {
		const { s, status, body } = await call(claims({ aud: AUDIENCE }));
		expect([status, body]).toEqual([403, { error: "bad_audience" }]);
		expect(s.mints).toHaveLength(0);
	});

	it("refuses a GitHub-read token at /v1/pool", async () => {
		const s = stub();
		const jwt = await sign(claims());
		const request = new Request("https://claude-pool-broker.example.workers.dev/v1/pool", { method: "POST", headers: { authorization: `Bearer ${jwt}` } });
		const response = await createHandler(s.deps)(request, { CLAUDE_POOL_TOKENS: JSON.stringify([{ name: "A", token: "sk-ant-x" }]) });
		expect(response.status).toBe(403);
		expect(await response.json()).toEqual({ error: "bad_audience" });
	});

	it.each([
		[{ repository: "shubhodeep1/not_registered" }, "repo_not_allowed"],
		[{ repository: "other/digital_pa", repository_owner: "other" }, "wrong_owner"],
	])("refuses a wrong repository %j", async (overrides, reason) => {
		const { s, status, body } = await call(claims(overrides));
		expect([status, body]).toEqual([403, { error: reason }]);
		expect(s.mints).toHaveLength(0);
	});

	it("refuses a pool-only workflow file", async () => {
		expect(ALLOWED_WORKFLOW_FILES).toContain("alert-triage.yml");
		const { s, status, body } = await call(claims({ job_workflow_ref: `${PREFIX}alert-triage.yml@refs/heads/main` }));
		expect([status, body]).toEqual([403, { error: "workflow_not_allowed" }]);
		expect(s.mints).toHaveLength(0);
	});

	it("refuses a consumer's own workflow file", async () => {
		const { status, body } = await call(claims({ job_workflow_ref: "shubhodeep1/digital_pa/.github/workflows/clarify.yml@refs/heads/main" }));
		expect([status, body]).toEqual([403, { error: "wrong_workflow" }]);
	});

	it("refuses an untrusted commit", async () => {
		const sha = "b".repeat(40);
		const s = stub();
		s.compare[`main...${sha}`] = { status: 200, body: { status: "diverged" } };
		const { status, body } = await call(claims({ job_workflow_ref: `${PREFIX}clarify.yml@${sha}`, job_workflow_sha: sha }), { s });
		expect([status, body]).toEqual([403, { error: "workflow_sha_unverified" }]);
		expect(s.mints).toHaveLength(0);
	});

	it("refuses a feature-branch ref", async () => {
		const { status, body } = await call(claims({ job_workflow_ref: `${PREFIX}clarify.yml@refs/heads/feature` }));
		expect([status, body]).toEqual([403, { error: "workflow_ref_not_allowed" }]);
	});

	it("refuses a missing bearer token", async () => {
		const s = stub();
		const request = new Request(`https://claude-pool-broker.example.workers.dev${GITHUB_READ_ROUTE}`, { method: "POST" });
		const response = await createHandler(s.deps)(request, env());
		expect(response.status).toBe(403);
		expect(routeLines(s)).toEqual(["CLAUDE_POOL broker github_read_token repository=unknown scope=own outcome=refused reason=missing_token"]);
	});

	it("answers 405 to GET", async () => {
		const { s, status, body } = await call(claims(), { method: "GET" });
		expect([status, body]).toEqual([405, { error: "method_not_allowed" }]);
		expect(s.mints).toHaveLength(0);
	});

	it.each([
		['{"scope":"all"}', "invalid_scope"],
		['{"scope":null}', "invalid_scope"],
		["not json", "invalid_body"],
		["[]", "invalid_body"],
		[`{"scope":"own","pad":"${"x".repeat(2000)}"}`, "invalid_body"],
	])("answers 400 to body %j", async (text, reason) => {
		const { s, status, body } = await call(claims(), { body: text });
		expect([status, body]).toEqual([400, { error: reason }]);
		expect(s.mints).toHaveLength(0);
	});

	it("answers 400 to a chunked body over the cap without Content-Length", async () => {
		const s = stub();
		stubs.push(s);
		const jwt = await sign(claims());
		s.jwts.push(jwt);
		const chunk = new TextEncoder().encode("x".repeat(300));
		const stream = new ReadableStream<Uint8Array>({
			start(controller) {
				for (let i = 0; i < 5; i++) {
					controller.enqueue(chunk);
				}
				controller.close();
			},
		});
		const init = { method: "POST", headers: { authorization: `Bearer ${jwt}` }, body: stream, duplex: "half" } as RequestInit;
		const request = new Request(`https://claude-pool-broker.example.workers.dev${GITHUB_READ_ROUTE}`, init);
		expect(request.headers.get("content-length")).toBeNull();
		const response = await createHandler(s.deps)(request, env());
		expect(response.status).toBe(400);
		expect(await response.json()).toEqual({ error: "invalid_body" });
		expect(s.mints).toHaveLength(0);
	});
});

describe("fleet scope", () => {
	it.each([...GITHUB_READ_FLEET_WORKFLOW_FILES])("works for coding-workflows %s", async (file) => {
		const { s, status, body } = await call(selfClaims(file), { body: '{"scope":"fleet"}' });
		expect(status).toBe(200);
		expect(body.repositories).toEqual(["coding-workflows", "btc_sweeper", "digital_pa"]);
		expect(s.mints[0].body.repositories).toEqual(["coding-workflows", "btc_sweeper", "digital_pa"]);
		expect(routeLines(s)).toEqual([`CLAUDE_POOL broker github_read_token repository=${SELF} scope=fleet outcome=granted reason=ok`]);
	});

	it.each(GITHUB_READ_WORKFLOW_FILES.filter((file) => !GITHUB_READ_FLEET_WORKFLOW_FILES.includes(file)))("is refused for coding-workflows %s", async (file) => {
		const { s, status, body } = await call(selfClaims(file), { body: '{"scope":"fleet"}' });
		expect([status, body]).toEqual([403, { error: "fleet_not_allowed" }]);
		expect(s.mints).toHaveLength(0);
		expect(routeLines(s)).toEqual([`CLAUDE_POOL broker github_read_token repository=${SELF} scope=fleet outcome=refused reason=fleet_not_allowed`]);
	});

	it.each([...GITHUB_READ_FLEET_WORKFLOW_FILES])("is refused for a consumer's job of %s", async (file) => {
		const { s, status, body } = await call(claims({ job_workflow_ref: `${PREFIX}${file}@refs/heads/main` }), { body: '{"scope":"fleet"}' });
		expect([status, body]).toEqual([403, { error: "fleet_not_allowed" }]);
		expect(s.mints).toHaveLength(0);
	});
});

describe("GitHub answer and settings", () => {
	it("refuses an answer with a write permission", async () => {
		const s = stub();
		s.mintAnswer = { status: 201, body: { token: ISSUED_TOKEN, expires_at: EXPIRES_AT, permissions: { ...READ_PERMISSIONS, contents: "write" } } };
		const { status, body } = await call(claims(), { s });
		expect([status, body]).toEqual([503, { error: "github_read_write_permission" }]);
		expect(JSON.stringify(body)).not.toContain(ISSUED_TOKEN);
		expect(routeLines(s)).toEqual(["CLAUDE_POOL broker github_read_token repository=shubhodeep1/digital_pa scope=own outcome=refused reason=write_permission"]);
	});

	it("answers 503 unavailable when GitHub fails", async () => {
		const s = stub();
		s.mintAnswer = { status: 502, body: { message: "bad gateway" } };
		const { status, body } = await call(claims(), { s });
		expect([status, body]).toEqual([503, { error: "github_read_unavailable" }]);
		expect(routeLines(s)).toEqual(["CLAUDE_POOL broker github_read_token repository=shubhodeep1/digital_pa scope=own outcome=error reason=server_error"]);
	});

	it.each([
		[{ GH_READ_APP_ID: undefined }, "app_id"],
		[{ GH_READ_APP_ID: "" }, "app_id"],
		[{ GH_READ_APP_INSTALLATION_ID: undefined }, "installation_id"],
		[{ GH_READ_APP_INSTALLATION_ID: "" }, "installation_id"],
		[{ GH_READ_APP_PRIVATE_KEY: undefined }, "key_missing"],
		[{ GH_READ_APP_PRIVATE_KEY: "" }, "key_missing"],
		[{ GH_READ_APP_PRIVATE_KEY: "pkcs1" }, "key_format"],
	])("answers 503 not configured for %j", async (overrides, reason) => {
		const settings = { ...overrides } as Partial<Env>;
		if (settings.GH_READ_APP_PRIVATE_KEY === "pkcs1") {
			settings.GH_READ_APP_PRIVATE_KEY = pkcs1Pem;
		}
		const { s, status, body } = await call(claims(), { env: env(settings) });
		expect([status, body]).toEqual([503, { error: "github_read_not_configured" }]);
		expect(s.mints).toHaveLength(0);
		expect(s.calls).not.toContain(MINT_URL);
		expect(routeLines(s)).toEqual([`CLAUDE_POOL broker github_read_token repository=shubhodeep1/digital_pa scope=own outcome=error reason=${reason}`]);
	});
});
