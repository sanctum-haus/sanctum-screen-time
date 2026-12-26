/*
 * The engine behind the screen tests: the demo engine of ../demo/engine.ts.
 * demo/engine.test.ts holds its answers against the recorded ones, so a
 * screen test cannot pass on an answer that the real engine never gives.
 */

import { cleanup } from '@testing-library/react';
import { afterEach, beforeEach, expect, vi } from 'vitest';
import recorded from '../contract/engine.json' with { type: 'json' };
import { answer, makeDemoState, type DemoState } from '../demo/engine';
import { setLocale } from './i18n';
import type { ConsoleAnswer, StatusResponse } from './types';

export interface TestEngine {
  /** One invented evening, new for each test. A device in `state.refuses` does not obey. */
  state: DemoState;
  /** These requests get a server error, and nothing changes. */
  broken: 'reads' | 'actions' | null;
  /**
   * The real engine's recorded refusal of an old key, or of a computer without
   * the parents' unlock. That one can look, so only its actions are refused.
   */
  refusal: 'old_key' | 'old_key_too_often' | 'pause_without_unlock' | null;
  /** An action waits for this before the engine answers. */
  gate: Promise<void> | null;
  /** Every action that the screen sent, in order: [method, path, body]. */
  actions: unknown[][];
  status: () => StatusResponse;
}

/** The words of the server error. */
export const BROKEN = 'the firewall does not answer';

/** The maker did not answer, so its console got nothing. The devices of the home obeyed. */
export const XBOX_SILENT: ConsoleAnswer = { service: 'xbox', status: 'skipped', reason: 'read_failed' };

/** The engine's answers to this route, with other values. */
export function withAnswer<R extends object>(route: string, change: (reply: R) => object): void {
  const real = globalThis.fetch;
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
    const reply = await real(path, init);
    if (path !== route) return reply;
    const body = (await reply.json()) as R;
    return new Response(JSON.stringify({ ...body, ...change(body) }), { status: reply.status });
  });
}

/** «POST /screen/mirror/* platform»: the route and the keys, without the values. */
function form(method: string, path: string, body: unknown): string {
  const route = path.replace(/=.*$/, '=*').replace(/^(\/screen\/\w+\/)(?!status$).+$/, '$1*');
  return [method, route, ...Object.keys(body ?? {}).sort()].join(' ');
}

const RECORDED = new Set(
  Object.values(recorded.exchanges)
    .filter((x) => x.status < 400)
    .map((x) => form(x.method, x.path, 'body' in x ? x.body : null)),
);

/** Call it once at the top of a test file. */
export function startTestEngine(): TestEngine {
  /** Requests in a form that the real engine never answered in the recording. */
  let unproven: string[] = [];
  const engine: TestEngine = {
    state: makeDemoState(),
    broken: null,
    refusal: null,
    gate: null,
    actions: [],
    status: () => answer(engine.state, 'GET', '/screen/status').body as StatusResponse,
  };

  beforeEach(() => {
    engine.state = makeDemoState();
    engine.broken = null;
    engine.refusal = null;
    engine.gate = null;
    engine.actions = [];
    unproven = [];
    setLocale('fr-CA');
    window.localStorage.clear();
    vi.stubGlobal('fetch', async (path: string, init: RequestInit = {}) => {
      const { method = 'GET' } = init;
      const body: unknown = typeof init.body === 'string' ? JSON.parse(init.body) : null;
      if (!RECORDED.has(form(method, path, body))) unproven.push(form(method, path, body));
      const looks = method === 'GET';
      if (!looks) {
        engine.actions.push(body === null ? [method, path] : [method, path, body]);
        await engine.gate;
      }
      if (engine.refusal !== null && !(looks && engine.refusal === 'pause_without_unlock')) {
        const { status, reply } = recorded.exchanges[engine.refusal];
        return new Response(JSON.stringify(reply), { status });
      }
      const reply =
        engine.broken === (looks ? 'reads' : 'actions')
          ? { http: 502, body: { error: BROKEN } }
          : answer(engine.state, method, path, body);
      return new Response(JSON.stringify(reply.body), { status: reply.http });
    });
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    // A new request belongs into tests/test_app_contract.py first.
    expect(unproven).toEqual([]);
  });

  return engine;
}
