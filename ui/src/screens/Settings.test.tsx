/*
 * Settings screen behavior tests. ../testEngine.ts answers the requests.
 *
 * Gates:
 *  - connection status: liveness poll ok ⇒ green; a refusal ⇒ red,
 *    classified, NEVER «Connecté» (the honesty gate)
 *  - pairing: loopback ⇒ no QR, a phone could not open it;
 *    non-loopback + token ⇒ local QR of https://<host>/app/#token=…;
 *    a refused token ⇒ no QR of it;
 *    #token adoption stores + scrubs the fragment
 *  - schedule mirrors: the state per child and per screen, the Parents'
 *    Guide link, and «C'est copié»
 *  - the log, two lines per request (audit.test.ts has the words)
 *  - language toggle flips fr-CA ⇄ en and persists
 */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { setToken, TOKEN_STORAGE_KEY } from '../api';
import {
  adoptTokenFromHash,
  isLoopbackHost,
  pairingUrl,
  parseTokenFromHash,
  qrModules,
} from '../pairing';
import { BROKEN, startTestEngine } from '../testEngine';
import { POLL_MS } from '../truth';
import { MIRROR_GUIDE_URL, mirrorLabel, mirrorTone, PairingCard, Settings } from './Settings';

const engine = startTestEngine();

async function renderSettings() {
  render(<Settings />);
  await screen.findByText('Connecté au serveur');
}

const section = (name: string) => screen.getByTestId(`settings-${name}`);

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
  it('label + tone follow the state that the engine reports', () => {
    const mirror = { platform: 'nintendo', configured_at: '2026-07-02T19:30:00', stale: false };
    expect(mirrorLabel(mirror)).toBe('Nintendo · À jour');
    expect(mirrorTone(mirror)).toBe('ok');
    expect(mirrorLabel({ ...mirror, stale: true })).toBe("Nintendo · Périmé, l'horaire a changé");
    expect(mirrorTone({ ...mirror, stale: true })).toBe('warn');
    expect(mirrorLabel({ ...mirror, platform: 'new' })).toBe('new · À jour');
    expect(mirrorLabel(undefined)).toBe('Pas configuré');
    expect(mirrorTone(undefined)).toBe('unknown');
  });
});

describe('rendering', () => {
  it('connection green, no pairing code on localhost', async () => {
    await renderSettings();
    expect(section('connection').dataset['tone']).toBe('ok');
    expect(section('pairing').textContent).toContain('Pas de code sur cette adresse');
    expect(section('pairing').textContent).toContain(
      "Ouvre l'application avec l'adresse que ton téléphone utilise, sur un appareil qui a déjà le jeton.",
    );
    expect(section('pairing').querySelector('svg')).toBeNull();
  });

  it('the log says what, for whom, when and by whom', async () => {
    await renderSettings();
    const rows = await within(section('audit')).findAllByRole('listitem');
    const lines = rows.map((row) => [...row.children].map((line) => line.textContent));
    expect(lines).toHaveLength(9);
    expect(lines[0]).toEqual([
      'Déblocage · Console du sous-sol',
      "aujourd'hui 19 h 42 · inconnu (192.0.2.10) · refusé",
    ]);
    expect(lines[3]).toEqual(['Pause · Tous les enfants · 1 h', 'hier 18 h 02 · un parent']);
  });

  it('the log is read again when the app comes back to the front', async () => {
    await renderSettings();
    await screen.findByText('Pause · Tous les enfants · 1 h');
    // The other parent, on another phone.
    await fetch('/screen/block', { method: 'POST', body: '{"target": "Sam"}' });
    fireEvent(document, new Event('visibilitychange'));
    expect(await screen.findByText('Blocage · Sam')).toBeTruthy();
  });

  it('the log can hold 500 rows, so the 15 second poll leaves it out', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const answer = globalThis.fetch;
    const asked: string[] = [];
    vi.stubGlobal('fetch', (path: string, init?: RequestInit) => {
      asked.push(path);
      return answer(path, init);
    });
    await renderSettings();
    expect(asked.splice(0).sort()).toEqual(['/screen/audit?days=7', '/screen/status']);
    await act(async () => void vi.advanceTimersByTime(POLL_MS));
    expect(asked).toEqual(['/screen/status']);
    vi.useRealTimers();
  });

  it('a log row that holds nonsense does not empty the app', async () => {
    const summary = '{"curfew": "x", "wake": "y"}';
    const [first] = engine.state.audit;
    engine.state.audit = [
      { ...first!, path: '/screen/schedule/Alex', target: 'Alex', summary, status: 401 },
    ];
    await renderSettings();
    const row = await within(section('audit')).findByRole('listitem');
    expect(row.textContent).toContain("Changement d'horaire · Alex · Couvre-feu x · réveil y");
  });

  it('language toggle flips fr-CA ⇄ en and persists the choice', async () => {
    await renderSettings();
    fireEvent.click(screen.getByRole('radio', { name: 'English' }));
    await screen.findByText('Connected to the server');
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Settings');
    expect(screen.getByText('Schedule mirrors')).toBeTruthy();
    expect(window.localStorage.getItem('sanctum.screen.locale')).toBe('en');

    fireEvent.click(screen.getByRole('radio', { name: 'Français' }));
    await screen.findByText('Connecté au serveur');
    expect(window.localStorage.getItem('sanctum.screen.locale')).toBe('fr-CA');
  });
});

describe("schedule mirrors: «C'est copié»", () => {
  const mirror = (target: string) => screen.getByTestId(`mirror-${target}`);
  const copied = (target: string) =>
    within(mirror(target)).getByRole<HTMLButtonElement>('button', { name: /^C'est copié/ });

  it('lists each child and each screen with its state', async () => {
    await renderSettings();
    expect(mirror('Alex').textContent).toBe('AlexApple · À jour');
    expect(mirror('Sam').textContent).toContain("Apple · Périmé, l'horaire a changé");
    expect(mirror('salon_tv').textContent).toContain('Pas configuré');
    expect(mirror('console').textContent).toBe('Console du sous-solNintendo · À jour');
    expect(section('mirrors').querySelectorAll('li')).toHaveLength(4);
    for (const target of ['Sam', 'salon_tv']) {
      const link = within(mirror(target)).getByRole('link', { name: 'Guide de configuration' });
      expect(link.getAttribute('href')).toBe(MIRROR_GUIDE_URL);
    }
  });

  it('a known platform needs one tap, and the log shows it', async () => {
    await renderSettings();
    fireEvent.click(copied('Sam'));
    await waitFor(() => expect(mirror('Sam').textContent).toBe('SamApple · À jour'));
    expect(engine.actions).toEqual([
      ['POST', '/screen/mirror/Sam', { platform: 'apple_downtime' }],
    ]);
    expect(await within(section('audit')).findByText("Copie de l'horaire · Sam · Apple")).toBeTruthy();
  });

  it('the first copy asks where it was made', async () => {
    await renderSettings();
    fireEvent.click(copied('salon_tv'));
    const dialog = within(screen.getByRole('dialog', { name: 'Horaire : Télé du salon' }));
    const confirm = dialog.getByRole<HTMLButtonElement>('button', { name: "C'est copié" });
    expect(confirm.disabled).toBe(true);
    fireEvent.click(dialog.getByRole('radio', { name: 'PlayStation' }));
    fireEvent.click(confirm);

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(mirror('salon_tv').textContent).toBe('Télé du salonPlayStation · À jour');
    expect(engine.actions).toEqual([['POST', '/screen/mirror/salon_tv', { platform: 'psn' }]]);
  });

  it('a refusal changes nothing, and says why', async () => {
    await renderSettings();
    engine.broken = 'actions';
    fireEvent.click(copied('Sam'));
    expect((await screen.findByRole('alert')).textContent).toContain(BROKEN);
    expect(mirror('Sam').textContent).toContain('Périmé');

    fireEvent.click(copied('salon_tv'));
    const dialog = screen.getByRole('dialog');
    expect(screen.queryByRole('alert')).toBeNull(); // the sheet starts without the old refusal
    fireEvent.click(within(dialog).getByRole('radio', { name: 'Xbox' }));
    const confirm = within(dialog).getByRole<HTMLButtonElement>('button', { name: "C'est copié" });
    fireEvent.click(confirm);
    expect(dialog.contains(await screen.findByRole('alert'))).toBe(true);
    await waitFor(() => expect(confirm.disabled).toBe(false));
    expect(document.contains(dialog)).toBe(true);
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
    expect(screen.queryByText('Pas de code sur cette adresse')).toBeNull();
  });

  it('a refused token: no code of it, and where a new one comes from', async () => {
    setToken('dead-token');
    engine.refusal = 'old_key';
    vi.stubGlobal('location', new URL('https://mini.tailnet.example/app/'));
    render(<Settings />);
    await within(section('pairing')).findByText(
      "Ce jeton n'est plus valide. Scanne un nouveau code depuis un appareil qui fonctionne encore.",
    );
    expect(screen.queryByRole('img')).toBeNull();
    expect(section('pairing').textContent).not.toContain('dead-token');

    // A cut network says nothing about the token, so the last clear word stays.
    const answer = globalThis.fetch;
    vi.stubGlobal('fetch', () => Promise.reject(new TypeError('Failed to fetch')));
    fireEvent(document, new Event('visibilitychange'));
    await screen.findByText('Serveur injoignable');
    expect(section('pairing').textContent).toContain("Ce jeton n'est plus valide.");

    vi.stubGlobal('fetch', answer);
    engine.refusal = null;
    fireEvent(document, new Event('visibilitychange'));
    expect(await screen.findByRole('img', { name: 'Code QR de jumelage' })).toBeTruthy();
  });

  it('a token that is refused while the parent looks loses its code', async () => {
    setToken('a-token');
    vi.stubGlobal('location', new URL('https://mini.tailnet.example/app/'));
    await renderSettings();
    expect(screen.getByRole('img', { name: 'Code QR de jumelage' })).toBeTruthy();
    engine.refusal = 'old_key';
    fireEvent(document, new Event('visibilitychange'));
    await within(section('pairing')).findByText(/Ce jeton n'est plus valide/);
    expect(screen.queryByRole('img')).toBeNull();
  });

  it('a server with an error says nothing about the token either', async () => {
    setToken('good-token');
    engine.broken = 'reads';
    vi.stubGlobal('location', new URL('https://mini.tailnet.example/app/'));
    render(<Settings />);
    await within(section('connection')).findByRole('alert');
    expect(section('pairing').textContent).not.toContain("n'est plus valide");
  });

  it('without a stored token: honest message, no QR', () => {
    render(
      <PairingCard hostname="mini.tailnet.example" origin="https://mini.tailnet.example" />,
    );
    expect(screen.queryByRole('img')).toBeNull();
    expect(screen.getByText(/Aucun jeton d'accès sur cet appareil/)).toBeTruthy();
  });
});

describe('honest connection status (the honesty gate)', () => {
  it('a server that refuses → red card, classified error, NEVER «Connecté»', async () => {
    engine.broken = 'reads';
    render(<Settings />);
    const banner = await within(section('connection')).findByRole('alert');
    expect(section('connection').dataset['tone']).toBe('bad');
    expect(banner.textContent).toContain('Le serveur a renvoyé une erreur.');
    expect(banner.textContent).toContain(BROKEN);
    expect(screen.queryByText('Connecté au serveur')).toBeNull();
    expect(screen.queryByText('Serveur injoignable')).toBeNull(); // it answered

    // Retry recovers once the server answers again. The log has its own retry.
    engine.broken = null;
    for (const name of ['connection', 'audit']) {
      fireEvent.click(within(section(name)).getByRole('button', { name: 'Réessayer' }));
    }
    await screen.findByText('Connecté au serveur');
    expect(await screen.findByText('Pause · Tous les enfants · 1 h')).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('a server that stops answering later → red too, the green line goes, and the log says it is old', async () => {
    await renderSettings();
    const rows = () => section('audit').querySelectorAll('li').length;
    await waitFor(() => expect(rows()).toBeGreaterThan(0));
    engine.broken = 'reads';
    fireEvent(document, new Event('visibilitychange'));
    await within(section('connection')).findByRole('alert');
    expect(section('connection').dataset['tone']).toBe('bad');
    expect(screen.queryByText('Connecté au serveur')).toBeNull();
    await within(section('audit')).findByRole('alert');
    expect(rows()).toBeGreaterThan(0);
  });

  it('a server that cannot be reached is named so', async () => {
    vi.stubGlobal('fetch', () => Promise.reject(new TypeError('Failed to fetch')));
    render(<Settings />);
    await screen.findByText('Serveur injoignable');
    expect(section('connection').dataset['tone']).toBe('bad');
  });
});
