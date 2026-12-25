/*
 * Home: the screen for the parents.
 *
 * One KidCard per child from /screen/status (NO hardcoded family), THE
 * full-width Pause button (--bad only while armed) opening the PauseSheet,
 * per-kid quick actions.
 *
 * Every mutation is optimistic-with-revert:
 *   snapshot → apply optimistic patch → call the engine → refetch truth
 *   on 2xx · restore snapshot + ErrorBanner on ANY classified failure.
 * A non-2xx can never leave success state on screen (honest transport).
 */

import { useCallback, useEffect, useState } from 'react';
import { ApiError, apiGet, apiPost } from '../api';
import { t } from '../i18n';
import { addMinutes, isoLocal } from '../time';
import type { ChildStatus, HomeworkResponse, MutationResponse, StatusResponse } from '../types';
import { ErrorBanner } from '../components/ErrorBanner';
import { KidCard } from '../components/KidCard';
import { PauseSheet, type PauseSelection } from '../components/PauseSheet';
import type { QuickActionId } from '../components/QuickActions';

const HOMEWORK_DEFAULT_MINUTES = 120; // engine default in handle_homework

function asApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err;
  // api.ts only throws ApiError; anything else is a programming error we
  // still surface honestly rather than swallow.
  return new ApiError('network', String(err), { cause: err });
}

function patchChild(
  status: StatusResponse,
  name: string,
  patch: (c: ChildStatus) => ChildStatus,
): StatusResponse {
  return {
    ...status,
    children: status.children.map((c) => (c.name === name ? patch(c) : c)),
  };
}

/** Optimistic pause patch — kid(s) blocked with an app-owned hold. */
export function optimisticPause(status: StatusResponse, sel: PauseSelection, now: Date): StatusResponse {
  const expiresAt =
    sel.duration.kind === 'minutes' ? isoLocal(addMinutes(now, sel.duration.minutes)) : null;
  const pauseOne = (c: ChildStatus): ChildStatus => ({
    ...c,
    personal_blocked: true,
    override_until: null,
    hold: {
      target: c.name,
      created_by: 'app',
      created_at: isoLocal(now),
      expires_at: expiresAt,
      reason: 'pause',
    },
  });
  if (sel.target === 'all') {
    return {
      ...status,
      children: status.children.map(pauseOne),
      screens: status.screens.map((s) => ({ ...s, blocked: true })),
      shared_blocked: true,
      shared_devices: status.shared_devices.map((d) => ({ ...d, blocked: true })),
    };
  }
  return patchChild(status, sel.target, pauseOne);
}

/** Optimistic +N bonus patch — override armed, any block cleared. */
export function optimisticOverride(status: StatusResponse, kid: string, minutes: number, now: Date): StatusResponse {
  return patchChild(status, kid, (c) => ({
    ...c,
    override_until: isoLocal(addMinutes(now, minutes)),
    personal_blocked: false,
    hold: null,
  }));
}

interface BusyState {
  kid: string;
  action: QuickActionId;
}

export function Home() {
  const [status, setStatus] = useState<StatusResponse | null>(null);
  const [loadError, setLoadError] = useState<ApiError | null>(null);
  const [actionError, setActionError] = useState<ApiError | null>(null);
  const [sheetOpen, setSheetOpen] = useState(false);
  const [pauseBusy, setPauseBusy] = useState(false);
  const [busy, setBusy] = useState<BusyState | null>(null);
  const [homework, setHomework] = useState<Record<string, string>>({});

  const refresh = useCallback(async () => {
    const fresh = await apiGet<StatusResponse>('/screen/status');
    setStatus(fresh);
    setLoadError(null);
  }, []);

  useEffect(() => {
    refresh().catch((err) => setLoadError(asApiError(err)));
  }, [refresh]);

  /**
   * The optimistic-with-revert core: snapshot, patch, call, refetch truth;
   * on failure restore the snapshot and surface the classified error.
   */
  async function runAction(
    patch: (s: StatusResponse) => StatusResponse,
    call: () => Promise<unknown>,
  ): Promise<boolean> {
    if (status === null) return false;
    const snapshot = status;
    setActionError(null);
    setStatus(patch(snapshot));
    try {
      await call();
    } catch (err) {
      setStatus(snapshot); // revert — the engine did NOT confirm
      setActionError(asApiError(err));
      return false;
    }
    try {
      await refresh(); // replace optimism with engine truth
    } catch (err) {
      // The mutation WAS confirmed; only the refetch failed. Keep the
      // optimistic view (best available truth) but say so.
      setActionError(asApiError(err));
    }
    return true;
  }

  async function confirmPause(sel: PauseSelection): Promise<void> {
    setPauseBusy(true);
    const payload =
      sel.duration.kind === 'minutes'
        ? { target: sel.target, minutes: sel.duration.minutes }
        : { target: sel.target, until_wake: true };
    const ok = await runAction(
      (s) => optimisticPause(s, sel, new Date()),
      () => apiPost<MutationResponse>('/screen/pause', payload),
    );
    setPauseBusy(false);
    if (ok) setSheetOpen(false);
    // On failure the sheet stays open: the parent sees the banner and can try again.
  }

  async function quickAction(kid: string, action: QuickActionId): Promise<void> {
    setBusy({ kid, action });
    try {
      switch (action) {
        case 'plus15':
        case 'plus30': {
          const minutes = action === 'plus15' ? 15 : 30;
          await runAction(
            (s) => optimisticOverride(s, kid, minutes, new Date()),
            () => apiPost<MutationResponse>('/screen/override', { target: kid, minutes }),
          );
          break;
        }
        case 'bedtime': {
          await runAction(
            (s) =>
              optimisticPause(s, { target: kid, duration: { kind: 'until_wake' } }, new Date()),
            () => apiPost<MutationResponse>('/screen/pause', { target: kid, until_wake: true }),
          );
          break;
        }
        case 'homework': {
          // No status field carries homework yet — optimistic local window,
          // reverted on failure, corrected from the engine's `until` on 2xx.
          const optimisticUntil = isoLocal(addMinutes(new Date(), HOMEWORK_DEFAULT_MINUTES));
          setActionError(null);
          setHomework((h) => ({ ...h, [kid]: optimisticUntil }));
          try {
            const res = await apiPost<HomeworkResponse>('/screen/homework', {
              target: kid,
              action: 'start',
            });
            if (res.until) {
              const until = res.until;
              setHomework((h) => ({ ...h, [kid]: until }));
            }
          } catch (err) {
            setHomework((h) => {
              const next = { ...h };
              delete next[kid];
              return next;
            });
            setActionError(asApiError(err));
          }
          break;
        }
      }
    } finally {
      setBusy(null);
    }
  }

  if (loadError && status === null) {
    return (
      <section className="screen">
        <h1 className="screen-title">{t('app.title')}</h1>
        <ErrorBanner error={loadError} onRetry={() => refresh().catch((e) => setLoadError(asApiError(e)))} />
      </section>
    );
  }

  if (status === null) {
    return (
      <section className="screen">
        <h1 className="screen-title">{t('app.title')}</h1>
        <p className="screen-placeholder">{t('common.loading')}</p>
      </section>
    );
  }

  const kidNames = status.children.map((c) => c.name);

  return (
    <section className="screen">
      <h1 className="screen-title">{t('app.title')}</h1>

      {actionError && (
        <ErrorBanner error={actionError} onDismiss={() => setActionError(null)} />
      )}

      <div className="kid-list">
        {status.children.map((child) => (
          <KidCard
            key={child.name}
            child={child}
            homeworkUntil={homework[child.name] ?? null}
            busyAction={busy?.kid === child.name ? busy.action : null}
            onQuickAction={(action) => void quickAction(child.name, action)}
          />
        ))}
      </div>

      {/* THE Pause button — full width, --bad ONLY while armed. */}
      <button
        type="button"
        className={sheetOpen ? 'pause-button pause-armed' : 'pause-button'}
        onClick={() => setSheetOpen(true)}
      >
        {t('home.pause.button')}
      </button>

      {sheetOpen && (
        <PauseSheet
          kids={kidNames}
          busy={pauseBusy}
          onConfirm={(sel) => void confirmPause(sel)}
          onCancel={() => setSheetOpen(false)}
        />
      )}
    </section>
  );
}
