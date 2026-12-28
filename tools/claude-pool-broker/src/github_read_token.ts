/**
 * Read-only GitHub App installation-token minter (issue #12406, project #12405,
 * docs/plans/github-app-read-allowance-plan.md Phase 1 step 1).
 *
 * Given App settings and a list of repository names, mint an installation
 * access token that can only read. This module is not wired to a route yet:
 * a later issue adds `POST /v1/github-read-token` to `src/index.ts` and imports
 * the helpers below.
 *
 * This module must not import from `src/index.ts`: the route issue makes
 * `index.ts` import this file, and a back-import would create a cycle. The
 * GitHub header values and the timeout are therefore duplicated here, each
 * commented with its twin in `index.ts`.
 *
 * The module never logs and never puts a key, JWT, token, thrown error or
 * response body into a result. Every failure reason is a fixed string literal.
 */

export const GITHUB_API_ROOT = "https://api.github.com";
// Twin of VERIFY_TIMEOUT_MS in src/index.ts.
export const GITHUB_READ_TOKEN_TIMEOUT_MS = 5000;
export const APP_JWT_BACKDATE_SECONDS = 60;
// GitHub refuses an App JWT whose `exp` is more than 10 minutes ahead; 9 minutes
// leaves 60 s of clock-skew margin.
export const APP_JWT_LIFETIME_SECONDS = 540;
// GitHub's documented upper bound for the `repositories` array.
export const MAX_TOKEN_REPOSITORIES = 500;
export const READ_PERMISSIONS: Readonly<Record<string, "read">> = Object.freeze({
	metadata: "read",
	contents: "read",
	issues: "read",
	pull_requests: "read",
	actions: "read",
	checks: "read",
	statuses: "read",
});
export const PKCS8_PEM_HEADER = "-----BEGIN PRIVATE KEY-----";
export const PKCS8_PEM_FOOTER = "-----END PRIVATE KEY-----";
export const PKCS1_PEM_HEADER = "-----BEGIN RSA PRIVATE KEY-----";

// Twins of the values in githubReadHeaders() inside createHandler in src/index.ts.
const GITHUB_ACCEPT = "application/vnd.github+json";
const GITHUB_API_VERSION = "2022-11-28";
const GITHUB_USER_AGENT = "claude-pool-broker";

const NUMERIC_ID_RE = /^[1-9][0-9]{0,19}$/;
const REPOSITORY_NAME_RE = /^[A-Za-z0-9._-]{1,100}$/;
const BASE64_RE = /^[A-Za-z0-9+/]+={0,2}$/;
// Whitespace or ASCII control characters (including DEL).
const TOKEN_FORBIDDEN_RE = /[\s\x00-\x1f\x7f]/;

export interface GithubReadAppSettings {
	appId: string;
	installationId: string;
	privateKeyPem: string;
}

export interface GithubReadTokenDeps {
	fetch: (input: string, init?: RequestInit) => Promise<Response>;
	// Milliseconds since the epoch, like Deps.now in src/index.ts.
	now: () => number;
	// Test-only override; production callers leave it out (5000 ms).
	timeoutMs?: number;
}

export type GithubReadTokenErrorReason =
	| "timeout"
	| "network"
	| "unauthorized"
	| "forbidden"
	| "not_found"
	| "unprocessable"
	| "rate_limited"
	| "server_error"
	| "http_error"
	| "bad_response"
	| "sign_failed";

export type GithubReadTokenResult =
	| { ok: true; token: string; expires_at: string }
	| { ok: false; kind: "not_configured"; reason: "app_id" | "installation_id" | "key_missing" | "key_format" }
	| { ok: false; kind: "invalid_input"; reason: "invalid_repositories" }
	| { ok: false; kind: "refused"; reason: "write_permission" }
	| { ok: false; kind: "error"; reason: GithubReadTokenErrorReason; http: number | null };

export interface AppJwtClaims {
	iat: number;
	exp: number;
	iss: string;
}

export interface InstallationTokenRequestBody {
	repositories: string[];
	permissions: Record<string, "read">;
}

function base64UrlEncode(bytes: Uint8Array): string
{
	let binary = "";
	for (const byte of bytes) {
		binary += String.fromCharCode(byte);
	}
	return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function base64UrlJson(value: unknown): string
{
	return base64UrlEncode(new TextEncoder().encode(JSON.stringify(value)));
}

/** App JWT claims per GitHub's docs: iat backdated 60 s, exp 9 min ahead, iss = App ID. */
export function buildAppJwtClaims(appId: string, nowMs: number): AppJwtClaims
{
	const nowSeconds = Math.floor(nowMs / 1000);
	return {
		iat: nowSeconds - APP_JWT_BACKDATE_SECONDS,
		exp: nowSeconds + APP_JWT_LIFETIME_SECONDS,
		iss: appId,
	};
}

/**
 * Build the access_tokens request body. Always holds an explicit `repositories`
 * array and an explicit read-only `permissions` object. Returns null for an
 * empty, oversized or malformed list: an omitted or empty `repositories` would
 * give a token for every installed repository, so it is refused, never omitted.
 */
export function buildInstallationTokenRequestBody(repositories: readonly string[]): InstallationTokenRequestBody | null
{
	if (!Array.isArray(repositories) || repositories.length === 0) {
		return null;
	}
	const seen = new Set<string>();
	const names: string[] = [];
	for (const name of repositories) {
		if (typeof name !== "string" || !REPOSITORY_NAME_RE.test(name) || name === "." || name === "..") {
			return null;
		}
		if (!seen.has(name)) {
			seen.add(name);
			names.push(name);
		}
	}
	if (names.length === 0 || names.length > MAX_TOKEN_REPOSITORIES) {
		return null;
	}
	return { repositories: names, permissions: { ...READ_PERMISSIONS } };
}

/**
 * Check the `permissions` object in GitHub's answer. Any value other than
 * exactly "read" (write, admin, or anything GitHub adds later) is refused.
 * A missing, non-object, array or empty object fails closed as bad_response.
 */
export function checkGrantedPermissions(permissions: unknown): { ok: true } | { ok: false; reason: "write_permission" | "bad_response" }
{
	if (permissions === null || typeof permissions !== "object" || Array.isArray(permissions)) {
		return { ok: false, reason: "bad_response" };
	}
	const entries = Object.entries(permissions as Record<string, unknown>);
	if (entries.length === 0) {
		return { ok: false, reason: "bad_response" };
	}
	for (const [, value] of entries) {
		if (value !== "read") {
			return { ok: false, reason: "write_permission" };
		}
	}
	return { ok: true };
}

/**
 * Import a PKCS#8 PEM RSA private key for RS256 signing. A PKCS#1 key
 * (`-----BEGIN RSA PRIVATE KEY-----`) is refused as key_format: it is converted
 * to PKCS#8 when the owner sets the secret, not at runtime. Errors are dropped,
 * never logged or returned.
 */
export async function importAppPrivateKey(pem: unknown): Promise<{ ok: true; key: CryptoKey } | { ok: false; reason: "key_missing" | "key_format" }>
{
	if (typeof pem !== "string" || pem.trim() === "") {
		return { ok: false, reason: "key_missing" };
	}
	if (pem.includes(PKCS1_PEM_HEADER)) {
		return { ok: false, reason: "key_format" };
	}
	const start = pem.indexOf(PKCS8_PEM_HEADER);
	const end = pem.indexOf(PKCS8_PEM_FOOTER);
	if (start < 0 || end < 0 || end <= start) {
		return { ok: false, reason: "key_format" };
	}
	const body = pem.slice(start + PKCS8_PEM_HEADER.length, end).replace(/\s+/g, "");
	if (body === "" || !BASE64_RE.test(body)) {
		return { ok: false, reason: "key_format" };
	}
	try {
		const binary = atob(body);
		const der = Uint8Array.from(binary, (ch) => ch.charCodeAt(0));
		const key = await crypto.subtle.importKey(
			"pkcs8",
			der,
			{ name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
			false,
			["sign"],
		);
		return { ok: true, key };
	} catch {
		return { ok: false, reason: "key_format" };
	}
}

/** Sign an RS256 App JWT (base64url, no padding) with WebCrypto. */
export async function buildAppJwt(appId: string, key: CryptoKey, nowMs: number): Promise<string>
{
	const signingInput = `${base64UrlJson({ alg: "RS256", typ: "JWT" })}.${base64UrlJson(buildAppJwtClaims(appId, nowMs))}`;
	const signature = await crypto.subtle.sign(
		"RSASSA-PKCS1-v1_5",
		key,
		new TextEncoder().encode(signingInput),
	);
	return `${signingInput}.${base64UrlEncode(new Uint8Array(signature))}`;
}

function mapHttpError(response: Response): GithubReadTokenErrorReason
{
	const status = response.status;
	if (status === 401) {
		return "unauthorized";
	}
	// A secondary rate limit answers 403 with retry-after while x-ratelimit-remaining is not "0".
	if (status === 429 || (status === 403 && (response.headers.get("x-ratelimit-remaining") === "0" || response.headers.has("retry-after")))) {
		return "rate_limited";
	}
	if (status === 403) {
		return "forbidden";
	}
	if (status === 404) {
		return "not_found";
	}
	if (status === 422) {
		return "unprocessable";
	}
	if (status >= 500 && status <= 599) {
		return "server_error";
	}
	return "http_error";
}

/**
 * Mint a read-only installation token for the given repository names.
 * Returns {token, expires_at} only when GitHub granted nothing but read
 * permissions. The token's length and format are not assumed.
 */
export async function mintGithubReadToken(
	settings: GithubReadAppSettings,
	repositories: readonly string[],
	deps: GithubReadTokenDeps,
): Promise<GithubReadTokenResult>
{
	const appId = settings?.appId;
	const installationId = settings?.installationId;
	if (typeof appId !== "string" || !NUMERIC_ID_RE.test(appId)) {
		return { ok: false, kind: "not_configured", reason: "app_id" };
	}
	// Digits only, so the URL path cannot be injected into.
	if (typeof installationId !== "string" || !NUMERIC_ID_RE.test(installationId)) {
		return { ok: false, kind: "not_configured", reason: "installation_id" };
	}
	const imported = await importAppPrivateKey(settings.privateKeyPem);
	if (!imported.ok) {
		return { ok: false, kind: "not_configured", reason: imported.reason };
	}
	const body = buildInstallationTokenRequestBody(repositories);
	if (body === null) {
		return { ok: false, kind: "invalid_input", reason: "invalid_repositories" };
	}
	let jwt: string;
	try {
		jwt = await buildAppJwt(appId, imported.key, deps.now());
	} catch {
		return { ok: false, kind: "error", reason: "sign_failed", http: null };
	}

	const controller = new AbortController();
	const timer = setTimeout(() => controller.abort(), deps.timeoutMs ?? GITHUB_READ_TOKEN_TIMEOUT_MS);
	let status: number;
	let text: string;
	try {
		let response: Response;
		try {
			response = await deps.fetch(`${GITHUB_API_ROOT}/app/installations/${installationId}/access_tokens`, {
				method: "POST",
				headers: {
					accept: GITHUB_ACCEPT,
					"x-github-api-version": GITHUB_API_VERSION,
					"user-agent": GITHUB_USER_AGENT,
					authorization: `Bearer ${jwt}`,
					"content-type": "application/json",
				},
				body: JSON.stringify(body),
				signal: controller.signal,
			});
		} catch {
			return { ok: false, kind: "error", reason: controller.signal.aborted ? "timeout" : "network", http: null };
		}
		status = response.status;
		if (status < 200 || status > 299) {
			// The error body is never read into the result; it is cancelled so the
			// connection is released now, not at garbage collection.
			const reason = mapHttpError(response);
			try {
				void response.body?.cancel().catch(() => {});
			} catch {
				// Ignored: cancelling is best effort.
			}
			return { ok: false, kind: "error", reason, http: status };
		}
		try {
			text = await response.text();
		} catch {
			return { ok: false, kind: "error", reason: controller.signal.aborted ? "timeout" : "network", http: status };
		}
	} finally {
		clearTimeout(timer);
	}

	let parsed: unknown;
	try {
		parsed = JSON.parse(text);
	} catch {
		return { ok: false, kind: "error", reason: "bad_response", http: status };
	}
	if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
		return { ok: false, kind: "error", reason: "bad_response", http: status };
	}
	const answer = parsed as Record<string, unknown>;
	const permissionCheck = checkGrantedPermissions(answer.permissions);
	if (!permissionCheck.ok) {
		// The token is dropped and never returned.
		if (permissionCheck.reason === "write_permission") {
			return { ok: false, kind: "refused", reason: "write_permission" };
		}
		return { ok: false, kind: "error", reason: "bad_response", http: status };
	}
	const token = answer.token;
	const expiresAt = answer.expires_at;
	if (typeof token !== "string" || token === "" || TOKEN_FORBIDDEN_RE.test(token)) {
		return { ok: false, kind: "error", reason: "bad_response", http: status };
	}
	// An expiry that is not in the future (deps.now() is in ms, like Date.parse) is refused.
	if (typeof expiresAt !== "string" || expiresAt === "" || !Number.isFinite(Date.parse(expiresAt)) || Date.parse(expiresAt) <= deps.now()) {
		return { ok: false, kind: "error", reason: "bad_response", http: status };
	}
	return { ok: true, token, expires_at: expiresAt };
}
