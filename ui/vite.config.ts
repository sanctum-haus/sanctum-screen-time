/// <reference types="vitest/config" />
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The demo mock API (demo/server.mjs, default port 8484). Dev and preview
// proxy /screen/* to it so the app's relative fetches hit the mock —
// same wiring the Playwright smoke and docs-shots pipelines use.
const DEMO_API = process.env.DEMO_API ?? 'http://127.0.0.1:8484';

// Served by Force Flow at /app/ (legacy /pwa/ untouched — plan Global Constraints).
export default defineConfig({
  base: '/app/',
  plugins: [react()],
  server: {
    proxy: { '/screen': DEMO_API },
  },
  preview: {
    proxy: { '/screen': DEMO_API },
  },
  test: {
    // NOTE: run via `npm test` — it sets NODE_OPTIONS=--no-experimental-webstorage.
    // Node 26 ships an experimental globalThis.localStorage that shadows
    // jsdom's and returns undefined without --localstorage-file.
    environment: 'jsdom',
    include: ['src/**/*.test.ts', 'src/**/*.test.tsx', 'demo/**/*.test.ts'],
  },
});
