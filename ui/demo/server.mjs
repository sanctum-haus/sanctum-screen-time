#!/usr/bin/env node
/*
 * Demo mock API server — powers dev, Playwright smoke, and the docs
 * screenshot pipeline (plan Task 2). Zero dependencies: node:http only.
 *
 * All payload shapes come from demo/fixtures.ts, which is typed against
 * src/types.ts — the single source of truth shared with the app (Node 26
 * type-stripping runs the .ts file directly; no build step).
 *
 * Endpoints (same paths the engine serves):
 *   GET  /screen/status     GET  /screen/coverage
 *   GET  /screen/limits     GET  /screen/audit
 *   GET  /screen/schedule   POST /screen/schedule/{target}
 *   POST /screen/pause      POST /screen/resume
 *   POST /screen/block      POST /screen/unblock
 *   POST /screen/override   POST /screen/homework
 *   POST /screen/slowlane   DELETE /screen/slowlane/{target}
 *
 * Deterministic clock (screenshot reproducibility):
 *   DEMO_NOW=2026-07-17T20:45  → clock frozen at that LOCAL time; every
 *   timestamp in every payload derives from it, so two runs are
 *   byte-identical. Unset → real wall clock.
 *
 * Error injection (honesty-gate smoke tests), on ANY endpoint:
 *   ?inject=502      → bare 502 {"error": …}          (api.ts kind 'server')
 *   ?inject=partial  → 502 + failures[] + *_partial   (api.ts kind 'partial')
 *   ?inject=slow     → delay DEMO_SLOW_MS (default 2500 ms), then normal
 *   Injection never mutates state — a failed call changes nothing.
 *
 * Env: PORT (default 8484; 0 = ephemeral), DEMO_NOW, DEMO_SLOW_MS.
 * Run: npm run demo   (from ui/)
 */

import http from 'node:http';
import {
  applyBlock,
  applyHomework,
  applyOverride,
  applyPause,
  applyResume,
  applyScheduleWrite,
  applySlowlane,
  applySlowlaneLift,
  applyUnblock,
  buildAudit,
  buildCoverage,
  buildSchedule,
  buildStatus,
  getLimits,
  injected502,
  injectedPartial,
  isoLocal,
  makeDemoState,
} from './fixtures.ts';

// ── Clock ───────────────────────────────────────────────────────

const DEMO_NOW = process.env.DEMO_NOW ?? '';
let pinned = null;
if (DEMO_NOW) {
  // 'YYYY-MM-DDTHH:mm' with no offset parses as LOCAL time — and fixtures
  // format from local components, so the emitted bytes are identical on
  // any machine regardless of timezone.
  pinned = new Date(DEMO_NOW);
  if (Number.isNaN(pinned.getTime())) {
    console.error(`demo: invalid DEMO_NOW: ${JSON.stringify(DEMO_NOW)}`);
    process.exit(1);
  }
}
const now = () => (pinned ? new Date(pinned.getTime()) : new Date());

const SLOW_MS = Number(process.env.DEMO_SLOW_MS ?? '2500');
const PORT = Number(process.env.PORT ?? '8484');

// ── State ───────────────────────────────────────────────────────

const state = makeDemoState(now());

// ── HTTP plumbing ───────────────────────────────────────────────

function send(res, http_, body) {
  const payload = JSON.stringify(body);
  res.writeHead(http_, {
    'Content-Type': 'application/json; charset=utf-8',
    // Dev convenience for direct-origin use; vite dev/preview proxy /screen
    // to this server so the app itself never needs CORS.
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Headers': 'Authorization, Content-Type, X-Sanctum-Actor',
    'Access-Control-Allow-Methods': 'GET, POST, DELETE, OPTIONS',
  });
  res.end(payload);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf-8')));
    req.on('error', reject);
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** route key → mutation action name for injected `_partial` statuses. */
const ACTIONS = {
  'POST /screen/pause': 'paused',
  'POST /screen/resume': 'resumed',
  'POST /screen/block': 'blocked',
  'POST /screen/unblock': 'unblocked',
  'POST /screen/override': 'override',
  'POST /screen/homework': 'homework',
  'POST /screen/slowlane': 'slowlane',
};

/** Action name for dynamic routes (path carries the target). */
function dynamicAction(method, pathname) {
  if (method === 'POST' && pathname.startsWith('/screen/schedule/')) return 'schedule';
  if (method === 'DELETE' && pathname.startsWith('/screen/slowlane/')) return 'slowlane_lift';
  return null;
}

async function handle(req, res) {
  if (req.method === 'OPTIONS') {
    res.writeHead(204, {
      'Access-Control-Allow-Origin': '*',
      'Access-Control-Allow-Headers': 'Authorization, Content-Type, X-Sanctum-Actor',
      'Access-Control-Allow-Methods': 'GET, POST, DELETE, OPTIONS',
    });
    res.end();
    return;
  }

  const url = new URL(req.url ?? '/', 'http://demo.local');
  const route = `${req.method} ${url.pathname}`;
  const actor = req.headers['x-sanctum-actor'] || 'demo';

  // Body first (also consumed on injected paths so the socket drains).
  let payload = {};
  if (req.method === 'POST') {
    const raw = await readBody(req);
    if (raw.length > 0) {
      try {
        payload = JSON.parse(raw);
      } catch {
        send(res, 400, { error: 'invalid JSON' });
        return;
      }
    }
  }

  // ── Error injection (state untouched, always) ──
  const inject = url.searchParams.get('inject');
  if (inject === 'slow') await sleep(SLOW_MS);
  if (inject === '502') {
    const r = injected502();
    send(res, r.http, r.body);
    return;
  }
  if (inject === 'partial') {
    const action = ACTIONS[route] ?? dynamicAction(req.method, url.pathname) ?? 'read';
    const target = typeof payload.target === 'string' ? payload.target : null;
    const r = injectedPartial(action, target);
    send(res, r.http, r.body);
    return;
  }

  // ── Dynamic routes (path carries the target) ──
  if (req.method === 'POST' && url.pathname.startsWith('/screen/schedule/')) {
    const target = decodeURIComponent(url.pathname.slice('/screen/schedule/'.length));
    const r = applyScheduleWrite(state, actor, now(), target, payload);
    send(res, r.http, r.body);
    return;
  }
  if (req.method === 'DELETE' && url.pathname.startsWith('/screen/slowlane/')) {
    const target = decodeURIComponent(url.pathname.slice('/screen/slowlane/'.length));
    const r = applySlowlaneLift(state, actor, now(), target);
    send(res, r.http, r.body);
    return;
  }

  switch (route) {
    case 'GET /screen/status':
      send(res, 200, buildStatus(state, now()));
      return;
    case 'GET /screen/coverage':
      send(res, 200, buildCoverage(state, now()));
      return;
    case 'GET /screen/schedule':
      send(res, 200, buildSchedule(state, now()));
      return;
    case 'GET /screen/limits': {
      const r = getLimits(state, url.searchParams.get('member'));
      send(res, r.http, r.body);
      return;
    }
    case 'GET /screen/audit': {
      const days = Number(url.searchParams.get('days') ?? '7');
      if (!Number.isInteger(days) || days < 1) {
        send(res, 400, { error: 'days must be a positive integer' });
        return;
      }
      send(res, 200, buildAudit(state, days, now()));
      return;
    }
    case 'POST /screen/pause': {
      const r = applyPause(state, actor, now(), payload);
      send(res, r.http, r.body);
      return;
    }
    case 'POST /screen/resume': {
      const r = applyResume(state, actor, now(), payload);
      send(res, r.http, r.body);
      return;
    }
    case 'POST /screen/block': {
      const r = applyBlock(state, actor, now(), payload);
      send(res, r.http, r.body);
      return;
    }
    case 'POST /screen/unblock': {
      const r = applyUnblock(state, actor, now(), payload);
      send(res, r.http, r.body);
      return;
    }
    case 'POST /screen/override': {
      const r = applyOverride(state, actor, now(), payload);
      send(res, r.http, r.body);
      return;
    }
    case 'POST /screen/homework': {
      const r = applyHomework(state, actor, now(), payload);
      send(res, r.http, r.body);
      return;
    }
    case 'POST /screen/slowlane': {
      const r = applySlowlane(state, actor, now(), payload);
      send(res, r.http, r.body);
      return;
    }
    default:
      send(res, 404, { error: `not found: ${route}` });
  }
}

const server = http.createServer((req, res) => {
  handle(req, res).catch((err) => {
    // Honest even in the mock: an unexpected throw is a 500, never a hang.
    send(res, 500, { error: String(err) });
  });
});

server.listen(PORT, '127.0.0.1', () => {
  const addr = server.address();
  const port = typeof addr === 'object' && addr ? addr.port : PORT;
  console.log(
    `demo API listening on http://127.0.0.1:${port}` +
      ` (now=${isoLocal(now())}${pinned ? ', pinned' : ''})`,
  );
});
