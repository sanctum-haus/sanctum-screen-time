/*
 * Playwright smoke tests: the built app in a real browser.
 *
 * Runs against `vite preview` (built app, base /app/) + the demo engine.
 * Its clock stands still at 2026-07-17T20:45, so every asserted time string
 * is deterministic: Alex is 75 min from curfew (ok), Sam is 15 min out,
 * inside the 30-min wind-down (warn).
 *
 * Covers:
 *   1. all 5 screens render the demo home (no hardcoded family: the
 *      roster comes from /screen/status);
 *   2. pause flow: sheet → optimistic flip → 200 → truth → the pause ends;
 *   3. ?inject=502 on pause → red ErrorBanner, NO success UI (honesty gate);
 *   4. ?inject=partial → the device that did not obey is named;
 *   5. fr-CA default + EN toggle flips the copy;
 *   6. prefers-reduced-motion honored (animation/transition durations
 *      collapse to zero);
 *   7. an error stays in view, and every sheet can be reached on a small
 *      phone, also when the parent holds it sideways;
 *   8. the address of the pairing code signs a phone in.
 *
 * Error injection uses the demo server's own ?inject=… contract: route
 * interception rewrites the app's request, so the failure is a real answer
 * of the server and not one that the test made up.
 *
 * One worker, source order (playwright.config.ts): the demo home is shared,
 * so each test that pauses it ends the pause.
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
  resumeButton: 'Reprendre internet',
  errServer: 'Le serveur a renvoyé une erreur.',
  errPartial: "Ça n'a pas fonctionné partout.",
  failuresTitle: "Appareils qui n'ont pas obéi : 1",
} as const;

const RE = {
  alexCountdown: /Couvre-feu dans 1 h 15/,
  samCurfew: /Bientôt le dodo.*Couvre-feu à 21\s*h\s*00/,
  consoleHold:
    /Bloqué par un parent · depuis 19\s*h\s*30 · jusqu'à demain 9\s*h\s*00/,
  scheduleAlexFriday: /Couvre-feu 22\s*h\s*00 · réveil 15\s*h\s*00/,
  auditPause: /Pause · Tous les enfants · 1 h\s*hier 18\s*h\s*02 · un parent/,
  pausedUntil2145: /En pause jusqu'à 21\s*h\s*45/,
  // Sam's curfew begins at 21:00, before the pause ends.
  pausedThenCurfew: /En pause, puis couvre-feu jusqu'à 7\s*h\s*00/,
  pausedAny: /En pause/,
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
 * demo server itself gives the failure (or the slow answer).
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
  await expect(confirm).toBeDisabled(); // duration REQUIRED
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

async function endEveryPause(request: import('@playwright/test').APIRequestContext) {
  const res = await request.post(`${DEMO_API}/screen/resume`, { data: { who: 'kids' } });
  expect(res.ok()).toBe(true);
}

// ── 1. All 5 screens render the demo home ───────────────────────

test('Home renders the roster in fr-CA', async ({ page }) => {
  await gotoHome(page);
  await expect(page.getByRole('heading', { level: 1, name: FR.title })).toBeVisible();

  const alex = page.getByTestId('kid-card-Alex');
  await expect(alex).toHaveAttribute('data-tone', 'ok');
  await expect(alex).toContainText('Alex');
  await expect(alex).toContainText(RE.alexCountdown);
  // Budget bar renders only when configured — Alex has one, Sam does not.
  await expect(alex.getByRole('progressbar', { name: "Budget d'écran" })).toBeVisible();
  await expect(alex).toContainText('Budget : il reste 36 min · compté, pas appliqué');
  for (const label of ['+15 min', '+30 min', 'Devoirs', 'Dodo maintenant']) {
    await expect(alex.getByRole('button', { name: label, exact: true })).toBeVisible();
  }

  const sam = page.getByTestId('kid-card-Sam');
  await expect(sam).toHaveAttribute('data-tone', 'warn');
  await expect(sam).toContainText(RE.samCurfew);
  await expect(sam.getByRole('progressbar')).toHaveCount(0);

  // THE pause button — present, full-width class, NOT armed while idle.
  const pause = page.getByRole('button', { name: FR.pauseButton, exact: true });
  await expect(pause).toBeVisible();
  await expect(pause).toHaveClass('pause-button');
});

test('Devices renders holds and what the network can close', async ({ page }) => {
  await gotoHome(page);
  await navTab(page, 'Appareils').click();

  const salon = page.getByTestId('device-salon_tv');
  await expect(salon).toContainText('Télé du salon');
  await expect(salon).toHaveAttribute('data-tone', 'ok');
  await expect(salon.getByRole('button', { name: 'Bloquer' })).toBeVisible();

  // The console's manual hold, «no invisible state»: by whom, since, until.
  const console_ = page.getByTestId('device-console');
  await expect(console_).toHaveAttribute('data-tone', 'bad');
  await expect(console_).toContainText(RE.consoleHold);
  await expect(console_).toContainText('confirmé sur 1 de 2');
  await expect(console_.getByRole('button', { name: 'Débloquer' })).toBeVisible();

  await expect(page.getByTestId('device-shared')).toContainText('Ordi de la famille');

  const alexPhone = page.getByTestId('kid-device-02:00:00:00:00:01');
  await expect(alexPhone).toContainText("Téléphone d'Alex");
  await expect(alexPhone).toContainText('Coupe son accès à internet par la maison');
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
  const video = alex.getByTestId('usage-video_streaming');
  await expect(video).toContainText('Vidéo');
  await expect(video).toContainText('49 min / 1 h 30');
  await expect(alex).toContainText('Crédits en banque : 15 min');

  const sam = page.getByTestId('activity-Sam');
  await expect(sam).toContainText("Pas de budget d'écran pour cet enfant.");
});

test('Settings renders connection, pairing, mirrors and audit', async ({ page }) => {
  await gotoHome(page);
  await navTab(page, 'Réglages').click();

  const connection = page.getByTestId('settings-connection');
  await expect(connection).toHaveAttribute('data-tone', 'ok');
  await expect(connection).toContainText('Connecté au serveur');

  // Loopback host ⇒ no code: a phone cannot reach this address.
  const pairing = page.getByTestId('settings-pairing');
  await expect(pairing).toContainText('Accès téléphone');
  await expect(pairing).toContainText('Pas de code sur cette adresse');

  const mirrors = page.getByTestId('settings-mirrors');
  await expect(mirrors.locator('.mirror-row')).toHaveCount(4);
  await expect(page.getByTestId('mirror-Alex')).toContainText('À jour');
  const stale = page.getByTestId('mirror-Sam');
  await expect(stale).toContainText("Périmé, l'horaire a changé");
  await expect(stale.getByRole('button', { name: "C'est copié, Sam" })).toBeVisible();
  await expect(stale.getByRole('link', { name: 'Guide de configuration' })).toBeVisible();

  // The log in household words. The demo clock stands still, so the text is exact.
  await expect(page.getByTestId('settings-audit')).toContainText(RE.auditPause);

  await expect(
    page.getByTestId('settings-language').getByRole('radio', { name: 'Français' }),
  ).toHaveAttribute('aria-checked', 'true');
});

// ── 2. Pause flow: sheet → optimistic → 200 → truth → resume ────

test('pause flow: confirm → optimistic flip → engine 200 → truth → resume', async ({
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

    // The 200 lands → sheet closes, truth refetched, state stays flipped.
    await expect(page.getByRole('dialog')).toBeHidden({ timeout: DEMO_SLOW_MS + 5000 });
    await expect(page.getByTestId('kid-card-Alex')).toHaveAttribute('data-tone', 'bad');
    await expect(page.getByTestId('kid-card-Sam')).toHaveAttribute('data-tone', 'bad');
    // Pinned 20:45 + «Souper 1 h» = engine hold until 21:45, for both.
    await expect(page.getByTestId('kid-card-Alex')).toContainText(RE.pausedUntil2145);
    await expect(page.getByTestId('kid-card-Sam')).toContainText(RE.pausedThenCurfew);

    // Engine-side truth, not just pixels.
    for (const child of await demoChildren(request)) {
      expect(child.personal_blocked).toBe(true);
    }

    // The way back is on the same screen, and it says what stays closed.
    await page.getByRole('button', { name: FR.resumeButton, exact: true }).click();
    await expect(page.getByTestId('kid-card-Alex')).toHaveAttribute('data-tone', 'ok');
    await expect(page.getByRole('status')).toHaveText(
      'Encore bloqué : Console du sous-sol (bloqué par un parent).',
    );
    await expect(page.getByRole('button', { name: FR.resumeButton, exact: true })).toHaveCount(0);
    for (const child of await demoChildren(request)) {
      expect(child.personal_blocked).toBe(false);
    }
  } finally {
    await endEveryPause(request);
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
  await expect(banner).toContainText('bad gateway (injected)');
  await expect(banner).toHaveCSS('border-top-color', 'rgb(255, 69, 58)'); // --bad

  // The sheet stays open for retry; NOTHING renders success.
  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(page.getByTestId('kid-card-Alex')).toHaveAttribute('data-tone', 'ok');
  await expect(page.getByTestId('kid-card-Sam')).toHaveAttribute('data-tone', 'warn');
  await expect(page.locator('.kid-card').getByText(RE.pausedAny)).toHaveCount(0);

  // Injection never mutates: the engine state is untouched.
  for (const child of await demoChildren(request)) {
    expect(child.personal_blocked).toBe(false);
  }
});

// ── 4. Partial failure: the deaf device is named, the rest is paused ──

test('partial failure: the TV is named, and the children are really paused', async ({
  page,
  request,
}) => {
  await gotoHome(page);
  await injectOnPause(page, 'partial');
  try {
    await confirmDinnerPause(page);

    const banner = page.getByRole('alert');
    await expect(banner).toBeVisible();
    await expect(banner).toContainText(FR.errPartial);
    await expect(banner).toContainText(FR.failuresTitle);
    await expect(banner).toContainText('Télé du salon · 02:00:00:00:00:03 · block_failed');

    await expect(page.getByRole('dialog')).toBeVisible();
    await expect(page.getByTestId('kid-card-Alex')).toContainText(RE.pausedUntil2145);
    for (const child of await demoChildren(request)) {
      expect(child.personal_blocked).toBe(true);
    }
  } finally {
    await endEveryPause(request);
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
  await expect(page.locator('html')).toHaveAttribute('lang', 'en');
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

// ── 7. Pairing ──────────────────────────────────────────────────

test('the address of the pairing code signs in, and the key leaves the address', async ({ page }) => {
  const asks = page.waitForRequest('**/screen/status');
  await page.goto('/app/#token=sample');
  expect((await asks).headers()['authorization']).toBe('Bearer sample');
  await expect(page.getByTestId('kid-card-Alex')).toBeVisible();
  expect(new URL(page.url()).hash).toBe('');
});

// ── 8. Small phones ─────────────────────────────────────────────

test('a refused tap at the end of a long screen shows its reason there', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await gotoHome(page);
  await navTab(page, 'Appareils').click();
  await page.route('**/screen/block', (route) =>
    route.continue({ url: `${route.request().url()}?inject=502` }),
  );
  const shared = page.getByTestId('device-shared');
  await shared.getByRole('button', { name: 'Bloquer' }).click();
  await expect(page.getByRole('alert')).toBeInViewport({ ratio: 1 });
  await expect(shared).toBeInViewport();
});

for (const size of [
  { width: 320, height: 568 },
  { width: 568, height: 320 },
]) {
  test(`every sheet can be reached on a phone of ${size.width} x ${size.height}`, async ({ page }) => {
    await page.setViewportSize(size);
    await gotoHome(page);

    /** From the title to the buttons, and nothing is wider than the phone. */
    async function reachesAll(): Promise<void> {
      const sheet = page.getByRole('dialog');
      for (const part of [
        sheet.getByRole('button', { name: 'Annuler' }),
        sheet.getByRole('heading'),
      ]) {
        await part.scrollIntoViewIfNeeded();
        await expect(part).toBeInViewport({ ratio: 1 });
      }
      const wider = await page.evaluate(() => {
        const panel = document.querySelector('.sheet-panel')!;
        return [document.documentElement, panel].map((el) => el.scrollWidth - el.clientWidth);
      });
      expect(wider).toEqual([0, 0]);
    }
    const cancel = () => page.getByRole('button', { name: 'Annuler' }).click();

    await injectOnPause(page, '502');
    await page.getByRole('button', { name: FR.pauseButton, exact: true }).click();
    await page.getByRole('radio', { name: 'Personnalisé' }).click();
    await reachesAll();
    await page.getByRole('radio', { name: FR.pauseDinner }).click();
    await page.getByRole('button', { name: FR.pauseConfirm }).click();
    await expect(page.getByRole('alert')).toBeInViewport({ ratio: 1 }); // the tap was at the bottom
    await reachesAll();
    await cancel();

    await navTab(page, 'Appareils').click();
    for (const name of ["Jusqu'à…", 'Ralentir']) {
      await page.getByTestId('device-salon_tv').getByRole('button', { name, exact: true }).click();
      await reachesAll();
      await cancel();
    }

    await navTab(page, 'Horaire').click();
    await page.getByRole('button', { name: 'Modifier, Alex, Vendredi' }).click();
    await reachesAll();
    await cancel();

    await navTab(page, 'Réglages').click();
    await page.getByRole('button', { name: "C'est copié, Télé du salon" }).click();
    await reachesAll();
  });
}
