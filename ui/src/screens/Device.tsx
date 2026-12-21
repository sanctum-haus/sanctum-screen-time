/*
 * Devices — per-screen rows (plan Task 4): HoldBadge («Bloqué manuellement
 * par papa · expire à 10 h 00»), RungBadges per underlying device
 * (réseau / miroir / agent), block/unblock, and the slow-lane action
 * (POST /screen/slowlane {target, mbit, duration_minutes}, DELETE to lift).
 *
 * Honest transport everywhere: an action is busy → engine call → refetch
 * truth; ANY classified failure surfaces the red ErrorBanner and the row
 * keeps showing the last engine truth. A non-2xx never renders success.
 */

import { useCallback, useEffect, useState } from 'react';
import { ApiError, apiDelete, apiGet, apiPost } from '../api';
import { t } from '../i18n';
import { formatClock, formatDuration } from '../time';
import type {
  ConsolePlaytime,
  CoverageResponse,
  DeviceCoverage,
  Hold,
  MutationResponse,
  Slowlane,
  SlowlaneResponse,
  StatusResponse,
} from '../types';
import { ErrorBanner } from '../components/ErrorBanner';
import { HoldBadge } from '../components/HoldBadge';
import { RungBadges } from '../components/RungBadges';
import { SlowlaneSheet, type SlowlaneSelection } from '../components/SlowlaneSheet';
import { UntilSheet } from '../components/UntilSheet';

export type DeviceTone = 'ok' | 'warn' | 'bad';

/** Status dot for a device row: blocked → bad, slow lane active → warn. */
export function deviceTone(blocked: boolean, slowlane: Slowlane | null): DeviceTone {
  if (blocked) return 'bad';
  if (slowlane) return 'warn';
  return 'ok';
}

function playtimeReason(reason: string): string {
  switch (reason) {
    case 'zero_limit':
      return t('playtime.reason.zero_limit');
    case 'outside_window':
      return t('playtime.reason.outside_window');
    case 'limit_reached':
      return t('playtime.reason.limit_reached');
    case 'limit_reached_logout':
      return t('playtime.reason.limit_reached_logout');
    case 'limit_reached_alarm':
      return t('playtime.reason.limit_reached_alarm');
    case 'limit_reached_notify_only':
      return t('playtime.reason.limit_reached_notify_only');
    case 'unrestricted':
      return t('playtime.reason.unrestricted');
    case 'within_limit':
      return t('playtime.reason.within_limit');
    case 'no_credentials':
      return t('playtime.reason.no_credentials');
    case 'multiple_children':
      return t('playtime.reason.multiple_children');
    case 'multiple_devices':
      return t('playtime.reason.multiple_devices');
    case 'platform_locked':
      return t('playtime.reason.platform_locked');
    case 'read_failed':
      return t('playtime.reason.read_failed');
    default:
      return t('playtime.reason.unknown');
  }
}

/** One line for a console maker's own playtime, separate from the network pause. */
export function playtimeText(service: string, row: ConsolePlaytime): string {
  if (row.configured === false || row.reason === 'no_credentials') {
    return t('playtime.unconfigured', { service });
  }
  if (row.blocked) {
    return t('playtime.locked', { service, reason: playtimeReason(row.reason) });
  }
  if (row.blocked == null && row.reason !== 'within_limit' && row.reason !== 'unrestricted') {
    return t('playtime.unclear', { service, reason: playtimeReason(row.reason) });
  }
  if (row.remaining_seconds != null && row.today_limit_seconds != null) {
    return t('playtime.remaining', {
      service,
      time: formatDuration(row.remaining_seconds / 60),
    });
  }
  return t('playtime.open', { service });
}

function asApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err;
  return new ApiError('network', String(err), { cause: err });
}

interface RowProps {
  testId: string;
  name: string;
  blocked: boolean;
  hold: Hold | null;
  slowlane: Slowlane | null;
  overrideUntil: string | null;
  coverage: DeviceCoverage[];
  busy: boolean;
  onBlockToggle: () => void;
  /** Present only where the engine accepts slow-lane targets (screens). */
  onSlowlane?: (() => void) | undefined;
  onSlowlaneLift?: (() => void) | undefined;
  onUntil?: (() => void) | undefined;
  psn?: ConsolePlaytime | undefined;
  nintendo?: ConsolePlaytime | undefined;
  xbox?: ConsolePlaytime | undefined;
}

function DeviceRow({
  testId,
  name,
  blocked,
  hold,
  slowlane,
  overrideUntil,
  coverage,
  busy,
  onBlockToggle,
  onSlowlane,
  onSlowlaneLift,
  onUntil,
  psn,
  nintendo,
  xbox,
}: RowProps) {
  const tone = deviceTone(blocked, slowlane);
  return (
    <article className="device-row" data-testid={testId} data-tone={tone}>
      <header className="device-head">
        <span className={`dot dot-${tone}`} aria-hidden="true" />
        <h3 className="device-name">{name}</h3>
        <span className="device-state">{t(`kid.status.${tone}`)}</span>
      </header>
      {hold && <HoldBadge hold={hold} />}
      {slowlane && (
        <p className="slowlane-line">
          {t('slowlane.active', { mbit: slowlane.mbit, time: formatClock(slowlane.expires_at) })}
        </p>
      )}
      {psn && (
        <p className={psn.blocked ? 'device-playtime device-playtime-bad' : 'device-playtime'}>
          {playtimeText('PlayStation', psn)}
        </p>
      )}
      {nintendo && (
        <p
          className={
            nintendo.blocked ? 'device-playtime device-playtime-bad' : 'device-playtime'
          }
        >
          {playtimeText('Nintendo', nintendo)}
        </p>
      )}
      {xbox && (
        <p className={xbox.blocked ? 'device-playtime device-playtime-bad' : 'device-playtime'}>
          {playtimeText('Xbox', xbox)}
        </p>
      )}
      {!blocked && overrideUntil !== null && (
        <p className="device-override">
          {t('devices.overrideUntil', { time: formatClock(overrideUntil) })}
        </p>
      )}
      {coverage.length > 0 && (
        <ul className="device-coverage">
          {coverage.map((c) => (
            <li key={c.target}>
              <span className="device-sub-name">{c.name}</span>
              <RungBadges coverage={c} />
            </li>
          ))}
        </ul>
      )}
      <div className="device-actions">
        <button type="button" className="device-btn" disabled={busy} onClick={onBlockToggle}>
          {blocked ? t('devices.unblock') : t('devices.block')}
        </button>
        {onUntil && (
          <button type="button" className="device-btn" disabled={busy} onClick={onUntil}>
            {t('devices.until')}
          </button>
        )}
        {slowlane
          ? onSlowlaneLift && (
              <button type="button" className="device-btn" disabled={busy} onClick={onSlowlaneLift}>
                {t('slowlane.lift')}
              </button>
            )
          : onSlowlane && (
              <button type="button" className="device-btn" disabled={busy} onClick={onSlowlane}>
                {t('slowlane.action')}
              </button>
            )}
      </div>
    </article>
  );
}

export function Devices() {
  const [status, setStatus] = useState<StatusResponse | null>(null);
  const [coverage, setCoverage] = useState<CoverageResponse | null>(null);
  const [loadError, setLoadError] = useState<ApiError | null>(null);
  const [actionError, setActionError] = useState<ApiError | null>(null);
  const [busyTarget, setBusyTarget] = useState<string | null>(null);
  const [sheetFor, setSheetFor] = useState<{ target: string; name: string } | null>(null);
  const [untilFor, setUntilFor] = useState<{ target: string; name: string } | null>(null);
  const [sheetBusy, setSheetBusy] = useState(false);

  const refresh = useCallback(async () => {
    const [st, cov] = await Promise.all([
      apiGet<StatusResponse>('/screen/status'),
      apiGet<CoverageResponse>('/screen/coverage'),
    ]);
    setStatus(st);
    setCoverage(cov);
    setLoadError(null);
  }, []);

  useEffect(() => {
    refresh().catch((err) => setLoadError(asApiError(err)));
  }, [refresh]);

  /** Busy → engine call → refetch truth; classified failure → banner. */
  async function runAction(target: string, call: () => Promise<unknown>): Promise<boolean> {
    setActionError(null);
    setBusyTarget(target);
    try {
      await call();
    } catch (err) {
      setActionError(asApiError(err));
      return false;
    } finally {
      setBusyTarget(null);
    }
    try {
      await refresh();
    } catch (err) {
      // The mutation WAS confirmed; only the refetch failed — say so.
      setActionError(asApiError(err));
    }
    return true;
  }

  function blockToggle(target: string, blocked: boolean): void {
    const path = blocked ? '/screen/unblock' : '/screen/block';
    void runAction(target, () => apiPost<MutationResponse>(path, { target }));
  }

  async function confirmSlowlane(sel: SlowlaneSelection): Promise<void> {
    if (sheetFor === null) return;
    setSheetBusy(true);
    const ok = await runAction(sheetFor.target, () =>
      apiPost<SlowlaneResponse>('/screen/slowlane', {
        target: sheetFor.target,
        mbit: sel.mbit,
        duration_minutes: sel.duration_minutes,
      }),
    );
    setSheetBusy(false);
    if (ok) setSheetFor(null);
    // On failure the sheet stays open — the banner explains, retry is one tap.
  }

  function liftSlowlane(target: string): void {
    void runAction(target, () =>
      apiDelete<SlowlaneResponse>(`/screen/slowlane/${encodeURIComponent(target)}`),
    );
  }

  if (loadError && (status === null || coverage === null)) {
    return (
      <section className="screen">
        <h1 className="screen-title">{t('nav.devices')}</h1>
        <ErrorBanner
          error={loadError}
          onRetry={() => refresh().catch((e) => setLoadError(asApiError(e)))}
        />
      </section>
    );
  }

  if (status === null || coverage === null) {
    return (
      <section className="screen">
        <h1 className="screen-title">{t('nav.devices')}</h1>
        <p className="screen-placeholder">{t('common.loading')}</p>
      </section>
    );
  }

  const kidDevices = coverage.devices.filter((c) => c.owner !== undefined);

  return (
    <section className="screen">
      <h1 className="screen-title">{t('nav.devices')}</h1>

      {actionError && <ErrorBanner error={actionError} onDismiss={() => setActionError(null)} />}

      <h2 className="section-title">{t('devices.screens')}</h2>
      <div className="device-list">
        {status.screens.map((screenRow) => (
          <DeviceRow
            key={screenRow.key}
            testId={`device-${screenRow.key}`}
            name={screenRow.name}
            blocked={screenRow.blocked}
            hold={screenRow.hold}
            slowlane={screenRow.slowlane}
            overrideUntil={screenRow.override_until}
            coverage={coverage.devices.filter((c) => c.screen_key === screenRow.key)}
            busy={busyTarget !== null}
            onBlockToggle={() => blockToggle(screenRow.key, screenRow.blocked)}
            onSlowlane={() => setSheetFor({ target: screenRow.key, name: screenRow.name })}
            onSlowlaneLift={() => liftSlowlane(screenRow.key)}
            onUntil={() => setUntilFor({ target: screenRow.key, name: screenRow.name })}
            psn={screenRow.psn}
            nintendo={screenRow.nintendo}
            xbox={screenRow.xbox}
          />
        ))}
      </div>

      <h2 className="section-title">{t('devices.shared')}</h2>
      <div className="device-list">
        {status.shared_devices.map((device) => (
          <DeviceRow
            key={device.key}
            testId={`device-shared-${device.key}`}
            name={device.name}
            blocked={device.blocked}
            hold={null}
            slowlane={null}
            overrideUntil={status.shared_override_until}
            coverage={coverage.devices.filter((c) => c.shared_key === device.key)}
            busy={busyTarget !== null}
            // Engine parity: shared devices block/unblock as the 'shared' group.
            onBlockToggle={() => blockToggle('shared', device.blocked)}
          />
        ))}
      </div>

      {kidDevices.length > 0 && (
        <>
          <h2 className="section-title">{t('devices.kids')}</h2>
          <ul className="kid-device-list">
            {kidDevices.map((c) => (
              <li key={c.target} className="kid-device" data-testid={`kid-device-${c.target}`}>
                <span className="device-sub-name">{c.name}</span>
                <RungBadges coverage={c} />
              </li>
            ))}
          </ul>
        </>
      )}

      {sheetFor && (
        <SlowlaneSheet
          name={sheetFor.name}
          busy={sheetBusy}
          onConfirm={(sel) => void confirmSlowlane(sel)}
          onCancel={() => setSheetFor(null)}
        />
      )}

      {untilFor && (
        <UntilSheet
          name={untilFor.name}
          busy={sheetBusy}
          onConfirm={(until) => {
            const target = untilFor.target;
            setSheetBusy(true);
            void runAction(target, () =>
              apiPost<MutationResponse>('/screen/override', { target, until }),
            ).then((ok) => {
              setSheetBusy(false);
              if (ok) setUntilFor(null);
            });
          }}
          onCancel={() => setUntilFor(null)}
        />
      )}
    </section>
  );
}
