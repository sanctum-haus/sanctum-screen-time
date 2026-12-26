/*
 * useTruth: what a screen shows is the engine's newest answer.
 */

import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from './api';
import { dismissLostRefusal, POLL_MS, useLostRefusal, useTruth } from './truth';

/** Answers that the test gives by hand, in any order. */
interface Pending {
  resolve: (value: string) => void;
  reject: (err: unknown) => void;
}
let asked: Pending[];
const load = () => new Promise<string>((resolve, reject) => asked.push({ resolve, reject }));

const REFUSED = new ApiError('server', 'no');

let visibility: DocumentVisibilityState;

beforeEach(() => {
  asked = [];
  visibility = 'visible';
  vi.useFakeTimers();
  vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility);
});

afterEach(() => {
  cleanup();
  dismissLostRefusal();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const settle = (change: () => void) =>
  act(async () => {
    change();
    await Promise.resolve();
  });
const comeToTheFront = () => settle(() => document.dispatchEvent(new Event('visibilitychange')));
const wait = (ms: number) => settle(() => vi.advanceTimersByTime(ms));

async function opened() {
  const { result, unmount } = renderHook(() => useTruth(load));
  await settle(() => asked[0]!.resolve('first'));
  expect(result.current.truth).toBe('first');
  return { result, unmount };
}

describe('when it asks', () => {
  it('at the start, every 15 seconds, and not after the screen is gone', async () => {
    const { result, unmount } = await opened();
    await wait(POLL_MS);
    expect(asked).toHaveLength(2);
    await settle(() => asked[1]!.resolve('second'));
    expect(result.current.truth).toBe('second');

    unmount();
    await wait(POLL_MS * 3);
    expect(asked).toHaveLength(2);
  });

  it('not in the back, and at once when it comes to the front', async () => {
    await opened();
    visibility = 'hidden';
    await wait(POLL_MS * 3);
    await comeToTheFront();
    expect(asked).toHaveLength(1);

    visibility = 'visible';
    await comeToTheFront();
    expect(asked).toHaveLength(2);
  });

  it('without the poll: at the start, and when it comes to the front', async () => {
    renderHook(() => useTruth(load, { poll: false }));
    await wait(POLL_MS * 3);
    expect(asked).toHaveLength(1);
    await comeToTheFront();
    expect(asked).toHaveLength(2);
  });
});

describe('what it shows', () => {
  it('drops an answer that a newer one has overtaken', async () => {
    const { result } = await opened();
    await wait(POLL_MS);
    await wait(POLL_MS);
    await settle(() => asked[2]!.resolve('newest'));
    await settle(() => asked[1]!.resolve('late'));
    expect(result.current.truth).toBe('newest');
  });

  it('drops a failure that a newer answer has overtaken', async () => {
    const { result } = await opened();
    await wait(POLL_MS);
    await wait(POLL_MS);
    await settle(() => asked[2]!.resolve('newest'));
    await settle(() => asked[1]!.reject(REFUSED));
    expect(result.current.loadError).toBeNull();
  });

  it('shows what comes later than the next poll, an answer and a failure', async () => {
    const { result } = await opened();
    await wait(POLL_MS);
    await wait(POLL_MS);
    await settle(() => asked[1]!.resolve('slow'));
    expect(result.current.truth).toBe('slow');

    await wait(POLL_MS);
    await settle(() => asked[2]!.reject(REFUSED));
    expect(result.current).toMatchObject({ truth: 'slow', loadError: REFUSED });
  });

  it('keeps the last truth after a failed fetch, and says that it failed', async () => {
    const { result } = await opened();
    await wait(POLL_MS);
    await settle(() => asked[1]!.reject(REFUSED));
    expect(result.current).toMatchObject({ truth: 'first', loadError: REFUSED });

    await wait(POLL_MS);
    await settle(() => asked[2]!.resolve('again'));
    expect(result.current).toMatchObject({ truth: 'again', loadError: null });
  });
});

/** Starts an action that the test answers by hand. */
async function tap(result: { current: ReturnType<typeof useTruth<string>> }) {
  let reply!: Pending;
  const call = () => new Promise<string>((resolve, reject) => (reply = { resolve, reject }));
  let answered: Promise<string | null> | undefined;
  await settle(() => {
    answered = result.current.act(call, (truth) => `${truth}, expected`);
  });
  return { reply, answered: answered! };
}

describe('an action', () => {
  it('shows the expected result, then the truth, and returns the reply', async () => {
    const { result } = await opened();
    const { reply, answered } = await tap(result);
    expect(result.current.truth).toBe('first, expected');

    await settle(() => reply.resolve('yes'));
    await settle(() => asked[1]!.resolve('after'));
    expect(result.current).toMatchObject({ truth: 'after', actionError: null });
    expect(await answered).toBe('yes');
  });

  it('takes the expected result back after a refusal, says why, and asks again', async () => {
    const { result } = await opened();
    const { reply, answered } = await tap(result);
    await settle(() => reply.reject(REFUSED));
    expect(result.current).toMatchObject({ truth: 'first', actionError: REFUSED });

    // Some devices can have obeyed, so the truth is fetched after a refusal too.
    await settle(() => asked[1]!.resolve('partly changed'));
    expect(result.current).toMatchObject({ truth: 'partly changed', actionError: REFUSED });
    expect(await answered).toBeNull();

    await settle(() => result.current.clearActionError());
    expect(result.current.actionError).toBeNull();
    await wait(POLL_MS);
    expect(asked).toHaveLength(3); // the poll runs again
  });

  it('that counts for all but a late device keeps its result, names the device, and returns the reply', async () => {
    const { result } = await opened();
    const { reply, answered } = await tap(result);
    const late = new ApiError('partial', 'one is late', { status: 200, body: 'yes, but' });
    await settle(() => reply.reject(late));
    expect(result.current).toMatchObject({ truth: 'first, expected', actionError: late });
    await settle(() => asked[1]!.resolve('after'));
    expect(result.current).toMatchObject({ truth: 'after', actionError: late });
    expect(await answered).toBe('yes, but');
  });

  it.each([207, 502])('that some devices refused (%i) is a refusal', async (status) => {
    const { result } = await opened();
    const { reply, answered } = await tap(result);
    await settle(() => reply.reject(new ApiError('partial', 'no', { status, body: 'partly' })));
    expect(result.current.truth).toBe('first');
    await settle(() => asked[1]!.resolve('partly changed'));
    expect(await answered).toBeNull();
  });

  it('that gets no answer does not leave an old view on the screen', async () => {
    const { result } = await opened();
    const { reply } = await tap(result);
    await wait(POLL_MS * 2);
    expect(asked).toHaveLength(1);
    await wait(POLL_MS);
    expect(asked).toHaveLength(2);
    await settle(() => asked[1]!.resolve('newer'));
    expect(result.current.truth).toBe('newer');

    // Its refusal comes at last. It does not bring the old view back.
    await settle(() => reply.reject(REFUSED));
    expect(result.current).toMatchObject({ truth: 'newer', actionError: REFUSED });
  });

  it('that is refused after a look has failed takes its expected result back too', async () => {
    const { result } = await opened();
    const { reply } = await tap(result);
    await wait(POLL_MS * 3);
    await settle(() => asked[1]!.reject(REFUSED));
    expect(result.current.truth).toBe('first, expected');
    await settle(() => reply.reject(REFUSED));
    expect(result.current.truth).toBe('first');
  });

  it('is not undone by a fetch that started before it, and no poll runs meanwhile', async () => {
    const { result } = await opened();
    await wait(POLL_MS);
    const { reply } = await tap(result);
    await settle(() => asked[1]!.resolve('from before'));
    await wait(POLL_MS * 2);
    expect(asked).toHaveLength(2);
    expect(result.current.truth).toBe('first, expected');

    await settle(() => reply.resolve('yes'));
    await settle(() => asked[2]!.resolve('after'));
    await wait(POLL_MS);
    expect(asked).toHaveLength(4); // the poll runs again
  });

  it('drops the old refusal when the next action starts', async () => {
    const { result } = await opened();
    const first = await tap(result);
    await settle(() => first.reply.reject(REFUSED));
    await settle(() => asked[1]!.resolve('same'));
    await tap(result);
    expect(result.current.actionError).toBeNull();
  });
});

describe('a refusal that comes after the parent left the screen', () => {
  it('is kept for the next screens, until the parent closes it', async () => {
    const lost = renderHook(() => useLostRefusal());
    const { result, unmount } = await opened();
    const { reply } = await tap(result);
    unmount();
    expect(lost.result.current).toBeNull();
    await settle(() => reply.reject(REFUSED));
    expect(lost.result.current?.error).toBe(REFUSED);
    expect(asked).toHaveLength(1); // nobody looks at the old screen any more

    const next = renderHook(() => useTruth(load));
    await settle(() => asked[1]!.resolve('first'));
    expect(lost.result.current?.error).toBe(REFUSED);
    await tap(next.result);
    expect(lost.result.current?.error).toBe(REFUSED);
    await settle(dismissLostRefusal);
    expect(lost.result.current).toBeNull();
  });

  it('is not kept twice: a screen that is still there shows it itself', async () => {
    const lost = renderHook(() => useLostRefusal());
    const { result } = renderHook(() => useTruth(load), { reactStrictMode: true });
    await settle(() => asked.forEach((pending) => pending.resolve('first')));
    const { reply } = await tap(result);
    await settle(() => reply.reject(REFUSED));
    expect(result.current.actionError).toBe(REFUSED);
    expect(lost.result.current).toBeNull();
  });
});
