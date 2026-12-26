/*
 * Devices — one row per screen, and one for all shared devices, because the
 * engine closes, opens and slows those as one group. Each row: what holds it
 * (HoldBadge), how firmly the network can close it (CoverageBadges),
 * block/unblock, «Jusqu'à…» and the slow lane
 * (POST /screen/slowlane {target, mbit, duration_minutes}, DELETE to lift).
 *
 * Honest transport everywhere: an action is busy → engine call → the truth
 * again. ANY classified failure surfaces the red ErrorBanner, and the row
 * shows only what the engine says. A non-2xx never renders success.
 */

import { useState } from 'react';
import { apiDelete, apiGet, apiPost } from '../api';
import { afterTheNight, bonusEnd, type Bonus } from '../hours';
import { t } from '../i18n';
import { targetNames, type Names } from '../names';
import { formatClock, formatDuration, parseLocalIso } from '../time';
import { useTruth } from '../truth';
import type {
  ConsolePlaytime,
  CoverageResponse,
  DeviceCoverage,
  MutationResponse,
  ScreenStatus,
  Slowlane,
  SlowlaneResponse,
  StatusResponse,
} from '../types';
import { CoverageBadges } from '../components/CoverageBadges';
import { HoldBadge, type Held } from '../components/HoldBadge';
import { Screen, sheetBanner } from '../components/Screen';
import { SlowlaneSheet, type SlowlaneSelection } from '../components/SlowlaneSheet';
import { UntilSheet } from '../components/UntilSheet';

interface DevicesTruth {
  status: StatusResponse;
  coverage: CoverageResponse;
}

async function loadDevices(): Promise<DevicesTruth> {
  const [status, coverage] = await Promise.all([
    apiGet<StatusResponse>('/screen/status'),
    apiGet<CoverageResponse>('/screen/coverage'),
  ]);
  return { status, coverage };
}

function deviceNames(truth: DevicesTruth | null): Names {
  const names = targetNames(truth?.status ?? null);
  for (const device of truth?.coverage.devices ?? []) names.set(device.mac, device.name);
  return names;
}

export type DeviceTone = 'ok' | 'warn' | 'bad';

/** Status dot for a device row: blocked → bad, slow lane active → warn. */
export function deviceTone(blocked: boolean, slowlane: Slowlane | undefined): DeviceTone {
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

interface PlaytimeLine {
  text: string;
  /** The maker keeps the console closed. */
  locked: boolean;
}

/** One line for a console maker's own playtime, separate from the network pause. */
export function playtimeLine(service: string, row: ConsolePlaytime): PlaytimeLine {
  const open = (text: string): PlaytimeLine => ({ text, locked: false });
  if (row.reason === 'no_credentials') return open(t('playtime.unconfigured', { service }));
  // After a failed read the engine sends the values from before, or none.
  if (row.configured === false || row.error != null) {
    return open(t('playtime.unclear', { service, reason: playtimeReason('read_failed') }));
  }
  const reason = playtimeReason(row.reason);
  if (row.blocked) return { text: t('playtime.locked', { service, reason }), locked: true };
  if (row.blocked == null && row.reason !== 'within_limit' && row.reason !== 'unrestricted') {
    return open(t('playtime.unclear', { service, reason }));
  }
  if (row.remaining_seconds != null && row.today_limit_seconds != null) {
    return open(
      t('playtime.remaining', { service, time: formatDuration(row.remaining_seconds / 60) }),
    );
  }
  return open(t('playtime.open', { service }));
}

/** What one card shows, and the engine's word for what it acts on. */
interface DeviceGroup {
  target: string;
  name: string;
  /** False: no device of this screen is known, so the network has nothing to close. */
  known: boolean;
  /** A parent connected the account of the console's maker, and that can close it too. */
  connected: boolean;
  held: Held;
  blocked: boolean;
  /** Until when more time keeps it open, or null when that changes nothing. */
  moreTime: string | null;
  slowlane: Slowlane | undefined;
  devices: DeviceCoverage[];
  playtime: PlaytimeLine[];
}

const openUntil = (end: string) => t('devices.overrideUntil', { time: formatClock(end) });

function moreTimeLine(row: Bonus, now: Date): string | null {
  const end = bonusEnd(row, now);
  if (end === null) return null;
  return afterTheNight(row, end)
    ? t('devices.overrideUntilWake', { time: formatClock(row.next_wake) })
    : openUntil(end);
}

function screenGroup(row: ScreenStatus, coverage: CoverageResponse, now: Date): DeviceGroup {
  const makers = [
    ['PlayStation', row.psn],
    ['Nintendo', row.nintendo],
    ['Xbox', row.xbox],
  ] as const;
  const known = row.device_count > 0;
  const connected = makers.some(([, line]) => line && line.reason !== 'no_credentials');
  let moreTime = known ? moreTimeLine(row, now) : null;
  // More time also moves the maker's own timer, so there its end always counts.
  if (connected && row.override_until !== null) moreTime = openUntil(row.override_until);
  return {
    target: row.key,
    name: row.name,
    known,
    connected,
    held: row,
    blocked: row.blocked,
    moreTime,
    slowlane: row.slowlane,
    devices: coverage.devices.filter((d) => d.screen_key === row.key),
    playtime: makers.flatMap(([service, line]) => (line ? [playtimeLine(service, line)] : [])),
  };
}

/** All shared devices on one card, or null in a home without any. */
function sharedGroup(status: StatusResponse, coverage: CoverageResponse, now: Date): DeviceGroup | null {
  const [first] = status.shared_devices;
  if (first === undefined) return null;
  // They close with the first child that has a curfew.
  const [child] = status.children
    .filter((c) => c.curfew !== null)
    .sort((a, b) => a.minutes_until_curfew - b.minutes_until_curfew);
  const bonus: Bonus = {
    override_until: status.shared_override_until,
    curfew: child?.curfew ?? null,
    curfew_active: child?.curfew_active ?? false,
    next_wake: first.next_wake,
  };
  return {
    target: 'shared',
    name: status.shared_devices.map((d) => d.name).join(', '),
    known: true,
    connected: false,
    held: first,
    blocked: status.shared_blocked,
    moreTime: moreTimeLine(bonus, now),
    slowlane: first.slowlane,
    devices: coverage.devices.filter((d) => d.shared_key !== undefined),
    playtime: [],
  };
}

interface RowProps {
  group: DeviceGroup;
  /** The engine's clock. */
  now: Date;
  busy: boolean;
  onBlockToggle: () => void;
  onUntil: () => void;
  onSlowlane: () => void;
  onSlowlaneLift: () => void;
}

function DeviceRow({ group, now, busy, onBlockToggle, onUntil, onSlowlane, onSlowlaneLift }: RowProps) {
  const { known, connected, blocked, slowlane, moreTime } = group;
  const tone = deviceTone(blocked, slowlane);
  // The engine refuses to block what nothing can close. What is closed can
  // always be opened.
  const canBlock = known || connected || blocked;
  const canSlow = known || slowlane !== undefined;
  return (
    <article className="device-row" data-testid={`device-${group.target}`} data-tone={tone}>
      <header className="device-head">
        <span className={`dot dot-${tone}`} aria-hidden="true" />
        <h3 className="device-name">{group.name}</h3>
        <span className="device-state">{t(`kid.status.${tone}`)}</span>
      </header>
      <HoldBadge held={group.held} now={now} />
      {slowlane && (
        <p className="slowlane-line">
          {t('slowlane.active', { mbit: slowlane.mbit, time: formatClock(slowlane.expires_at) })}
        </p>
      )}
      {group.playtime.map(({ text, locked }) => (
        <p key={text} className={locked ? 'device-playtime device-playtime-bad' : 'device-playtime'}>
          {text}
        </p>
      ))}
      {!blocked && moreTime !== null && <p className="device-override">{moreTime}</p>}
      {!known && <p className="device-unknown">{t('devices.none')}</p>}
      <CoverageBadges devices={group.devices} blocked={blocked} />
      {(canBlock || canSlow) && (
        <div className="device-actions" role="group" aria-label={group.name}>
          {canBlock && (
            <>
              <button type="button" className="device-btn" disabled={busy} onClick={onBlockToggle}>
                {blocked ? t('devices.unblock') : t('devices.block')}
              </button>
              <button type="button" className="device-btn" disabled={busy} onClick={onUntil}>
                {t('devices.until')}
              </button>
            </>
          )}
          {canSlow && (
            <button
              type="button"
              className="device-btn"
              disabled={busy}
              onClick={slowlane ? onSlowlaneLift : onSlowlane}
            >
              {slowlane ? t('slowlane.lift') : t('slowlane.action')}
            </button>
          )}
        </div>
      )}
    </article>
  );
}

interface OpenSheet {
  kind: 'slowlane' | 'until';
  target: string;
  name: string;
}

export function Devices() {
  const source = useTruth(loadDevices, { names: deviceNames });
  const [sheet, setSheet] = useState<OpenSheet | null>(null);
  const [busy, setBusy] = useState(false);

  /** On a failure an open sheet stays open: it says why, and a tap tries again. */
  async function run(call: () => Promise<unknown>): Promise<void> {
    setBusy(true);
    const reply = await source.act(call);
    setBusy(false);
    if (reply !== null) setSheet(null);
  }

  function open(kind: OpenSheet['kind'], { target, name }: DeviceGroup): void {
    source.clearActionError();
    setSheet({ kind, target, name });
  }

  function row(group: DeviceGroup, now: Date) {
    const { target, blocked } = group;
    return (
      <DeviceRow
        key={target}
        group={group}
        now={now}
        busy={busy}
        onBlockToggle={() =>
          void run(() =>
            apiPost<MutationResponse>(blocked ? '/screen/unblock' : '/screen/block', { target }),
          )
        }
        onUntil={() => open('until', group)}
        onSlowlane={() => open('slowlane', group)}
        onSlowlaneLift={() =>
          void run(() => apiDelete<SlowlaneResponse>(`/screen/slowlane/${encodeURIComponent(target)}`))
        }
      />
    );
  }

  function sheetProps({ name }: OpenSheet) {
    return {
      name,
      busy,
      banner: sheetBanner(source),
      onCancel: () => setSheet(null),
    };
  }

  return (
    <Screen title={t('nav.devices')} source={source} sheetOpen={sheet !== null}>
      {({ status, coverage }) => {
        const now = parseLocalIso(status.timestamp);
        const shared = sharedGroup(status, coverage, now);
        const kidDevices = coverage.devices.filter((d) => d.owner !== undefined);
        const closed = new Set(status.children.filter((c) => c.personal_blocked).map((c) => c.name));
        return (
          <>
            {status.screens.length > 0 && (
              <>
                <h2 className="section-title">{t('devices.screens')}</h2>
                <div className="device-list">
                  {status.screens.map((s) => row(screenGroup(s, coverage, now), now))}
                </div>
              </>
            )}

            {shared && (
              <>
                <h2 className="section-title">{t('devices.shared')}</h2>
                <div className="device-list">{row(shared, now)}</div>
              </>
            )}

            {kidDevices.length > 0 && (
              <>
                <h2 className="section-title">{t('devices.kids')}</h2>
                <ul className="kid-device-list">
                  {kidDevices.map((d) => (
                    <li key={d.mac} className="kid-device" data-testid={`kid-device-${d.mac}`}>
                      <span className="kid-device-name">{d.name}</span>
                      <CoverageBadges devices={[d]} blocked={closed.has(d.owner ?? '')} />
                    </li>
                  ))}
                </ul>
                <p className="kid-device-note">{t('devices.kidsNote')}</p>
              </>
            )}

            {sheet?.kind === 'slowlane' && (
              <SlowlaneSheet
                {...sheetProps(sheet)}
                onConfirm={(sel: SlowlaneSelection) =>
                  void run(() =>
                    apiPost<SlowlaneResponse>('/screen/slowlane', { target: sheet.target, ...sel }),
                  )
                }
              />
            )}
            {sheet?.kind === 'until' && (
              <UntilSheet
                {...sheetProps(sheet)}
                now={now}
                onConfirm={(until) =>
                  void run(() =>
                    apiPost<MutationResponse>('/screen/override', { target: sheet.target, until }),
                  )
                }
              />
            )}
          </>
        );
      }}
    </Screen>
  );
}
