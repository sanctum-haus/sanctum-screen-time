/*
 * Demo server contract tests (Task 2 gate) — tests the REAL boundary:
 * spawns `node demo/server.mjs` as a subprocess (env parsing included)
 * and speaks HTTP to it, exactly like vite dev/preview, Playwright smoke,
 * and the docs screenshot pipeline will.
 *
 * Gates:
 *  - payload shapes match src/types.ts (compile-time via fixtures.ts +
 *    runtime spot checks here)
 *  - deterministic clock: DEMO_NOW pin → byte-identical responses
 *  - placeholder family only: Alex + Sam, MACs FA:CE:DE:CA:CA:xx
 *  - mutations flip state honestly (pause → hold visible in status)
 *  - ?inject=502|partial|slow behave per spec and NEVER mutate state
 */

// @vitest-environment node

import { spawn, type ChildProcessByStdio } from 'node:child_process';
import { dirname, join } from 'node:path';
import type { Readable } from 'node:stream';
import { fileURLToPath } from 'node:url';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import type {
  AuditResponse,
  CoverageResponse,
  LimitsResponse,
  MutationResponse,
  ScheduleResponse,
  ScheduleWriteResponse,
  SlowlaneResponse,
  StatusResponse,
} from '../src/types';

const SERVER = join(dirname(fileURLToPath(import.meta.url)), 'server.mjs');
const DEMO_NOW = '2026-07-17T20:45';
const SLOW_MS = 300;

type DemoProc = ChildProcessByStdio<null, Readable, Readable>;

let proc: DemoProc;
let base = '';

function startServer(env: Record<string, string>): Promise<{ proc: DemoProc; base: string }> {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [SERVER], {
      env: { ...process.env, PORT: '0', ...env },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let out = '';
    let err = '';
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error(`demo server did not report a port in 10s\nstdout: ${out}\nstderr: ${err}`));
    }, 10_000);
    child.stdout.on('data', (chunk: Buffer) => {
      out += chunk.toString('utf-8');
      const m = out.match(/listening on (http:\/\/127\.0\.0\.1:\d+)/);
      if (m?.[1]) {
        clearTimeout(timer);
        resolve({ proc: child, base: m[1] });
      }
    });
    child.stderr.on('data', (chunk: Buffer) => {
      err += chunk.toString('utf-8');
    });
    child.on('exit', (code) => {
      clearTimeout(timer);
      reject(new Error(`demo server exited early (code ${code})\nstdout: ${out}\nstderr: ${err}`));
    });
  });
}

async function get(path: string): Promise<Response> {
  return fetch(`${base}${path}`);
}

async function post(path: string, body?: unknown): Promise<Response> {
  return fetch(`${base}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Sanctum-Actor': 'app' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
}

async function del(path: string): Promise<Response> {
  return fetch(`${base}${path}`, {
    method: 'DELETE',
    headers: { 'X-Sanctum-Actor': 'app' },
  });
}

async function status(): Promise<StatusResponse> {
  const res = await get('/screen/status');
  expect(res.status).toBe(200);
  return (await res.json()) as StatusResponse;
}

beforeAll(async () => {
  const started = await startServer({ DEMO_NOW, DEMO_SLOW_MS: String(SLOW_MS) });
  proc = started.proc;
  base = started.base;
});

afterAll(() => {
  proc?.kill();
});

describe('deterministic clock (DEMO_NOW pin)', () => {
  it('pins every timestamp to the demo clock', async () => {
    const body = await status();
    expect(body.timestamp).toBe('2026-07-17T20:45:00');
  });

  it('two consecutive reads are byte-identical', async () => {
    const a = await (await get('/screen/status')).text();
    const b = await (await get('/screen/status')).text();
    expect(a).toBe(b);
    const ca = await (await get('/screen/coverage')).text();
    const cb = await (await get('/screen/coverage')).text();
    expect(ca).toBe(cb);
  });
});

describe('GET /screen/status — fixture family', () => {
  it('serves the placeholder family: Alex (budget) + Sam (no budget)', async () => {
    const body = await status();
    expect(body.children.map((c) => c.name)).toEqual(['Alex', 'Sam']);

    const alex = body.children[0]!;
    expect(alex.budget).not.toBeNull();
    expect(alex.budget!.daily_minutes).toBe(120);
    expect(alex.budget!.remaining_minutes).toBe(36);
    expect(alex.minutes_until_curfew).toBe(75); // 20:45 → 22:00

    const sam = body.children[1]!;
    expect(sam.budget).toBeNull();
    expect(sam.minutes_until_curfew).toBe(15); // 20:45 → 21:00, wind-down

    // Console carries papa's manual hold — owner + expiry visible (v4 doctrine).
    const console_ = body.screens.find((s) => s.key === 'console')!;
    expect(console_.blocked).toBe(true);
    expect(console_.hold).not.toBeNull();
    expect(console_.hold!.created_by).toBe('papa');
    expect(console_.hold!.expires_at).toBe('2026-07-18T10:00:00');
  });

  it('uses only placeholder MACs (docs no-leak rule)', async () => {
    const raw = await (await get('/screen/status')).text();
    const macs = raw.match(/\b[0-9A-F]{2}(:[0-9A-F]{2}){5}\b/g) ?? [];
    expect(macs.length).toBeGreaterThan(0);
    for (const mac of macs) {
      expect(mac).toMatch(/^FA:CE:DE:CA:CA:\d{2}$/);
    }
  });
});

describe('GET /screen/coverage', () => {
  it('reports the three rungs per device', async () => {
    const res = await get('/screen/coverage');
    expect(res.status).toBe(200);
    const body = (await res.json()) as CoverageResponse;
    expect(body.timestamp).toBe('2026-07-17T20:45:00');
    expect(body.devices.length).toBe(6);
    const rungs = new Set(['ok', 'stale', 'missing', 'unknown']);
    for (const d of body.devices) {
      expect(d.target).toMatch(/^FA:CE:DE:CA:CA:\d{2}$/);
      expect(rungs.has(d.network)).toBe(true);
      expect(rungs.has(d.mirror)).toBe(true);
      expect(rungs.has(d.agent)).toBe(true);
    }
    // The stale-mirror fixture (Parents' Guide «miroir périmé» state).
    expect(body.devices.some((d) => d.mirror === 'stale' && d.mirror_stale)).toBe(true);
    // The live-agent fixture with a pinned heartbeat.
    const pc = body.devices.find((d) => d.agent === 'ok')!;
    expect(pc.agent_last_beat).toBe('2026-07-17T20:44:00');
  });
});

describe('GET /screen/limits', () => {
  it('serves per-member budget groups', async () => {
    const res = await get('/screen/limits?member=Alex');
    expect(res.status).toBe(200);
    const body = (await res.json()) as LimitsResponse;
    expect(body.member).toBe('Alex');
    expect(body.date).toBe('2026-07-17');
    expect(body.groups['entertainment']!.remaining_minutes).toBe(36);
    expect(body.enforced).toBe(false);
  });

  it('400 without member, 404 for an unknown child', async () => {
    expect((await get('/screen/limits')).status).toBe(400);
    expect((await get('/screen/limits?member=zelda')).status).toBe(404);
  });
});

describe('GET /screen/audit', () => {
  it('serves seeded entries within the window', async () => {
    const res = await get('/screen/audit?days=7');
    expect(res.status).toBe(200);
    const body = (await res.json()) as AuditResponse;
    expect(body.days).toBe(7);
    expect(body.entries.length).toBeGreaterThanOrEqual(6);
    const pause = body.entries.find((e) => e.action === 'pause')!;
    expect(pause.actor).toBe('maman');
    expect(pause.minutes).toBe(60);
    expect(pause.ts).toBe('2026-07-16T18:02:00'); // hier 18 h 02
  });

  it('a shorter window filters old rows out', async () => {
    const res = await get('/screen/audit?days=1');
    const body = (await res.json()) as AuditResponse;
    expect(body.entries.every((e) => e.ts >= '2026-07-16T20:45:00')).toBe(true);
  });
});

describe('mutations — pause / resume', () => {
  it('rejects a pause without a duration (REQUIRED per spec)', async () => {
    const res = await post('/screen/pause', { target: 'all' });
    expect(res.status).toBe(400);
    const before = await status();
    expect(before.children.every((c) => !c.personal_blocked)).toBe(true);
  });

  it('pause all → holds with owner+expiry visible in status; resume clears', async () => {
    const res = await post('/screen/pause', { target: 'all', minutes: 60 });
    expect(res.status).toBe(200);
    const body = (await res.json()) as MutationResponse;
    expect(body.status).toBe('paused');
    expect(body.failures).toEqual([]);
    expect(body.results!.length).toBe(6);
    expect(body.results!.every((r) => r.ok)).toBe(true);

    const paused = await status();
    expect(paused.children.every((c) => c.personal_blocked)).toBe(true);
    expect(paused.screens.every((s) => s.blocked)).toBe(true);
    expect(paused.shared_blocked).toBe(true);
    const hold = paused.children[0]!.hold!;
    expect(hold.created_by).toBe('app'); // X-Sanctum-Actor header
    expect(hold.expires_at).toBe('2026-07-17T21:45:00'); // 20:45 + 60
    expect(hold.reason).toBe('pause');

    const resumed = await post('/screen/resume', { target: 'all' });
    expect(resumed.status).toBe(200);
    expect(((await resumed.json()) as MutationResponse).status).toBe('resumed');
    const after = await status();
    expect(after.children.every((c) => !c.personal_blocked && c.hold === null)).toBe(true);
    expect(after.screens.every((s) => !s.blocked && s.hold === null)).toBe(true);
    expect(after.shared_blocked).toBe(false);
  });

  it("pause until_wake → hold with expires_at null (jusqu'au réveil)", async () => {
    const res = await post('/screen/pause', { target: 'Sam', until_wake: true });
    expect(res.status).toBe(200);
    const st = await status();
    const sam = st.children.find((c) => c.name === 'Sam')!;
    expect(sam.personal_blocked).toBe(true);
    expect(sam.hold!.expires_at).toBeNull();
    // Only Sam — Alex untouched.
    expect(st.children.find((c) => c.name === 'Alex')!.personal_blocked).toBe(false);
    await post('/screen/resume', { target: 'Sam' });
  });

  it('rejects an unknown target', async () => {
    const res = await post('/screen/pause', { target: 'ganon', minutes: 30 });
    expect(res.status).toBe(400);
  });
});

describe('mutations — block / unblock / override', () => {
  it('block places an until-wake manual hold; unblock clears it and arms a 12 h override', async () => {
    const res = await post('/screen/block', { target: 'salon_tv' });
    expect(res.status).toBe(200);
    let tv = (await status()).screens.find((s) => s.key === 'salon_tv')!;
    expect(tv.blocked).toBe(true);
    expect(tv.hold!.reason).toBe('manual');
    expect(tv.hold!.expires_at).toBeNull();

    const un = await post('/screen/unblock', { target: 'salon_tv' });
    expect(un.status).toBe(200);
    tv = (await status()).screens.find((s) => s.key === 'salon_tv')!;
    expect(tv.blocked).toBe(false);
    expect(tv.hold).toBeNull();
    expect(tv.override_until).toBe('2026-07-18T08:45:00'); // 20:45 + 12 h
  });

  it('block rejects a kid target (engine parity: kids are paused, not blocked)', async () => {
    expect((await post('/screen/block', { target: 'Alex' })).status).toBe(400);
  });

  it('override extends and cancels a hold; caps at 120 min', async () => {
    await post('/screen/block', { target: 'salon_tv' });
    const res = await post('/screen/override', { target: 'salon_tv', minutes: 30 });
    expect(res.status).toBe(200);
    const body = (await res.json()) as MutationResponse;
    expect(body.status).toBe('ok');
    expect(body.override_until).toBe('2026-07-17T21:15:00');
    expect(body.minutes).toBe(30);
    const tv = (await status()).screens.find((s) => s.key === 'salon_tv')!;
    expect(tv.blocked).toBe(false);
    expect(tv.override_until).toBe('2026-07-17T21:15:00');

    const over = await post('/screen/override', { target: 'Alex', minutes: 240 });
    expect(over.status).toBe(400);
  });

  it('mutations land in the audit trail with the actor', async () => {
    const res = await get('/screen/audit?days=1');
    const body = (await res.json()) as AuditResponse;
    const mine = body.entries.filter((e) => e.actor === 'app');
    expect(mine.length).toBeGreaterThan(0);
    expect(mine.some((e) => e.action === 'pause' && e.target === 'all')).toBe(true);
    expect(mine.some((e) => e.action === 'override' && e.target === 'salon_tv')).toBe(true);
  });
});

describe('mutations — homework', () => {
  it('start → started with until = now + default 120 min, audited', async () => {
    const res = await post('/screen/homework', { target: 'Alex', action: 'start' });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { status: string; target: string; until?: string; blocked_categories?: string[] };
    expect(body.status).toBe('started');
    expect(body.target).toBe('Alex');
    expect(body.until).toBe('2026-07-17T22:45:00'); // 20:45 + 120 (engine default)
    expect(body.blocked_categories).toEqual(['gaming', 'social', 'streaming']);

    const audit = (await (await get('/screen/audit?days=1')).json()) as AuditResponse;
    expect(audit.entries.some((e) => e.action === 'homework' && e.target === 'Alex' && e.actor === 'app')).toBe(true);
  });

  it('stop → stopped; unknown kid and bad action → 400', async () => {
    const res = await post('/screen/homework', { target: 'Alex', action: 'stop' });
    expect(res.status).toBe(200);
    expect(((await res.json()) as { status: string }).status).toBe('stopped');

    expect((await post('/screen/homework', { target: 'salon_tv', action: 'start' })).status).toBe(400);
    expect((await post('/screen/homework', { target: 'Alex', action: 'nap' })).status).toBe(400);
    expect((await post('/screen/homework', { target: 'Alex', action: 'start', minutes: 0 })).status).toBe(400);
  });
});

describe('error injection (?inject=…)', () => {
  it('inject=502 → bare 502, state untouched', async () => {
    const before = await (await get('/screen/status')).text();
    const res = await post('/screen/pause?inject=502', { target: 'all', minutes: 60 });
    expect(res.status).toBe(502);
    const body = (await res.json()) as { error?: string };
    expect(body.error).toContain('injected');
    const after = await (await get('/screen/status')).text();
    expect(after).toBe(before); // NO mutation on an injected failure
  });

  it('inject=partial → 502 + non-empty failures[] + *_partial status, state untouched', async () => {
    const before = await (await get('/screen/status')).text();
    const res = await post('/screen/pause?inject=partial', { target: 'all', minutes: 60 });
    expect(res.status).toBe(502);
    const body = (await res.json()) as MutationResponse;
    expect(body.status).toBe('paused_partial');
    expect(body.failures!.length).toBeGreaterThan(0);
    expect(body.failures![0]!.error).toContain('injected');
    const after = await (await get('/screen/status')).text();
    expect(after).toBe(before);
  });

  it('inject=partial on a GET uses the generic read action', async () => {
    const res = await get('/screen/status?inject=partial');
    expect(res.status).toBe(502);
    const body = (await res.json()) as MutationResponse;
    expect(body.status).toBe('read_partial');
    expect(body.failures!.length).toBeGreaterThan(0);
  });

  it('inject=slow delays the (otherwise normal) response', async () => {
    const t0 = performance.now();
    const res = await get('/screen/status?inject=slow');
    const elapsed = performance.now() - t0;
    expect(res.status).toBe(200);
    expect(elapsed).toBeGreaterThanOrEqual(SLOW_MS - 20);
    const body = (await res.json()) as StatusResponse;
    expect(body.timestamp).toBe('2026-07-17T20:45:00');
  });
});

describe('transport hygiene', () => {
  it('unknown /screen route → 404, invalid JSON body → 400', async () => {
    expect((await get('/screen/nope')).status).toBe(404);
    const res = await fetch(`${base}/screen/pause`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{not json',
    });
    expect(res.status).toBe(400);
  });
});

describe('GET /screen/schedule — the 4-layer read (Task 4)', () => {
  it('serves the 4 layers per kid with the effective weekend layer', async () => {
    const res = await get('/screen/schedule');
    expect(res.status).toBe(200);
    const body = (await res.json()) as ScheduleResponse;
    expect(body.today).toBe('Friday'); // 2026-07-17, engine strftime %A parity
    expect(body.date).toBe('2026-07-17');
    expect(body.is_weekend_night).toBe(true);
    expect(body.is_holiday).toBe(false);

    const alex = body.schedules['Alex']!;
    expect(alex.schedule_type).toBe('friday');
    expect(alex.effective_curfew).toBe('22:00');
    expect(alex.friday).toEqual({ curfew: '22:00', wake: '15:00' });
    expect(alex.weekend).toEqual({ curfew: '22:00', wake: '07:30' });
    expect(alex.weekday).toEqual({ curfew: '20:30', wake: '07:00' });
    expect(alex.study_mode).toEqual({ curfew: '20:00', wake: '07:00', enabled: false });
    // Sam's study layer is unset — {} exactly like the engine emits.
    expect(body.schedules['Sam']!.study_mode).toEqual({});
  });

  it('two consecutive reads are byte-identical (screenshot determinism)', async () => {
    const a = await (await get('/screen/schedule')).text();
    const b = await (await get('/screen/schedule')).text();
    expect(a).toBe(b);
  });
});

describe('POST /screen/schedule/{target} — layer writes', () => {
  it('writes one layer, reports before/after, and the read reflects it', async () => {
    const res = await post('/screen/schedule/Alex', {
      layer: 'weekday',
      curfew: '21:00',
      wake: '07:15',
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as ScheduleWriteResponse;
    expect(body.ok).toBe(true);
    expect(body.layer).toBe('weekday');
    expect(body.before).toEqual({ curfew: '20:30', wake: '07:00' });
    expect(body.after).toEqual({ curfew: '21:00', wake: '07:15' });

    const sched = (await (await get('/screen/schedule')).json()) as ScheduleResponse;
    expect(sched.schedules['Alex']!.weekday).toEqual({ curfew: '21:00', wake: '07:15' });
    // Weekday is NOT tonight's effective layer (Friday is) — effective view untouched.
    expect(sched.schedules['Alex']!.effective_curfew).toBe('22:00');
  });

  it('writing the effective layer updates the status view too', async () => {
    const res = await post('/screen/schedule/Sam', {
      layer: 'weekend',
      curfew: '21:15',
      wake: '07:30',
    });
    expect(res.status).toBe(200);
    const sched = (await (await get('/screen/schedule')).json()) as ScheduleResponse;
    expect(sched.schedules['Sam']!.effective_curfew).toBe('21:15');

    const st = await status();
    const sam = st.children.find((c) => c.name === 'Sam')!;
    expect(sam.curfew).toBe('21:15');
    expect(sam.minutes_until_curfew).toBe(30); // 20:45 → 21:15

    // Restore the fixture value for any later reader.
    await post('/screen/schedule/Sam', { layer: 'weekend', curfew: '21:00', wake: '07:00' });
  });

  it('rejects a bad layer, bad HH:MM, and an unknown target', async () => {
    expect(
      (await post('/screen/schedule/Alex', { layer: 'nap', curfew: '21:00', wake: '07:00' }))
        .status,
    ).toBe(400);
    expect(
      (await post('/screen/schedule/Alex', { layer: 'weekday', curfew: '25:00', wake: '07:00' }))
        .status,
    ).toBe(400);
    expect(
      (await post('/screen/schedule/Alex', { layer: 'weekday', curfew: '21:00', wake: '9h30' }))
        .status,
    ).toBe(400);
    const unknown = await post('/screen/schedule/ganon', {
      layer: 'weekday',
      curfew: '21:00',
      wake: '07:00',
    });
    expect(unknown.status).toBe(400);
    const body = (await unknown.json()) as { valid_family?: string[] };
    expect(body.valid_family).toEqual(['Alex', 'Sam']);
  });

  it('schedule writes land in the audit trail', async () => {
    const audit = (await (await get('/screen/audit?days=1')).json()) as AuditResponse;
    expect(
      audit.entries.some((e) => e.action === 'schedule' && e.actor === 'app' && e.target === 'Alex'),
    ).toBe(true);
  });
});

describe('slow lane — POST /screen/slowlane + DELETE /screen/slowlane/{target}', () => {
  it('duration is REQUIRED; mbit and target are validated; nothing mutates on a 400', async () => {
    const before = await (await get('/screen/status')).text();
    expect((await post('/screen/slowlane', { target: 'salon_tv', mbit: 5 })).status).toBe(400);
    expect(
      (await post('/screen/slowlane', { target: 'salon_tv', mbit: 0, duration_minutes: 30 }))
        .status,
    ).toBe(400);
    expect(
      (await post('/screen/slowlane', { target: 'salon_tv', mbit: 99, duration_minutes: 30 }))
        .status,
    ).toBe(400);
    expect(
      (await post('/screen/slowlane', { target: 'salon_tv', mbit: 5, duration_minutes: 0 }))
        .status,
    ).toBe(400);
    expect(
      (await post('/screen/slowlane', { target: 'salon_tv', mbit: 5, duration_minutes: 999 }))
        .status,
    ).toBe(400);
    // Slow-lane targets are members or screens — never 'shared'/'all'.
    expect(
      (await post('/screen/slowlane', { target: 'shared', mbit: 5, duration_minutes: 30 })).status,
    ).toBe(400);
    expect(await (await get('/screen/status')).text()).toBe(before);
  });

  it('throttles a screen: status exposes {mbit, expires_at}; DELETE lifts it', async () => {
    const res = await post('/screen/slowlane', {
      target: 'salon_tv',
      mbit: 5,
      duration_minutes: 60,
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as SlowlaneResponse;
    expect(body.status).toBe('slowlane');
    expect(body.mbit).toBe(5);
    expect(body.expires_at).toBe('2026-07-17T21:45:00'); // 20:45 + 60
    expect(body.failures).toEqual([]);

    let tv = (await status()).screens.find((s) => s.key === 'salon_tv')!;
    expect(tv.slowlane).toEqual({ mbit: 5, expires_at: '2026-07-17T21:45:00' });
    // A throttle is NOT a block — no hold, not blocked.
    expect(tv.blocked).toBe(false);
    expect(tv.hold).toBeNull();

    const lifted = await del('/screen/slowlane/salon_tv');
    expect(lifted.status).toBe(200);
    expect(((await lifted.json()) as SlowlaneResponse).status).toBe('slowlane_lifted');
    tv = (await status()).screens.find((s) => s.key === 'salon_tv')!;
    expect(tv.slowlane).toBeNull();
  });

  it('throttles a kid (member target) and audits both directions', async () => {
    expect(
      (await post('/screen/slowlane', { target: 'Alex', mbit: 2, duration_minutes: 30 })).status,
    ).toBe(200);
    const alex = (await status()).children.find((c) => c.name === 'Alex')!;
    expect(alex.slowlane).toEqual({ mbit: 2, expires_at: '2026-07-17T21:15:00' });
    expect(alex.personal_blocked).toBe(false);

    expect((await del('/screen/slowlane/Alex')).status).toBe(200);
    expect((await status()).children.find((c) => c.name === 'Alex')!.slowlane).toBeNull();

    const audit = (await (await get('/screen/audit?days=1')).json()) as AuditResponse;
    expect(
      audit.entries.some((e) => e.action === 'slowlane' && e.target === 'Alex' && e.minutes === 30),
    ).toBe(true);
    expect(audit.entries.some((e) => e.action === 'slowlane_lift' && e.target === 'Alex')).toBe(
      true,
    );
  });

  it('DELETE on an unknown target → 400; injection never mutates', async () => {
    expect((await del('/screen/slowlane/ganon')).status).toBe(400);

    const before = await (await get('/screen/status')).text();
    const res = await post('/screen/slowlane?inject=502', {
      target: 'salon_tv',
      mbit: 5,
      duration_minutes: 60,
    });
    expect(res.status).toBe(502);
    expect(await (await get('/screen/status')).text()).toBe(before);

    const partial = await post('/screen/slowlane?inject=partial', {
      target: 'salon_tv',
      mbit: 5,
      duration_minutes: 60,
    });
    expect(partial.status).toBe(502);
    const pbody = (await partial.json()) as MutationResponse;
    expect(pbody.status).toBe('slowlane_partial');
    expect(pbody.failures!.length).toBeGreaterThan(0);
    expect(await (await get('/screen/status')).text()).toBe(before);
  });
});
