/*
 * Playwright smoke config (plan Task 7) — runs e2e/smoke.spec.ts against
 * `vite preview` (the BUILT app at base /app/) + the demo mock API
 * (demo/server.mjs), exactly the wiring the docs-shots pipeline reuses.
 *
 * Determinism:
 *  - DEMO_NOW pins the demo clock to 2026-07-17T20:45 — every asserted
 *    time string («21 h 45», «hier 18 h 02») is reproducible bytes.
 *  - One worker, no parallelism: the demo server is STATEFUL (a pause
 *    mutates it), so specs run in source order against one shared state.
 *  - reuseExistingServer: false — a stray dev server on these ports fails
 *    the run loudly instead of silently testing unpinned state.
 *
 * Ports are non-default (demo 8493, preview 4181) so the smoke run never
 * collides with a live `npm run dev` / `npm run demo` session.
 */

import { defineConfig } from '@playwright/test';

export const DEMO_PORT = 8493;
export const PREVIEW_PORT = 4181;

/** Demo API origin — specs hit it directly to verify engine-side truth. */
export const DEMO_API = `http://127.0.0.1:${DEMO_PORT}`;

/** Pinned demo clock (plan Task 2) — 20:45 puts Sam inside wind-down. */
export const DEMO_NOW = '2026-07-17T20:45';

/** `?inject=slow` delay — the observable optimistic-update window. */
export const DEMO_SLOW_MS = 1500;

export default defineConfig({
  testDir: 'e2e',
  fullyParallel: false,
  workers: 1,
  reporter: [['list']],
  timeout: 30_000,
  use: {
    baseURL: `http://127.0.0.1:${PREVIEW_PORT}`,
    // Phone viewport — the mom-phone surface (bottom tab bar layout).
    viewport: { width: 390, height: 844 },
    locale: 'fr-CA',
    screenshot: 'only-on-failure',
  },
  webServer: [
    {
      command: 'node demo/server.mjs',
      url: `${DEMO_API}/screen/status`,
      env: {
        PORT: String(DEMO_PORT),
        DEMO_NOW,
        DEMO_SLOW_MS: String(DEMO_SLOW_MS),
      },
      reuseExistingServer: false,
      timeout: 30_000,
    },
    {
      command: 'npm run e2e:serve',
      url: `http://127.0.0.1:${PREVIEW_PORT}/app/`,
      env: { DEMO_API },
      reuseExistingServer: false,
      timeout: 180_000,
    },
  ],
});
