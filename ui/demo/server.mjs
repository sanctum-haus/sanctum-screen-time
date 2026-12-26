#!/usr/bin/env node
/*
 * The demo engine as a web server, for development, the browser tests and the
 * pictures of the Parents' Guide. It needs nothing but Node.
 *
 * engine.ts holds the answers. This file carries them, and it can make a
 * request fail, on every path:
 *   ?inject=502      a bare 502, as from a gateway. Nothing changes.
 *   ?inject=partial  one device of this request does not obey. The answer is
 *                    the engine's own (200, 207 or 502, with `failures`), and
 *                    the other devices of the request do change.
 *   ?inject=slow     the answer comes after DEMO_SLOW_MS.
 *
 * Env: PORT (default 8484; 0 = any free port), DEMO_SLOW_MS (default 2500).
 * Run: npm run demo   (from ui/)
 */

import http from 'node:http';
import { CLOCK, answer, devicesFor, makeDemoState } from './engine.ts';

const PORT = Number(process.env.PORT ?? '8484');
const SLOW_MS = Number(process.env.DEMO_SLOW_MS ?? '2500');

const state = makeDemoState();

async function textOf(request) {
  const chunks = [];
  for await (const chunk of request) chunks.push(chunk);
  return Buffer.concat(chunks).toString('utf-8');
}

async function replyTo(request) {
  const url = new URL(request.url ?? '/', 'http://demo.local');
  const text = await textOf(request);
  let body = null;
  if (text !== '') {
    try {
      body = JSON.parse(text);
    } catch {
      return { http: 400, body: { error: 'invalid JSON' } };
    }
  }

  const inject = url.searchParams.get('inject');
  if (inject === '502') return { http: 502, body: { error: 'bad gateway (injected)' } };
  if (inject === 'slow') await new Promise((done) => setTimeout(done, SLOW_MS));
  const deaf = inject === 'partial' ? devicesFor(url.pathname, body).slice(0, 1) : [];
  state.refuses = new Set(deaf);
  return answer(state, request.method ?? 'GET', url.pathname + url.search, body);
}

const server = http.createServer((request, response) => {
  replyTo(request)
    .catch((error) => ({ http: 500, body: { error: String(error) } }))
    .then((reply) => {
      response.writeHead(reply.http, { 'Content-Type': 'application/json; charset=utf-8' });
      response.end(JSON.stringify(reply.body));
    });
});

server.listen(PORT, '127.0.0.1', () => {
  const address = server.address();
  const port = typeof address === 'object' && address ? address.port : PORT;
  console.log(`demo engine listening on http://127.0.0.1:${port} (its clock stands at ${CLOCK.slice(0, 16)})`);
});
