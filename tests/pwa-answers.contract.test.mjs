/*
 * The older phone page (pwa/): what it says when a device did not obey, and how a
 * new version of it arrives.
 *
 * More time, homework mode and a used credit count at once. They answer 200 with
 * `failures`, and the engine asks the late device again. The page must not ask for a
 * second tap then: on «Mode devoirs» it would end the homework that has just begun.
 *
 * Run: node --test tests/pwa-answers.contract.test.mjs
 */
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const read = (name) => readFileSync(new URL(`../pwa/${name}`, import.meta.url), "utf8");
const page = read("index.html");

function between(start, end) {
  const from = page.indexOf(start);
  const to = page.indexOf(end, from);
  assert.ok(from >= 0 && to > from, `not in the page: ${start} ... ${end}`);
  return page.slice(from, to);
}

/** The page's own functions, with an engine whose console is late. */
function open(answerTo) {
  const sent = [];
  const toasts = [];
  const context = vm.createContext({
    window: {},
    state: { screens: [] },
    haptic() {},
    render() {},
    poll() {},
    showToast: (text) => toasts.push(text),
    authedFetch: async (url, { body } = {}) => {
      if (body) sent.push([url, JSON.parse(body)]);
      const { status = 200, reply } = answerTo(url, body ? JSON.parse(body) : null);
      return { ok: status < 400, status, json: async () => reply };
    },
  });
  vm.runInContext(between("async function fetchJSON", "// --- Clock ---"), context);
  vm.runInContext(between("window.handleOverride", "window.handleGrantCredit"), context);
  return { window: context.window, sent, toasts };
}

const LATE = [{ target: "shared", mac: "02:00:00:00:00:04", name: "Console", error: "block_failed" }];

test("homework with a late device has begun, and the page asks for no second tap", async () => {
  let runs = false;
  const { window, sent, toasts } = open((_url, body) => {
    if (body === null) return { reply: { jordan: { active: runs } } };
    runs = body.action === "start";
    return { reply: { status: runs ? "started" : "stopped", failures: LATE } };
  });
  await window.handleHomework();
  assert.deepEqual(sent.map(([, body]) => body.action), ["start"]);
  assert.equal(toasts.at(-1), "C'est fait, mais 1 appareil(s) en retard. Le système redemande.");
});

test("more time with a late device counts too", async () => {
  const { window, toasts } = open(() => ({ reply: { status: "ok", failures: LATE } }));
  await window.handleExtend("jordan");
  assert.doesNotMatch(toasts.at(-1), /réessayez/);
});

test("a block that a device refused asks for a new try", async () => {
  const { window, toasts } = open(() => ({ status: 502, reply: { status: "blocked_partial", failures: LATE } }));
  await window.handleBedtimeNow();
  assert.equal(toasts.at(-1), "1 appareil(s) n'ont pas obéi — réessayez");
});

test("the service worker takes the page from the network, and from the cache without one", async () => {
  const listeners = {};
  const context = vm.createContext({
    self: { addEventListener: (name, listener) => (listeners[name] = listener) },
    caches: { match: async () => "the page of last month" },
    fetch: async () => "the new page",
  });
  vm.runInContext(read("sw.js"), context);
  const ask = async () => {
    let answer;
    listeners.fetch({ request: { url: "https://home.example/pwa/" }, respondWith: (given) => (answer = given) });
    return answer;
  };
  assert.equal(await ask(), "the new page");
  context.fetch = async () => {
    throw new TypeError("Failed to fetch");
  };
  assert.equal(await ask(), "the page of last month");
});
