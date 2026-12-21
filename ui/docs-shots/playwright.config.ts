/*
 * Playwright config for the docs screenshot pipeline (plan Task 8).
 * Run: npm run docs:shots   (from ui/)
 *
 * Same wiring as the e2e smoke config — built app via `vite preview` at
 * base /app/ + the stateful demo mock API with DEMO_NOW pinned — but on
 * its own ports so `npm run docs:shots` never collides with a live
 * `npm run e2e` / `npm run dev` session.
 *
 * Determinism levers (the shoot spec asserts byte-equality per shot):
 *  - DEMO_NOW pins the demo server clock; page.clock pins the browser's.
 *  - One worker, shots in manifest order (the demo server is stateful).
 *  - reuseExistingServer: false — a stray server fails loudly, never
 *    silently feeds unpinned state into the captures.
 *  - --hide-scrollbars: overlay-scrollbar fade is the one animation CSS
 *    can't reach; without it, scrolled captures race the fade-out.
 */

import { fileURLToPath } from 'node:url';
import { defineConfig } from '@playwright/test';
import { DEMO_API, DEMO_NOW, DEMO_PORT, PREVIEW_PORT } from './shots.config';

const UI_ROOT = fileURLToPath(new URL('..', import.meta.url));

export default defineConfig({
  testDir: fileURLToPath(new URL('.', import.meta.url)),
  fullyParallel: false,
  workers: 1,
  reporter: [['list']],
  // One test = one named shot = up to 8 driven captures (2 locales ×
  // 2 viewports × 2 determinism passes) in fresh browser contexts.
  timeout: 120_000,
  use: {
    baseURL: `http://127.0.0.1:${PREVIEW_PORT}`,
    launchOptions: { args: ['--hide-scrollbars'] },
  },
  webServer: [
    {
      command: 'node demo/server.mjs',
      cwd: UI_ROOT,
      url: `${DEMO_API}/screen/status`,
      env: { PORT: String(DEMO_PORT), DEMO_NOW },
      reuseExistingServer: false,
      timeout: 30_000,
    },
    {
      command: `npx vite build && npx vite preview --host 127.0.0.1 --port ${PREVIEW_PORT} --strictPort`,
      cwd: UI_ROOT,
      url: `http://127.0.0.1:${PREVIEW_PORT}/app/`,
      env: { DEMO_API },
      reuseExistingServer: false,
      timeout: 180_000,
    },
  ],
});
