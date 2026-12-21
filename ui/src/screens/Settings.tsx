/*
 * Settings (plan Task 5): connection status (liveness poll), pairing QR
 * (staged-not-flipped on loopback — spec §P2), mirror status list per
 * device with Parents' Guide link, audit log as human sentences, and the
 * language toggle.
 *
 * Honest transport throughout: each section renders engine truth or its
 * own classified error — a failed poll shows red, never a stale green.
 */

import { useCallback, useEffect, useState } from 'react';
import { ApiError, apiGet, getToken } from '../api';
import { auditSentence, targetNames } from '../audit';
import { t, getLocale, setLocale, useLocale } from '../i18n';
import { isLoopbackHost, pairingUrl } from '../pairing';
import { formatClock, isoLocal, parseLocalIso } from '../time';
import type { AuditResponse, CoverageResponse, DeviceCoverage, StatusResponse } from '../types';
import { ErrorBanner } from '../components/ErrorBanner';
import { PairingQr } from '../components/PairingQr';

/** Liveness poll cadence — a dead server shows red within this window. */
export const CONNECTION_POLL_MS = 15_000;

/** Parents' Guide mirror wizards on sanctum.run (spec §P4/§P6). */
export const MIRROR_GUIDE_URL = 'https://sanctum.run/parents-guide/mirrors/';

function asApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err;
  return new ApiError('network', String(err), { cause: err });
}

type Conn =
  | { ok: true; at: Date }
  | { ok: false; at: Date; error: ApiError };

/** Mirror staleness honors BOTH the rung state and the explicit flag. */
export function mirrorIsStale(device: DeviceCoverage): boolean {
  return device.mirror_stale || device.mirror === 'stale';
}

export type MirrorTone = 'ok' | 'warn' | 'unknown';

export function mirrorTone(device: DeviceCoverage): MirrorTone {
  if (mirrorIsStale(device)) return 'warn';
  if (device.mirror === 'ok') return 'ok';
  return 'unknown';
}

/** «À jour» / «Périmé — l'horaire a changé» / «Pas configuré». */
export function mirrorLabel(device: DeviceCoverage): string {
  if (mirrorIsStale(device)) return t('settings.mirrors.stale');
  if (device.mirror === 'ok') return t('settings.mirrors.ok');
  if (device.mirror === 'missing') return t('settings.mirrors.missing');
  return t('settings.mirrors.unknown');
}

export interface PairingCardProps {
  /** Overridable for tests — defaults to the real location. */
  hostname?: string;
  origin?: string;
}

/**
 * Phone-access card. Loopback host ⇒ the remote serving path is staged,
 * not flipped: show «En attente d'activation», never a QR that couldn't
 * work from a phone (spec §P2).
 */
export function PairingCard({
  hostname = window.location.hostname,
  origin = window.location.origin,
}: PairingCardProps) {
  const token = getToken();
  const staged = isLoopbackHost(hostname);
  return (
    <section className="settings-card" data-testid="settings-pairing">
      <h2 className="settings-card-title">{t('settings.pairing.title')}</h2>
      {staged ? (
        <>
          <p className="settings-line">
            <span className="dot dot-warn" aria-hidden="true" />
            {t('settings.pairing.staged')}
          </p>
          <p className="settings-muted">{t('settings.pairing.stagedHint')}</p>
        </>
      ) : token === null ? (
        <p className="settings-muted">{t('settings.pairing.noToken')}</p>
      ) : (
        <>
          <PairingQr url={pairingUrl(origin, token)} />
          <p className="settings-muted">{t('settings.pairing.scan')}</p>
          <p className="pairing-url">
            <code>{pairingUrl(origin, token)}</code>
          </p>
        </>
      )}
    </section>
  );
}

export function Settings() {
  // Locale subscription: the toggle below must re-render THIS screen even
  // when it's rendered outside the App shell (tests, future embeds).
  useLocale();

  const [status, setStatus] = useState<StatusResponse | null>(null);
  const [conn, setConn] = useState<Conn | null>(null);
  const [coverage, setCoverage] = useState<CoverageResponse | null>(null);
  const [coverageError, setCoverageError] = useState<ApiError | null>(null);
  const [audit, setAudit] = useState<AuditResponse | null>(null);
  const [auditError, setAuditError] = useState<ApiError | null>(null);

  /** Liveness poll — connection card truth AND the roster for audit names. */
  const pollStatus = useCallback(async () => {
    try {
      const st = await apiGet<StatusResponse>('/screen/status');
      setStatus(st);
      setConn({ ok: true, at: new Date() });
    } catch (err) {
      setConn({ ok: false, at: new Date(), error: asApiError(err) });
    }
  }, []);

  useEffect(() => {
    void pollStatus();
    apiGet<CoverageResponse>('/screen/coverage')
      .then((cov) => {
        setCoverage(cov);
        setCoverageError(null);
      })
      .catch((err) => setCoverageError(asApiError(err)));
    apiGet<AuditResponse>('/screen/audit?days=7')
      .then((a) => {
        setAudit(a);
        setAuditError(null);
      })
      .catch((err) => setAuditError(asApiError(err)));
    const id = window.setInterval(() => {
      void pollStatus();
    }, CONNECTION_POLL_MS);
    return () => window.clearInterval(id);
  }, [pollStatus]);

  const names = targetNames(status);
  // Relative days («hier», «aujourd'hui») anchor on the ENGINE's clock when
  // we have it — deterministic under the demo's pinned DEMO_NOW.
  const auditNow = status !== null ? parseLocalIso(status.timestamp) : new Date();
  const locale = getLocale();

  return (
    <section className="screen">
      <h1 className="screen-title">{t('nav.settings')}</h1>

      <div className="settings-list">
        <section
          className="settings-card"
          data-testid="settings-connection"
          data-tone={conn === null ? 'unknown' : conn.ok ? 'ok' : 'bad'}
        >
          <h2 className="settings-card-title">{t('settings.connection.title')}</h2>
          {conn === null && <p className="settings-muted">{t('common.loading')}</p>}
          {conn !== null && conn.ok && (
            <p className="settings-line">
              <span className="dot dot-ok" aria-hidden="true" />
              {t('settings.connection.ok')}
              <span className="settings-muted">
                {' · '}
                {t('settings.connection.checkedAt', { time: formatClock(isoLocal(conn.at)) })}
              </span>
            </p>
          )}
          {conn !== null && !conn.ok && (
            <>
              <p className="settings-line">
                <span className="dot dot-bad" aria-hidden="true" />
                {t('settings.connection.down')}
              </p>
              <ErrorBanner error={conn.error} onRetry={() => void pollStatus()} />
            </>
          )}
        </section>

        <PairingCard />

        <section className="settings-card" data-testid="settings-mirrors">
          <h2 className="settings-card-title">{t('settings.mirrors.title')}</h2>
          <p className="settings-muted">{t('settings.mirrors.intro')}</p>
          {coverageError !== null && coverage === null && <ErrorBanner error={coverageError} />}
          {coverage !== null && (
            <ul className="mirror-list">
              {coverage.devices.map((device) => (
                <li key={device.target} className="mirror-row" data-testid={`mirror-${device.target}`}>
                  <span className="mirror-name">{device.name}</span>
                  <span className={`mirror-state mirror-${mirrorTone(device)}`}>
                    {mirrorLabel(device)}
                  </span>
                  {mirrorTone(device) !== 'ok' && (
                    <a
                      className="mirror-guide"
                      href={MIRROR_GUIDE_URL}
                      target="_blank"
                      rel="noreferrer"
                    >
                      {t('settings.mirrors.guide')}
                    </a>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="settings-card" data-testid="settings-audit">
          <h2 className="settings-card-title">{t('settings.audit.title')}</h2>
          {auditError !== null && audit === null && <ErrorBanner error={auditError} />}
          {audit !== null &&
            (audit.entries.length === 0 ? (
              <p className="settings-muted">{t('settings.audit.empty')}</p>
            ) : (
              <ol className="audit-list">
                {audit.entries.map((entry, i) => (
                  <li key={`${entry.ts}-${i}`} className="audit-row">
                    {auditSentence(entry, names, auditNow)}
                  </li>
                ))}
              </ol>
            ))}
        </section>

        <section className="settings-card" data-testid="settings-language">
          <h2 className="settings-card-title" id="settings-language-label">
            {t('language.label')}
          </h2>
          <div className="segment-row" role="radiogroup" aria-labelledby="settings-language-label">
            <button
              type="button"
              role="radio"
              aria-checked={locale === 'fr-CA'}
              className={locale === 'fr-CA' ? 'segment segment-on' : 'segment'}
              onClick={() => setLocale('fr-CA')}
            >
              {t('language.fr')}
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={locale === 'en'}
              className={locale === 'en' ? 'segment segment-on' : 'segment'}
              onClick={() => setLocale('en')}
            >
              {t('language.en')}
            </button>
          </div>
        </section>
      </div>
    </section>
  );
}
