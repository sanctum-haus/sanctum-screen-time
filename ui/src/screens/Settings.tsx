/*
 * Settings: connection status (liveness poll), pairing QR (not on localhost,
 * and not of a refused token), the copies of the schedule in the devices' own parental
 * controls, the log of the last 7 days, and the language toggle.
 *
 * Honest transport throughout: each section renders engine truth or its
 * own classified error — a failed poll shows red, never a stale green.
 */

import { useCallback, useEffect, useState } from 'react';
import { apiGet, apiPost, asApiError, getToken, type ApiError } from '../api';
import { auditWhat, auditWhen } from '../audit';
import { t, getLocale, setLocale, useLocale } from '../i18n';
import { targetNames } from '../names';
import { isLoopbackHost, pairingUrl } from '../pairing';
import { formatClock, isoLocal, parseLocalIso } from '../time';
import { useTruth } from '../truth';
import type { AuditResponse, Mirror, MirrorResponse, StatusResponse } from '../types';
import { ErrorBanner } from '../components/ErrorBanner';
import { MirrorSheet, platformName } from '../components/MirrorSheet';
import { PairingQr } from '../components/PairingQr';

/** Parents' Guide mirror wizards on sanctum.run. */
export const MIRROR_GUIDE_URL = 'https://sanctum.run/parents-guide/mirrors/';

interface Connection {
  status: StatusResponse;
  /** The clock of this device, when the server answered. */
  at: Date;
}

async function loadConnection(): Promise<Connection> {
  const status = await apiGet<StatusResponse>('/screen/status');
  return { status, at: new Date() };
}

export type MirrorTone = 'ok' | 'warn' | 'unknown';

export function mirrorTone(mirror: Mirror | undefined): MirrorTone {
  if (mirror === undefined) return 'unknown';
  return mirror.stale ? 'warn' : 'ok';
}

/** «Nintendo · À jour» / «Apple · Périmé, l'horaire a changé» / «Pas configuré». */
export function mirrorLabel(mirror: Mirror | undefined): string {
  if (mirror === undefined) return t('settings.mirrors.missing');
  const state = mirror.stale ? t('settings.mirrors.stale') : t('settings.mirrors.ok');
  return `${platformName(mirror.platform)} · ${state}`;
}

export interface PairingCardProps {
  /** The engine refuses the token of this device, so a code of it would open nothing. */
  refused?: boolean;
  /** Overridable for tests — defaults to the real location. */
  hostname?: string;
  origin?: string;
}

/**
 * Phone-access card: the way to give a second phone the token of this device.
 * No QR on localhost: a phone cannot open that address.
 */
export function PairingCard({
  refused = false,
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
      ) : refused ? (
        <p className="settings-muted">{t('settings.pairing.refused')}</p>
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

/** A child or a screen: whose schedule is copied. */
interface MirrorTarget {
  target: string;
  name: string;
  mirror: Mirror | undefined;
}

function mirrorTargets({ children, screens }: StatusResponse): MirrorTarget[] {
  return [
    ...children.map((c) => ({ target: c.name, name: c.name, mirror: c.mirror })),
    ...screens.map((s) => ({ target: s.key, name: s.name, mirror: s.mirror })),
  ];
}

export function Settings() {
  // Locale subscription: the toggle below must re-render THIS screen even
  // when it's rendered outside the App shell (tests, future embeds).
  useLocale();

  const connection = useTruth(loadConnection);
  const { truth, loadError, actionError, clearActionError } = connection;
  const [audit, setAudit] = useState<AuditResponse | null>(null);
  const [auditError, setAuditError] = useState<ApiError | null>(null);
  const [askWhere, setAskWhere] = useState<MirrorTarget | null>(null);
  const [busy, setBusy] = useState(false);

  /**
   * The log can hold 500 rows, so it is not a part of the 15 second poll. It
   * is read when the screen opens, when the app comes back to the front, and
   * after «C'est copié».
   */
  const loadAudit = useCallback(async () => {
    try {
      setAudit(await apiGet<AuditResponse>('/screen/audit?days=7'));
      setAuditError(null);
    } catch (err) {
      setAuditError(asApiError(err));
    }
  }, []);

  useEffect(() => {
    void loadAudit();
    const again = () => {
      if (document.visibilityState === 'visible') void loadAudit();
    };
    document.addEventListener('visibilitychange', again);
    return () => document.removeEventListener('visibilitychange', again);
  }, [loadAudit]);

  async function copied(target: string, platform: string): Promise<void> {
    setBusy(true);
    const reply = await connection.act(() =>
      apiPost<MirrorResponse>(`/screen/mirror/${encodeURIComponent(target)}`, { platform }),
    );
    setBusy(false);
    if (reply !== null) setAskWhere(null);
    void loadAudit();
  }

  const names = targetNames(truth?.status ?? null);
  // Relative days («hier», «aujourd'hui») anchor on the ENGINE's clock.
  const auditNow = truth !== null ? parseLocalIso(truth.status.timestamp) : new Date();
  const locale = getLocale();
  const refused = actionError && (
    <ErrorBanner error={actionError} names={names} onDismiss={clearActionError} />
  );

  return (
    <section className="screen">
      <h1 className="screen-title">{t('nav.settings')}</h1>

      <div className="settings-list">
        <section
          className="settings-card"
          data-testid="settings-connection"
          data-tone={loadError !== null ? 'bad' : truth !== null ? 'ok' : 'unknown'}
        >
          <h2 className="settings-card-title">{t('settings.connection.title')}</h2>
          {loadError !== null ? (
            <>
              {/* Any other failure came from the server, so the server can be reached. */}
              {loadError.kind === 'network' && (
                <p className="settings-line">
                  <span className="dot dot-bad" aria-hidden="true" />
                  {t('settings.connection.down')}
                </p>
              )}
              <ErrorBanner error={loadError} onRetry={() => void connection.refresh()} />
            </>
          ) : truth !== null ? (
            <p className="settings-line">
              <span className="dot dot-ok" aria-hidden="true" />
              {t('settings.connection.ok')}
              <span className="settings-muted">
                {' · '}
                {t('settings.connection.checkedAt', { time: formatClock(isoLocal(truth.at)) })}
              </span>
            </p>
          ) : (
            <p className="settings-muted">{t('common.loading')}</p>
          )}
        </section>

        <PairingCard refused={loadError?.kind === 'auth'} />

        <section className="settings-card" data-testid="settings-mirrors">
          <h2 className="settings-card-title">{t('settings.mirrors.title')}</h2>
          <p className="settings-muted">{t('settings.mirrors.intro')}</p>
          {askWhere === null && refused}
          {truth !== null && (
            <ul className="mirror-list">
              {mirrorTargets(truth.status).map((row) => (
                <li key={row.target} className="mirror-row" data-testid={`mirror-${row.target}`}>
                  <span className="mirror-name">{row.name}</span>
                  <span className={`mirror-state mirror-${mirrorTone(row.mirror)}`}>
                    {mirrorLabel(row.mirror)}
                  </span>
                  {mirrorTone(row.mirror) !== 'ok' && (
                    <span className="mirror-actions">
                      <button
                        type="button"
                        className="device-btn"
                        aria-label={`${t('settings.mirrors.done')}, ${row.name}`}
                        disabled={busy}
                        onClick={() => {
                          if (row.mirror) {
                            void copied(row.target, row.mirror.platform);
                          } else {
                            clearActionError();
                            setAskWhere(row);
                          }
                        }}
                      >
                        {t('settings.mirrors.done')}
                      </button>
                      <a className="mirror-guide" href={MIRROR_GUIDE_URL} target="_blank" rel="noreferrer">
                        {t('settings.mirrors.guide')}
                      </a>
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="settings-card" data-testid="settings-audit">
          <h2 className="settings-card-title">{t('settings.audit.title')}</h2>
          {auditError !== null && <ErrorBanner error={auditError} onRetry={() => void loadAudit()} />}
          {audit !== null &&
            (audit.entries.length === 0 ? (
              <p className="settings-muted">{t('settings.audit.empty')}</p>
            ) : (
              <ol className="audit-list">
                {audit.entries.map((entry) => (
                  <li key={entry.id} className="audit-row">
                    <p>{auditWhat(entry, names)}</p>
                    <p className="audit-when">{auditWhen(entry, auditNow)}</p>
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

      {askWhere && (
        <MirrorSheet
          name={askWhere.name}
          busy={busy}
          banner={actionError && <ErrorBanner error={actionError} names={names} />}
          onConfirm={(platform) => void copied(askWhere.target, platform)}
          onCancel={() => setAskWhere(null)}
        />
      )}
    </section>
  );
}
