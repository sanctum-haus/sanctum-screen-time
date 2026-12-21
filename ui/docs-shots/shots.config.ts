/*
 * Docs screenshot manifest (plan Task 8) — named shots × locale (fr, en)
 * × viewport (phone 390×844 @2x, desktop 1200×800).
 *
 * Each shot drives the BUILT app (vite preview at /app/) against the demo
 * mock API with the clock pinned at DEMO_NOW, so every rendered string —
 * countdowns, «expire à 10 h 00», audit sentences — is reproducible bytes.
 * The captured PNGs feed the Parents' Guide (spec §P6): placeholder family
 * only (Alex/Sam, FA:CE:DE:CA:CA:XX MACs) — zero real family data by
 * construction.
 *
 * EXECUTION ORDER CONTRACT: the demo server is STATEFUL and boots fresh
 * per pipeline run. Shots run in array order, one worker — read-only shots
 * first, state-arming shots (`more-time`, `homework`) LAST, so every shot
 * sees the same server state on every run. `more-time` arms an override on
 * Alex that no demo endpoint clears; `homework` runs after it and wins the
 * next-event precedence, so the leftover override is never visible.
 */

import { expect, type APIRequestContext, type Page } from '@playwright/test';
import { LOCALE_STORAGE_KEY, type Locale } from '../src/i18n';

export { LOCALE_STORAGE_KEY };

// ── Pipeline wiring (ports distinct from the e2e smoke run) ─────

export const DEMO_PORT = 8494;
export const PREVIEW_PORT = 4182;
export const DEMO_API = `http://127.0.0.1:${DEMO_PORT}`;

/** Pinned demo clock — same instant the smoke suite uses (plan Task 2). */
export const DEMO_NOW = '2026-07-17T20:45';

/**
 * Browser timezone for every capture. The demo emits offset-less local
 * ISO strings and the app formats them through Intl, so pinning the
 * context timezone (with page.clock fixed at DEMO_NOW) makes every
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
    homeworkBtn: string;
    alexCountdown: RegExp;
    consoleHold: RegExp;
    staleMirror: RegExp;
    weekendEffective: string;
    entertainmentUsed: RegExp;
    connectionChecked: RegExp;
    pairingStaged: string;
    bonusUntil: RegExp;
    homeworkUntil: RegExp;
  }
> = {
  fr: {
    pauseButton: 'Pause internet',
    dinner: 'Souper 1 h',
    confirm: 'Mettre en pause',
    homeworkBtn: 'Devoirs',
    alexCountdown: /Couvre-feu dans 1 h 15/,
    consoleHold: /Bloqué manuellement par papa · expire à 10\s*h\s*00/,
    staleMirror: /périmé/,
    weekendEffective: 'En vigueur',
    entertainmentUsed: /1 h 24 \/ 2 h/,
    connectionChecked: /vérifié à 20\s*h\s*45/,
    pairingStaged: "En attente d'activation",
    bonusUntil: /Temps bonus jusqu'à 21\s*h\s*15/,
    homeworkUntil: /Devoirs jusqu'à 22\s*h\s*45/,
  },
  en: {
    pauseButton: 'Pause the internet',
    dinner: 'Supper 1 hr',
    confirm: 'Pause now',
    homeworkBtn: 'Homework',
    alexCountdown: /Curfew in 1 hr 15 min/,
    consoleHold: /Blocked manually by papa · expires at 10:00/,
    staleMirror: /out of date/,
    weekendEffective: 'Active now',
    entertainmentUsed: /1 hr 24 min \/ 2 hr/,
    connectionChecked: /checked at 8:45/,
    pairingStaged: 'Waiting for activation',
    bonusUntil: /Bonus time until 9:15/,
    homeworkUntil: /Homework until 10:45/,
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
  await expect(page.getByTestId('settings-pairing')).toContainText(COPY[locale].pairingStaged);
  await expect(page.getByTestId('settings-mirrors').locator('.mirror-row')).toHaveCount(6);
  await expect(page.getByTestId('settings-audit').locator('.audit-row').first()).toBeVisible();
}

// ── The manifest ────────────────────────────────────────────────

export interface ShotDef {
  /** Output basename: out/<name>.<locale>.<viewport>.png */
  name: string;
  /** Tab index in the app shell (Accueil/Appareils/Horaire/Activité/Réglages). */
  tab: number;
  /** One-time, idempotent server-side arm before this shot's captures. */
  arm?: (api: APIRequestContext) => Promise<void>;
  /** Drive a fresh page into the exact state to capture, and settle it. */
  prepare: (page: Page, locale: ShotLocale) => Promise<void>;
  /** data-testid scrolled into view before capture (instant, no smooth). */
  scrollTo?: string;
}

export const SHOTS: readonly ShotDef[] = [
  // ── Read-only shots (fixture state, untouched) ──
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
      const console_ = page.getByTestId('device-console');
      await expect(console_).toContainText(COPY[locale].consoleHold);
      // Coverage payload landed too (rung badges on the kid devices).
      await expect(page.getByTestId('kid-device-FA:CE:DE:CA:CA:02')).toContainText(
        COPY[locale].staleMirror,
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
      await expect(alex.getByTestId('usage-entertainment')).toContainText(
        COPY[locale].entertainmentUsed,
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
    // Armed once via the demo API (idempotent under the pinned clock):
    // +30 min on Alex ⇒ «Temps bonus jusqu'à 21 h 15» on every capture.
    arm: async (api) => {
      const res = await api.post(`${DEMO_API}/screen/override`, {
        data: { target: 'Alex', minutes: 30 },
      });
      expect(res.ok()).toBe(true);
    },
    prepare: async (page, locale) => {
      await expect(page.getByTestId('kid-card-Alex')).toContainText(COPY[locale].bonusUntil);
      await expect(page.getByTestId('kid-card-Sam')).toBeVisible();
    },
  },
  {
    name: 'homework',
    tab: 0,
    // Homework display is client-local (Home keeps the window from the
    // engine's `until`), so each capture clicks «Devoirs» itself. The demo
    // reply derives from the pinned clock ⇒ identical bytes every time.
    // NOTE: no settleHome here — Alex's next-event line is the armed
    // `more-time` bonus at this point, not the curfew countdown.
    prepare: async (page, locale) => {
      const alex = page.getByTestId('kid-card-Alex');
      await expect(alex).toBeVisible();
      await expect(page.getByTestId('kid-card-Sam')).toBeVisible();
      await expect(alex.getByRole('progressbar')).toBeVisible(); // budget landed
      await alex.getByRole('button', { name: COPY[locale].homeworkBtn, exact: true }).click();
      await expect(alex).toContainText(COPY[locale].homeworkUntil);
    },
  },
];
