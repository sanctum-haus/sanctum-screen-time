/*
 * Honest-transport contract tests:
 *   401, 429 → auth · 403 → locked or refused · 502 → server
 *   {failures:[...]} → partial · no answer, or one that is not JSON → network
 *   + token from localStorage['sanctum.screen.token']
 *   + a non-2xx NEVER resolves as success.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import recorded from '../contract/engine.json' with { type: 'json' };
import {
  api,
  ApiError,
  apiGet,
  apiPost,
  asApiError,
  TOKEN_STORAGE_KEY,
} from './api';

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
  it.each([
    ['old_key', 'auth', 'unauthorized'],
    // After 5 wrong tries the engine does not look at the key for 5 minutes.
    ['old_key_too_often', 'auth', 'rate_limited'],
    ['pause_without_unlock', 'locked', 'Unlock with Touch ID or PIN in Holocron / Command Center'],
  ] as const)("the engine's «%s» is %s, and its words are kept", async (name, kind, message) => {
    const { status, reply } = recorded.exchanges[name];
    fetchMock.mockResolvedValueOnce(jsonResponse(reply, status));
    expect(await classify(apiPost('/screen/pause'))).toMatchObject({ kind, status, message });
  });

  it('any other 403 is a refusal: a new code does not help', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ error: 'forbidden' }, 403));
    const err = await classify(apiGet('/screen/status'));
    expect(err).toMatchObject({ kind: 'refused', status: 403, message: 'forbidden' });
  });

  it('a page that is not JSON is no answer of the engine, also with a 200', async () => {
    const page = '<!doctype html><title>Sign in to this Wi-Fi</title>';
    fetchMock.mockResolvedValueOnce(new Response(page, { status: 200 }));
    expect(await classify(apiGet('/screen/status'))).toMatchObject({ kind: 'network', status: 200 });
  });

  it('classifies a bare 502 as server', async () => {
    fetchMock.mockResolvedValueOnce(new Response('Bad Gateway', { status: 502 }));
    const err = await classify(apiPost('/screen/pause', { who: 'kids', until: 'wake' }));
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
      { target: 'shared', mac: '02:00:00:00:00:01', error: 'bridge timeout' },
      { target: 'shared', mac: '02:00:00:00:00:02', error: 'policy stuck' },
    ];
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ status: 'blocked_partial', target: 'shared', failures }, 502),
    );
    const err = await classify(apiPost('/screen/block', { target: 'shared' }));
    expect(err.kind).toBe('partial');
    expect(err.status).toBe(502);
    expect(err.failures).toEqual(failures);
  });

  it.each([200, 207])('classifies a %i carrying failures[] as partial — never success', async (status) => {
    const failures = [{ target: 'tv', mac: '02:00:00:00:00:01', error: 'block_failed' }];
    fetchMock.mockResolvedValueOnce(jsonResponse({ status: 'paused_partial', failures }, status));
    const err = await classify(apiPost('/screen/pause', { who: 'kids', until: 'wake' }));
    expect(err.kind).toBe('partial');
    expect(err.status).toBe(status);
    expect(err.failures).toEqual(failures);
  });

  it('the maker of a console that refused stands beside the devices, and the other makers do not', async () => {
    const tv = { target: 'tv', mac: '02:00:00:00:00:01', error: 'unblock_failed' };
    const consoles = [
      { service: 'playstation', status: 'failed', reason: 'rejected' },
      { service: 'playstation', status: 'granted', minutes: 15 },
      { service: 'nintendo', status: 'skipped', reason: 'read_failed' },
      { service: 'xbox', status: 'skipped', reason: 'no_credentials' },
      { service: 'steam', status: 'skipped', reason: 'no_family_timer' },
    ];
    fetchMock.mockResolvedValueOnce(jsonResponse({ status: 'ok', failures: [tv], consoles }));
    const err = await classify(apiPost('/screen/override', { target: 'Alex', minutes: 15 }));
    expect(err.kind).toBe('partial');
    expect(err.failures).toEqual([
      tv,
      { name: 'PlayStation', error: 'rejected' },
      { name: 'Nintendo', error: 'read_failed' },
    ]);
  });

  it('a maker who has nothing to change is no failure', async () => {
    const reply = { status: 'ok', consoles: [{ service: 'xbox', status: 'skipped', reason: 'limits_off' }] };
    fetchMock.mockResolvedValueOnce(jsonResponse(reply));
    await expect(apiPost('/screen/override', { target: 'Alex', minutes: 15 })).resolves.toEqual(reply);
  });

  it('treats an empty failures[] on a 200 as clean success', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ status: 'ok', failures: [] }, 200));
    await expect(apiPost('/screen/resume', { who: 'kids' })).resolves.toEqual({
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

  it('asApiError keeps a classified error, and shows any other one', () => {
    const known = new ApiError('auth', 'no');
    expect(asApiError(known)).toBe(known);
    expect(asApiError(new TypeError('x is undefined')).message).toBe('TypeError: x is undefined');
  });

  it('never resolves on ANY non-2xx (honesty gate: no silent success)', async () => {
    for (const status of [400, 404, 409, 429, 500, 502, 503]) {
      fetchMock.mockResolvedValueOnce(jsonResponse({ error: `status ${status}` }, status));
      await expect(apiGet('/screen/status')).rejects.toBeInstanceOf(ApiError);
    }
  });
});

describe('how long it waits', () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());

  it('gives a look up after 10 seconds, also when only the start of the answer came', async () => {
    const stalled = new Response(new ReadableStream(), { status: 200 });
    for (const answer of [null, stalled]) {
      const start = Date.now();
      let waited: number | null = null;
      fetchMock.mockImplementationOnce((_path, init) => {
        const cut = new Promise<never>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => {
            waited = Date.now() - start;
            reject(init.signal?.reason);
          });
        });
        if (answer !== null) answer.json = () => cut;
        return answer === null ? cut : Promise.resolve(answer);
      });
      const failed = classify(apiGet('/screen/status'));
      await vi.advanceTimersByTimeAsync(10_000);
      expect(waited).toBe(10_000);
      expect(await failed).toMatchObject({
        kind: 'network',
        message: expect.stringContaining('no answer in 10 s'),
      });
    }
  });

  it('lets an action take its time, and leaves no clock running after a look', async () => {
    fetchMock.mockImplementation(async () => jsonResponse({ ok: true }));
    await apiPost('/screen/pause', { who: 'kids', until: 'wake' });
    expect(fetchMock.mock.calls[0]![1]?.signal).toBeUndefined();
    await apiGet('/screen/status');
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe('request shaping', () => {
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
    await apiPost('/screen/pause', { who: 'kids', duration_minutes: 60 });
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe('/screen/pause');
    expect(init?.method).toBe('POST');
    const headers = new Headers(init?.headers);
    expect(headers.get('Content-Type')).toBe('application/json');
    expect(init?.body).toBe(JSON.stringify({ who: 'kids', duration_minutes: 60 }));
  });

  it('returns the parsed body on clean 2xx', async () => {
    const payload = { timestamp: '2026-07-17T20:45:00', children: [] };
    fetchMock.mockResolvedValueOnce(jsonResponse(payload));
    await expect(api<typeof payload>('/screen/status')).resolves.toEqual(payload);
  });
});
