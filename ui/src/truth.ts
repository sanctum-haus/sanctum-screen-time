/*
 * The engine's truth on a screen.
 *
 * It is fetched when the screen opens, every 15 seconds while a parent looks
 * at it, when the app comes back to the front, and after every action. A
 * refused action can have changed some devices, so it is fetched then too.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { asApiError, type ApiError } from './api';

export const POLL_MS = 15_000;

/** `load` has to be the same function on every render. */
export function useTruth<T>(load: () => Promise<T>) {
  const [truth, setTruth] = useState<T | null>(null);
  /** The last fetch failed, so what the screen shows can be old. */
  const [loadError, setLoadError] = useState<ApiError | null>(null);
  /** The engine refused the last action, or a part of it. */
  const [actionError, setActionError] = useState<ApiError | null>(null);
  const newest = useRef(0);
  const acting = useRef(0);

  /** Never throws: a failure lands in `loadError`, and the old view stays. */
  const refresh = useCallback(async () => {
    newest.current += 1;
    const mine = newest.current;
    try {
      const fresh = await load();
      if (mine !== newest.current) return; // something newer has overtaken this answer
      setTruth(fresh);
      setLoadError(null);
    } catch (err) {
      if (mine === newest.current) setLoadError(asApiError(err));
    }
  }, [load]);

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
   */
  async function act<R>(call: () => Promise<R>, patch?: (truth: T) => T): Promise<R | null> {
    const before = truth;
    let reply: R | null = null;
    newest.current += 1; // a fetch that is still on its way does not know this action
    acting.current += 1;
    setActionError(null);
    if (patch && before !== null) setTruth(patch(before));
    try {
      reply = await call();
    } catch (err) {
      setTruth(before);
      setActionError(asApiError(err));
    }
    await refresh();
    acting.current -= 1;
    return reply;
  }

  return { truth, loadError, actionError, clearActionError: () => setActionError(null), refresh, act };
}
