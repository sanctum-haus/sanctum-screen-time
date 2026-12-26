/*
 * Home: the screen for the parents.
 *
 * One KidCard per child from /screen/status (NO hardcoded family), THE
 * full-width Pause button (--bad only while armed) opening the PauseSheet,
 * the button that ends a pause, and per-kid quick actions.
 *
 * Every action shows its expected result at once. Then the engine's truth
 * replaces it, and a refusal takes it back and says why (see truth.ts).
 */

import { useState } from 'react';
import { apiGet, apiPost } from '../api';
import { t } from '../i18n';
import { targetNames, type Names } from '../names';
import { addMinutes, isoLocal, parseLocalIso } from '../time';
import { useTruth } from '../truth';
import type {
  ChildStatus,
  HomeworkResponse,
  HomeworkStatusResponse,
  MutationResponse,
  PauseRequest,
  PauseResponse,
  ResumeResponse,
  StatusResponse,
} from '../types';
import { ErrorBanner } from '../components/ErrorBanner';
import { KidCard } from '../components/KidCard';
import { PauseSheet } from '../components/PauseSheet';
import type { QuickActionId } from '../components/QuickActions';
import { Screen } from '../components/Screen';

const HOMEWORK_MINUTES = 120; // the engine's own default

interface HomeTruth {
  status: StatusResponse;
  homework: HomeworkStatusResponse;
}

async function loadHome(): Promise<HomeTruth> {
  const [status, homework] = await Promise.all([
    apiGet<StatusResponse>('/screen/status'),
    apiGet<HomeworkStatusResponse>('/screen/homework/status'),
  ]);
  return { status, homework };
}

/** An end that the app shows before the engine answers, on the engine's clock. */
function inMinutes(status: StatusResponse, minutes: number): string {
  return isoLocal(addMinutes(parseLocalIso(status.timestamp), minutes));
}

/** Optimistic pause: the chosen children are closed, each until its own end. */
export function optimisticPause(status: StatusResponse, request: PauseRequest): StatusResponse {
  const pauseOne = (c: ChildStatus): ChildStatus => {
    const paused = { ...c, personal_blocked: true, override_until: null };
    // A parent's block stays below the pause, and the engine names the block.
    if (c.hold_kind === 'manual') return paused;
    return {
      ...paused,
      hold_kind: 'pause',
      held_by: 'parent',
      held_since: status.timestamp,
      hold_expires_at: 'until' in request ? c.next_wake : inMinutes(status, request.duration_minutes),
      hold_reason: null,
    };
  };
  const { who } = request;
  return {
    ...status,
    children: status.children.map((c) => (who === 'kids' || who.includes(c.name) ? pauseOne(c) : c)),
  };
}

/** Optimistic +N: the grant is there. The engine opens the devices, not the app. */
export function optimisticBonus(status: StatusResponse, kid: string, minutes: number): StatusResponse {
  return {
    ...status,
    children: status.children.map((c) =>
      c.name === kid ? { ...c, override_until: inMinutes(status, minutes) } : c,
    ),
  };
}

function optimisticHomework(home: HomeTruth, kid: string): HomeworkStatusResponse {
  const until = inMinutes(home.status, HOMEWORK_MINUTES);
  return { ...home.homework, [kid]: { active: true, until, remaining_minutes: HOMEWORK_MINUTES } };
}

function withoutHomework(home: HomeTruth, kid: string): HomeworkStatusResponse {
  return Object.fromEntries(Object.entries(home.homework).filter(([name]) => name !== kid));
}

/** True while a pause holds a child, a screen or the shared devices. */
export function pauseRuns(status: StatusResponse): boolean {
  return [...status.children, ...status.screens, ...status.shared_devices].some(
    (row) => row.hold_kind === 'pause',
  );
}

/** «Encore bloqué : Télé du salon (couvre-feu), Console (bloqué par un parent).» */
export function stillBlockedLine(rows: ResumeResponse['still_blocked'], names: Names): string {
  const list = rows.map(({ target, reason }) => {
    const name = names.get(target) ?? target;
    if (reason === 'curfew') return t('home.resume.curfew', { name });
    if (reason === 'manual hold') return t('home.resume.manual', { name });
    return `${name} (${reason})`;
  });
  return t('home.resume.still', { list: list.join(', ') });
}

/** The action that is on its way, on the card of one child or on none. */
interface Busy {
  kid: string | null;
  action: QuickActionId | null;
}

const WHOLE_HOME: Busy = { kid: null, action: null };

export function Home() {
  const home = useTruth(loadHome);
  const [sheetOpen, setSheetOpen] = useState(false);
  const [busy, setBusy] = useState<Busy | null>(null);
  /** What the engine added to its yes. It stays until the next action. */
  const [notice, setNotice] = useState<string | null>(null);

  const names = targetNames(home.truth?.status ?? null);
  const kids = home.truth?.status.children.map((c) => c.name) ?? [];

  async function run<R>(
    mine: Busy,
    call: () => Promise<R>,
    patch?: (truth: HomeTruth) => HomeTruth,
  ): Promise<R | null> {
    setBusy(mine);
    setNotice(null);
    const reply = await home.act(call, patch);
    setBusy(null);
    return reply;
  }

  async function pause(request: PauseRequest, mine: Busy): Promise<void> {
    const reply = await run(
      mine,
      () => apiPost<PauseResponse>('/screen/pause', request),
      (h) => ({ ...h, status: optimisticPause(h.status, request) }),
    );
    if (reply === null) return; // an open sheet stays open: it says why, and a tap tries again
    setSheetOpen(false);
    const others = reply.paused.filter((target) => !kids.includes(target));
    if (others.length > 0) {
      const list = others.map((target) => names.get(target) ?? target).join(', ');
      setNotice(t('home.pause.also', { list }));
    }
  }

  async function resume(who: PauseRequest['who'], mine: Busy): Promise<void> {
    const reply = await run(mine, () => apiPost<ResumeResponse>('/screen/resume', { who }));
    if (reply !== null && reply.still_blocked.length > 0) {
      setNotice(stillBlockedLine(reply.still_blocked, names));
    }
  }

  function quickAction(kid: string, action: QuickActionId): void {
    const mine = { kid, action };
    switch (action) {
      case 'plus15':
      case 'plus30': {
        const minutes = action === 'plus15' ? 15 : 30;
        void run(
          mine,
          () => apiPost<MutationResponse>('/screen/override', { target: kid, minutes }),
          (h) => ({ ...h, status: optimisticBonus(h.status, kid, minutes) }),
        );
        break;
      }
      case 'bedtime':
        void pause({ who: [kid], until: 'wake' }, mine);
        break;
      case 'resume':
        void resume([kid], mine);
        break;
      case 'unblock':
        void run(mine, () => apiPost<MutationResponse>('/screen/unblock', { target: kid }));
        break;
      case 'homework':
        void run(
          mine,
          () => apiPost<HomeworkResponse>('/screen/homework', { target: kid, action: 'start' }),
          (h) => ({ ...h, homework: optimisticHomework(h, kid) }),
        );
        break;
      case 'homeworkStop':
        void run(
          mine,
          () => apiPost<HomeworkResponse>('/screen/homework', { target: kid, action: 'stop' }),
          (h) => ({ ...h, homework: withoutHomework(h, kid) }),
        );
        break;
    }
  }

  return (
    <Screen title={t('app.title')} source={home} names={names} sheetOpen={sheetOpen}>
      {({ status, homework }) => (
        <>
          <div className="kid-list">
            {status.children.map((child) => {
              const lesson = homework[child.name];
              return (
                <KidCard
                  key={child.name}
                  child={child}
                  homeworkUntil={lesson?.active ? lesson.until : null}
                  busyAction={busy?.kid === child.name ? busy.action : null}
                  disabled={busy !== null}
                  onQuickAction={(action) => quickAction(child.name, action)}
                />
              );
            })}
          </div>

          {/* THE Pause button — full width, --bad ONLY while armed. It never moves. */}
          <button
            type="button"
            className={sheetOpen ? 'pause-button pause-armed' : 'pause-button'}
            onClick={() => {
              home.clearActionError();
              setSheetOpen(true);
            }}
          >
            {t('home.pause.button')}
          </button>
          {pauseRuns(status) && (
            <button
              type="button"
              className="pause-button resume-button"
              disabled={busy !== null}
              onClick={() => void resume('kids', WHOLE_HOME)}
            >
              {t('home.resume.button')}
            </button>
          )}
          <p className="screen-notice" role="status">
            {notice}
          </p>

          {sheetOpen && (
            <PauseSheet
              kids={kids}
              busy={busy !== null}
              banner={home.actionError && <ErrorBanner error={home.actionError} names={names} />}
              onConfirm={(request) => void pause(request, WHOLE_HOME)}
              onCancel={() => setSheetOpen(false)}
            />
          )}
        </>
      )}
    </Screen>
  );
}
