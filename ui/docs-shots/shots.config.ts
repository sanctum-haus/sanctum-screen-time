/*
 * Docs screenshot manifest: named shots × locale (fr, en)
 * × viewport (phone 390×844 @2x, desktop 1200×800).
 *
 * Each shot drives the BUILT app (vite preview at /app/) against the demo
 * engine, whose clock stands still, so every rendered string (countdowns,
 * «jusqu'à demain 9 h 00», the log) is reproducible bytes. The captured
 * PNGs feed the Parents' Guide. The family is invented (Alex and Sam,
 * 02:00:00:00:00:XX MACs).
 *
 * EXECUTION ORDER CONTRACT: the demo server is STATEFUL and boots fresh
 * per pipeline run. Shots run in array order, one worker: read-only shots
 * first, state-arming shots (`more-time`, `homework`, `paused`) LAST, so
 * every shot sees the same server state on every run. `homework` hides the
 * bonus of `more-time` on Alex's card, and the pause of `paused` ends it.
 */

import { expect, type APIRequestContext, type Page } from '@playwright/test';
import { LOCALE_STORAGE_KEY, type Locale } from '../src/i18n';

export { LOCALE_STORAGE_KEY };

// ── Pipeline wiring (ports distinct from the e2e smoke run) ─────

export const DEMO_PORT = 8494;
export const PREVIEW_PORT = 4182;
export const DEMO_API = `http://127.0.0.1:${DEMO_PORT}`;

/**
 * Browser timezone for every capture. The demo emits offset-less local
 * ISO strings and the app formats them through Intl, so pinning the
 * context timezone (with page.clock fixed at the demo's clock) makes every
 * client-rendered clock string deterministic too.
 */
export const SHOT_TIMEZONE = 'America/Toronto';

// ── Variants ────────────────────────────────────────────────────

export type ShotLocale = 'fr' | 'en';
export const SHOT_LOCALES: readonly ShotLocale[] = ['fr', 'en'];

/** localStorage value for src/i18n.ts (key LOCALE_STORAGE_KEY). */
export const APP_LOCALE: Record<ShotLocale, Locale> = {
  fr: 'fr-CA',
  en: 'en',
};

export type ShotViewportName = 'phone' | 'desktop';
export interface ShotViewport {
  width: number;
  height: number;
  deviceScaleFactor: number;
}
export const SHOT_VIEWPORTS: Record<ShotViewportName, ShotViewport> = {
  phone: { width: 390, height: 844, deviceScaleFactor: 2 },
  desktop: { width: 1200, height: 800, deviceScaleFactor: 1 },
};
export const SHOT_VIEWPORT_NAMES: readonly ShotViewportName[] = ['phone', 'desktop'];

// ── Locale-specific driving copy (verbatim from src/i18n.ts) ────
// Clock strings go through Intl, which may join with narrow no-break
// spaces depending on ICU — \s* in the regexes covers both.

const COPY: Record<
  ShotLocale,
  {
    pauseButton: string;
    dinner: string;
    confirm: string;
    alexCountdown: RegExp;
    consoleHold: RegExp;
    hardPause: string;
    weekendEffective: string;
    videoUsed: RegExp;
    connectionChecked: RegExp;
    noPairingCode: string;
    bonusUntil: RegExp;
    homeworkUntil: RegExp;
    pausedUntil: RegExp;
    pausedThenCurfew: RegExp;
    resumeButton: string;
  }
> = {
  fr: {
    pauseButton: 'Pause internet',
    dinner: 'Souper 1 h',
    confirm: 'Mettre en pause',
    alexCountdown: /Couvre-feu dans 1 h 15/,
    consoleHold:
      /Bloqué par un parent · depuis 19\s*h\s*30 · jusqu'à demain 9\s*h\s*00/,
    hardPause: 'Coupe son accès à internet par la maison',
    weekendEffective: 'En vigueur',
    videoUsed: /49 min \/ 1 h 30/,
    connectionChecked: /vérifié à 20\s*h\s*45/,
    noPairingCode: 'Pas de code sur cette adresse',
    bonusUntil: /Temps bonus jusqu'à 22\s*h\s*30/,
    homeworkUntil: /Devoirs jusqu'à 22\s*h\s*45/,
    pausedUntil: /En pause jusqu'à 21\s*h\s*45/,
    pausedThenCurfew: /En pause, puis couvre-feu jusqu'à 7\s*h\s*00/,
    resumeButton: 'Reprendre internet',
  },
  en: {
    pauseButton: 'Pause the internet',
    dinner: 'Supper 1 hr',
    confirm: 'Pause now',
    alexCountdown: /Curfew in 1 hr 15 min/,
    consoleHold: /Blocked by a parent · since 7:30.* · until tomorrow 9:00/,
    hardPause: 'Cuts its internet at home',
    weekendEffective: 'Active now',
    videoUsed: /49 min \/ 1 hr 30 min/,
    connectionChecked: /checked at 8:45/,
    noPairingCode: 'No code at this address',
    bonusUntil: /Bonus time until 10:30/,
    homeworkUntil: /Homework until 10:45/,
    pausedUntil: /Paused until 9:45/,
    pausedThenCurfew: /Paused, then curfew until 7:00/,
    resumeButton: 'Resume the internet',
  },
};

// ── Shared settle helpers ───────────────────────────────────────

/** Home roster rendered = /screen/status answered — the app is live. */
async function settleHome(page: Page, locale: ShotLocale): Promise<void> {
  const alex = page.getByTestId('kid-card-Alex');
  await expect(alex).toBeVisible();
  await expect(page.getByTestId('kid-card-Sam')).toBeVisible();
  await expect(alex).toContainText(COPY[locale].alexCountdown);
  await expect(alex.getByRole('progressbar')).toBeVisible(); // budget landed
}

/** Every Settings card loaded — any of them can be inside the frame. */
async function settleSettings(page: Page, locale: ShotLocale): Promise<void> {
  const connection = page.getByTestId('settings-connection');
  await expect(connection).toHaveAttribute('data-tone', 'ok');
  // Also proves the fixed page clock works: «vérifié à 20 h 45».
  await expect(connection).toContainText(COPY[locale].connectionChecked);
  await expect(page.getByTestId('settings-pairing')).toContainText(COPY[locale].noPairingCode);
  await expect(page.getByTestId('settings-mirrors').locator('.mirror-row')).toHaveCount(4);
  await expect(page.getByTestId('settings-audit').locator('.audit-row').first()).toBeVisible();
}

/** One request to the demo engine. Its clock stands still, so a repeat changes nothing. */
async function post(api: APIRequestContext, path: string, data: object): Promise<void> {
  const res = await api.post(`${DEMO_API}${path}`, { data });
  expect(res.ok()).toBe(true);
}

// ── The manifest ────────────────────────────────────────────────

export interface ShotDef {
  /** Output basename: out/<name>.<locale>.<viewport>.png */
  name: string;
  /** Tab index in the app shell (Accueil/Appareils/Horaire/Activité/Réglages). */
  tab: number;
  /** The state of the demo home for this shot, set once before its captures. */
  arm?: (api: APIRequestContext) => Promise<void>;
  /** Drive a fresh page into the exact state to capture, and settle it. */
  prepare: (page: Page, locale: ShotLocale) => Promise<void>;
  /** data-testid scrolled into view before capture (instant, no smooth). */
  scrollTo?: string;
}

export const SHOTS: readonly ShotDef[] = [
  // ── Read-only shots (the demo home as it starts) ──
  {
    name: 'home',
    tab: 0,
    prepare: settleHome,
  },
  {
    name: 'pause-sheet',
    tab: 0,
    prepare: async (page, locale) => {
      await settleHome(page, locale);
      await page.getByRole('button', { name: COPY[locale].pauseButton, exact: true }).click();
      const sheet = page.getByRole('dialog');
      await expect(sheet).toBeVisible();
      // Show the flow mid-choice: «Souper 1 h» picked, confirm armed.
      await sheet.getByRole('radio', { name: COPY[locale].dinner }).click();
      await expect(sheet.getByRole('button', { name: COPY[locale].confirm })).toBeEnabled();
    },
  },
  {
    name: 'device-held-until',
    tab: 1,
    prepare: async (page, locale) => {
      await expect(page.getByTestId('device-console')).toContainText(COPY[locale].consoleHold);
      await expect(page.getByTestId('kid-device-02:00:00:00:00:02')).toContainText(
        COPY[locale].hardPause,
      );
    },
    scrollTo: 'device-console',
  },
  {
    name: 'schedule',
    tab: 2,
    prepare: async (page, locale) => {
      await expect(page.getByTestId('schedule-Alex')).toBeVisible();
      await expect(page.getByTestId('layer-Alex-friday')).toContainText(
        COPY[locale].weekendEffective,
      );
    },
  },
  {
    name: 'budget',
    tab: 3,
    prepare: async (page, locale) => {
      const alex = page.getByTestId('activity-Alex');
      await expect(alex.getByRole('progressbar')).toBeVisible();
      await expect(alex.getByTestId('usage-video_streaming')).toContainText(
        COPY[locale].videoUsed,
      );
      await expect(page.getByTestId('activity-Sam')).toBeVisible();
    },
  },
  {
    name: 'settings-pairing',
    tab: 4,
    prepare: settleSettings,
    scrollTo: 'settings-pairing',
  },
  {
    name: 'audit',
    tab: 4,
    prepare: settleSettings,
    scrollTo: 'settings-audit',
  },

  // ── State-arming shots — LAST (see execution order contract) ──
  {
    name: 'more-time',
    tab: 0,
    // What «+30 min» sends: 30 minutes after the curfew of tonight.
    arm: (api) => post(api, '/screen/override', { target: 'Alex', until: '2026-07-17T22:30:00' }),
    prepare: async (page, locale) => {
      await expect(page.getByTestId('kid-card-Alex')).toContainText(COPY[locale].bonusUntil);
      await expect(page.getByTestId('kid-card-Sam')).toBeVisible();
    },
  },
  {
    name: 'homework',
    tab: 0,
    arm: (api) => post(api, '/screen/homework', { target: 'Alex', action: 'start' }),
    prepare: async (page, locale) => {
      await expect(page.getByTestId('kid-card-Alex')).toContainText(COPY[locale].homeworkUntil);
      await expect(page.getByTestId('kid-card-Sam')).toBeVisible();
    },
  },
  {
    name: 'paused',
    tab: 0,
    arm: async (api) => {
      await post(api, '/screen/homework', { target: 'Alex', action: 'stop' });
      await post(api, '/screen/pause', { who: 'kids', duration_minutes: 60 });
    },
    prepare: async (page, locale) => {
      await expect(page.getByTestId('kid-card-Alex')).toContainText(COPY[locale].pausedUntil);
      // Sam's curfew begins before the pause ends.
      await expect(page.getByTestId('kid-card-Sam')).toContainText(COPY[locale].pausedThenCurfew);
      await expect(page.getByRole('button', { name: COPY[locale].resumeButton })).toBeVisible();
    },
  },
];
