/*
 * The engine's truth on a screen.
 *
 * It is fetched when the screen opens, every 15 seconds while a parent looks
 * at it, when the app comes back to the front, and after every action. A
 * refused action can have changed some devices, so it is fetched then too.
 */

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { asApiError, type ApiError } from './api';
import type { Names } from './names';

export const POLL_MS = 15_000;

/** An action whose answer got lost must not leave an old view on the screen for good. */
const PATIENCE_MS = 2 * POLL_MS;

// ── A refusal that comes after the parent left the screen ───────
// The engine can need seconds for an action. The screen that sent it can be
// gone by then, so its refusal waits here, and App shows it.

interface LostRefusal {
  error: ApiError;
  /** The home's names on the screen that is gone. */
  names: Names;
}

let lostRefusal: LostRefusal | null = null;
const lostListeners = new Set<() => void>();

function setLostRefusal(refusal: LostRefusal | null): void {
  lostRefusal = refusal;
  for (const tell of lostListeners) tell();
}

function onLostRefusal(tell: () => void): () => void {
  lostListeners.add(tell);
  return () => lostListeners.delete(tell);
}

export const dismissLostRefusal = () => setLostRefusal(null);

export function useLostRefusal(): LostRefusal | null {
  return useSyncExternalStore(onLostRefusal, () => lostRefusal);
}

// ── The truth of one screen ─────────────────────────────────────

interface Options<T> {
  /** False: fetched when the screen opens and when the app comes to the front, not every 15 seconds. */
  poll?: boolean;
  /** The home's names, for a refusal that lists devices. */
  names?: (truth: T | null) => Names;
}

const NO_NAMES: Names = new Map();

/** `load` has to be the same function on every render. */
export function useTruth<T>(load: () => Promise<T>, { poll = true, names: namesIn }: Options<T> = {}) {
  const [truth, setTruth] = useState<T | null>(null);
  const names = namesIn?.(truth) ?? NO_NAMES;
  /** The last fetch failed, so what the screen shows can be old. */
  const [loadError, setLoadError] = useState<ApiError | null>(null);
  /** The engine refused the last action, or a part of it. */
  const [actionError, setActionError] = useState<ApiError | null>(null);
  /** Every fetch has a number. `landed` is the highest one that has answered. */
  const newest = useRef(0);
  const landed = useRef(0);
  const acting = useRef(0);
  const actedAt = useRef(0);
  const here = useRef(false);

  /** Never throws: a failure lands in `loadError`, and the old view stays. */
  const refresh = useCallback(async () => {
    newest.current += 1;
    const mine = newest.current;
    /** False when something newer has overtaken this answer. A slow answer still counts. */
    const counts = () => {
      if (mine <= landed.current) return false;
      landed.current = mine;
      return true;
    };
    try {
      const fresh = await load();
      if (!counts()) return;
      setTruth(fresh);
      setLoadError(null);
    } catch (err) {
      if (counts()) setLoadError(asApiError(err));
    }
  }, [load]);

  useEffect(() => {
    here.current = true;
    return () => {
      here.current = false;
    };
  }, []);

  useEffect(() => {
    void refresh();
    const again = () => {
      // The end of an action fetches the truth, so nothing else asks meanwhile.
      const waits = acting.current > 0 && Date.now() - actedAt.current <= PATIENCE_MS;
      if (document.visibilityState === 'visible' && !waits) void refresh();
    };
    document.addEventListener('visibilitychange', again);
    const timer = poll ? window.setInterval(again, POLL_MS) : undefined;
    return () => {
      document.removeEventListener('visibilitychange', again);
      window.clearInterval(timer);
    };
  }, [refresh, poll]);

  /**
   * One action of a parent. `patch` shows the expected result at once, and a
   * refusal takes it back. Returns the engine's answer, or null after a refusal.
   * With a 200 the wish counts, also when a device or a maker is late: that one is
   * named, and the answer comes back all the same.
   * After a change of the screen it only keeps a refusal, for the next screen.
   */
  async function act<R>(call: () => Promise<R>, patch?: (truth: T) => T): Promise<R | null> {
    const before = truth;
    const expected = patch && before !== null ? patch(before) : before;
    let reply: R | null = null;
    landed.current = newest.current; // a fetch that is still on its way does not know this action
    acting.current += 1;
    actedAt.current = Date.now();
    setActionError(null);
    setTruth(expected);
    try {
      reply = await call();
    } catch (err) {
      const error = asApiError(err);
      if (!here.current) setLostRefusal({ error, names });
      setActionError(error);
      if (error.kind === 'partial' && error.status === 200) reply = error.body as R;
      else setTruth((shown) => (shown === expected ? before : shown)); // else a newer answer stands there
    }
    if (here.current) await refresh();
    acting.current -= 1;
    return reply;
  }

  const clearActionError = () => setActionError(null);
  return { truth, names, loadError, actionError, clearActionError, refresh, act };
}
