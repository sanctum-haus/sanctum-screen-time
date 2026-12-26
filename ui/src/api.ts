/*
 * Honest transport: the ONLY fetch path in the app.
 *
 * Rules, non-negotiable:
 *  - Every response checks `res.ok`. A non-2xx can NEVER resolve as success.
 *  - Errors are classified, because each kind asks something else of a parent:
 *    'auth'     the engine does not take the key: a new code is needed
 *    'locked'   this computer needs the parents' unlock first
 *    'refused'  the key is good, and it may not do this
 *    'partial'  some devices did not obey
 *    'server'   the engine said no, or it has a fault
 *    'network'  no answer of the engine came
 *  - `failures[]` is surfaced verbatim, with every status. The engine sends it
 *    with a 207 when some devices refused, with a 502 when none obeyed, and with
 *    a 200 when the wish counts and it asks a late device again.
 *  - The maker of a console that did not take the wish is such a failure too.
 *  - Bearer token read from localStorage['sanctum.screen.token'] per call
 *    (never cached — a rotated token must take effect on the next request).
 *
 * (An answer that is not 2xx must never look like a success: a 502 throws,
 * always.)
 */

import type { ConsoleAnswer, Failure } from './types';

export const TOKEN_STORAGE_KEY = 'sanctum.screen.token';

/** A look that takes longer than this has failed. */
export const READ_TIMEOUT_MS = 10_000;

export type ApiErrorKind = 'auth' | 'locked' | 'refused' | 'partial' | 'server' | 'network';

export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  /** HTTP status, or null when no answer came. */
  readonly status: number | null;
  /** The devices and makers that did not obey (empty unless kind='partial'). */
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

/** Every failure as an ApiError. A mistake of our own is shown too, not hidden. */
export function asApiError(err: unknown): ApiError {
  return err instanceof ApiError ? err : new ApiError('network', String(err), { cause: err });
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

const MAKERS: Record<string, string> = { playstation: 'PlayStation', xbox: 'Xbox', nintendo: 'Nintendo' };

/** The other rows of `consoles` are a yes, or a maker who has nothing to change. */
function makerRefused({ status, reason }: ConsoleAnswer): boolean {
  return status === 'failed' || reason === 'read_failed';
}

function extractFailures(body: unknown): Failure[] {
  if (typeof body !== 'object' || body === null) return [];
  const { failures, consoles } = body as { failures?: Failure[]; consoles?: ConsoleAnswer[] };
  const makers = Array.isArray(consoles) ? consoles.filter(makerRefused) : [];
  return [
    ...(Array.isArray(failures) ? failures : []),
    ...makers.map(({ service, reason }) => ({ name: MAKERS[service] ?? service, error: reason ?? null })),
  ];
}

/** The first of these fields that says something. `detail` is the engine's sentence for people. */
function extractErrorMessage(body: unknown, fallback: string): string {
  if (typeof body === 'object' && body !== null) {
    const { detail, error, status } = body as Record<string, unknown>;
    for (const words of [detail, error, status]) {
      if (typeof words === 'string' && words.length > 0) return words;
    }
  }
  return fallback;
}

/** A refusal at the door, or null. The engine answers 429 only to a wrong key that comes too often. */
function doorKind(status: number, body: unknown): ApiErrorKind | null {
  if (status === 401 || status === 429) return 'auth';
  if (status !== 403) return null;
  const { error } = (body ?? {}) as { error?: unknown };
  return error === 'parent_unlock_required' ? 'locked' : 'refused';
}

/**
 * Core request. Resolves ONLY on a 2xx with a JSON body that carries no
 * failures. Everything else throws a classified ApiError.
 */
export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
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
  let unreadable: unknown = null;
  try {
    body = await res.json();
  } catch (cause) {
    unreadable = cause;
  }

  const failures = extractFailures(body);

  const door = doorKind(res.status, body);
  if (door !== null) {
    throw new ApiError(door, extractErrorMessage(body, `HTTP ${res.status}`), {
      status: res.status,
      body,
    });
  }

  // Some devices refused. A 207 is a 2xx, and still NOT a success.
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

  // Something else answered, such as the sign-in page of a hotel's Wi-Fi, or the
  // answer was cut in the middle.
  if (unreadable !== null) {
    throw new ApiError('network', `unreadable answer: ${String(unreadable)}`, {
      status: res.status,
      cause: unreadable,
    });
  }

  return body as T;
}

/**
 * GET helper. It gives up after READ_TIMEOUT_MS: without that, a phone that
 * lost the network shows an old view for minutes and does not say so.
 */
export async function apiGet<T>(path: string): Promise<T> {
  const tooLong = new AbortController();
  const timer = window.setTimeout(() => {
    tooLong.abort(new DOMException(`no answer in ${READ_TIMEOUT_MS / 1000} s`, 'TimeoutError'));
  }, READ_TIMEOUT_MS);
  try {
    return await api<T>(path, { method: 'GET', signal: tooLong.signal });
  } finally {
    window.clearTimeout(timer);
  }
}

/**
 * POST helper — JSON body. It has no time limit: the engine asks every device
 * and looks whether each one obeyed.
 */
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
