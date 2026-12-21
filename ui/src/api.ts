/*
 * Honest transport — the ONLY fetch path in the app (plan Global Constraints).
 *
 * Rules, non-negotiable:
 *  - Every response checks `res.ok`. A non-2xx can NEVER resolve as success.
 *  - Errors are classified: 'auth' | 'partial' | 'server' | 'network'.
 *  - `failures[]` from the engine's fan-out mutations is surfaced verbatim.
 *  - Bearer token read from localStorage['sanctum.screen.token'] per call
 *    (never cached — a rotated token must take effect on the next request).
 *  - Every request carries `X-Sanctum-Actor: app` for the audit trail.
 *
 * (The live Holocron panel's silent-success bug must not be ported: it
 * rendered green on non-2xx. Here a 502 throws, always.)
 */

import type { Failure } from './types';

export const TOKEN_STORAGE_KEY = 'sanctum.screen.token';

export type ApiErrorKind = 'auth' | 'partial' | 'server' | 'network';

export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  /** HTTP status, or null when the request never reached the server. */
  readonly status: number | null;
  /** Engine fan-out failures, surfaced verbatim (empty unless kind='partial'). */
  readonly failures: Failure[];
  /** Parsed response body when one existed and parsed as JSON. */
  readonly body: unknown;

  constructor(
    kind: ApiErrorKind,
    message: string,
    opts: { status?: number | null; failures?: Failure[]; body?: unknown; cause?: unknown } = {},
  ) {
    super(message);
    this.name = 'ApiError';
    this.kind = kind;
    this.status = opts.status ?? null;
    this.failures = opts.failures ?? [];
    this.body = opts.body;
    if (opts.cause !== undefined) {
      // Error.cause — assigned manually to keep lib target independence.
      (this as { cause?: unknown }).cause = opts.cause;
    }
  }
}

function readToken(): string | null {
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY);
  } catch {
    // Storage can throw in private modes — treat as "no token", never crash.
    return null;
  }
}

/** Read the stored token (Settings pairing QR — same storage the transport uses). */
export function getToken(): string | null {
  return readToken();
}

export function setToken(token: string): void {
  window.localStorage.setItem(TOKEN_STORAGE_KEY, token);
}

export function clearToken(): void {
  window.localStorage.removeItem(TOKEN_STORAGE_KEY);
}

function extractFailures(body: unknown): Failure[] {
  if (
    typeof body === 'object' &&
    body !== null &&
    Array.isArray((body as { failures?: unknown }).failures)
  ) {
    return (body as { failures: Failure[] }).failures;
  }
  return [];
}

function extractErrorMessage(body: unknown, fallback: string): string {
  if (typeof body === 'object' && body !== null) {
    const err = (body as { error?: unknown }).error;
    if (typeof err === 'string' && err.length > 0) return err;
    const status = (body as { status?: unknown }).status;
    if (typeof status === 'string' && status.length > 0) return status;
  }
  return fallback;
}

/**
 * Core request. Resolves ONLY on a 2xx whose body carries no failures.
 * Everything else throws a classified ApiError.
 */
export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set('X-Sanctum-Actor', 'app');
  headers.set('Accept', 'application/json');
  if (init.body !== undefined && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  const token = readToken();
  if (token) headers.set('Authorization', `Bearer ${token}`);

  let res: Response;
  try {
    res = await fetch(path, { ...init, headers });
  } catch (cause) {
    // fetch rejected: DNS, refused connection, offline, CORS. Never reached
    // the engine — classified 'network'.
    throw new ApiError('network', `network error: ${String(cause)}`, { cause });
  }

  // Body parse is best-effort: classification must not depend on a body
  // existing (a bare 502 from a dead upstream has none).
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }

  const failures = extractFailures(body);

  if (res.status === 401 || res.status === 403) {
    throw new ApiError('auth', extractErrorMessage(body, `auth rejected (HTTP ${res.status})`), {
      status: res.status,
      body,
    });
  }

  // Partial fan-out: the engine sends 502 + failures[] ("*_partial" status);
  // a 200 carrying failures[] is equally NOT a success — some legs failed.
  if (failures.length > 0) {
    throw new ApiError(
      'partial',
      extractErrorMessage(body, `partial failure: ${failures.length} target(s) failed`),
      { status: res.status, failures, body },
    );
  }

  if (!res.ok) {
    throw new ApiError('server', extractErrorMessage(body, `HTTP ${res.status}`), {
      status: res.status,
      body,
    });
  }

  return body as T;
}

/** GET helper. */
export function apiGet<T>(path: string): Promise<T> {
  return api<T>(path, { method: 'GET' });
}

/** POST helper — JSON body. */
export function apiPost<T>(path: string, payload?: unknown): Promise<T> {
  return api<T>(path, {
    method: 'POST',
    ...(payload === undefined ? {} : { body: JSON.stringify(payload) }),
  });
}

/** DELETE helper — no body (e.g. lifting a slow lane). */
export function apiDelete<T>(path: string): Promise<T> {
  return api<T>(path, { method: 'DELETE' });
}
