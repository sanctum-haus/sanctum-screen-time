/*
 * Settings screen behavior tests (Task 5 gate).
 *
 * Same in-test engine pattern as Home/Device tests: demo/fixtures.ts
 * (typed against src/types.ts) serves the GET endpoints honestly.
 *
 * Gates:
 *  - audit rows become human sentences — THE exemplar:
 *    «Maman a mis en pause “Tous les enfants” — 1 h — hier 18 h 02»
 *  - pairing: loopback ⇒ staged («En attente d'activation», no QR);
 *    non-loopback + token ⇒ local QR of https://<host>/app/#token=…;
 *    #token adoption stores + scrubs the fragment
 *  - mirror status list per device: stale flag + Parents' Guide link
 *  - language toggle flips fr-CA ⇄ en and persists
 *  - connection status: liveness poll ok ⇒ green; injected 502 ⇒ red,
 *    classified, NEVER «Connecté» (the honesty gate)
 */

import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  buildAudit,
  buildCoverage,
  buildStatus,
  injected502,
  makeDemoState,
  type DemoState,
  type Reply,
} from '../../demo/fixtures';
import { setToken, TOKEN_STORAGE_KEY } from '../api';
import { auditSentence, formatDayTime, targetNames } from '../audit';
import { setLocale } from '../i18n';
import {
  adoptTokenFromHash,
  isLoopbackHost,
  pairingUrl,
  parseTokenFromHash,
  qrModules,
} from '../pairing';
import type { AuditEntry } from '../types';
import {
  MIRROR_GUIDE_URL,
  mirrorLabel,
  mirrorTone,
  PairingCard,
  Settings,
} from './Settings';

const NOW = new Date('2026-07-17T20:45:00');

let state: DemoState;
let failStatus: Reply | null = null;
const fetchMock = vi.fn<typeof fetch>();

function json(reply: Reply): Response {
  return new Response(JSON.stringify(reply.body), {
    status: reply.http,
    headers: { 'Content-Type': 'application/json' },
  });
}

function installRoutes(): void {
  fetchMock.mockImplementation(async (input) => {
    const url = String(input);
    const path = url.split('?')[0] ?? url;
    if (path === '/screen/status') {
      return json(failStatus ?? { http: 200, body: buildStatus(state, NOW) });
    }
    if (path === '/screen/coverage') {
      return json({ http: 200, body: buildCoverage(state, NOW) });
    }
    if (path === '/screen/audit') {
      return json({ http: 200, body: buildAudit(state, 7, NOW) });
    }
    return json({ http: 404, body: { error: `not found: ${url}` } });
  });
}

beforeEach(() => {
  setLocale('fr-CA');
  state = makeDemoState(NOW);
  failStatus = null;
  vi.stubGlobal('fetch', fetchMock);
  fetchMock.mockReset();
  installRoutes();
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('auditSentence (pure)', () => {
  const names = {
    all: 'Tous les enfants',
    salon_tv: 'Télé du salon',
    Sam: 'Sam',
  };

  it('renders THE exemplar: «Maman a mis en pause “Tous les enfants” — 1 h — hier 18 h 02»', () => {
    const entry: AuditEntry = {
      ts: '2026-07-16T18:02:00',
      actor: 'maman',
      action: 'pause',
      target: 'all',
      minutes: 60,
      detail: 'souper',
    };
    expect(auditSentence(entry, names, NOW)).toBe(
      'Maman a mis en pause “Tous les enfants” — 1 h — hier 18 h 02',
    );
  });

  it('engine actor reads «Le système», same-day reads «aujourd’hui», no duration segment', () => {
    const entry: AuditEntry = {
      ts: '2026-07-17T19:30:00',
      actor: 'engine',
      action: 'block',
      target: 'salon_tv',
      minutes: null,
      detail: 'couvre-feu',
    };
    expect(auditSentence(entry, names, NOW)).toBe(
      "Le système a bloqué “Télé du salon” — aujourd'hui 19 h 30",
    );
  });

  it('older rows fall back to a short date via Intl', () => {
    const entry: AuditEntry = {
      ts: '2026-07-15T16:30:00',
      actor: 'maman',
      action: 'override',
      target: 'Sam',
      minutes: 30,
      detail: null,
    };
    const sentence = auditSentence(entry, names, NOW);
    expect(sentence.startsWith('Maman a donné du temps de plus à “Sam” — 30 min — ')).toBe(true);
    expect(sentence).toContain('15 juill.');
    expect(sentence).toContain('16 h 30');
  });

  it('unknown actions degrade honestly (raw action shown, never dropped)', () => {
    const entry: AuditEntry = {
      ts: '2026-07-17T19:00:00',
      actor: 'papa',
      action: 'mystery_action',
      target: 'Sam',
      minutes: null,
      detail: null,
    };
    const sentence = auditSentence(entry, names, NOW);
    expect(sentence).toContain('Papa');
    expect(sentence).toContain('mystery_action');
    expect(sentence).toContain('“Sam”');
  });

  it('flips to English with the locale', () => {
    setLocale('en');
    const entry: AuditEntry = {
      ts: '2026-07-16T18:02:00',
      actor: 'maman',
      action: 'pause',
      target: 'all',
      minutes: 60,
      detail: null,
    };
    const sentence = auditSentence(entry, { all: 'All the kids' }, NOW);
    expect(sentence).toContain('Maman paused “All the kids” — 1 hr — yesterday');
    expect(sentence).toContain('6:02');
  });

  it('targetNames maps all/shared/kids/screens from the status roster', () => {
    const roster = targetNames(buildStatus(state, NOW));
    expect(roster['all']).toBe('Tous les enfants');
    expect(roster['console']).toBe('Console du sous-sol');
    expect(roster['Alex']).toBe('Alex');
    expect(roster['ordi_famille']).toBe('Ordi de la famille');
  });

  it('formatDayTime: today / yesterday / dated', () => {
    expect(formatDayTime('2026-07-17T08:05:00', NOW)).toBe("aujourd'hui 8 h 05");
    expect(formatDayTime('2026-07-16T23:59:00', NOW)).toBe('hier 23 h 59');
    expect(formatDayTime('2026-07-12T21:30:00', NOW)).toContain('12 juill.');
  });
});

describe('pairing (pure)', () => {
  it('parseTokenFromHash extracts the token fragment', () => {
    expect(parseTokenFromHash('#token=abc')).toBe('abc');
    expect(parseTokenFromHash('#lang=fr&token=t%20k')).toBe('t k');
    expect(parseTokenFromHash('token=zzz')).toBe('zzz');
    expect(parseTokenFromHash('')).toBeNull();
    expect(parseTokenFromHash('#')).toBeNull();
    expect(parseTokenFromHash('#token=')).toBeNull();
    expect(parseTokenFromHash('#other=1')).toBeNull();
  });

  it('isLoopbackHost: loopback in, tailnet out', () => {
    expect(isLoopbackHost('localhost')).toBe(true);
    expect(isLoopbackHost('127.0.0.1')).toBe(true);
    expect(isLoopbackHost('::1')).toBe(true);
    expect(isLoopbackHost('demo.localhost')).toBe(true);
    expect(isLoopbackHost('mini.tailnet.example')).toBe(false);
  });

  it('pairingUrl builds origin + /app/ + encoded token fragment', () => {
    expect(pairingUrl('https://mini.tailnet.example', 'ab/c')).toBe(
      'https://mini.tailnet.example/app/#token=ab%2Fc',
    );
  });

  it('qrModules: square, deterministic, carries the top-left finder pattern', () => {
    const url = 'https://mini.tailnet.example/app/#token=secret-jeton';
    const m = qrModules(url);
    expect(m.length).toBeGreaterThanOrEqual(21); // version 1 minimum
    for (const row of m) expect(row.length).toBe(m.length);
    for (let i = 0; i < 7; i += 1) {
      expect(m[0]![i]).toBe(true); // finder outer ring
      expect(m[6]![i]).toBe(true);
      expect(m[i]![0]).toBe(true);
      expect(m[i]![6]).toBe(true);
    }
    expect(m[7]![0]).toBe(false); // separator is light
    expect(qrModules(url)).toEqual(m); // same text, same matrix
  });

  it('adoptTokenFromHash stores the token and scrubs the fragment', () => {
    window.location.hash = '#token=paired-secret';
    expect(adoptTokenFromHash()).toBe(true);
    expect(window.localStorage.getItem(TOKEN_STORAGE_KEY)).toBe('paired-secret');
    expect(window.location.hash).toBe('');
  });

  it('adoptTokenFromHash is a no-op without a token fragment', () => {
    window.location.hash = '';
    expect(adoptTokenFromHash()).toBe(false);
    expect(window.localStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
  });
});

describe('mirror helpers (pure)', () => {
  it('label + tone follow the rung state and the stale flag', () => {
    const base = {
      target: 'FA:CE:DE:CA:CA:99',
      name: 'X',
      network: 'ok',
      agent: 'missing',
      agent_last_beat: null,
    } as const;
    expect(mirrorLabel({ ...base, mirror: 'ok', mirror_stale: false })).toBe('À jour');
    expect(mirrorTone({ ...base, mirror: 'ok', mirror_stale: false })).toBe('ok');
    expect(mirrorLabel({ ...base, mirror: 'stale', mirror_stale: true })).toBe(
      "Périmé — l'horaire a changé",
    );
    expect(mirrorTone({ ...base, mirror: 'stale', mirror_stale: true })).toBe('warn');
    // Belt: the explicit flag alone marks staleness too.
    expect(mirrorTone({ ...base, mirror: 'ok', mirror_stale: true })).toBe('warn');
    expect(mirrorLabel({ ...base, mirror: 'missing', mirror_stale: false })).toBe('Pas configuré');
    expect(mirrorTone({ ...base, mirror: 'missing', mirror_stale: false })).toBe('unknown');
  });
});

describe('rendering from fixtures', () => {
  it('connection green, pairing staged on loopback, mirrors listed, audit in sentences', async () => {
    render(<Settings />);
    await screen.findByText('Connecté au serveur');
    expect(screen.getByTestId('settings-connection').dataset['tone']).toBe('ok');

    // Staged, not flipped: jsdom runs on localhost ⇒ waiting state, no QR.
    const pairing = screen.getByTestId('settings-pairing');
    expect(pairing.textContent).toContain('Accès téléphone');
    expect(pairing.textContent).toContain("En attente d'activation");
    expect(pairing.querySelector('svg')).toBeNull();

    // Mirror status list per device — stale flag + Parents' Guide link.
    const sam = await screen.findByTestId('mirror-FA:CE:DE:CA:CA:02');
    expect(sam.textContent).toContain('Tablette de Sam');
    expect(sam.textContent).toContain("Périmé — l'horaire a changé");
    expect(
      within(sam).getByRole('link', { name: 'Guide de configuration' }).getAttribute('href'),
    ).toBe(MIRROR_GUIDE_URL);
    const alex = screen.getByTestId('mirror-FA:CE:DE:CA:CA:01');
    expect(alex.textContent).toContain('À jour');
    expect(within(alex).queryByRole('link')).toBeNull();
    const tv = screen.getByTestId('mirror-FA:CE:DE:CA:CA:03');
    expect(tv.textContent).toContain('Pas configuré');
    expect(within(tv).getByRole('link', { name: 'Guide de configuration' })).toBeTruthy();

    // Audit — engine rows as household sentences, roster names resolved.
    await screen.findByText('Maman a mis en pause “Tous les enfants” — 1 h — hier 18 h 02');
    expect(
      screen.getByText("Papa a bloqué “Console du sous-sol” — aujourd'hui 19 h 30"),
    ).toBeTruthy();
    expect(
      screen.getByText("Le système a remis l'internet pour “Tous les enfants” — hier 19 h 02"),
    ).toBeTruthy();
  });

  it('language toggle flips fr-CA ⇄ en and persists the choice', async () => {
    render(<Settings />);
    await screen.findByText('Connecté au serveur');

    fireEvent.click(screen.getByRole('radio', { name: 'English' }));
    await screen.findByText('Connected to the server');
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Settings');
    expect(screen.getByText('Schedule mirrors')).toBeTruthy();
    expect(window.localStorage.getItem('sanctum.screen.locale')).toBe('en');

    fireEvent.click(screen.getByRole('radio', { name: 'Français' }));
    await screen.findByText('Connecté au serveur');
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Réglages');
    expect(window.localStorage.getItem('sanctum.screen.locale')).toBe('fr-CA');
  });
});

describe('pairing card states (non-loopback)', () => {
  it('shows the local QR + URL when a token exists', () => {
    setToken('secret-jeton');
    render(
      <PairingCard hostname="mini.tailnet.example" origin="https://mini.tailnet.example" />,
    );
    expect(screen.getByRole('img', { name: 'Code QR de jumelage' })).toBeTruthy();
    expect(
      screen.getByText('https://mini.tailnet.example/app/#token=secret-jeton'),
    ).toBeTruthy();
    expect(screen.queryByText("En attente d'activation")).toBeNull();
  });

  it('without a stored token: honest message, no QR', () => {
    render(
      <PairingCard hostname="mini.tailnet.example" origin="https://mini.tailnet.example" />,
    );
    expect(screen.queryByRole('img')).toBeNull();
    expect(screen.getByText(/Aucun jeton d'accès enregistré/)).toBeTruthy();
  });
});

describe('honest connection status (the honesty gate)', () => {
  it('502 on the liveness poll → red card, classified error, NEVER «Connecté»', async () => {
    failStatus = injected502();
    render(<Settings />);

    await screen.findByText('Serveur injoignable');
    expect(screen.getByTestId('settings-connection').dataset['tone']).toBe('bad');
    const banner = screen.getByRole('alert');
    expect(banner.textContent).toContain("Le serveur a renvoyé une erreur. Rien n'a été modifié.");
    expect(banner.textContent).toContain('injected server error (demo)');
    expect(screen.queryByText('Connecté au serveur')).toBeNull();

    // Sections that DID load still render their truth.
    await screen.findByTestId('mirror-FA:CE:DE:CA:CA:01');
    expect(screen.getByTestId('settings-audit').textContent).toContain('Maman a mis en pause');

    // Retry recovers once the server answers again.
    failStatus = null;
    fireEvent.click(
      within(screen.getByTestId('settings-connection')).getByRole('button', {
        name: 'Réessayer',
      }),
    );
    await screen.findByText('Connecté au serveur');
    expect(screen.getByTestId('settings-connection').dataset['tone']).toBe('ok');
  });
});
