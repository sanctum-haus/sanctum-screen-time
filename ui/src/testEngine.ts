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
import type { StatusResponse } from './types';

export interface TestEngine {
  /** One invented evening, new for each test. A device in `state.refuses` does not obey. */
  state: DemoState;
  /** These requests get a server error, and nothing changes. */
  broken: 'reads' | 'actions' | null;
  /** Every action that the screen sent, in order: [method, path, body]. */
  actions: unknown[][];
  status: () => StatusResponse;
}

/** The words of the server error. */
export const BROKEN = 'the firewall does not answer';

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
    actions: [],
    status: () => answer(engine.state, 'GET', '/screen/status').body as StatusResponse,
  };

  beforeEach(() => {
    engine.state = makeDemoState();
    engine.broken = null;
    engine.actions = [];
    unproven = [];
    setLocale('fr-CA');
    window.localStorage.clear();
    vi.stubGlobal('fetch', async (path: string, init: RequestInit = {}) => {
      const { method = 'GET' } = init;
      const body: unknown = typeof init.body === 'string' ? JSON.parse(init.body) : null;
      if (!RECORDED.has(form(method, path, body))) unproven.push(form(method, path, body));
      if (method !== 'GET') engine.actions.push(body === null ? [method, path] : [method, path, body]);
      const broken = engine.broken === (method === 'GET' ? 'reads' : 'actions');
      const reply = broken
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
