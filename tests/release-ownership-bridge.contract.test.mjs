// release-ownership-bridge.contract.test.mjs: a release deletes only screen-time's
// own rules (2026-12-09), end to end through the real Node bridge.
//
// REAL: the bridge's HTTP server, auth, route dispatch and the release handlers
// (/host/:mac/rules, /pause, /unpause, /unrules, GET /policies?mac=).
// STUBBED: the box at the FWMessage/transport boundary, as a policy store that
// behaves like the box's Policy.js on create (a string `tag` is dropped, a
// `timestamp` is added, `dnsmasq_only` defaults to false, unknown fields are kept),
// and ssh (recorded, never run).
// The same scenario as sanctum-rs tests/contract.rs
// releases_delete_only_screen_times_own_rules, so both bridges answer alike.
//
// Run: node --test tests/release-ownership-bridge.contract.test.mjs

import { test, after } from "node:test";
import assert from "node:assert/strict";
import { once } from "node:events";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const TOKEN = "release-ownership-test-token";
process.env.FIREWALLA_BRIDGE_TOKEN = TOKEN;
process.env.FIREWALLA_BRIDGE_PORT = "0";            // ephemeral — never the live :1984 bridge
process.env.FIREWALLA_BRIDGE_HOST = "127.0.0.1";    // ip-allow: loopback test server, never the LAN
process.env.FIREWALLA_LAN_IP = "127.0.0.1";         // ip-allow: pins discovery to loopback so nothing probes a real box
process.env.FIREWALLA_BOX_RETRY_DELAY_MS = "1";
process.env.FIREWALLA_BOX_RETRY_TRIES = "2";
process.env.SANCTUM_FW_UNSTAMPED_CUTOFF = "1000";   // unstamped rules made at t < 1000 are screen-time's
const LEDGER_DIR = mkdtempSync(join(tmpdir(), "fw-ledger-"));
const LEDGER = join(LEDGER_DIR, "reenabled-rules.json");
process.env.FIREWALLA_BRIDGE_LEDGER_PATH = LEDGER; // never under deployed/ or the live runtime directory

const bridge = (await import("../deployed/firewalla-bridge.js")).default;
await bridge._test.initSdkPromise;
for (const t of bridge._test.timers) clearInterval(t);

class FWMessage { constructor(mtype, data, target) { Object.assign(this, { mtype, data, target }); } }
class FWCmdMessage { constructor(item, value, target) { Object.assign(this, { item, value, target }); } }
class FWGetMessage { constructor(item, value) { Object.assign(this, { item, value }); } }
class FWInitMessage { constructor(target) { this.target = target; } }

const M = "02:00:00:00:00:01";
const OTHER = "02:00:00:00:00:09";
let store = [];
let nextPid = 500;
const sshCalls = [];
const setCalls = [];       // `set` messages (a device's host policy is one)
let disableFails = false;  // policy:disable answers as the box does on a bad id

function seed() {
  const dns = (pid, extra = {}) => ({ pid, type: "dns", target: `d${pid}.example`, action: "block", direction: "bidirection", dnsmasq_only: true, scope: [M], timestamp: 500, ...extra });
  // As the box stores a pause: it adds dnsmasq_only=false (all 38 live device blocks, 2026-12-09).
  const pause = (pid, extra = {}) => ({ pid, type: "mac", target: M, action: "block", direction: "bidirection", timestamp: 500, activatedTime: 500, dnsmasq_only: false, ...extra });
  store = [
    dns(601, { sanctum_owner: "screen-time", timestamp: 5000 }),     // stamped: ours
    dns(602),                                                         // legacy shape before the cutoff: ours
    dns(603, { timestamp: 5000 }),                                    // made by hand after the cutoff
    dns(604, { aid: "7", alarm_type: "ALARM_INTEL", reason: "intel" }), // made from an alarm
    dns(605, { scope: [M, OTHER] }),                                  // two devices
    pause(611, { sanctum_owner: "screen-time", timestamp: 5000 }),   // our pause
    pause(612),                                                       // our pre-stamp pause
    pause(613, { timestamp: 5000 }),                                  // a pause made by hand
  ];
  nextPid = 500;
  sshCalls.length = 0;
  setCalls.length = 0;
  disableFails = false;
  const ledger = bridge._test.reenabledLedger;
  for (const r of ledger.forMac(M, "")) ledger.forget(r.pid);
}

// The box's isEqualToPolicy, as far as the bridge's rules reach (the stamp is not compared).
const normScope = (s) => (Array.isArray(s) ? s.map((x) => String(x).toUpperCase()).sort().join(",") : "");
const sameRule = (a, b) => a.type === b.type
  && String(a.target).toUpperCase() === String(b.target).toUpperCase()
  && a.action === b.action && (a.direction || "") === (b.direction || "")
  && normScope(a.scope) === normScope(b.scope);

const FWGroupApiStub = {
  async sendMessageToBox(_group, msg) {
    if (msg instanceof FWInitMessage) return { model: "goldpro", mode: "router", tags: {}, networkProfiles: [], policyRules: [] };
    if (msg instanceof FWGetMessage) {
      if (msg.item === "policies") return { policies: store.map((p) => ({ ...p })) };
      return {};
    }
    if (msg instanceof FWCmdMessage) {
      const v = msg.value || {};
      if (msg.item === "policy:create") {
        if (v.target === "reenabled.example") return { pid: 4242, updated: true };
        // checkAndSave with the same rule stored DISABLED: the box enables that rule and
        // answers with it plus `updated: true` ("duplicated_and_updated", 2026-12-10).
        const twin = store.find((p) => String(p.disabled) === "1" && sameRule(p, v));
        if (twin) {
          twin.disabled = "0";
          return { ...twin, updated: true };
        }
        // No duplicate check (like the sanctum-rs mock): the seed holds same-shape rules
        // made at different times, and the box's "already exists" path has its own tests.
        // Policy.js: keep every field, drop a tag that is not a non-empty array, stamp the time.
        const p = { pid: nextPid++, ...v };
        if (Object.prototype.hasOwnProperty.call(p, "tag") && !(Array.isArray(p.tag) && p.tag.length)) delete p.tag;
        if (!p.timestamp) p.timestamp = Date.now() / 1000;
        if (!Object.prototype.hasOwnProperty.call(p, "dnsmasq_only")) p.dnsmasq_only = false;
        store.push(p);
        return { pid: p.pid };
      }
      if (msg.item === "policy:delete") {
        store = store.filter((p) => String(p.pid) !== String(v.policyID));
        return { ok: true };
      }
      if (msg.item === "policy:disable") {
        const p = store.find((x) => String(x.pid) === String(v.policyID));
        if (disableFails || !p) throw new Error("invalid policy");
        p.disabled = "1";
        return {};
      }
      if (msg.item === "policy:batch") {
        const ids = ((v.actions || {}).delete || []).map(String);
        store = store.filter((p) => !ids.includes(String(p.pid)));
        return { delete: ids.map(() => "ok") };
      }
      return { ok: true };
    }
    if (msg instanceof FWMessage) {
      setCalls.push(msg);
      return { ok: true };
    }
    throw new Error("transport stub: unknown message class");
  },
  async login() { return {}; },
};

global._fw = { FWGroupApi: FWGroupApiStub, fwGroup: null };
global._fwModels = { FWMessage, FWCmdMessage, FWGetMessage, FWInitMessage };
global._fwServices = {
  FeatureService: class { async enableFeature() { return {}; } async disableFeature() { return {}; } },
  HostService: class { async getAll() { return { hosts: [] }; } },
};
bridge._test.setSdkReady(true);
bridge._test.setFwGroup({ gid: "test-gid", localIp: "127.0.0.1" }); // ip-allow: stub group object, loopback
bridge._test.setSshExec(async (cmd) => { sshCalls.push(cmd); return ""; });

const server = bridge.server;
if (!server.listening) await once(server, "listening");
const BASE = `http://127.0.0.1:${server.address().port}`; // ip-allow: loopback ephemeral test server
after(() => {
  server.close();
  rmSync(LEDGER_DIR, { recursive: true, force: true });
  for (const t of bridge._test.timers) clearInterval(t);
  bridge._test.setSshExec(null);
});

async function req(method, path, body) {
  const headers = { connection: "close", authorization: `Bearer ${TOKEN}` };
  let payload;
  if (body !== undefined) { payload = JSON.stringify(body); headers["content-type"] = "application/json"; }
  const r = await fetch(BASE + path, { method, headers, body: payload });
  return { status: r.status, json: await r.json() };
}
const owned = async () => {
  const r = await req("GET", `/policies?mac=${encodeURIComponent(M)}`);
  assert.equal(r.status, 200);
  return Object.fromEntries(r.json.policies.map((p) => [p.pid, p.bridge_owned]));
};
const pids = () => store.map((p) => p.pid).sort((a, b) => a - b);

test("GET /policies?mac= says which rules a release would delete", async () => {
  seed();
  assert.deepEqual(await owned(), {
    601: true, 602: true, 603: false, 604: false, 605: false, 611: true, 612: true, 613: false,
  });
});

test("/unrules deletes screen-time's DNS blocks and names the ones it keeps", async () => {
  seed();
  const r = await req("POST", `/host/${M}/unrules`);
  assert.equal(r.status, 200);
  assert.equal(r.json.success, true);
  assert.equal(r.json.cleaned, 2);
  assert.deepEqual(r.json.removed.map((x) => x.pid).sort(), [601, 602]);
  assert.deepEqual(r.json.kept.map((k) => [k.pid, k.reason]), [
    [603, "unstamped, made after the cutoff"],
    [604, "unstamped, made from an alarm"],
    [605, "unstamped, scoped to several devices"],
  ]);
  assert.deepEqual(pids(), [603, 604, 605, 611, 612, 613]);
});

test("/host/:mac/rules stamps what it creates and reports a re-enabled rule", async () => {
  seed();
  const r = await req("POST", `/host/${M}/rules`, { services: ["new.example", "reenabled.example"] });
  assert.equal(r.status, 200);
  assert.equal(r.json.results[1].reenabled, true);
  assert.deepEqual(bridge._test.reenabledLedger.forMac(M, "dns:").map((x) => x.pid), [4242], "remembered for the release");
  const created = store.find((p) => p.target === "new.example");
  assert.equal(created.sanctum_owner, "screen-time");
  assert.equal((await owned())[created.pid], true);
});

test("/pause stamps the pause; /unpause removes only screen-time's rules", async () => {
  seed();
  const p = await req("POST", `/host/${M}/pause`);
  assert.equal(p.status, 200);
  const pause = store.find((x) => x.type === "mac" && x.pid >= 500 && x.pid < 600);
  assert.ok(pause, "the new pause is on the box");
  assert.equal(pause.sanctum_owner, "screen-time");
  assert.equal(Object.prototype.hasOwnProperty.call(pause, "tag"), false);

  const u = await req("POST", `/host/${M}/unpause`);
  assert.equal(u.status, 200);
  assert.equal(u.json.rulesRemoved, 3);                 // the new pause, 611 and 612
  assert.equal(u.json.dnsRulesRemoved, 2);              // 601 + 602
  assert.equal(u.json.blocked, true);                   // 613, made by hand, still holds the device
  assert.equal(u.json.verified, false);
  assert.equal(u.json.heldByKeptRule, true);
  assert.equal(u.json.success, true);
  assert.deepEqual(u.json.keptRules.map((k) => k.pid).sort(), [603, 604, 605, 613]);
  assert.deepEqual(pids(), [603, 604, 605, 613]);
});

test("cutoff 0: an unstamped rule is never released, a stamped one always is", async () => {
  seed();
  const prev = process.env.SANCTUM_FW_UNSTAMPED_CUTOFF;
  process.env.SANCTUM_FW_UNSTAMPED_CUTOFF = "0";
  try {
    const o = await owned();
    assert.equal(o[602], false);
    assert.equal(o[612], false);
    assert.equal(o[601], true);
    assert.equal(o[611], true);
  } finally {
    process.env.SANCTUM_FW_UNSTAMPED_CUTOFF = prev;
  }
});


// ── 2026-12-10: the residuals, the same scenarios as sanctum-rs tests/contract.rs ──────

test("/unpause leaves the device's host policy alone (no acl or family write)", async () => {
  seed();
  await req("POST", `/host/${M}/pause`);
  setCalls.length = 0;
  const u = await req("POST", `/host/${M}/unpause`);
  assert.equal(u.status, 200);
  assert.equal(u.json.aclResult.skipped, true);
  const onDevice = setCalls.filter((c) => c.data && c.data.item === "policy" && String(c.target).toUpperCase() === M);
  assert.deepEqual(onDevice, [], "nothing is written on the device");
});

test("a release switches back off what a curfew switched on, and only that", async () => {
  seed();
  // As the box stores a rule made in the app and then switched off.
  const off = (pid, target, ts) => ({ pid, type: "dns", target, action: "block", direction: "bidirection",
    dnsmasq_only: true, scope: [M], timestamp: ts, disabled: "1" });
  store = [
    off(701, "handmade-off.example", 5000),   // the operator's
    off(702, "legacy-off.example", 500),      // screen-time's pre-stamp shape
    off(704, "untouched-off.example", 5000),  // no curfew asks for it
    { pid: 703, type: "mac", target: M, action: "block", direction: "bidirection", timestamp: 5000, disabled: "1" },
  ];
  const s = (pid) => store.find((x) => x.pid === pid);

  // The curfew: the box switches 701, 702 and 703 on instead of making new rules.
  const r = await req("POST", `/host/${M}/rules`, { services: ["handmade-off.example", "legacy-off.example", "fresh.example"] });
  const byDomain = Object.fromEntries(r.json.results.map((x) => [x.domain, x]));
  assert.equal(byDomain["handmade-off.example"].reenabled, true);
  assert.equal(byDomain["handmade-off.example"].pid, 701);
  assert.equal(byDomain["legacy-off.example"].reenabled, true);
  assert.equal(byDomain["fresh.example"].reenabled, undefined);
  const p = await req("POST", `/host/${M}/pause`);
  assert.equal(p.json.blocked, true);
  assert.equal(p.json.ruleResult.pid, 703);
  assert.equal(p.json.ruleResult.updated, true);

  // Remembered on disk: the release may come after a restart.
  const saved = JSON.parse(readFileSync(LEDGER, "utf-8"));
  assert.deepEqual(Object.keys(saved.reenabled_rules).sort(), ["701", "702", "703"]);
  assert.equal(saved.reenabled_rules["703"].what, "pause");
  assert.equal(saved.reenabled_rules["701"].what, "dns:handmade-off.example");

  // GET /policies?mac= says what the release will do with each.
  const pols = (await req("GET", `/policies?mac=${encodeURIComponent(M)}`)).json.policies;
  const byPid = Object.fromEntries(pols.map((x) => [x.pid, x]));
  assert.equal(byPid[701].restores_disabled, true);
  assert.equal(byPid[701].bridge_owned, false);
  assert.equal(byPid[702].restores_disabled, undefined, "screen-time's own: deleted, not restored");
  assert.equal(byPid[702].bridge_owned, true);
  assert.equal(byPid[703].restores_disabled, true);
  assert.equal(byPid[704].restores_disabled, undefined);

  // /unrules: 701 back off; 702 and fresh.example (500) deleted; 704 untouched.
  const un = await req("POST", `/host/${M}/unrules`);
  assert.equal(un.json.success, true);
  assert.deepEqual(un.json.restoredDisabled.map((x) => [x.pid, x.action]).sort((a, b) => a[0] - b[0]),
    [[701, "disabled"], [702, "released"]]);
  assert.deepEqual(un.json.removed.map((x) => x.pid).sort((a, b) => a - b), [500, 702]);
  assert.equal(un.json.kept.some((k) => k.pid === 701), false, "restored, not reported as kept");
  assert.equal(un.json.kept.some((k) => k.pid === 704), true);
  assert.equal(s(701).disabled, "1", "off again, not deleted");
  assert.equal(s(702), undefined);
  assert.equal(s(704).disabled, "1");
  assert.equal(s(703).disabled, "0", "/unrules leaves the pause");

  // /unpause: 703 back off, so nothing holds the device.
  const u = await req("POST", `/host/${M}/unpause`);
  assert.equal(u.json.success, true);
  assert.equal(u.json.verified, true);
  assert.equal(u.json.heldByKeptRule, false);
  assert.equal(u.json.rulesRemoved, 0);
  assert.deepEqual(u.json.restoredDisabled, [{ pid: 703, what: "pause", action: "disabled" }]);
  assert.equal(s(703).disabled, "1");
  assert.equal(s(701).disabled, "1");

  // Nothing left to remember; a second release has nothing to restore.
  assert.deepEqual(JSON.parse(readFileSync(LEDGER, "utf-8")).reenabled_rules, {});
  const again = await req("POST", `/host/${M}/unpause`);
  assert.deepEqual(again.json.restoredDisabled, []);
});

test("an unpause that cannot switch the block back off fails, remembers it, and never SSH-cleans it", async () => {
  seed();
  store = [{ pid: 703, type: "mac", target: M, action: "block", direction: "bidirection", timestamp: 5000, disabled: "1" }];
  const p = await req("POST", `/host/${M}/pause`);
  assert.equal(p.json.ruleResult.updated, true);
  disableFails = true;
  sshCalls.length = 0;
  const u = await req("POST", `/host/${M}/unpause`);
  assert.equal(u.status, 200);
  assert.equal(u.json.success, false, "703 still blocks the device");
  assert.equal(u.json.blocked, true);
  assert.equal(u.json.heldByKeptRule, false, "703 is not a rule the release keeps");
  assert.equal(u.json.restoredDisabled[0].action, "error");
  assert.ok(u.json.cleanupErrors.some((e) => e.pid === 703 && e.restore === true));
  assert.equal(sshCalls.some((c) => c.includes("703")), false, "the operator's rule is never SSH-cleaned");
  assert.deepEqual(bridge._test.reenabledLedger.forMac(M, "pause").map((x) => x.pid), [703], "kept for the next release");
});

test("in production the ledger sits in KEY_DIR, the one folder the bridge's user owns at the satellite", () => {
  // At the satellite the bridge runs as `sanctum`; firewalla/ is dan's 0755 (a ledger there is
  // never written) and the rest of the tree is the fleet receiver's (a file `sanctum` writes there
  // stopped every apply 2026-11-27..12-09). KEY_DIR is sanctum's 0700 and holds topology.json.
  const src = readFileSync(new URL("../deployed/firewalla-bridge.js", import.meta.url), "utf8");
  assert.match(src, /const KEY_DIR = path\.join\(__dirname, "firewalla", "keys"\);/);
  assert.match(src, /process\.env\.FIREWALLA_BRIDGE_LEDGER_PATH\s*\|\|\s*path\.join\(KEY_DIR, "reenabled-rules\.json"\);/);
});
