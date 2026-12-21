// dns-floor-bridge.contract.test.mjs — contract tests for the seven dns-floor
// additive bridge routes (design §8, "Contracts at the Boundary").
//
// What is stubbed and what is real:
//   * REAL: the bridge's HTTP server, auth gate, route dispatch, boundary
//     validation, init-payload cache, and response shaping — the test drives
//     the real handler over real HTTP (node:http + fetch), not a re-implementation.
//   * STUBBED: the SDK at the FWMessage/transport boundary ONLY —
//     global._fwModels (recorder FWMessage/FWCmdMessage/FWGetMessage/
//     FWInitMessage classes) and global._fw.FWGroupApi.sendMessageToBox
//     (records every message that would cross to the box, returns canned
//     box responses). Route logic is never mocked (§8 sub-rule 3).
//
// Contract source (§8 sub-rule 2 — different author than the bridge code):
//   expected message shapes are the ones the design pinned from upstream
//   netbot.js setHandler target-prefix dispatch (lines 859–950):
//     FWMessage('set', {item:'policy', value}, target) with target
//     '0.0.0.0' = system | 'network:<uuid>' | 'tag:<uid>'   (ip-allow: netbot system-target token, not an endpoint)
//   and policy:create rides FWCmdMessage('policy:create', value, '0.0.0.0').
//   The raw-FWMessage quirk is part of the contract: mtype MUST be 'set'
//   (the SDK's FWSetMessage class sends mtype 'cmd' — never "fix" to it).
//
// DEVIATION (recorded): §8 wanted the init-cache parser fed the captured
// 484KB live payload as fixture. That artifact is not in this repo, so the
// fixture below is hand-built but pinned to the design's documented live
// baseline (runtimeFeatures doh:true / safe_search:false /
// bypass_prevention:false, tags 17='TV' 18='Quarantine', LAN br0 uuid).
//
// Doctrine guard (I-1): doh_block stays BLOCKED-UNCONFIRMED — this file
// asserts that NO bypass_prevention write path exists ('app' is rejected by
// the /policy/system allowlist) and never encodes one.
//
// Run: node --test tests/dns-floor-bridge.contract.test.mjs

import { test, after } from "node:test";
import assert from "node:assert/strict";
import { once } from "node:events";

// ─── Environment BEFORE the bridge module loads ─────────────────────────────
const TOKEN = "test-token-dns-floor-contract";
process.env.FIREWALLA_BRIDGE_TOKEN = TOKEN;
process.env.FIREWALLA_BRIDGE_PORT = "0";            // ephemeral — never the live :1984 bridge
// The bridge's ledger of switched-on rules (2026-12-10) goes to a temp file, never under
// deployed/ or the live runtime directory.
process.env.FIREWALLA_BRIDGE_LEDGER_PATH = (await import("node:path")).join(
  (await import("node:fs")).mkdtempSync((await import("node:path")).join((await import("node:os")).tmpdir(), "fw-ledger-")),
  "reenabled-rules.json");
process.env.FIREWALLA_BRIDGE_HOST = "127.0.0.1";    // ip-allow: loopback test server, never the LAN
process.env.FIREWALLA_LAN_IP = "127.0.0.1";         // ip-allow: pins discovery to loopback so no mDNS/TCP ever probes the real box
process.env.FIREWALLA_BOX_RETRY_DELAY_MS = "1";     // keep Initializing retries fast in this suite
process.env.FIREWALLA_BOX_RETRY_TRIES = "3";

const bridge = (await import("../deployed/firewalla-bridge.js")).default;
await bridge._test.initSdkPromise;                   // real initSDK fails fast (no SDK dir in worktree) — no box contact
for (const t of bridge._test.timers) clearInterval(t); // kill rediscovery/token-refresh timers before they can fire

// ─── SDK stub at the FWMessage/transport boundary ───────────────────────────
const LAN_UUID = "3584d77c-2844-4f42-aa4e-e2b4d4f6e9fe";
const ALLOWLIST = ["safeSearch", "family", "adblock", "doh", "unbound"];

class FWMessage {
  constructor(mtype, data, target) { this.mtype = mtype; this.data = data; this.target = target; }
}
class FWCmdMessage {
  constructor(item, value, target) { this.item = item; this.value = value; this.target = target; }
}
class FWGetMessage {
  constructor(item, value) { this.item = item; this.value = value; }
}
class FWInitMessage {
  constructor(target) { this.target = target; }
}

const sent = [];          // every message that crossed the transport boundary
const featureCalls = [];  // every FeatureService toggle that reached the SDK
const boxState = {
  dynamicFeatures: {},    // mutated by the FeatureService stub (simulates the box minting a dynamic flag)
  failInit: false,        // when true, FWInitMessage transport throws (verify path down)
  alreadyExists: false,   // when true, policy:create throws the box's duplicate error
  createErrors: [],       // queued errors for policy:create (shift per call)
};

const hostState = {
  queue: [],              // errors to throw from HostService.getAll, then succeed
  hosts: [{
    mac: "AA:BB:CC:DD:EE:FF",
    ipv4Addr: "192.0.2.10",
    name: "xbox",
    lastActive: Date.now() / 1000,
    policy: {},
  }],
};

// Pinned from the design's recorded 2026-06-10 live baseline (see DEVIATION note).
function makeInitPayload() {
  return {
    model: "goldpro",
    mode: "router",
    version: "1.982",
    branch: "release_6_0",
    runtimeFeatures: {
      doh: true,                  // box-own DoH upstream — NOT client DoH blocking (I-1)
      safe_search: false,
      bypass_prevention: false,
      family_protect: false,
      adblock: true,
      unbound: false,
    },
    runtimeDynamicFeatures: { ...boxState.dynamicFeatures },
    policy: { qos: { state: false } },
    tags: {
      17: { uid: "17", name: "TV" },
      18: { uid: "18", name: "Quarantine" },
    },
    networkProfiles: [{ uuid: LAN_UUID, intf: "br0" }],
    policyRules: [],
    dohConfig: { selectedServers: ["quad9", "cloudflare", "google", "opendns"] },
    safeSearchConfig: {},
  };
}

const FWGroupApiStub = {
  async sendMessageToBox(_group, msg) {
    sent.push(msg);
    if (msg instanceof FWInitMessage) {
      if (boxState.failInit) throw new Error("simulated init transport failure");
      return makeInitPayload();
    }
    if (msg instanceof FWGetMessage) {
      if (msg.item === "sysInfo") return { releaseInfo: { Model: "Gold Pro", Version: "1.982" } };
      if (msg.item === "policies") return { policies: [] };
      return {};
    }
    if (msg instanceof FWCmdMessage) {
      if (msg.item === "policy:create") {
        if (boxState.createErrors.length) {
          const e = boxState.createErrors.shift();
          throw e instanceof Error ? e : new Error(String(e));
        }
        if (boxState.alreadyExists) throw new Error("Policy already exists");
        return { pid: 4242 };
      }
      return { ok: true };
    }
    if (msg instanceof FWMessage) return { ok: true };
    throw new Error("transport stub: unknown message class");
  },
  async login() { return {}; },
};

class FeatureServiceStub {
  constructor(_group) {}
  async enableFeature(name) {
    featureCalls.push(["enable", name]);
    boxState.dynamicFeatures[name] = 1;
    return { ok: true };
  }
  async disableFeature(name) {
    featureCalls.push(["disable", name]);
    boxState.dynamicFeatures[name] = 0;
    return { ok: true };
  }
}

class HostServiceStub {
  constructor(_group) {}
  async getAll() {
    if (hostState.queue.length) {
      const e = hostState.queue.shift();
      throw e instanceof Error ? e : new Error(String(e));
    }
    return { hosts: hostState.hosts };
  }
}

global._fw = { FWGroupApi: FWGroupApiStub, fwGroup: null };
global._fwModels = { FWMessage, FWCmdMessage, FWGetMessage, FWInitMessage };
global._fwServices = { FeatureService: FeatureServiceStub, HostService: HostServiceStub };
bridge._test.setSdkReady(true);
bridge._test.setFwGroup({ gid: "test-gid", localIp: "127.0.0.1" }); // ip-allow: stub group object, loopback

const server = bridge.server;
if (!server.listening) await once(server, "listening");
const BASE = `http://127.0.0.1:${server.address().port}`; // ip-allow: loopback ephemeral test server

after(() => {
  server.close();
  for (const t of bridge._test.timers) clearInterval(t);
});

// ─── Helpers ────────────────────────────────────────────────────────────────
async function req(method, path, { body, rawBody, noAuth } = {}) {
  const headers = { connection: "close" }; // keep-alive sockets would wedge server.close()
  if (!noAuth) headers.authorization = `Bearer ${TOKEN}`;
  let payload;
  if (rawBody !== undefined) { payload = rawBody; headers["content-type"] = "application/json"; }
  else if (body !== undefined) { payload = JSON.stringify(body); headers["content-type"] = "application/json"; }
  const r = await fetch(BASE + path, { method, headers, body: payload });
  let json = null;
  try { json = await r.json(); } catch (_) { /* non-JSON body */ }
  return { status: r.status, json };
}
const initSends = () => sent.filter((m) => m instanceof FWInitMessage).length;
function resetStubs() {
  sent.length = 0;
  featureCalls.length = 0;
  boxState.failInit = false;
  boxState.alreadyExists = false;
  boxState.createErrors = [];
  boxState.dynamicFeatures = {};
  hostState.queue = [];
  bridge._test.invalidateInitCache();
  bridge._test.clearHostsCache();
}
async function warmCache() {
  const r = await req("GET", "/features");
  assert.equal(r.status, 200, "cache warm-up GET /features must succeed");
}

// ═════════════════════════════════════════════════════════════════════════════
// A. Bearer auth on every new route (only /health is exempt)
// ═════════════════════════════════════════════════════════════════════════════
test("auth: all seven new routes 401 without Bearer, zero SDK traffic", async () => {
  resetStubs();
  const routes = [
    ["GET", "/features"],
    ["GET", "/network-profiles"],
    ["GET", "/tags"],
    ["POST", "/policy/system"],
    ["POST", `/network/${LAN_UUID}/policy`],
    ["POST", "/tag/18/policy"],
    ["POST", "/rules"],
    ["POST", "/feature/safe_search/enable"],
    ["POST", "/feature/safe_search/disable"],
  ];
  for (const [method, path] of routes) {
    const r = await req(method, path, { noAuth: true, body: method === "POST" ? {} : undefined });
    assert.equal(r.status, 401, `${method} ${path} must 401 without auth`);
    assert.equal(r.json.error, "Unauthorized");
  }
  assert.equal(sent.length, 0, "no message may cross the transport for unauthenticated requests");
  assert.equal(featureCalls.length, 0);
});

// ═════════════════════════════════════════════════════════════════════════════
// B. FWMessage contract per write route (the exact shape netbot dispatches on)
// ═════════════════════════════════════════════════════════════════════════════
test("POST /policy/system emits FWMessage('set',{item:'policy',value},'0.0.0.0') verbatim", async () => {
  resetStubs();
  await warmCache();
  const baseline = sent.length;
  const r = await req("POST", "/policy/system", { body: { safeSearch: { state: true } } });
  assert.equal(r.status, 200);
  assert.deepEqual(r.json.policies.map((p) => p.key), ["safeSearch"]);
  assert.equal(r.json.target, "system");
  const writes = sent.slice(baseline).filter((m) => m instanceof FWMessage);
  assert.equal(writes.length, 1, "exactly one set message");
  const m = writes[0];
  assert.equal(m.mtype, "set", "raw-FWMessage contract: mtype 'set' (FWSetMessage's 'cmd' quirk is a violation)");
  assert.deepEqual(m.data, { item: "policy", value: { safeSearch: { state: true } } });
  assert.equal(m.target, "0.0.0.0"); // ip-allow: netbot system-policy target token, not an endpoint
});

test("POST /policy/system multi-key: one FWMessage per key, body order, values verbatim (no 1/0 coercion)", async () => {
  resetStubs();
  await warmCache();
  const baseline = sent.length;
  const r = await req("POST", "/policy/system", { body: { family: true, adblock: false } });
  assert.equal(r.status, 200);
  const writes = sent.slice(baseline).filter((m) => m instanceof FWMessage);
  assert.equal(writes.length, 2);
  assert.deepEqual(writes[0].data, { item: "policy", value: { family: true } });
  assert.deepEqual(writes[1].data, { item: "policy", value: { adblock: false } });
  for (const w of writes) {
    assert.equal(w.mtype, "set");
    assert.equal(w.target, "0.0.0.0"); // ip-allow: netbot system-policy target token
  }
});

test("POST /network/:uuid/policy targets 'network:<uuid>' (lowercased), membership-checked", async () => {
  resetStubs();
  await warmCache();
  const baseline = sent.length;
  // Uppercase on the wire — contract requires the lowercased target.
  const r = await req("POST", `/network/${LAN_UUID.toUpperCase()}/policy`, { body: { safeSearch: { state: false } } });
  assert.equal(r.status, 200);
  assert.equal(r.json.target, `network:${LAN_UUID}`);
  const writes = sent.slice(baseline).filter((m) => m instanceof FWMessage);
  assert.equal(writes.length, 1);
  assert.equal(writes[0].mtype, "set");
  assert.deepEqual(writes[0].data, { item: "policy", value: { safeSearch: { state: false } } });
  assert.equal(writes[0].target, `network:${LAN_UUID}`);
});

test("POST /tag/:uid/policy targets 'tag:<uid>'", async () => {
  resetStubs();
  await warmCache();
  const baseline = sent.length;
  const r = await req("POST", "/tag/18/policy", { body: { unbound: { state: false } } });
  assert.equal(r.status, 200);
  const writes = sent.slice(baseline).filter((m) => m instanceof FWMessage);
  assert.equal(writes.length, 1);
  assert.equal(writes[0].mtype, "set");
  assert.deepEqual(writes[0].data, { item: "policy", value: { unbound: { state: false } } });
  assert.equal(writes[0].target, "tag:18");
});

test("POST /rules emits FWCmdMessage('policy:create', …) with dnsmasq_only:true, no expire keys when non-expiring", async () => {
  resetStubs();
  await warmCache();
  const baseline = sent.length;
  const r = await req("POST", "/rules", { body: { type: "dns", target: "nonce-3f9a2c.com" } });
  assert.equal(r.status, 200);
  assert.equal(r.json.pid, 4242);
  assert.equal(r.json.existed, false);
  const cmds = sent.slice(baseline).filter((m) => m instanceof FWCmdMessage);
  assert.equal(cmds.length, 1);
  assert.equal(cmds[0].item, "policy:create");
  assert.equal(cmds[0].target, "0.0.0.0"); // ip-allow: sendCmd default system target token
  assert.deepEqual(cmds[0].value, {
    type: "dns",
    target: "nonce-3f9a2c.com",
    action: "block",
    direction: "bidirection",
    dnsmasq_only: true,
  });
});

test("POST /rules: lowercase MACs uppercased, tag refs preserved, expire epoch→duration + autoDeleteWhenExpires:'1'", async () => {
  resetStubs();
  await warmCache();
  const baseline = sent.length;
  const expireAt = Math.floor(Date.now() / 1000) + 3600;
  const r = await req("POST", "/rules", {
    body: {
      type: "category",
      target: "games",
      action: "allow",
      scope: ["aa:bb:cc:dd:ee:ff"],
      tag: [`intf:${LAN_UUID}`, "tag:18"],
      expire: expireAt,
    },
  });
  assert.equal(r.status, 200);
  assert.equal(r.json.expire, expireAt, "response echoes the caller's absolute epoch");
  const cmds = sent.slice(baseline).filter((m) => m instanceof FWCmdMessage);
  assert.equal(cmds.length, 1);
  const v = cmds[0].value;
  assert.equal(v.type, "category");
  assert.equal(v.target, "games");
  assert.equal(v.action, "allow");
  assert.equal(v.dnsmasq_only, true);
  assert.deepEqual(v.scope, ["AA:BB:CC:DD:EE:FF"], "mixed-case MAC accepted and canonicalized");
  assert.deepEqual(v.tag, [`intf:${LAN_UUID}`, "tag:18"]);
  // expire is a DURATION on the box (epoch would overflow the delete timer)
  assert.ok(Number.isInteger(v.expire), "expire must be an integer duration");
  assert.ok(v.expire > 3500 && v.expire <= 3600, `duration ≈3600s, got ${v.expire}`);
  assert.equal(v.autoDeleteWhenExpires, "1", "expiring rules must carry autoDeleteWhenExpires:'1'");
});

test("POST /rules: box 'Policy already exists' is idempotent success, never a 500", async () => {
  resetStubs();
  await warmCache();
  boxState.alreadyExists = true;
  const r = await req("POST", "/rules", { body: { type: "dns", target: "nonce-3f9a2c.com" } });
  assert.equal(r.status, 200);
  assert.equal(r.json.success, true);
  assert.equal(r.json.existed, true);
  assert.equal(r.json.pid, null, "no pid is minted for an idempotent duplicate");
});

// ═════════════════════════════════════════════════════════════════════════════
// C. Hardened POST /feature/:name/enable|disable — closed-loop verify
// ═════════════════════════════════════════════════════════════════════════════
test("POST /feature/family_protect/enable: SDK toggle + fresh init re-read; verified reflects OBSERVED state", async () => {
  resetStubs();
  await warmCache();
  const initBefore = initSends();
  const r = await req("POST", "/feature/family_protect/enable", { body: {} });
  assert.equal(r.status, 200);
  assert.deepEqual(featureCalls, [["enable", "family_protect"]], "exactly one SDK toggle");
  assert.equal(initSends(), initBefore + 1, "closed-loop verify must re-read init fresh");
  assert.equal(r.json.feature, "family_protect");
  assert.equal(r.json.action, "enabled");
  assert.equal(r.json.observed, true, "dynamic flag wins over static runtimeFeatures bool");
  assert.equal(r.json.verified, true);
  assert.equal(r.json.success, true, "success means VERIFIED, not just ACKed");
});

test("POST /feature/adblock/disable: closed-loop verify on the disable path", async () => {
  resetStubs();
  await warmCache();
  const r = await req("POST", "/feature/adblock/disable", { body: {} });
  assert.equal(r.status, 200);
  assert.deepEqual(featureCalls, [["disable", "adblock"]]);
  assert.equal(r.json.observed, false);
  assert.equal(r.json.verified, true);
  assert.equal(r.json.success, true);
});

test("feature verify honest-null: when the re-read fails, verified=null and success=false — never fabricated", async () => {
  resetStubs();
  await warmCache();          // name validation reads the warm cache
  boxState.failInit = true;   // verify re-read will fail at the transport
  const r = await req("POST", "/feature/adblock/enable", { body: {} });
  assert.equal(r.status, 200);
  assert.deepEqual(featureCalls, [["enable", "adblock"]], "the toggle itself did fire");
  assert.equal(r.json.observed, null);
  assert.equal(r.json.verified, null, "unverifiable is null, not true/false");
  assert.equal(r.json.success, false, "no verified read ⇒ no success claim");
});

test("feature typo 'safesearch' → 400 pre-SDK, and NO junk dynamic flag is minted", async () => {
  resetStubs();
  await warmCache();
  const baseline = sent.length;
  const r = await req("POST", "/feature/safesearch/enable", { body: {} });
  assert.equal(r.status, 400);
  assert.match(r.json.error, /Unknown feature/);
  assert.equal(featureCalls.length, 0, "typo must die before the SDK");
  assert.equal(sent.length, baseline, "no transport traffic for the rejected toggle");
  const fresh = await req("GET", "/features?fresh=1");
  assert.equal(fresh.status, 200);
  assert.ok(!Object.prototype.hasOwnProperty.call(fresh.json.dynamicFeatures, "safesearch"),
    "no junk dynamic flag after the rejected typo");
});

test("feature name failing the charset regex → 400 pre-SDK", async () => {
  resetStubs();
  await warmCache();
  const r = await req("POST", `/feature/${encodeURIComponent("safe search!")}/enable`, { body: {} });
  assert.equal(r.status, 400);
  assert.match(r.json.error, /Invalid feature name/);
  assert.equal(featureCalls.length, 0);
});

test("feature validation fails CLOSED: cache unavailable → 503, toggle never fires", async () => {
  resetStubs();
  boxState.failInit = true;   // cold cache + failing init ⇒ cannot validate the name
  const r = await req("POST", "/feature/safe_search/enable", { body: {} });
  assert.equal(r.status, 503);
  assert.match(r.json.error, /cannot validate feature name/);
  assert.equal(featureCalls.length, 0, "fail-closed: no write when the name can't be validated");
});

// ═════════════════════════════════════════════════════════════════════════════
// D. Read projections (GET /features, /tags, /network-profiles)
// ═════════════════════════════════════════════════════════════════════════════
test("GET /features serves {features, dynamicFeatures, systemPolicy} from the init cache (design baseline values)", async () => {
  resetStubs();
  const r = await req("GET", "/features");
  assert.equal(r.status, 200);
  assert.equal(r.json.features.doh, true);                 // box-own DoH upstream (I-1: NOT client DoH block)
  assert.equal(r.json.features.safe_search, false);
  assert.equal(r.json.features.bypass_prevention, false);  // doh_block stays BLOCKED-UNCONFIRMED
  assert.deepEqual(r.json.dynamicFeatures, {});
  assert.deepEqual(r.json.systemPolicy, { qos: { state: false } });
  assert.equal(r.json.fresh, false);
  assert.ok(!Number.isNaN(Date.parse(r.json.cachedAt)), "cachedAt is an ISO timestamp");
});

test("GET /tags resolves the tag registry (17='TV', 18='Quarantine')", async () => {
  resetStubs();
  const r = await req("GET", "/tags");
  assert.equal(r.status, 200);
  assert.equal(r.json.count, 2);
  assert.equal(r.json.tags["17"].name, "TV");
  assert.equal(r.json.tags["18"].name, "Quarantine");
});

test("GET /network-profiles projects profiles + extracted uuids[]", async () => {
  resetStubs();
  const r = await req("GET", "/network-profiles");
  assert.equal(r.status, 200);
  assert.equal(r.json.count, 1);
  assert.deepEqual(r.json.uuids, [LAN_UUID]);
  assert.equal(r.json.networkProfiles[0].intf, "br0");
});

test("GET /features with cold cache AND failing init → honest 503, never an empty 200", async () => {
  resetStubs();
  boxState.failInit = true;
  const r = await req("GET", "/features");
  assert.equal(r.status, 503);
  assert.match(r.json.error, /init payload unavailable/);
});

// ═════════════════════════════════════════════════════════════════════════════
// E. Cache semantics — 5-min TTL cache, ?fresh=1, invalidate-on-write
// ═════════════════════════════════════════════════════════════════════════════
test("cache: consecutive reads share one init; ?fresh=1 forces a re-init", async () => {
  resetStubs();
  await req("GET", "/features");
  const afterFirst = initSends();
  assert.equal(afterFirst, 1, "first read populates via exactly one init");
  await req("GET", "/features");
  await req("GET", "/tags");
  await req("GET", "/network-profiles");
  assert.equal(initSends(), afterFirst, "warm reads add zero init sends (484KB payload — never per-call)");
  const fresh = await req("GET", "/features?fresh=1");
  assert.equal(fresh.json.fresh, true);
  assert.equal(initSends(), afterFirst + 1, "?fresh=1 forces exactly one re-init");
});

test("cache: invalidated by POST /policy/system", async () => {
  resetStubs();
  await warmCache();
  await req("POST", "/policy/system", { body: { adblock: true } });
  const before = initSends();
  await req("GET", "/features");
  assert.equal(initSends(), before + 1, "policy write must invalidate the init cache");
});

test("cache: invalidated by POST /tag/:uid/policy", async () => {
  resetStubs();
  await warmCache();
  await req("POST", "/tag/17/policy", { body: { family: true } });
  const before = initSends();
  await req("GET", "/features");
  assert.equal(initSends(), before + 1);
});

test("cache: invalidated by POST /rules", async () => {
  resetStubs();
  await warmCache();
  await req("POST", "/rules", { body: { type: "dns", target: "nonce-77ab1e.com" } });
  const before = initSends();
  await req("GET", "/features");
  assert.equal(initSends(), before + 1);
});

test("cache: invalidated by the EXISTING POST /host/:mac/policy write path", async () => {
  resetStubs();
  await warmCache();
  const r = await req("POST", "/host/AA:BB:CC:DD:EE:FF/policy", { body: { family: true } });
  assert.equal(r.status, 200);
  const before = initSends();
  await req("GET", "/features");
  assert.equal(initSends(), before + 1, "host policy rides the init payload — must invalidate");
});

test("cache: invalidated by the EXISTING POST /system/qos write path", async () => {
  resetStubs();
  await warmCache();
  const r = await req("POST", "/system/qos", { body: { state: false } });
  assert.equal(r.status, 200);
  const before = initSends();
  await req("GET", "/features");
  assert.equal(initSends(), before + 1, "system qos write must invalidate the init cache");
});

test("cache: a rejected (400) write does NOT invalidate", async () => {
  resetStubs();
  await warmCache();
  const before = initSends();
  const r = await req("POST", "/policy/system", { body: { app: { bypass_prevention: { state: true } } } });
  assert.equal(r.status, 400);
  await req("GET", "/features");
  assert.equal(initSends(), before, "no re-init after a validation reject");
});

// ═════════════════════════════════════════════════════════════════════════════
// F. Hostile inputs (§8 sub-rule 4) — every row 400 BEFORE any SDK call
// ═════════════════════════════════════════════════════════════════════════════
test("/policy/system allowlist: app / dnsmasq / vpn / __proto__ all 400 pre-SDK (I-1: no bypass_prevention path)", async () => {
  resetStubs();
  await warmCache(); // warm so any send below would be a WRITE, not a cache read
  const baseline = sent.length;
  for (const rawBody of [
    JSON.stringify({ app: { bypass_prevention: { state: true } } }),
    JSON.stringify({ dnsmasq: { state: false } }),
    JSON.stringify({ vpn: true }),
    '{"__proto__": {"polluted": true}}', // raw: JSON.stringify would silently drop a literal __proto__ own-key
  ]) {
    const r = await req("POST", "/policy/system", { rawBody });
    assert.equal(r.status, 400, `must reject: ${rawBody}`);
    assert.deepEqual(r.json.allowed, ALLOWLIST, "the allowlist itself is part of the contract");
  }
  assert.equal(sent.length, baseline, "zero transport traffic for rejected keys");
});

test("/policy/system value rows: literal-%-and-space string, array, empty, non-object — all 400 pre-SDK", async () => {
  resetStubs();
  await warmCache();
  const baseline = sent.length;
  const rows = [
    { body: { safeSearch: "100% safe value" } },     // hostile: literal % + space as a value
    { body: { safeSearch: [true] } },                // array is not boolean|object
    { body: {} },                                    // no keys
    { rawBody: "[1,2]" },                            // array body
    { rawBody: '"just a string"' },                  // non-object body
  ];
  for (const row of rows) {
    const r = await req("POST", "/policy/system", row);
    assert.equal(r.status, 400, `must reject: ${JSON.stringify(row)}`);
  }
  assert.equal(sent.length, baseline);
});

test("/network/:uuid/policy hostile uuids: path traversal 400, unknown-but-valid-shape 400 — pre-SDK", async () => {
  resetStubs();
  await warmCache();
  const baseline = sent.length;
  const traversal = await req("POST", `/network/${encodeURIComponent("../../etc")}/policy`, { body: { family: true } });
  assert.equal(traversal.status, 400);
  assert.match(traversal.json.error, /Invalid network uuid/);
  const unknown = await req("POST", "/network/00000000-0000-4000-8000-000000000000/policy", { body: { family: true } });
  assert.equal(unknown.status, 400);
  assert.match(unknown.json.error, /Unknown network uuid/);
  assert.equal(sent.length, baseline, "membership check served from warm cache — zero sends, zero writes");
});

test("/tag/:uid/policy hostile uids: shell metacharacters and non-digits 400 pre-SDK", async () => {
  resetStubs();
  await warmCache();
  const baseline = sent.length;
  for (const uid of [encodeURIComponent("18; rm -rf /"), "abc", encodeURIComponent("18 OR 1=1"), "-1"]) {
    const r = await req("POST", `/tag/${uid}/policy`, { body: { family: true } });
    assert.equal(r.status, 400, `must reject uid: ${uid}`);
    assert.match(r.json.error, /Invalid tag uid/);
  }
  assert.equal(sent.length, baseline);
});

test("/rules hostile rows: bad type, %/space/non-ASCII targets, bad MACs, bad tag refs — all 400 pre-SDK", async () => {
  resetStubs();
  await warmCache();
  const baseline = sent.length;
  const rows = [
    { type: "qos", target: "whatever" },                                  // type outside dns|category
    { type: "dns", target: "50% rabais épicé.com" },                      // literal % + space + non-ASCII (the ugly row)
    { type: "dns", target: "" },                                          // empty target
    { type: "category", target: "porn; rm -rf /" },                       // shell metacharacters
    { type: "dns", target: "ok.com", action: "drop" },                    // action outside block|allow
    { type: "dns", target: "ok.com", scope: ["ZZ:ZZ:ZZ:ZZ:ZZ:ZZ"] },      // invalid MAC
    { type: "dns", target: "ok.com", scope: [] },                         // empty scope
    { type: "dns", target: "ok.com", scope: "AA:BB:CC:DD:EE:FF" },        // scope not an array
    { type: "dns", target: "ok.com", tag: ["intf:../../etc"] },           // traversal in intf ref
    { type: "dns", target: "ok.com", tag: ["tag:18; rm -rf /"] },         // metacharacters in tag ref
    { type: "dns", target: "ok.com", tag: [] },                           // empty tag array
  ];
  for (const body of rows) {
    const r = await req("POST", "/rules", { body });
    assert.equal(r.status, 400, `must reject: ${JSON.stringify(body)}`);
  }
  assert.equal(sent.length, baseline, "every hostile row died before the SDK");
});

// ═════════════════════════════════════════════════════════════════════════════
// H. GET /hosts stale-cache + Initializing retry (2026-08-20 page storm)
// ═════════════════════════════════════════════════════════════════════════════
const INIT_ERR = "Initializing Firewalla Device, please try later";

test("GET /hosts: one Initializing error retries and returns 200", async () => {
  resetStubs();
  hostState.queue = [new Error(INIT_ERR)];
  const r = await req("GET", "/hosts");
  assert.equal(r.status, 200);
  assert.equal(r.json.stale, undefined);
  assert.equal(r.json.count, 1);
  assert.equal(r.json.hosts[0].mac, "AA:BB:CC:DD:EE:FF");
});

test("GET /hosts: after retries fail, serve last-good inventory with stale:true", async () => {
  resetStubs();
  const warm = await req("GET", "/hosts");
  assert.equal(warm.status, 200);
  assert.equal(warm.json.stale, undefined);
  hostState.queue = [new Error(INIT_ERR), new Error(INIT_ERR), new Error(INIT_ERR)];
  const r = await req("GET", "/hosts");
  assert.equal(r.status, 200, "must not 500 when a last-good inventory exists");
  assert.equal(r.json.stale, true);
  assert.ok(r.json.stale_ms >= 0);
  assert.equal(r.json.count, 1);
  assert.equal(r.json.hosts[0].mac, "AA:BB:CC:DD:EE:FF");
});

test("GET /hosts: no cache and all retries fail → 500", async () => {
  resetStubs();
  hostState.queue = [new Error(INIT_ERR), new Error(INIT_ERR), new Error(INIT_ERR)];
  const r = await req("GET", "/hosts");
  assert.equal(r.status, 500);
  assert.match(r.json.error, /Initializing Firewalla Device/i);
});

test("POST /host/:mac/rules: Initializing on first domain retries then 200", async () => {
  resetStubs();
  boxState.createErrors = [new Error(INIT_ERR)];
  const r = await req("POST", "/host/AA:BB:CC:DD:EE:FF/rules", {
    body: { services: ["nonce-retry.example"], action: "block" },
  });
  assert.equal(r.status, 200);
  assert.equal(r.json.success, true);
  assert.equal(r.json.retryable_errors, 0);
});

test("POST /host/:mac/rules: Initializing after retries stays HTTP 200, success false", async () => {
  resetStubs();
  boxState.createErrors = [new Error(INIT_ERR), new Error(INIT_ERR), new Error(INIT_ERR)];
  const r = await req("POST", "/host/AA:BB:CC:DD:EE:FF/rules", {
    body: { services: ["nonce-fail.example"], action: "block" },
  });
  assert.equal(r.status, 200, "must not 500 — that opened the enforcement breaker every 22:30");
  assert.equal(r.json.success, false);
  assert.equal(r.json.retryable_errors, 1);
  assert.equal(r.json.results[0].retryable, true);
});
