/*
 * Activity — by-group usage bars + the budget view (plan Task 4), fed by
 * /screen/limits per kid (roster from /screen/status — never hardcoded).
 *
 * Bar fills are STATUS, not decoration: accent while healthy, --warn from
 * 80% of the cap, --bad when the cap is spent. Groups without a cap render
 * numbers only («sans limite») — an honest absence, not a full green bar.
 */

import { useCallback, useEffect, useState } from 'react';
import { ApiError, apiGet } from '../api';
import { t, type MessageKey } from '../i18n';
import { formatDuration } from '../time';
import type { LimitGroup, LimitsResponse, StatusResponse } from '../types';
import { BudgetBar } from '../components/BudgetBar';
import { ErrorBanner } from '../components/ErrorBanner';

export type UsageTone = 'ok' | 'warn' | 'bad';

const WARN_FROM_PCT = 80;

/** Fill tone for a capped group — same ladder as the budget bar. */
export function usageTone(group: LimitGroup): UsageTone {
  if (group.cap_minutes === null) return 'ok';
  if ((group.remaining_minutes ?? 0) <= 0) return 'bad';
  if ((group.used_minutes / group.cap_minutes) * 100 >= WARN_FROM_PCT) return 'warn';
  return 'ok';
}

const GROUP_LABELS: Record<string, MessageKey> = {
  entertainment: 'activity.groups.entertainment',
  games: 'activity.groups.games',
  gaming: 'activity.groups.gaming',
  educational: 'activity.groups.educational',
  social: 'activity.groups.social',
  streaming: 'activity.groups.streaming',
  video_streaming: 'activity.groups.video_streaming',
};

/** Translated group name; unknown engine groups fall back to the raw key. */
export function groupLabel(group: string): string {
  const key = GROUP_LABELS[group];
  return key === undefined ? group : t(key);
}

function asApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err;
  return new ApiError('network', String(err), { cause: err });
}

function UsageRow({ name, group }: { name: string; group: LimitGroup }) {
  const tone = usageTone(group);
  const capped = group.cap_minutes !== null;
  const pct = capped
    ? Math.min(100, Math.max(0, (group.used_minutes / (group.cap_minutes as number)) * 100))
    : 0;
  const numbers = capped
    ? t('activity.used', {
        used: formatDuration(group.used_minutes),
        cap: formatDuration(group.cap_minutes as number),
      })
    : t('activity.usedNoCap', { used: formatDuration(group.used_minutes) });

  return (
    <li className="usage-row" data-testid={`usage-${name}`}>
      <div className="usage-head">
        <span className="usage-name">{groupLabel(name)}</span>
        <span className="usage-nums">{numbers}</span>
      </div>
      {capped && (
        <div className="usage-track">
          <div className={`usage-fill usage-${tone}`} style={{ width: `${pct}%` }} />
        </div>
      )}
    </li>
  );
}

export function Activity() {
  const [status, setStatus] = useState<StatusResponse | null>(null);
  const [limits, setLimits] = useState<Record<string, LimitsResponse> | null>(null);
  const [loadError, setLoadError] = useState<ApiError | null>(null);

  const refresh = useCallback(async () => {
    const st = await apiGet<StatusResponse>('/screen/status');
    const perKid = await Promise.all(
      st.children.map(async (child) => {
        const lim = await apiGet<LimitsResponse>(
          `/screen/limits?member=${encodeURIComponent(child.name)}`,
        );
        return [child.name, lim] as const;
      }),
    );
    setStatus(st);
    setLimits(Object.fromEntries(perKid));
    setLoadError(null);
  }, []);

  useEffect(() => {
    refresh().catch((err) => setLoadError(asApiError(err)));
  }, [refresh]);

  if (loadError && (status === null || limits === null)) {
    return (
      <section className="screen">
        <h1 className="screen-title">{t('nav.activity')}</h1>
        <ErrorBanner
          error={loadError}
          onRetry={() => refresh().catch((e) => setLoadError(asApiError(e)))}
        />
      </section>
    );
  }

  if (status === null || limits === null) {
    return (
      <section className="screen">
        <h1 className="screen-title">{t('nav.activity')}</h1>
        <p className="screen-placeholder">{t('common.loading')}</p>
      </section>
    );
  }

  return (
    <section className="screen">
      <h1 className="screen-title">{t('nav.activity')}</h1>

      <div className="activity-list">
        {status.children.map((child) => {
          const kidLimits = limits[child.name];
          return (
            <article className="activity-card" key={child.name} data-testid={`activity-${child.name}`}>
              <h2 className="activity-kid">{child.name}</h2>

              {/* Budget view — the cross-device daily budget when configured. */}
              {child.budget ? (
                <BudgetBar budget={child.budget} />
              ) : (
                <p className="activity-no-budget">{t('activity.noBudget')}</p>
              )}

              {kidLimits && (
                <>
                  <h3 className="section-subtitle">{t('activity.sectionGroups')}</h3>
                  <ul className="usage-list">
                    {Object.entries(kidLimits.groups).map(([name, group]) => (
                      <UsageRow key={name} name={name} group={group} />
                    ))}
                  </ul>
                  <p className="activity-credits">
                    {t('activity.credits', {
                      duration: formatDuration(kidLimits.credit_balance_minutes),
                    })}
                  </p>
                  <p className="activity-earned">
                    {t('activity.earned', {
                      edu: kidLimits.earned_today.educational,
                      steps: kidLimits.earned_today.steps,
                    })}
                  </p>
                </>
              )}
            </article>
          );
        })}
      </div>
    </section>
  );
}
