import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import {
	APP_JWT_BACKDATE_SECONDS,
	APP_JWT_LIFETIME_SECONDS,
	GITHUB_API_ROOT,
	GITHUB_READ_TOKEN_TIMEOUT_MS,
	MAX_TOKEN_REPOSITORIES,
	READ_PERMISSIONS,
	buildAppJwt,
	buildAppJwtClaims,
	buildInstallationTokenRequestBody,
	checkGrantedPermissions,
	importAppPrivateKey,
	mintGithubReadToken,
	type GithubReadAppSettings,
	type GithubReadTokenDeps,
	type GithubReadTokenResult,
} from "../src/github_read_token";

const NOW_MS = Date.UTC(2026, 11, 28, 12, 0, 0);
const NOW = Math.floor(NOW_MS / 1000);
const TOKEN = "ghs_TESTTOKEN_xyz";
const EXPIRES_AT = "2026-12-28T13:00:00Z";
const ALL_READ = {
	metadata: "read",
	contents: "read",
	issues: "read",
	pull_requests: "read",
	actions: "read",
	checks: "read",
	statuses: "read",
};

let keyPair: CryptoKeyPair;
let pkcs8Pem: string;
let pemBody: string;
let consoleSpies: Array<ReturnType<typeof vi.spyOn>> = [];

interface Call
{
	url: string;
	init: RequestInit | undefined;
}

function toBase64(bytes: Uint8Array): string
{
	let binary = "";
	for (const byte of bytes) {
		binary += String.fromCharCode(byte);
	}
	return btoa(binary);
}

function fromBase64Url(text: string): Uint8Array
{
	const padded = text.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (text.length % 4)) % 4);
	return Uint8Array.from(atob(padded), (ch) => ch.charCodeAt(0));
}

function decodeSegment(text: string): unknown
{
	return JSON.parse(new TextDecoder().decode(fromBase64Url(text)));
}

function settings(overrides: Partial<GithubReadAppSettings> = {}): GithubReadAppSettings
{
	return { appId: "123", installationId: "456", privateKeyPem: pkcs8Pem, ...overrides };
}

function fakeFetch(responder: () => Response | Promise<Response>): { calls: Call[]; deps: GithubReadTokenDeps }
{
	const calls: Call[] = [];
	const deps: GithubReadTokenDeps = {
		fetch: async (url: string, init?: RequestInit) =>
		{
			calls.push({ url, init });
			return responder();
		},
		now: () => NOW_MS,
	};
	return { calls, deps };
}

function okResponse(overrides: Record<string, unknown> = {}): Response
{
	return new Response(JSON.stringify({ token: TOKEN, expires_at: EXPIRES_AT, permissions: { ...ALL_READ }, ...overrides }), { status: 201 });
}

function sentJwt(calls: Call[]): string
{
	const headers = calls[0].init?.headers as Record<string, string>;
	return headers.authorization.replace(/^Bearer /, "");
}

function expectNoSecrets(result: GithubReadTokenResult, jwt: string | null): void
{
	expect(result.ok).toBe(false);
	const serialized = JSON.stringify(result);
	expect(serialized).not.toContain(TOKEN);
	expect(serialized).not.toContain(pemBody.slice(0, 64));
	expect(serialized).not.toContain("PRIVATE KEY");
	if (jwt !== null) {
		expect(serialized).not.toContain(jwt);
		expect(serialized).not.toContain(jwt.split(".")[2]);
	}
}

beforeAll(async () =>
{
	keyPair = await crypto.subtle.generateKey(
		{ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
		true,
		["sign", "verify"],
	) as CryptoKeyPair;
	const der = new Uint8Array(await crypto.subtle.exportKey("pkcs8", keyPair.privateKey) as ArrayBuffer);
	pemBody = toBase64(der);
	const lines = pemBody.match(/.{1,64}/g) ?? [];
	pkcs8Pem = `-----BEGIN PRIVATE KEY-----\n${lines.join("\n")}\n-----END PRIVATE KEY-----\n`;
});

beforeEach(() =>
{
	consoleSpies = [
		vi.spyOn(console, "log").mockImplementation(() => {}),
		vi.spyOn(console, "warn").mockImplementation(() => {}),
		vi.spyOn(console, "error").mockImplementation(() => {}),
		vi.spyOn(console, "info").mockImplementation(() => {}),
		vi.spyOn(console, "debug").mockImplementation(() => {}),
	];
});

afterEach(() =>
{
	// The module never logs: no console call may happen in any test.
	for (const spy of consoleSpies) {
		expect(spy).not.toHaveBeenCalled();
		spy.mockRestore();
	}
	vi.useRealTimers();
});

describe("JWT claims", () =>
{
	it("backdates iat by 60 s, sets exp under 10 minutes ahead and iss to the App ID", () =>
	{
		const claims = buildAppJwtClaims("123", NOW_MS);
		expect(claims).toEqual({ iat: NOW - 60, exp: NOW + 540, iss: "123" });
		expect(APP_JWT_BACKDATE_SECONDS).toBe(60);
		expect(APP_JWT_LIFETIME_SECONDS).toBe(540);
		expect(claims.exp - NOW).toBeLessThanOrEqual(600);
	});

	it("signs an RS256 JWT that verifies with the public key", async () =>
	{
		const imported = await importAppPrivateKey(pkcs8Pem);
		expect(imported.ok).toBe(true);
		if (!imported.ok) {
			return;
		}
		const jwt = await buildAppJwt("123", imported.key, NOW_MS);
		expect(jwt).not.toContain("=");
		const [header, payload, signature] = jwt.split(".");
		expect(decodeSegment(header)).toEqual({ alg: "RS256", typ: "JWT" });
		expect(decodeSegment(payload)).toEqual({ iat: NOW - 60, exp: NOW + 540, iss: "123" });
		const valid = await crypto.subtle.verify(
			"RSASSA-PKCS1-v1_5",
			keyPair.publicKey,
			fromBase64Url(signature),
			new TextEncoder().encode(`${header}.${payload}`),
		);
		expect(valid).toBe(true);
	});

	it("sends the signed JWT as the bearer authorization", async () =>
	{
		const { calls, deps } = fakeFetch(() => okResponse());
		const result = await mintGithubReadToken(settings(), ["repo-a"], deps);
		expect(result.ok).toBe(true);
		const jwt = sentJwt(calls);
		const [header, payload, signature] = jwt.split(".");
		expect(decodeSegment(payload)).toEqual({ iat: NOW - 60, exp: NOW + 540, iss: "123" });
		const valid = await crypto.subtle.verify(
			"RSASSA-PKCS1-v1_5",
			keyPair.publicKey,
			fromBase64Url(signature),
			new TextEncoder().encode(`${header}.${payload}`),
		);
		expect(valid).toBe(true);
	});
});

describe("request body", () =>
{
	it("always sends both repositories and the seven read permissions", async () =>
	{
		const { calls, deps } = fakeFetch(() => okResponse());
		await mintGithubReadToken(settings(), ["repo-b", "repo-a", "repo-b"], deps);
		expect(calls).toHaveLength(1);
		expect(calls[0].url).toBe(`${GITHUB_API_ROOT}/app/installations/456/access_tokens`);
		expect(calls[0].url).toBe("https://api.github.com/app/installations/456/access_tokens");
		expect(calls[0].init?.method).toBe("POST");
		const headers = calls[0].init?.headers as Record<string, string>;
		expect(headers.accept).toBe("application/vnd.github+json");
		expect(headers["x-github-api-version"]).toBe("2022-11-28");
		expect(headers["user-agent"]).toBe("claude-pool-broker");
		expect(headers["content-type"]).toBe("application/json");
		expect(calls[0].init?.signal).toBeInstanceOf(AbortSignal);
		const body = JSON.parse(String(calls[0].init?.body));
		expect(Object.keys(body).sort()).toEqual(["permissions", "repositories"]);
		expect(body.repositories).toEqual(["repo-b", "repo-a"]);
		expect(body.permissions).toEqual(ALL_READ);
	});

	it("builds a fresh copy of the read permissions", () =>
	{
		const body = buildInstallationTokenRequestBody(["repo"]);
		expect(body).toEqual({ repositories: ["repo"], permissions: ALL_READ });
		expect(body?.permissions).not.toBe(READ_PERMISSIONS);
		expect(Object.isFrozen(READ_PERMISSIONS)).toBe(true);
	});

	it("accepts exactly the documented maximum after de-duplication", () =>
	{
		const names = Array.from({ length: MAX_TOKEN_REPOSITORIES }, (_, i) => `r${i}`);
		expect(MAX_TOKEN_REPOSITORIES).toBe(500);
		expect(buildInstallationTokenRequestBody([...names, "r0"])?.repositories).toHaveLength(500);
	});

	it("rejects empty, malformed and oversized lists without fetching", async () =>
	{
		const tooMany = Array.from({ length: 501 }, (_, i) => `r${i}`);
		const bad: unknown[] = [[], ["owner/repo"], [".."], ["."], [""], tooMany, ["a b"], ["x".repeat(101)], [42], "repo"];
		for (const repositories of bad) {
			expect(buildInstallationTokenRequestBody(repositories as string[])).toBeNull();
			const { calls, deps } = fakeFetch(() => okResponse());
			const result = await mintGithubReadToken(settings(), repositories as string[], deps);
			expect(result).toEqual({ ok: false, kind: "invalid_input", reason: "invalid_repositories" });
			expect(calls).toHaveLength(0);
		}
	});
});

describe("write permission refusal", () =>
{
	it("refuses a token granted write or admin", async () =>
	{
		for (const permissions of [{ ...ALL_READ, contents: "write" }, { ...ALL_READ, administration: "admin" }, { metadata: "read", issues: "triage" }]) {
			const { calls, deps } = fakeFetch(() => okResponse({ permissions }));
			const result = await mintGithubReadToken(settings(), ["repo"], deps);
			expect(result).toEqual({ ok: false, kind: "refused", reason: "write_permission" });
			expect(result).not.toHaveProperty("token");
			expectNoSecrets(result, sentJwt(calls));
		}
	});

	it("fails closed when the permissions object is missing or empty", async () =>
	{
		expect(checkGrantedPermissions(undefined)).toEqual({ ok: false, reason: "bad_response" });
		expect(checkGrantedPermissions(null)).toEqual({ ok: false, reason: "bad_response" });
		expect(checkGrantedPermissions({})).toEqual({ ok: false, reason: "bad_response" });
		expect(checkGrantedPermissions(["read"])).toEqual({ ok: false, reason: "bad_response" });
		expect(checkGrantedPermissions("read")).toEqual({ ok: false, reason: "bad_response" });
		expect(checkGrantedPermissions({ contents: "write" })).toEqual({ ok: false, reason: "write_permission" });
		expect(checkGrantedPermissions(ALL_READ)).toEqual({ ok: true });
		const { calls, deps } = fakeFetch(() => okResponse({ permissions: undefined }));
		const result = await mintGithubReadToken(settings(), ["repo"], deps);
		expect(result).toEqual({ ok: false, kind: "error", reason: "bad_response", http: 201 });
		expectNoSecrets(result, sentJwt(calls));
	});
});

describe("errors and timeouts", () =>
{
	it("uses a 5-second default timeout", () =>
	{
		expect(GITHUB_READ_TOKEN_TIMEOUT_MS).toBe(5000);
	});

	it("maps an aborted request to timeout", async () =>
	{
		const calls: Call[] = [];
		const deps: GithubReadTokenDeps = {
			fetch: (url: string, init?: RequestInit) =>
			{
				calls.push({ url, init });
				return new Promise<Response>((_, reject) =>
				{
					init?.signal?.addEventListener("abort", () => reject(new Error(`aborted ${TOKEN}`)));
				});
			},
			now: () => NOW_MS,
			timeoutMs: 20,
		};
		const result = await mintGithubReadToken(settings(), ["repo"], deps);
		expect(result).toEqual({ ok: false, kind: "error", reason: "timeout", http: null });
		expectNoSecrets(result, sentJwt(calls));
	});

	it("aborts after 5000 ms when no timeout override is given", async () =>
	{
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
		let signal: AbortSignal | undefined;
		let markFetched: () => void = () => {};
		const fetched = new Promise<void>((resolve) =>
		{
			markFetched = resolve;
		});
		const deps: GithubReadTokenDeps = {
			fetch: (_url: string, init?: RequestInit) =>
			{
				signal = init?.signal ?? undefined;
				markFetched();
				return new Promise<Response>((_, reject) =>
				{
					init?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
				});
			},
			now: () => NOW_MS,
		};
		const pending = mintGithubReadToken(settings(), ["repo"], deps);
		// Key import and signing finish on real time before fetch is called.
		await fetched;
		expect(signal).toBeDefined();
		await vi.advanceTimersByTimeAsync(4999);
		expect(signal?.aborted).toBe(false);
		await vi.advanceTimersByTimeAsync(1);
		expect(signal?.aborted).toBe(true);
		expect(await pending).toEqual({ ok: false, kind: "error", reason: "timeout", http: null });
	});

	it("maps a thrown fetch to network", async () =>
	{
		const { calls, deps } = fakeFetch(() =>
		{
			throw new Error(`boom ${TOKEN}`);
		});
		const result = await mintGithubReadToken(settings(), ["repo"], deps);
		expect(result).toEqual({ ok: false, kind: "error", reason: "network", http: null });
		expectNoSecrets(result, sentJwt(calls));
	});

	it("maps non-2xx statuses to reason codes", async () =>
	{
		const cases: Array<[number, Record<string, string>, string]> = [
			[401, {}, "unauthorized"],
			[403, {}, "forbidden"],
			[403, { "x-ratelimit-remaining": "0" }, "rate_limited"],
			[403, { "x-ratelimit-remaining": "12", "retry-after": "60" }, "rate_limited"],
			[404, {}, "not_found"],
			[422, {}, "unprocessable"],
			[429, {}, "rate_limited"],
			[500, {}, "server_error"],
			[502, {}, "server_error"],
			[418, {}, "http_error"],
		];
		for (const [status, headers, reason] of cases) {
			const { calls, deps } = fakeFetch(() => new Response(JSON.stringify({ message: `bad ${TOKEN}` }), { status, headers }));
			const result = await mintGithubReadToken(settings(), ["repo"], deps);
			expect(result).toEqual({ ok: false, kind: "error", reason, http: status });
			expectNoSecrets(result, sentJwt(calls));
		}
	});

	it("maps malformed success bodies to bad_response", async () =>
	{
		const bodies: string[] = [
			"not json",
			"null",
			"[]",
			JSON.stringify({ expires_at: EXPIRES_AT, permissions: ALL_READ }),
			JSON.stringify({ token: "", expires_at: EXPIRES_AT, permissions: ALL_READ }),
			JSON.stringify({ token: `${TOKEN}\n`, expires_at: EXPIRES_AT, permissions: ALL_READ }),
			JSON.stringify({ token: `${TOKEN} x`, expires_at: EXPIRES_AT, permissions: ALL_READ }),
			JSON.stringify({ token: 12345, expires_at: EXPIRES_AT, permissions: ALL_READ }),
			JSON.stringify({ token: TOKEN, permissions: ALL_READ }),
			JSON.stringify({ token: TOKEN, expires_at: "not a date", permissions: ALL_READ }),
			JSON.stringify({ token: TOKEN, expires_at: "2026-12-28T11:59:59Z", permissions: ALL_READ }),
			JSON.stringify({ token: TOKEN, expires_at: "2026-12-28T12:00:00Z", permissions: ALL_READ }),
		];
		for (const text of bodies) {
			const { calls, deps } = fakeFetch(() => new Response(text, { status: 201 }));
			const result = await mintGithubReadToken(settings(), ["repo"], deps);
			expect(result).toEqual({ ok: false, kind: "error", reason: "bad_response", http: 201 });
			expectNoSecrets(result, sentJwt(calls));
		}
	});
});

describe("key handling and settings", () =>
{
	it("treats a PKCS#1 key as not configured without fetching", async () =>
	{
		const pkcs1 = `-----BEGIN RSA PRIVATE KEY-----\n${pemBody.slice(0, 64)}\n-----END RSA PRIVATE KEY-----\n`;
		const { calls, deps } = fakeFetch(() => okResponse());
		const result = await mintGithubReadToken(settings({ privateKeyPem: pkcs1 }), ["repo"], deps);
		expect(result).toEqual({ ok: false, kind: "not_configured", reason: "key_format" });
		expect(calls).toHaveLength(0);
		expectNoSecrets(result, null);
		expect(await importAppPrivateKey(pkcs1)).toEqual({ ok: false, reason: "key_format" });
	});

	it("treats a garbage or non-PEM key as key_format", async () =>
	{
		const garbage = [
			"-----BEGIN PRIVATE KEY-----\nAAAAAAAA\n-----END PRIVATE KEY-----\n",
			"-----BEGIN PRIVATE KEY-----\n!!!not base64!!!\n-----END PRIVATE KEY-----\n",
			"-----BEGIN PRIVATE KEY-----\n-----END PRIVATE KEY-----\n",
			"not a pem at all",
			`-----BEGIN PRIVATE KEY-----\n${pemBody}`,
		];
		for (const pem of garbage) {
			const { calls, deps } = fakeFetch(() => okResponse());
			const result = await mintGithubReadToken(settings({ privateKeyPem: pem }), ["repo"], deps);
			expect(result).toEqual({ ok: false, kind: "not_configured", reason: "key_format" });
			expect(calls).toHaveLength(0);
			expectNoSecrets(result, null);
		}
	});

	it("treats an empty key as key_missing", async () =>
	{
		for (const pem of ["", "   ", undefined]) {
			const { calls, deps } = fakeFetch(() => okResponse());
			const result = await mintGithubReadToken(settings({ privateKeyPem: pem as unknown as string }), ["repo"], deps);
			expect(result).toEqual({ ok: false, kind: "not_configured", reason: "key_missing" });
			expect(calls).toHaveLength(0);
		}
	});

	it("rejects non-numeric App and installation IDs", async () =>
	{
		for (const appId of ["abc", "", "0", "12a"]) {
			const { calls, deps } = fakeFetch(() => okResponse());
			const result = await mintGithubReadToken(settings({ appId }), ["repo"], deps);
			expect(result).toEqual({ ok: false, kind: "not_configured", reason: "app_id" });
			expect(calls).toHaveLength(0);
		}
		for (const installationId of ["1/../x", "", "abc", "45 6"]) {
			const { calls, deps } = fakeFetch(() => okResponse());
			const result = await mintGithubReadToken(settings({ installationId }), ["repo"], deps);
			expect(result).toEqual({ ok: false, kind: "not_configured", reason: "installation_id" });
			expect(calls).toHaveLength(0);
		}
	});
});

describe("success", () =>
{
	it("returns exactly token and expires_at", async () =>
	{
		const { deps } = fakeFetch(() => okResponse({ repository_selection: "selected" }));
		const result = await mintGithubReadToken(settings(), ["repo"], deps);
		expect(result).toEqual({ ok: true, token: TOKEN, expires_at: EXPIRES_AT });
		expect(Object.keys(result).sort()).toEqual(["expires_at", "ok", "token"]);
	});

	it("passes a long new-format token through unchanged", async () =>
	{
		const longToken = `ghs_123_${"eyJhbGciOiJSUzI1NiJ9".repeat(20)}.${"a".repeat(300)}.${"b-_".repeat(100)}`;
		const { deps } = fakeFetch(() => okResponse({ token: longToken }));
		const result = await mintGithubReadToken(settings(), ["repo"], deps);
		expect(result).toEqual({ ok: true, token: longToken, expires_at: EXPIRES_AT });
	});
});
