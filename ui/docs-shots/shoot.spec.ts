/*
 * Docs screenshot pipeline driver.
 *
 * One test per named shot, in manifest order (the demo server is stateful
 * — see the execution order contract in shots.config.ts). For every
 * locale × viewport variant the shot is driven TWICE in fully fresh
 * browser contexts and the two captures must be byte-identical (SHA-256
 * equality) before the PNG is written to out/<name>.<locale>.<viewport>.png
 * — the determinism gate the Parents' Guide hash-diff check relies on.
 *
 * Determinism levers per capture:
 *  - fresh context: pinned viewport, locale, timezone, reduced motion;
 *  - page.clock.setFixedTime(CLOCK): the browser's clock matches the demo
 *    server's (Settings' «vérifié à …» line is real time);
 *  - system fonts awaited, screenshot with animations disabled + no caret;
 *  - instant (non-smooth) scrollIntoView, overlay scrollbars hidden at
 *    the browser level (see playwright.config.ts).
 */

import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test, type Browser, type Page } from '@playwright/test';
import { CLOCK } from '../demo/engine';
import {
  APP_LOCALE,
  LOCALE_STORAGE_KEY,
  PREVIEW_PORT,
  SHOTS,
  SHOT_LOCALES,
  SHOT_TIMEZONE,
  SHOT_VIEWPORTS,
  SHOT_VIEWPORT_NAMES,
  type ShotDef,
  type ShotLocale,
  type ShotViewportName,
} from './shots.config';

const OUT_DIR = fileURLToPath(new URL('./out/', import.meta.url));
const APP_URL = `http://127.0.0.1:${PREVIEW_PORT}/app/`;

/** Post-settle paint budget — layout is already asserted; this only lets
 *  the compositor finish. The double-capture hash gate catches any excess. */
const PAINT_SETTLE_MS = 250;

test.beforeAll(() => {
  // Fresh out/ every run — a renamed shot must not leave a stale twin.
  fs.rmSync(OUT_DIR, { recursive: true, force: true });
  fs.mkdirSync(OUT_DIR, { recursive: true });
});

const sha256 = (buf: Buffer): string => createHash('sha256').update(buf).digest('hex');

/** PNG IHDR pixel size (bytes 16-24, big-endian) — validates @2x output. */
function pngSize(buf: Buffer): { width: number; height: number } {
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
}

async function driveAndCapture(
  browser: Browser,
  shot: ShotDef,
  locale: ShotLocale,
  viewportName: ShotViewportName,
): Promise<Buffer> {
  const vp = SHOT_VIEWPORTS[viewportName];
  const context = await browser.newContext({
    viewport: { width: vp.width, height: vp.height },
    deviceScaleFactor: vp.deviceScaleFactor,
    locale: APP_LOCALE[locale],
    timezoneId: SHOT_TIMEZONE,
    reducedMotion: 'reduce',
  });
  try {
    await context.addInitScript(
      ([key, value]) => {
        window.localStorage.setItem(key as string, value as string);
      },
      [LOCALE_STORAGE_KEY, APP_LOCALE[locale]] as const,
    );
    const page = await context.newPage();
    // Client clock = demo server clock (local time, without an offset).
    await page.clock.setFixedTime(new Date(CLOCK));
    await page.goto(APP_URL);

    if (shot.tab !== 0) {
      await page.locator('nav .tab').nth(shot.tab).click();
    }
    await shot.prepare(page, locale);

    if (shot.scrollTo !== undefined) {
      await page.getByTestId(shot.scrollTo).scrollIntoViewIfNeeded();
    }
    // Park the virtual mouse in a non-interactive corner: after a driven
    // click the cursor rests on the clicked control and its :hover paint
    // races the re-render (observed on the pause-sheet radio) — and docs
    // shots should not show hover states anyway.
    await page.mouse.move(0, 0);
    await settlePaint(page);
    return await page.screenshot({ animations: 'disabled', caret: 'hide', scale: 'device' });
  } finally {
    await context.close();
  }
}

async function settlePaint(page: Page): Promise<void> {
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(PAINT_SETTLE_MS);
}

for (const shot of SHOTS) {
  test(`shot: ${shot.name}`, async ({ browser, request }, testInfo) => {
    if (shot.arm !== undefined) {
      await shot.arm(request);
    }

    for (const locale of SHOT_LOCALES) {
      for (const viewportName of SHOT_VIEWPORT_NAMES) {
        const label = `${shot.name}.${locale}.${viewportName}`;

        // Determinism gate: two independent drives, identical bytes.
        const first = await driveAndCapture(browser, shot, locale, viewportName);
        const second = await driveAndCapture(browser, shot, locale, viewportName);
        if (sha256(first) !== sha256(second)) {
          // Keep both captures for diagnosis before failing.
          fs.writeFileSync(testInfo.outputPath(`${label}.a.png`), first);
          fs.writeFileSync(testInfo.outputPath(`${label}.b.png`), second);
        }
        expect(sha256(second), `non-deterministic capture: ${label}`).toBe(sha256(first));

        // @2x contract: pixel size = CSS viewport × deviceScaleFactor.
        const vp = SHOT_VIEWPORTS[viewportName];
        expect(pngSize(first)).toEqual({
          width: vp.width * vp.deviceScaleFactor,
          height: vp.height * vp.deviceScaleFactor,
        });

        fs.writeFileSync(path.join(OUT_DIR, `${label}.png`), first);
      }
    }
  });
}
