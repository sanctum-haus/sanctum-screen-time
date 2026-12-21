/*
 * Playwright smoke — plan Task 7.
 *
 * Runs against `vite preview` (built app, base /app/) + the demo mock API
 * with the clock pinned at DEMO_NOW=2026-07-17T20:45, so every asserted
 * time string is deterministic: Alex is 75 min from curfew (ok), Sam is
 * 15 min out — inside her 30-min wind-down (warn).
 *
 * Covers the plan's six assertions:
 *   1. all 5 screens render with fixture data (no hardcoded family — the
 *      roster comes from /screen/status);
 *   2. pause flow: confirm sheet → optimistic flip → mock 200 → state flips;
 *   3. ?inject=502 on pause → red ErrorBanner, NO success UI (honesty gate);
 *   4. ?inject=partial → failures[] listed verbatim;
 *   5. fr-CA default + EN toggle flips the copy;
 *   6. prefers-reduced-motion honored (animation/transition durations
 *      collapse to zero).
 *
 * Error injection uses the demo server's own ?inject=… contract: route
 * interception rewrites the app's /screen/pause URL, so the failure is a
 * real HTTP 502 from the mock — not a fabricated in-test response.
 *
 * ORDERING CONTRACT: one worker, source order (playwright.config.ts).
 * Read-only render specs come first; the pause-flow spec mutates the
 * shared demo state and restores it via /screen/resume — which also
 * releases the fixture console hold, so the Devices hold assertion must
 * stay ABOVE the pause-flow spec. Injected failures never mutate state.
 */

import { expect, test, type Page } from '@playwright/test';
import { DEMO_API, DEMO_SLOW_MS } from '../playwright.config';

// ── fr-CA copy under test (verbatim from src/i18n.ts) ───────────
// Clock strings go through Intl, which may join with narrow no-break
// spaces depending on ICU — \s* in the regexes covers both.

const FR = {
  title: "Temps d'écran",
  pauseButton: 'Pause internet',
  pauseConfirm: 'Mettre en pause',
  pauseDinner: 'Souper 1 h',
  durationHint: 'Choisis une durée pour continuer.',
  errServer: "Le serveur a renvoyé une erreur. Rien n'a été modifié.",
  errPartial: "Ça n'a pas fonctionné partout — certains appareils n'ont pas répondu.",
  failuresTitle: 'Appareils en échec (1)',
} as const;

const RE = {
  alexCountdown: /Couvre-feu dans 1 h 15/,
  samWinddown: /Ralenti avant le dodo — couvre-feu à 21\s*h\s*00/,
  consoleHold: /Bloqué manuellement par papa · expire à 10\s*h\s*00/,
  scheduleAlexFriday: /Couvre-feu 23\s*h\s*00 · réveil 16\s*h\s*00/,
  auditPause: /Maman a mis en pause “Tous les enfants” — 1 h — hier 18\s*h\s*02/,
  pausedUntil2145: /En pause jusqu'à 21\s*h\s*45/,
  pausedUntilAny: /En pause jusqu'à/,
};

// ── Helpers ─────────────────────────────────────────────────────

async function gotoHome(page: Page): Promise<void> {
  await page.goto('/app/');
  // Roster rendered = /screen/status answered — the app is live.
  await expect(page.getByTestId('kid-card-Alex')).toBeVisible();
  await expect(page.getByTestId('kid-card-Sam')).toBeVisible();
}

function navTab(page: Page, name: string) {
  return page.locator('nav').getByRole('button', { name, exact: true });
}

/**
 * Rewrite the app's POST /screen/pause to carry ?inject=<mode>, so the
 * demo server itself produces the failure (or the slow window).
 */
async function injectOnPause(page: Page, mode: '502' | 'partial' | 'slow'): Promise<void> {
  await page.route('**/screen/pause', (route) => {
    const url = new URL(route.request().url());
    url.searchParams.set('inject', mode);
    return route.continue({ url: url.toString() });
  });
}

/**
 * Drive the pause flow to the confirm click: open the sheet, verify the
 * duration is REQUIRED (confirm disabled until chosen), pick «Souper 1 h»
 * (target stays the default «Tous les enfants»), confirm.
 */
async function confirmDinnerPause(page: Page): Promise<void> {
  await page.getByRole('button', { name: FR.pauseButton, exact: true }).click();
  const sheet = page.getByRole('dialog');
  await expect(sheet).toBeVisible();
  const confirm = sheet.getByRole('button', { name: FR.pauseConfirm });
  await expect(confirm).toBeDisabled(); // duration REQUIRED (plan Task 3)
  await expect(sheet.getByText(FR.durationHint)).toBeVisible();
  await sheet.getByRole('radio', { name: FR.pauseDinner }).click();
  await expect(confirm).toBeEnabled();
  await confirm.click();
}

interface DemoStatus {
  children: { name: string; personal_blocked: boolean }[];
}

/** Engine-side truth, straight from the demo API (never via the UI). */
async function demoChildren(
  request: import('@playwright/test').APIRequestContext,
): Promise<DemoStatus['children']> {
  const res = await request.get(`${DEMO_API}/screen/status`);
  expect(res.ok()).toBe(true);
  const body = (await res.json()) as DemoStatus;
  expect(body.children.length).toBeGreaterThan(0);
  return body.children;
}

// ── 1. All 5 screens render with fixture data ───────────────────

test('Home renders the fixture roster in fr-CA', async ({ page }) => {
  await gotoHome(page);
  await expect(page.getByRole('heading', { level: 1, name: FR.title })).toBeVisible();

  const alex = page.getByTestId('kid-card-Alex');
  await expect(alex).toHaveAttribute('data-tone', 'ok');
  await expect(alex).toContainText('Alex');
  await expect(alex).toContainText(RE.alexCountdown);
  // Budget bar renders only when configured — Alex has one, Sam does not.
  await expect(alex.getByRole('progressbar', { name: "Budget d'écran" })).toBeVisible();
  await expect(alex).toContainText("Il reste 36 min aujourd'hui");
  for (const label of ['+15 min', '+30 min', 'Devoirs', 'Dodo maintenant']) {
    await expect(alex.getByRole('button', { name: label, exact: true })).toBeVisible();
  }

  const sam = page.getByTestId('kid-card-Sam');
  await expect(sam).toHaveAttribute('data-tone', 'warn');
  await expect(sam).toContainText(RE.samWinddown);
  await expect(sam.getByRole('progressbar')).toHaveCount(0);

  // THE pause button — present, full-width class, NOT armed while idle.
  const pause = page.getByRole('button', { name: FR.pauseButton, exact: true });
  await expect(pause).toBeVisible();
  await expect(pause).toHaveClass('pause-button');
});

test('Devices renders holds and enforcement-ladder rungs', async ({ page }) => {
  await gotoHome(page);
  await navTab(page, 'Appareils').click();

  const salon = page.getByTestId('device-salon_tv');
  await expect(salon).toContainText('Télé du salon');
  await expect(salon).toHaveAttribute('data-tone', 'ok');
  await expect(salon.getByRole('button', { name: 'Bloquer' })).toBeVisible();

  // The fixture manual hold — «no invisible state»: owner AND expiry shown.
  const console_ = page.getByTestId('device-console');
  await expect(console_).toHaveAttribute('data-tone', 'bad');
  await expect(console_).toContainText(RE.consoleHold);
  await expect(console_.getByRole('button', { name: 'Débloquer' })).toBeVisible();

  const shared = page.getByTestId('device-shared-ordi_famille');
  await expect(shared).toContainText('Ordi de la famille');

  // Rung badges: réseau ✓ everywhere; Sam's tablet mirror is stale.
  const alexPhone = page.getByTestId('kid-device-FA:CE:DE:CA:CA:01');
  await expect(alexPhone).toContainText("Téléphone d'Alex");
  await expect(alexPhone).toContainText('réseau ✓');
  await expect(alexPhone).toContainText('agent —');
  const samTablet = page.getByTestId('kid-device-FA:CE:DE:CA:CA:02');
  await expect(samTablet).toContainText('miroir ⚠︎ périmé');
});

test('Schedule renders the standing week per member', async ({ page }) => {
  await gotoHome(page);
  await navTab(page, 'Horaire').click();

  const alex = page.getByTestId('schedule-Alex');
  await expect(alex).toBeVisible();
  for (const label of ['Semaine', 'Vendredi', 'Samedi', 'Dimanche', 'Fin de semaine', 'Congés', 'Études']) {
    await expect(alex).toContainText(label);
  }
  // Friday 17 July, and Alex has a friday layer — that row is tonight.
  const alexFriday = page.getByTestId('layer-Alex-friday');
  await expect(alexFriday).toContainText('En vigueur');
  await expect(alexFriday).toContainText(RE.scheduleAlexFriday);
  await expect(page.getByTestId('layer-Alex-weekend')).not.toContainText('En vigueur');

  // Sam has no named days, so Friday night still uses the weekend fallback.
  await expect(page.getByTestId('layer-Sam-friday')).toContainText('Pas défini');
  await expect(page.getByTestId('layer-Sam-weekend')).toContainText('En vigueur');
  await expect(page.getByTestId('layer-Sam-study_mode')).toContainText('Pas défini');
});

test('Activity renders usage bars, budget and no-budget states', async ({ page }) => {
  await gotoHome(page);
  await navTab(page, 'Activité').click();

  const alex = page.getByTestId('activity-Alex');
  await expect(alex.getByRole('progressbar', { name: "Budget d'écran" })).toBeVisible();
  const entertainment = alex.getByTestId('usage-entertainment');
  await expect(entertainment).toContainText('Divertissement');
  await expect(entertainment).toContainText('1 h 24 / 2 h');
  await expect(alex).toContainText('Crédits en banque — 15 min');

  const sam = page.getByTestId('activity-Sam');
  await expect(sam).toContainText('Pas de budget configuré — le temps est suivi, pas limité.');
});

test('Settings renders connection, staged pairing, mirrors and audit', async ({ page }) => {
  await gotoHome(page);
  await navTab(page, 'Réglages').click();

  const connection = page.getByTestId('settings-connection');
  await expect(connection).toHaveAttribute('data-tone', 'ok');
  await expect(connection).toContainText('Connecté au serveur');

  // Loopback host ⇒ pairing is STAGED, not flipped (spec §P2).
  const pairing = page.getByTestId('settings-pairing');
  await expect(pairing).toContainText('Accès téléphone');
  await expect(pairing).toContainText("En attente d'activation");

  const mirrors = page.getByTestId('settings-mirrors');
  await expect(mirrors.locator('.mirror-row')).toHaveCount(6);
  await expect(page.getByTestId('mirror-FA:CE:DE:CA:CA:01')).toContainText('À jour');
  const stale = page.getByTestId('mirror-FA:CE:DE:CA:CA:02');
  await expect(stale).toContainText("Périmé — l'horaire a changé");
  await expect(stale.getByRole('link', { name: 'Guide de configuration' })).toBeVisible();

  // The audit log as a household sentence — exact, clock pinned.
  await expect(page.getByTestId('settings-audit')).toContainText(RE.auditPause);

  await expect(
    page.getByTestId('settings-language').getByRole('radio', { name: 'Français' }),
  ).toHaveAttribute('aria-checked', 'true');
});

// ── 2. Pause flow: sheet → optimistic → mock 200 → state flips ──

test('pause flow: confirm → optimistic flip → engine 200 → truth persists', async ({
  page,
  request,
}) => {
  await gotoHome(page);
  // ?inject=slow holds the demo's 200 for DEMO_SLOW_MS — the window in
  // which the optimistic patch is observable BEFORE the engine confirms.
  await injectOnPause(page, 'slow');

  try {
    await confirmDinnerPause(page);

    // Optimistic phase: cards flip immediately, sheet still open (busy).
    await expect(page.getByTestId('kid-card-Alex')).toHaveAttribute('data-tone', 'bad');
    await expect(page.getByTestId('kid-card-Sam')).toHaveAttribute('data-tone', 'bad');
    await expect(page.getByRole('dialog')).toBeVisible();

    // Mock 200 lands → sheet closes, truth refetched, state stays flipped.
    await expect(page.getByRole('dialog')).toBeHidden({ timeout: DEMO_SLOW_MS + 5000 });
    await expect(page.getByTestId('kid-card-Alex')).toHaveAttribute('data-tone', 'bad');
    await expect(page.getByTestId('kid-card-Sam')).toHaveAttribute('data-tone', 'bad');
    // Pinned 20:45 + «Souper 1 h» = engine hold until 21:45, on BOTH cards.
    await expect(page.getByTestId('kid-card-Alex')).toContainText(RE.pausedUntil2145);
    await expect(page.getByTestId('kid-card-Sam')).toContainText(RE.pausedUntil2145);

    // Engine-side truth, not just pixels.
    for (const child of await demoChildren(request)) {
      expect(child.personal_blocked).toBe(true);
    }
  } finally {
    // Restore shared demo state for the specs that follow.
    const res = await request.post(`${DEMO_API}/screen/resume`, { data: { target: 'all' } });
    expect(res.ok()).toBe(true);
    for (const child of await demoChildren(request)) {
      expect(child.personal_blocked).toBe(false);
    }
  }
});

// ── 3. The honesty gate: 502 can NEVER render success ───────────

test('honesty gate: injected 502 on pause → red banner, full revert, zero success UI', async ({
  page,
  request,
}) => {
  await gotoHome(page);
  await injectOnPause(page, '502');
  await confirmDinnerPause(page);

  // Red ErrorBanner with the classified copy AND the server's own message.
  const banner = page.getByRole('alert');
  await expect(banner).toBeVisible();
  await expect(banner).toContainText(FR.errServer);
  await expect(banner).toContainText('injected server error (demo)');
  await expect(banner).toHaveCSS('border-top-color', 'rgb(255, 69, 58)'); // --bad

  // The sheet stays open for retry; NOTHING renders success.
  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(page.getByTestId('kid-card-Alex')).toHaveAttribute('data-tone', 'ok');
  await expect(page.getByTestId('kid-card-Sam')).toHaveAttribute('data-tone', 'warn');
  await expect(page.getByText(RE.pausedUntilAny)).toHaveCount(0);

  // Injection never mutates: the engine state is untouched.
  for (const child of await demoChildren(request)) {
    expect(child.personal_blocked).toBe(false);
  }
});

// ── 4. Partial failure: failures[] surfaced verbatim ────────────

test('partial failure: failures[] listed, state reverted', async ({ page, request }) => {
  await gotoHome(page);
  await injectOnPause(page, 'partial');
  await confirmDinnerPause(page);

  const banner = page.getByRole('alert');
  await expect(banner).toBeVisible();
  await expect(banner).toContainText(FR.errPartial);
  await expect(banner).toContainText(FR.failuresTitle);
  // The failed leg, verbatim from the engine's fan-out contract.
  await expect(banner).toContainText('FA:CE:DE:CA:CA:04');
  await expect(banner).toContainText('bridge timeout (injected)');

  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(page.getByTestId('kid-card-Alex')).toHaveAttribute('data-tone', 'ok');
  await expect(page.getByText(RE.pausedUntilAny)).toHaveCount(0);
  for (const child of await demoChildren(request)) {
    expect(child.personal_blocked).toBe(false);
  }
});

// ── 5. fr-CA default + EN toggle ────────────────────────────────

test('fr-CA is the default; the EN toggle flips the copy and persists', async ({ page }) => {
  await gotoHome(page); // fresh context — no stored locale
  await expect(page.locator('html')).toHaveAttribute('lang', 'fr-CA');
  await expect(navTab(page, 'Accueil')).toBeVisible();
  await expect(page.getByRole('button', { name: FR.pauseButton, exact: true })).toBeVisible();

  await navTab(page, 'Réglages').click();
  await page
    .getByTestId('settings-language')
    .getByRole('radio', { name: 'English' })
    .click();

  // Whole shell flips — nav, screen content, document language.
  await expect(page.locator('html')).toHaveAttribute('lang', 'en');
  await expect(navTab(page, 'Home')).toBeVisible();
  await expect(page.getByTestId('settings-pairing')).toContainText('Phone access');
  await expect(page.getByTestId('settings-connection')).toContainText('Connected to the server');

  await navTab(page, 'Home').click();
  await expect(
    page.getByRole('button', { name: 'Pause the internet', exact: true }),
  ).toBeVisible();

  // Persisted: a reload comes back in English.
  await page.reload();
  await expect(navTab(page, 'Home')).toBeVisible();
  await expect(
    page.getByRole('button', { name: 'Pause the internet', exact: true }),
  ).toBeVisible();
});

// ── 6. prefers-reduced-motion honored ───────────────────────────

async function motionDurations(page: Page): Promise<{
  durFastS: number;
  durSlowS: number;
  sheetAnimationS: number;
  tabTransitionS: number;
}> {
  const [durFast, durSlow] = await page.evaluate(() => {
    const style = getComputedStyle(document.documentElement);
    return [
      style.getPropertyValue('--dur-fast').trim(),
      style.getPropertyValue('--dur-slow').trim(),
    ];
  });
  const sheetAnimationS = await page
    .locator('.sheet-panel')
    .evaluate((el) => parseFloat(getComputedStyle(el).animationDuration));
  const tabTransitionS = await page
    .locator('.tab')
    .first()
    .evaluate((el) => parseFloat(getComputedStyle(el).transitionDuration));
  return {
    durFastS: durationSeconds(durFast ?? ''),
    durSlowS: durationSeconds(durSlow ?? ''),
    sheetAnimationS,
    tabTransitionS,
  };
}

/**
 * CSS <time> → seconds. The production stylesheet is minified, so the
 * token can read `180ms` (source) or `.18s` (dist) — parse, don't match text.
 */
function durationSeconds(cssTime: string): number {
  const n = parseFloat(cssTime);
  expect(Number.isNaN(n), `unparseable CSS time: ${JSON.stringify(cssTime)}`).toBe(false);
  return cssTime.endsWith('ms') ? n / 1000 : n;
}

test('reduced motion: animation and transition durations collapse to zero', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await gotoHome(page);
  await page.getByRole('button', { name: FR.pauseButton, exact: true }).click();
  await expect(page.getByRole('dialog')).toBeVisible();

  const reduced = await motionDurations(page);
  expect(reduced.durFastS).toBe(0);
  expect(reduced.durSlowS).toBe(0);
  expect(reduced.sheetAnimationS).toBeLessThan(0.001); // effectively none
  expect(reduced.tabTransitionS).toBeLessThan(0.001);

  // Baseline contrast — proves the media query does the work: the same
  // page WITHOUT the preference animates at the token durations.
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  const baseline = await motionDurations(page);
  expect(baseline.durFastS).toBeCloseTo(0.18, 3);
  expect(baseline.durSlowS).toBeCloseTo(0.26, 3);
  expect(baseline.sheetAnimationS).toBeCloseTo(0.26, 3);
  expect(baseline.tabTransitionS).toBeCloseTo(0.18, 3);
});
