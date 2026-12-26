/*
 * The demo server, started as `npm run demo` starts it, and asked over HTTP.
 * engine.test.ts checks the answers. This file checks the way they travel, and
 * the errors that the browser tests order.
 */

// @vitest-environment node

import { spawn, type ChildProcess } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { afterAll, beforeAll, expect, it } from 'vitest';
import type { PauseResponse, StatusResponse } from '../src/types';

const SLOW_MS = 300;

let server: ChildProcess;
let base = '';

beforeAll(async () => {
  const child = spawn(process.execPath, [fileURLToPath(new URL('./server.mjs', import.meta.url))], {
    env: { ...process.env, PORT: '0', DEMO_SLOW_MS: String(SLOW_MS) },
    stdio: ['ignore', 'pipe', 'inherit'],
  });
  server = child;
  base = await new Promise<string>((resolve, reject) => {
    child.stdout.on('data', (chunk: Buffer) => {
      const address = /http:\/\/127\.0\.0\.1:\d+/.exec(chunk.toString('utf-8'));
      if (address) resolve(address[0]);
    });
    child.on('exit', (code) => reject(new Error(`the demo server stopped with code ${code}`)));
  });
});

afterAll(() => {
  server.kill();
});

function ask(method: string, path: string, body?: unknown): Promise<Response> {
  return fetch(base + path, { method, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
}

async function status(): Promise<StatusResponse> {
  return (await (await ask('GET', '/screen/status')).json()) as StatusResponse;
}

it('gives the same bytes on every read, as JSON', async () => {
  const first = await ask('GET', '/screen/status');
  expect(first.status).toBe(200);
  expect(first.headers.get('content-type')).toContain('application/json');
  expect(await first.text()).toBe(await (await ask('GET', '/screen/status')).text());
});

it('carries the query, the body, and the target in the path', async () => {
  expect(await (await ask('GET', '/screen/limits?member=Sam')).json()).toMatchObject({ member: 'Sam' });
  const slow = { target: 'salon_tv', mbit: 5, duration_minutes: 30 };
  expect(await (await ask('POST', '/screen/slowlane', slow)).json()).toMatchObject({ target: 'salon_tv' });
  expect((await status()).screens[0]?.slowlane).toMatchObject({ mbit: 5 });
  expect((await ask('DELETE', '/screen/slowlane/salon_tv')).status).toBe(200);
  expect((await status()).screens[0]?.slowlane).toBeUndefined();
});

it('answers 404 to an unknown path, and 400 to a body that is not JSON', async () => {
  expect((await ask('GET', '/screen/nope')).status).toBe(404);
  const broken = await fetch(`${base}/screen/pause`, { method: 'POST', body: '{not json' });
  expect(broken.status).toBe(400);
});

it('inject=502: a bare 502, and nothing changes', async () => {
  const before = await status();
  const reply = await ask('POST', '/screen/pause?inject=502', { who: 'kids', duration_minutes: 60 });
  expect(reply.status).toBe(502);
  expect(await reply.json()).toEqual({ error: 'bad gateway (injected)' });
  expect(await status()).toEqual(before);
});

it('inject=partial: one device does not obey, and only in this request', async () => {
  const pause = { who: 'kids', duration_minutes: 60 };
  const partly = await ask('POST', '/screen/pause?inject=partial', pause);
  expect(partly.status).toBe(207);
  const reply = (await partly.json()) as PauseResponse;
  expect(reply.failures).toEqual([
    { target: 'salon_tv', mac: '02:00:00:00:00:03', error: 'block_failed' },
  ]);
  const { children, screens } = await status();
  expect(children.map((child) => child.personal_blocked)).toEqual([true, true]);
  expect(screens[0]?.blocked).toBe(false);

  expect((await ask('POST', '/screen/pause', pause)).status).toBe(200);
  expect((await ask('POST', '/screen/resume', { who: 'kids' })).status).toBe(200);
});

it('inject=slow: the same answer, later', async () => {
  const start = performance.now();
  const reply = await ask('GET', '/screen/status?inject=slow');
  expect(performance.now() - start).toBeGreaterThanOrEqual(SLOW_MS - 20);
  expect(await reply.json()).toEqual(await status());
});
