/*
 * Honest-transport contract tests (Task 1 gate):
 *   401 → auth · 502 → server · {failures:[...]} → partial · fetch reject → network
 *   + token from localStorage['sanctum.screen.token']
 *   + X-Sanctum-Actor: app header on every request
 *   + a non-2xx NEVER resolves as success.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api, ApiError, apiGet, apiPost, TOKEN_STORAGE_KEY } from './api';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

async function classify(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise;
  } catch (err) {
    expect(err).toBeInstanceOf(ApiError);
    return err as ApiError;
  }
  throw new Error('expected the request to throw, but it resolved');
}

const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  vi.stubGlobal('fetch', fetchMock);
  fetchMock.mockReset();
  window.localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('error classification', () => {
  it('classifies 401 as auth', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ error: 'bad token' }, 401));
    const err = await classify(apiGet('/screen/status'));
    expect(err.kind).toBe('auth');
    expect(err.status).toBe(401);
    expect(err.message).toBe('bad token');
  });

  it('classifies 403 as auth', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ error: 'forbidden' }, 403));
    const err = await classify(apiGet('/screen/status'));
    expect(err.kind).toBe('auth');
    expect(err.status).toBe(403);
  });

  it('classifies a bare 502 as server', async () => {
    fetchMock.mockResolvedValueOnce(new Response('Bad Gateway', { status: 502 }));
    const err = await classify(apiPost('/screen/pause', { target: 'all' }));
    expect(err.kind).toBe('server');
    expect(err.status).toBe(502);
  });

  it('classifies a 500 with JSON error body as server, message surfaced', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ error: 'boom' }, 500));
    const err = await classify(apiGet('/screen/coverage'));
    expect(err.kind).toBe('server');
    expect(err.message).toBe('boom');
  });

  it('classifies engine partial (502 + failures[]) as partial and surfaces failures', async () => {
    const failures = [
      { mac: 'FA:CE:DE:CA:CA:01', ok: false, error: 'bridge timeout' },
      { mac: 'FA:CE:DE:CA:CA:02', ok: false, error: 'policy stuck' },
    ];
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ status: 'block_partial', target: 'shared', failures }, 502),
    );
    const err = await classify(apiPost('/screen/block', { target: 'shared' }));
    expect(err.kind).toBe('partial');
    expect(err.status).toBe(502);
    expect(err.failures).toEqual(failures);
  });

  it('classifies a 200 carrying failures[] as partial — never success', async () => {
    const failures = [{ mac: 'FA:CE:DE:CA:CA:01', ok: false, error: 'unreachable' }];
    fetchMock.mockResolvedValueOnce(jsonResponse({ status: 'ok', failures }, 200));
    const err = await classify(apiPost('/screen/unblock', { target: 'tv' }));
    expect(err.kind).toBe('partial');
    expect(err.failures).toEqual(failures);
  });

  it('treats an empty failures[] on a 200 as clean success', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ status: 'ok', failures: [] }, 200));
    await expect(apiPost('/screen/resume', { target: 'all' })).resolves.toEqual({
      status: 'ok',
      failures: [],
    });
  });

  it('classifies a fetch rejection as network', async () => {
    fetchMock.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    const err = await classify(apiGet('/screen/status'));
    expect(err.kind).toBe('network');
    expect(err.status).toBeNull();
  });

  it('never resolves on ANY non-2xx (honesty gate: no silent success)', async () => {
    for (const status of [400, 404, 409, 429, 500, 502, 503]) {
      fetchMock.mockResolvedValueOnce(jsonResponse({ error: `status ${status}` }, status));
      await expect(apiGet('/screen/status')).rejects.toBeInstanceOf(ApiError);
    }
  });
});

describe('request shaping', () => {
  it('sends X-Sanctum-Actor: app on every request', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ ok: true }));
    await apiGet('/screen/status');
    const [, init] = fetchMock.mock.calls[0]!;
    const headers = new Headers(init?.headers);
    expect(headers.get('X-Sanctum-Actor')).toBe('app');
  });

  it("injects the bearer token from localStorage['sanctum.screen.token']", async () => {
    window.localStorage.setItem(TOKEN_STORAGE_KEY, 'secret-abc');
    fetchMock.mockResolvedValueOnce(jsonResponse({ ok: true }));
    await apiGet('/screen/status');
    const [, init] = fetchMock.mock.calls[0]!;
    const headers = new Headers(init?.headers);
    expect(headers.get('Authorization')).toBe('Bearer secret-abc');
  });

  it('omits the Authorization header when no token is stored', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ ok: true }));
    await apiGet('/screen/status');
    const [, init] = fetchMock.mock.calls[0]!;
    const headers = new Headers(init?.headers);
    expect(headers.get('Authorization')).toBeNull();
  });

  it('re-reads the token per call (rotation takes effect immediately)', async () => {
    window.localStorage.setItem(TOKEN_STORAGE_KEY, 'old');
    fetchMock.mockResolvedValue(jsonResponse({ ok: true }));
    await apiGet('/screen/status');
    window.localStorage.setItem(TOKEN_STORAGE_KEY, 'new');
    fetchMock.mockResolvedValue(jsonResponse({ ok: true }));
    await apiGet('/screen/status');
    const headersSecond = new Headers(fetchMock.mock.calls[1]![1]?.headers);
    expect(headersSecond.get('Authorization')).toBe('Bearer new');
  });

  it('POSTs JSON with Content-Type and serialized body', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ status: 'ok' }));
    await apiPost('/screen/pause', { target: 'all', minutes: 60 });
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe('/screen/pause');
    expect(init?.method).toBe('POST');
    const headers = new Headers(init?.headers);
    expect(headers.get('Content-Type')).toBe('application/json');
    expect(init?.body).toBe(JSON.stringify({ target: 'all', minutes: 60 }));
  });

  it('returns the parsed body on clean 2xx', async () => {
    const payload = { timestamp: '2026-07-17T20:45:00', children: [] };
    fetchMock.mockResolvedValueOnce(jsonResponse(payload));
    await expect(api<typeof payload>('/screen/status')).resolves.toEqual(payload);
  });
});
