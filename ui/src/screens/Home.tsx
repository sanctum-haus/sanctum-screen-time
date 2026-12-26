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
import { moreTime, type MoreTime } from '../moreTime';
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
import { KidCard } from '../components/KidCard';
import { PauseSheet } from '../components/PauseSheet';
import { quickActions, type QuickActionId } from '../components/QuickActions';
import { Screen, sheetBanner } from '../components/Screen';

const HOMEWORK_MINUTES = 120; // the engine's own default

/** The app does not ask while it is in the back, so a card can be old when a parent taps. */
const OLD_MS = 60_000;

interface HomeTruth {
  status: StatusResponse;
  homework: HomeworkStatusResponse;
  /** The clock of this device, when the engine answered. */
  at: number;
}

async function loadHome(): Promise<HomeTruth> {
  const [status, homework] = await Promise.all([
    apiGet<StatusResponse>('/screen/status'),
    apiGet<HomeworkStatusResponse>('/screen/homework/status'),
  ]);
  return { status, homework, at: Date.now() };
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
      then_curfew_until: null, // only the engine knows it
    };
  };
  const { who } = request;
  return {
    ...status,
    children: status.children.map((c) => (who === 'kids' || who.includes(c.name) ? pauseOne(c) : c)),
  };
}

/** Optimistic +N: the grant is there. The engine opens the devices, not the app. */
export function optimisticBonus(status: StatusResponse, kid: string, end: Date): StatusResponse {
  return {
    ...status,
    children: status.children.map((c) =>
      c.name === kid ? { ...c, override_until: isoLocal(end) } : c,
    ),
  };
}

/** What «+15 min» asks for, or null when this child has no such button now. */
function grantFor({ status }: HomeTruth, kid: string, action: 'plus15' | 'plus30'): MoreTime | null {
  const child = status.children.find((c) => c.name === kid);
  if (child === undefined || !quickActions(child, false).includes(action)) return null;
  return moreTime(child, action === 'plus15' ? 15 : 30, parseLocalIso(status.timestamp));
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

/** The targets in the engine's yes to a pause, or to the end of one. */
export type Answered =
  | { paused: string[]; /** Chosen children who have no device to pause. */ without: string[] }
  | { resumed: string[]; still: ResumeResponse['still_blocked'] };

/** What holds a target now, and if its devices are closed. */
function rowNow(status: StatusResponse, target: string): { hold: string | null; closed: boolean } {
  if (target === 'shared') {
    const hold = status.shared_devices[0]?.hold_kind ?? null;
    return { hold, closed: status.shared_blocked };
  }
  const child = status.children.find((c) => c.name === target);
  if (child) return { hold: child.hold_kind, closed: child.personal_blocked };
  const screen = status.screens.find((s) => s.key === target);
  return { hold: screen?.hold_kind ?? null, closed: screen?.blocked ?? false };
}

/**
 * What the cards of the children do not show: which other devices stopped or
 * opened with the last action, and which are still closed. The line names only
 * what is true now, so it empties when a pause ends.
 */
export function noticeLine(answered: Answered, status: StatusResponse, names: Names): string {
  const others = (targets: string[]) =>
    targets.filter((target) => !status.children.some((c) => c.name === target));
  const list = (targets: string[]) => targets.map((target) => names.get(target) ?? target).join(', ');
  const parts: string[] = [];
  if ('paused' in answered) {
    parts.push(...answered.without.map((name) => t('home.pause.nobody', { name })));
    const also = others(answered.paused).filter((target) => rowNow(status, target).hold === 'pause');
    if (also.length > 0) parts.push(t('home.pause.also', { list: list(also) }));
  } else {
    const also = others(answered.resumed).filter((target) => !rowNow(status, target).closed);
    if (also.length > 0) parts.push(t('home.resume.also', { list: list(also) }));
    const still = answered.still.filter(({ target }) => rowNow(status, target).closed);
    if (still.length > 0) parts.push(stillBlockedLine(still, names));
  }
  return parts.join(' ');
}

/** How long the line about the last action stays. */
const NOTICE_MS = 10 * 60_000;

/** The action that is on its way, on the card of one child or on none. */
interface Busy {
  kid: string | null;
  action: QuickActionId | null;
}

const WHOLE_HOME: Busy = { kid: null, action: null };

export function Home() {
  const home = useTruth(loadHome, { names: (truth) => targetNames(truth?.status ?? null) });
  const [sheetOpen, setSheetOpen] = useState(false);
  const [busy, setBusy] = useState<Busy | null>(null);
  /** The last yes of the engine to a pause, or to the end of one. The next action empties it. */
  const [answered, setAnswered] = useState<(Answered & { at: number }) | null>(null);

  const kids = home.truth?.status.children.map((c) => c.name) ?? [];

  async function run<R>(
    mine: Busy,
    call: () => Promise<R>,
    patch?: (truth: HomeTruth) => HomeTruth,
  ): Promise<R | null> {
    setBusy(mine);
    setAnswered(null);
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
    const chosen = request.who === 'kids' ? kids : request.who;
    const without = chosen.filter((name) => !reply.paused.includes(name));
    setAnswered({ at: Date.now(), paused: reply.paused, without });
  }

  async function resume(who: PauseRequest['who'], mine: Busy): Promise<void> {
    const reply = await run(mine, () => apiPost<ResumeResponse>('/screen/resume', { who }));
    if (reply === null) return;
    // «Reprendre internet» says it already. One child's button opens the TV too.
    const resumed = who === 'kids' ? [] : reply.resumed;
    setAnswered({ at: Date.now(), resumed, still: reply.still_blocked });
  }

  function quickAction(shown: HomeTruth, kid: string, action: QuickActionId): void {
    const mine = { kid, action };
    switch (action) {
      case 'plus15':
      case 'plus30': {
        // The clock of an old card is wrong, so a new look comes first.
        const old = Date.now() - shown.at > OLD_MS;
        const expected = old ? null : grantFor(shown, kid, action);
        void run(
          mine,
          async () => {
            const grant = expected ?? grantFor(await loadHome(), kid, action);
            return grant && apiPost<MutationResponse>('/screen/override', grant.body);
          },
          (h) => (expected ? { ...h, status: optimisticBonus(h.status, kid, expected.end) } : h),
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
    <Screen title={t('app.title')} source={home} sheetOpen={sheetOpen}>
      {(truth) => {
        const { status, homework } = truth;
        const now = parseLocalIso(status.timestamp);
        const fresh = answered !== null && Date.now() - answered.at < NOTICE_MS;
        return (
          <>
            <div className="kid-list">
              {status.children.map((child) => {
                const lesson = homework[child.name];
                return (
                  <KidCard
                    key={child.name}
                    child={child}
                    now={now}
                    homeworkUntil={lesson?.active ? lesson.until : null}
                    busyAction={busy?.kid === child.name ? busy.action : null}
                    disabled={busy !== null}
                    onQuickAction={(action) => quickAction(truth, child.name, action)}
                  />
                );
              })}
            </div>

            {/* THE Pause button — full width, --bad ONLY while armed. It never moves. */}
            <button
              type="button"
              className={sheetOpen ? 'pause-button pause-armed' : 'pause-button'}
              disabled={busy !== null}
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
              {fresh && noticeLine(answered, status, home.names)}
            </p>

            {sheetOpen && (
              <PauseSheet
                kids={kids}
                busy={busy !== null}
                banner={sheetBanner(home)}
                onConfirm={(request) => void pause(request, WHOLE_HOME)}
                onCancel={() => setSheetOpen(false)}
              />
            )}
          </>
        );
      }}
    </Screen>
  );
}
