/*
 * The engine's truth on a screen.
 *
 * It is fetched when the screen opens, every 15 seconds while a parent looks
 * at it, when the app comes back to the front, and after every action. A
 * refused action can have changed some devices, so it is fetched then too.
 */

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { asApiError, type ApiError } from './api';

export const POLL_MS = 15_000;

// ── A refusal that comes after the parent left the screen ───────
// The engine can need seconds for an action. The screen that sent it can be
// gone by then, so its refusal waits here, and App shows it.

let lostRefusal: ApiError | null = null;
const lostListeners = new Set<() => void>();

function setLostRefusal(refusal: ApiError | null): void {
  lostRefusal = refusal;
  for (const tell of lostListeners) tell();
}

function onLostRefusal(tell: () => void): () => void {
  lostListeners.add(tell);
  return () => lostListeners.delete(tell);
}

export const dismissLostRefusal = () => setLostRefusal(null);

export function useLostRefusal(): ApiError | null {
  return useSyncExternalStore(onLostRefusal, () => lostRefusal);
}

// ── The truth of one screen ─────────────────────────────────────

/** `load` has to be the same function on every render. */
export function useTruth<T>(load: () => Promise<T>) {
  const [truth, setTruth] = useState<T | null>(null);
  /** The last fetch failed, so what the screen shows can be old. */
  const [loadError, setLoadError] = useState<ApiError | null>(null);
  /** The engine refused the last action, or a part of it. */
  const [actionError, setActionError] = useState<ApiError | null>(null);
  /** Every fetch has a number. `landed` is the highest one that has answered. */
  const newest = useRef(0);
  const landed = useRef(0);
  const acting = useRef(0);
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
      if (document.visibilityState === 'visible' && acting.current === 0) void refresh();
    };
    document.addEventListener('visibilitychange', again);
    const timer = window.setInterval(again, POLL_MS);
    return () => {
      document.removeEventListener('visibilitychange', again);
      window.clearInterval(timer);
    };
  }, [refresh]);

  /**
   * One action of a parent. `patch` shows the expected result at once, and a
   * refusal takes it back. Returns the engine's answer, or null after a refusal.
   * After a change of the screen it only keeps a refusal, for the next screen.
   */
  async function act<R>(call: () => Promise<R>, patch?: (truth: T) => T): Promise<R | null> {
    const before = truth;
    let reply: R | null = null;
    landed.current = newest.current; // a fetch that is still on its way does not know this action
    acting.current += 1;
    dismissLostRefusal();
    setActionError(null);
    if (patch && before !== null) setTruth(patch(before));
    try {
      reply = await call();
    } catch (err) {
      if (!here.current) setLostRefusal(asApiError(err));
      setTruth(before);
      setActionError(asApiError(err));
    }
    if (here.current) await refresh();
    acting.current -= 1;
    return reply;
  }

  return { truth, loadError, actionError, clearActionError: () => setActionError(null), refresh, act };
}
