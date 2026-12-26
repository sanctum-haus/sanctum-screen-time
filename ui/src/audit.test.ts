/*
 * The log in the words of a home. The rows are the engine's own, from
 * ../contract/engine.json.
 */

import { beforeEach, describe, expect, it } from 'vitest';
import recorded from '../contract/engine.json' with { type: 'json' };
import { auditWhat, auditWhen } from './audit';
import { setLocale } from './i18n';
import { targetNames } from './names';
import type { AuditEntry } from './types';

const NOW = new Date('2026-07-17T20:45:00');
const names = () => targetNames(recorded.exchanges.status_at_rest.reply);
const rows: AuditEntry[] = recorded.exchanges.audit_after_the_evening.reply.entries;

const BLOCK: AuditEntry = {
  id: 1,
  ts: '2026-07-17T19:30:00',
  actor: 'parent',
  method: 'POST',
  path: '/screen/block',
  target: 'console',
  summary: '{"target": "console"}',
  status: 200,
};

beforeEach(() => setLocale('fr-CA'));

describe('auditWhat', () => {
  it('says every request of the recorded evening in plain words', () => {
    expect(rows.map((row) => auditWhat(row, names())).reverse()).toEqual([
      "Changement d'horaire · Sam · Semaine · Couvre-feu 20 h 00 · réveil 7 h 00",
      'Devoirs · Alex · 45 min',
      'Fin des devoirs · Alex',
      'Temps de plus · Sam · 30 min',
      'Voie lente · Console du sous-sol · 5 Mbit/s · 1 h',
      'Pause · Tous les enfants · 1 h',
      'Fin de la pause · Tous les enfants',
      'Blocage · Console du sous-sol',
      'Déblocage · Console du sous-sol',
      // The evening itself.
      'Pause · Tous les enfants · 1 h',
      'Fin de la pause · Tous les enfants',
      "Pause · Sam · jusqu'au réveil",
      'Temps de plus · Sam · 15 min',
      'Fin de la pause · Sam',
      'Blocage · Sam',
      'Temps de plus · Sam · 15 min',
      'Déblocage · Sam',
      'Déblocage · Console du sous-sol',
      'Blocage · Console du sous-sol',
      'Blocage · Ordi de la famille',
      'Déblocage · Ordi de la famille',
      "Temps de plus · Alex · jusqu'à 22 h 15",
      "Temps de plus · Alex · jusqu'à 22 h 45",
      "Temps de plus · Télé du salon · jusqu'à 23 h 30",
      'Temps de plus · Console du sous-sol · 30 min',
      "Temps de plus · Ordi de la famille · jusqu'à 23 h 30",
      'Devoirs · Alex',
      'Fin des devoirs · Alex',
      'Voie lente · Console du sous-sol · 5 Mbit/s · 1 h',
      'Voie lente · Ordi de la famille · 2 Mbit/s · 30 min',
      'Fin de la voie lente · Console du sous-sol',
      'Fin de la voie lente · Ordi de la famille',
      "Changement d'horaire · Alex · Vendredi · Couvre-feu 22 h 30 · réveil 15 h 00",
      "Copie de l'horaire · Alex · Apple",
      "Copie de l'horaire · Télé du salon · Apple",
      // Refused by the engine. The second line of the row says so.
      'Pause · all',
      'Pause · Tous les enfants',
      'Temps de plus · Alex · 2 h 01',
      "Temps de plus · Alex · jusqu'à 8 h 00",
      "Temps de plus · Alex · jusqu'à 20 h 15",
      'Temps de plus · x · 15 min',
      "Changement d'horaire · Sam · Samedi · Couvre-feu 0 h 30 · réveil 10 h 00",
      // Some devices did not obey.
      'Blocage · Télé du salon',
      'Pause · Tous les enfants · 1 h',
      'Fin de la pause · Tous les enfants',
      'Déblocage · Télé du salon',
      'Déblocage · Télé du salon',
      'Pause · Tous les enfants · 1 h',
      'Voie lente · Console du sous-sol · 5 Mbit/s · 1 h',
      'Fin de la voie lente · Console du sous-sol',
      'Voie lente · Console du sous-sol · 5 Mbit/s · 1 h',
      'Devoirs · Sam',
      'Fin des devoirs · Sam',
      'Blocage · Télé du salon',
      "Temps de plus · Télé du salon · jusqu'à 21 h 00",
      'Déblocage · Télé du salon',
    ]);
  });

  it.each([
    ['POST', '/screen/holidays', null, '{"name": "Relâche", "start": "2027-03-01"}', "Ajout d'un congé · Relâche"],
    ['DELETE', '/screen/holidays/Rel%C3%A2che', 'Relâche', null, "Retrait d'un congé · Relâche"],
    ['POST', '/screen/reload', null, null, 'Relecture des réglages'],
    ['POST', '/screen/block', 'salon_tv', '{"minutes": 90, "target": "salon_tv"}', 'Blocage · Télé du salon · 1 h 30'],
    ['POST', '/screen/pause', '["Alex", "Sam"]', '{"duration_minutes": 5}', 'Pause · Alex, Sam · 5 min'],
  ])('%s %s', (method, path, target, summary, expected) => {
    expect(auditWhat({ ...BLOCK, method, path, target, summary }, names())).toBe(expected);
  });

  it('shows an hour that is none as it is: anybody in the home can write into the log', () => {
    const schedule = { ...BLOCK, path: '/screen/schedule/Alex', target: 'Alex', status: 401 };
    for (const [curfew, wake] of [['x', 'y'], ['24:00', '7:60'], ['2026-07-17T', '٢١:٠٠']]) {
      const summary = JSON.stringify({ curfew, wake });
      expect(auditWhat({ ...schedule, summary }, names())).toBe(
        `Changement d'horaire · Alex · Couvre-feu ${curfew} · réveil ${wake}`,
      );
    }
    const more = { ...BLOCK, path: '/screen/override', summary: '{"until": "1am"}' };
    expect(auditWhat(more, names())).toBe("Temps de plus · Console du sous-sol · jusqu'à 1am");
  });

  it('shows a route that is new here, and never hides a row', () => {
    const route = { method: 'POST', path: '/screen/new/thing', target: 'x', summary: null };
    expect(auditWhat({ ...BLOCK, ...route }, names())).toBe('POST /screen/new/thing');
    expect(auditWhat({ ...BLOCK, method: 'PUT' }, names())).toBe('PUT /screen/block');
  });

  it('does without the details of a body that the engine cut, or that is no object', () => {
    const pause = { ...BLOCK, path: '/screen/pause', target: 'kids' };
    for (const summary of ['{"duration_minutes": 60, "who": "ki', '[1, 2]', '"x"', null]) {
      expect(auditWhat({ ...pause, summary }, names())).toBe('Pause · Tous les enfants');
    }
    expect(auditWhat({ ...pause, summary: '{"duration_minutes": "60"}' }, names())).toBe(
      'Pause · Tous les enfants',
    );
    expect(auditWhat({ ...BLOCK, target: '[cut' }, names())).toBe('Blocage · [cut');
  });
});

describe('auditWhen', () => {
  const when = (change: Partial<AuditEntry>) => auditWhen({ ...BLOCK, ...change }, NOW);

  it('says when and by whom', () => {
    expect(when({})).toBe("aujourd'hui 19 h 30 · un parent");
    expect(when({ ts: '2026-07-16T18:02:00' })).toBe('hier 18 h 02 · un parent');
    expect(when({ actor: 'loopback' })).toBe("aujourd'hui 19 h 30 · depuis l'ordinateur du serveur");
    expect(when({ actor: 'kid:Sam' })).toBe("aujourd'hui 19 h 30 · Sam");
    expect(when({ actor: 'agent:pc-01' })).toBe("aujourd'hui 19 h 30 · pc-01");
    expect(when({ actor: 'unknown' })).toBe("aujourd'hui 19 h 30 · inconnu");
    expect(when({ actor: 'forwarded:2001:db8::1' })).toBe(
      "aujourd'hui 19 h 30 · inconnu (2001:db8::1)",
    );
    expect(when({ actor: 'new' })).toBe("aujourd'hui 19 h 30 · new");
  });

  it.each([
    [200, ''],
    [207, ' · en partie'],
    [401, ' · refusé'],
    [502, ' · échec'],
  ])('HTTP %i → "%s"', (status, end) => {
    expect(when({ status })).toBe(`aujourd'hui 19 h 30 · un parent${end}`);
  });

  it('speaks English too', () => {
    setLocale('en');
    const pause = rows.find((row) => row.id === 9)!;
    expect(auditWhat(pause, names())).toBe('Pause · All the kids · 1 hr');
    expect(auditWhen(pause, NOW)).toMatch(/^yesterday 6:02.* · a parent$/);
  });
});
