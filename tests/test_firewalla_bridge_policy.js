"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");

const {
  OWNER_FIELD,
  OWNER_SCREEN_TIME,
  UNSTAMPED_CUTOFF_DEFAULT,
  unstampedCutoff,
  dnsBlockOwnership,
  pauseRuleOwnership,
  selectDnsBlockRelease,
  bridgeOwned,
  batchDeletePolicyIds,
  expireEpochToDuration,
  cleanupScreenTimePauseRules,
  listScreenTimePauseRulePids,
  listWinddownQosPids,
  normalizePid,
  isAlreadyExistsError,
  policyList,
  blockedMacSet,
  validateTagName,
  parseTagUids,
  mergeHostTags,
  isDisabled,
  reenabledRuleUnchanged,
  createReenabledLedger,
  restoreReenabled,
} = require("../deployed/firewalla-bridge-policy.js");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

test("normalizePid accepts positive integers and digit strings", () => {
  assert.equal(normalizePid(42), 42);
  assert.equal(normalizePid("17"), 17);
  assert.equal(normalizePid("0009"), 9);
});

test("normalizePid rejects empty and malformed values", () => {
  assert.equal(normalizePid(null), null);
  assert.equal(normalizePid(""), null);
  assert.equal(normalizePid("abc"), null);
  assert.equal(normalizePid(0), null);
});

// ── release ownership (2026-12-09): the same rule as the hub's bridge ─────────
// Records are shaped as the box stores them: Policy.js drops a string `tag` and adds
// `timestamp`, so the old fixtures (tag: "screen-time-pause", no timestamp) never
// existed on a box.

const M = "3C:8C:F8:00:0A:10";
const BEFORE = "1790000000.25";   // 2026-09-21: before the cutoff
const AFTER = 1797500000;         // 2026-12-17 04:33 EST: after it
// As the box stores a pause (a live one, 2026-12-09): it adds dnsmasq_only=false,
// activatedTime and hit statistics.
const pauseLegacy = (pid, extra = {}) => ({ type: "mac", target: M, action: "block", direction: "bidirection", pid, timestamp: BEFORE, activatedTime: BEFORE, lastActivatedTime: BEFORE, dnsmasq_only: false, hitCount: "3", lastHitTs: "1", lastHitFlow: "{}", trust: "true", upnp: "false", ...extra });
const pauseStamped = (pid, extra = {}) => ({ ...pauseLegacy(pid), sanctum_owner: "screen-time", timestamp: AFTER, ...extra });
const dnsLegacy = (pid, extra = {}) => ({ type: "dns", target: "youtube.com", action: "block", direction: "bidirection", dnsmasq_only: true, scope: [M], pid, timestamp: BEFORE, lastActivatedTime: BEFORE, expire: "3600", autoDeleteWhenExpires: "1", trust: true, upnp: false, ...extra });
const dnsStamped = (pid, extra = {}) => ({ ...dnsLegacy(pid), sanctum_owner: "screen-time", timestamp: AFTER, ...extra });

test("listScreenTimePauseRulePids deletes only screen-time's pauses", () => {
  const result = listScreenTimePauseRulePids(
    [
      pauseStamped("12"),
      pauseLegacy(13),
      { type: "mac", target: M, action: "allow", pid: 14, timestamp: BEFORE },
      dnsLegacy(15),
      pauseLegacy(16, { timestamp: AFTER }),                 // made by hand after the cutoff
      pauseStamped(""),
      pauseLegacy(17, { aid: "7", alarm_type: "ALARM_VIDEO" }), // made from an alarm
    ],
    M
  );
  assert.deepEqual(result.deletions, [12, 13]);
  assert.deepEqual(result.skipped, [{ pid: "", target: M }]);
  assert.deepEqual(result.kept, [
    { pid: 16, target: M, reason: "unstamped, made after the cutoff" },
    { pid: 17, target: M, reason: "unstamped, made from an alarm" },
  ]);
});

test("cleanupScreenTimePauseRules keeps deleting valid policies past malformed ones", async () => {
  const deleted = [];
  const result = await cleanupScreenTimePauseRules({
    mac: M,
    policies: [pauseStamped(""), pauseStamped("21"), pauseLegacy(22), pauseLegacy(23, { timestamp: AFTER })],
    // The box's netbot.js reads value.policyID (string) — sending {pid} was
    // the 2026-06-07 "invalid policy" bug. Assert the REAL consumer contract.
    sendCmd: async (_item, value) => {
      deleted.push(value.policyID);
    },
  });
  assert.deepEqual(deleted, ["21", "22"]);
  assert.equal(result.cleaned, 2);
  assert.equal(result.success, false);
  assert.deepEqual(result.skipped, [{ pid: "", target: M }]);
  assert.deepEqual(result.kept, [{ pid: 23, target: M, reason: "unstamped, made after the cutoff" }]);
  assert.deepEqual(result.errors, []);
});

test("dnsBlockOwnership: who made a DNS block on this device", () => {
  const c = UNSTAMPED_CUTOFF_DEFAULT;
  const own = (p) => { const o = dnsBlockOwnership(p, M, c); return o && (o.owned ? o.kind : o.reason); };
  assert.equal(own(dnsStamped(1)), "stamped");
  assert.equal(own(dnsLegacy(2)), "legacy");
  assert.equal(own(dnsLegacy(3, { scope: [M.toLowerCase()] })), "legacy");
  assert.equal(own(dnsLegacy(4, { timestamp: AFTER })), "unstamped, made after the cutoff");
  assert.equal(own(dnsLegacy(5, { aid: "77", alarm_type: "ALARM_INTEL", reason: "intel" })), "unstamped, made from an alarm");
  assert.equal(own(dnsLegacy(6, { notes: "homework" })), "unstamped, carries notes");
  assert.equal(own(dnsLegacy(7, { purpose: "family" })), "unstamped, carries a purpose");
  assert.equal(own(dnsLegacy(8, { tag: ["tag:1"] })), "unstamped, scoped to a group or network");
  assert.equal(own(dnsLegacy(9, { cronTime: "0 21 * * *" })), "unstamped, has a field the bridge never sends");
  assert.equal(own(dnsLegacy(10, { scope: [M, "02:00:00:00:00:09"] })), "unstamped, scoped to several devices");
  assert.equal(own(dnsLegacy(11, { dnsmasq_only: false })), "unstamped, not a DNS-only block");
  assert.equal(own(dnsLegacy(12, { direction: "outbound" })), "unstamped, direction is not the bridge's");
  assert.equal(own(dnsLegacy(13, { timestamp: "" })), "unstamped, no creation time");
  assert.equal(own(dnsStamped(14, { sanctum_owner: "someone-else" })), "stamped by another owner");
  assert.equal(own(dnsStamped(15, { scope: [M, "02:00:00:00:00:09"] })), "stamped, but its scope was widened by hand");
  assert.equal(own(dnsStamped(16, { tag: ["tag:1"] })), "stamped, but a group was added by hand");
  // not a candidate at all
  assert.equal(dnsBlockOwnership(dnsLegacy(17, { action: "allow" }), M, c), null);
  assert.equal(dnsBlockOwnership(dnsLegacy(18, { scope: ["02:00:00:00:00:09"] }), M, c), null);
  assert.equal(dnsBlockOwnership(pauseLegacy(19), M, c), null);
});

test("a live pause (box default dnsmasq_only=false) is screen-time's; a DNS-only device block is not", () => {
  const c = UNSTAMPED_CUTOFF_DEFAULT;
  assert.equal(pauseRuleOwnership(pauseLegacy(1), M, c).kind, "legacy");
  const { dnsmasq_only: _drop, ...older } = pauseLegacy(2);
  assert.equal(pauseRuleOwnership(older, M, c).kind, "legacy");
  assert.equal(pauseRuleOwnership(pauseLegacy(3, { dnsmasq_only: "true" }), M, c).reason, "unstamped, a DNS-only device block");
});

test("cutoff 0 never releases an unstamped rule; the stamp always does", () => {
  assert.equal(dnsBlockOwnership(dnsLegacy(1), M, 0).owned, false);
  assert.equal(pauseRuleOwnership(pauseLegacy(2), M, 0).owned, false);
  assert.equal(dnsBlockOwnership(dnsStamped(3), M, 0).owned, true);
  assert.equal(pauseRuleOwnership(pauseStamped(4), M, 0).owned, true);
  assert.equal(pauseRuleOwnership(pauseStamped(5, { scope: [M] }), M, 0).reason, "stamped, but changed by hand");
});

test("selectDnsBlockRelease names what it keeps and why", () => {
  const sel = selectDnsBlockRelease(
    [dnsStamped(601), dnsLegacy("602"), dnsLegacy(603, { timestamp: AFTER }), dnsLegacy(604, { aid: "1" }), pauseLegacy(605)],
    M,
    UNSTAMPED_CUTOFF_DEFAULT
  );
  assert.deepEqual(sel.delete, [{ pid: 601, target: "youtube.com" }, { pid: 602, target: "youtube.com" }]);
  assert.deepEqual(sel.kept.map((k) => [k.pid, k.reason]), [
    [603, "unstamped, made after the cutoff"],
    [604, "unstamped, made from an alarm"],
  ]);
  assert.deepEqual(sel.skipped, []);
});

test("bridgeOwned answers only for rules a release looks at", () => {
  const c = UNSTAMPED_CUTOFF_DEFAULT;
  assert.equal(bridgeOwned(dnsStamped(1), M, c), true);
  assert.equal(bridgeOwned(pauseLegacy(2), M, c), true);
  assert.equal(bridgeOwned(dnsLegacy(3, { timestamp: AFTER }), M, c), false);
  assert.equal(bridgeOwned({ type: "category", target: "porn", action: "block", scope: [M], pid: 4 }, M, c), null);
  assert.equal(bridgeOwned({ type: "mac", target: M, action: "allow", pid: 5 }, M, c), null);
});

test("unstampedCutoff reads SANCTUM_FW_UNSTAMPED_CUTOFF, else the default", () => {
  assert.equal(unstampedCutoff({}), UNSTAMPED_CUTOFF_DEFAULT);
  assert.equal(unstampedCutoff({ SANCTUM_FW_UNSTAMPED_CUTOFF: "0" }), 0);
  assert.equal(unstampedCutoff({ SANCTUM_FW_UNSTAMPED_CUTOFF: " 1234 " }), 1234);
  assert.equal(unstampedCutoff({ SANCTUM_FW_UNSTAMPED_CUTOFF: "-1" }), UNSTAMPED_CUTOFF_DEFAULT);
  assert.equal(unstampedCutoff({ SANCTUM_FW_UNSTAMPED_CUTOFF: "soon" }), UNSTAMPED_CUTOFF_DEFAULT);
});

test("same stamp and cutoff as the hub's bridge (sanctum-rs policy.rs)", (t) => {
  const fs = require("node:fs");
  const os = require("node:os");
  const path = require("node:path");
  const src = path.join(os.homedir(), "Projects/sanctum-rs/services/sanctum-firewalla/src/policy.rs");
  if (!fs.existsSync(src) || !fs.readFileSync(src, "utf8").includes("UNSTAMPED_CUTOFF_DEFAULT")) {
    t.skip("the hub bridge source with the stamp is not on this machine");
    return;
  }
  const text = fs.readFileSync(src, "utf8");
  assert.ok(text.includes(`pub const OWNER_FIELD: &str = "${OWNER_FIELD}";`));
  assert.ok(text.includes(`pub const OWNER_SCREEN_TIME: &str = "${OWNER_SCREEN_TIME}";`));
  const rustCutoff = String(UNSTAMPED_CUTOFF_DEFAULT).replace(/\B(?=(\d{3})+(?!\d))/g, "_");
  assert.ok(text.includes(`pub const UNSTAMPED_CUTOFF_DEFAULT: i64 = ${rustCutoff};`));
});

// ── policy:create idempotency (2026-06-09 storm: "Policy already exists" was
//    treated as a hard failure → dead-SSH fallback noise / 500'd /rules) ─────

test("isAlreadyExistsError matches the box's create-conflict in its real shapes", () => {
  assert.equal(isAlreadyExistsError(new Error("Policy already exists")), true);
  assert.equal(isAlreadyExistsError(new Error("policy already exists")), true);
  assert.equal(isAlreadyExistsError(new Error("Error: Policy already exists (pid 2862)")), true);
});

test("isAlreadyExistsError rejects everything else (fail toward real-error handling)", () => {
  assert.equal(isAlreadyExistsError(new Error("Unknow target")), false);
  assert.equal(isAlreadyExistsError(new Error("timeout")), false);
  assert.equal(isAlreadyExistsError(null), false);
  assert.equal(isAlreadyExistsError(undefined), false);
  assert.equal(isAlreadyExistsError({}), false);
});

// ── blocked derivation must be host-presence-independent (sleeping devices
//    drop out of the box inventory while their mac-block stays active) ───────

test("policyList unwraps both raw-array and envelope shapes", () => {
  const arr = [{ pid: 1 }];
  assert.deepEqual(policyList(arr), arr);
  assert.deepEqual(policyList({ policies: arr }), arr);
  assert.deepEqual(policyList(null), []);
  assert.deepEqual(policyList({}), []);
});

// ── bedtime wind-down: tagged per-device QoS throttle cleanup ────────────────

test("listWinddownQosPids matches only our tagged qos rules for the MAC", () => {
  const result = listWinddownQosPids(
    [
      // ours, this MAC → matched (app_name is the marker that PERSISTS on
      // the box — Policy.js deletes non-array `tag` fields)
      { type: "mac", target: "3C:8C:F8:00:0A:10", action: "qos", app_name: "screen-time-winddown", pid: "31" },
      // ours, other MAC → not this device's
      { type: "mac", target: "AA:BB:CC:DD:EE:99", action: "qos", app_name: "screen-time-winddown", pid: "32" },
      // PARENT-made qos rule on the same MAC — must never be cleaned by us
      { type: "mac", target: "3C:8C:F8:00:0A:10", action: "qos", rateLimit: 5, pid: "33" },
      // our pause rule (different feature) → untouched by unthrottle
      { type: "mac", target: "3C:8C:F8:00:0A:10", action: "block", tag: "screen-time-pause", pid: "34" },
      // malformed pid → skipped, reported
      { type: "mac", target: "3C:8C:F8:00:0A:10", action: "qos", app_name: "screen-time-winddown", pid: "" },
    ],
    "3C:8C:F8:00:0A:10"
  );
  assert.deepEqual(result.deletions, [31]);
  assert.deepEqual(result.skipped, [
    { pid: "", target: "3C:8C:F8:00:0A:10", tag: "screen-time-winddown" },
  ]);
});

test("listWinddownQosPids ignores rules whose app_name marker is missing", () => {
  // If the box ever strips app_name too, we must FAIL SAFE: better to leave a
  // throttle to its expire than to sweep a parent's hand-made rule.
  const result = listWinddownQosPids(
    [{ type: "mac", target: "3C:8C:F8:00:0A:10", action: "qos", rateLimit: 1, pid: "40" }],
    "3C:8C:F8:00:0A:10"
  );
  assert.deepEqual(result.deletions, []);
});

// ── expire is a DURATION on the box (Policy.js: activatedTime + expire < now).
//    Sending an absolute epoch (what every Sanctum caller does) never expires
//    naturally AND — with autoDeleteWhenExpires — overflows PM2's setTimeout
//    (epoch*1000 ≫ 2^31-1 ms) so Node fires the delete IMMEDIATELY: rules
//    vanished at creation (2026-06-10). The bridge owns the conversion. ──────

test("expireEpochToDuration converts a future epoch to remaining seconds", () => {
  const nowS = Math.floor(Date.now() / 1000);
  const dur = expireEpochToDuration(nowS + 3600);
  assert.ok(dur >= 3598 && dur <= 3600, `expected ~3600, got ${dur}`);
});

test("expireEpochToDuration passes small values through as durations", () => {
  assert.equal(expireEpochToDuration(1800), 1800);
});

test("expireEpochToDuration rejects past epochs and non-positive values", () => {
  const nowS = Math.floor(Date.now() / 1000);
  assert.equal(expireEpochToDuration(nowS - 10), null);
  assert.equal(expireEpochToDuration(0), null);
  assert.equal(expireEpochToDuration(-5), null);
});

test("blockedMacSet derives active mac-blocks from the policy list alone", () => {
  const raw = {
    policies: [
      { type: "mac", target: "48:f1:eb:00:0a:10", action: "block", pid: "2862" },
      { type: "mac", target: "AA:BB:CC:DD:EE:01", action: "allow", pid: "9" },
      { type: "dns", target: "youtube.com", action: "block", scope: ["AA:BB:CC:DD:EE:02"] },
      { type: "mac", action: "block" }, // no target — ignored
    ],
  };
  const s = blockedMacSet(raw);
  assert.equal(s.has("48:F1:EB:00:0A:10"), true, "case-normalized to upper");
  assert.equal(s.has("AA:BB:CC:DD:EE:01"), false, "allow is not a block");
  assert.equal(s.has("AA:BB:CC:DD:EE:02"), false, "dns scope is not a mac-block");
  assert.equal(s.size, 1);
});

// ── batch deletes: the 07:00 wake stampede fix (2026-06-11). Wake cleanup
//    deleted ~33 rules per screen as SEQUENTIAL policy:delete round-trips —
//    the burst overwhelmed the box API every morning (one critical/day).
//    policy:batch does a chunk per encipher message. ─────────────────────────

test("batchDeletePolicyIds chunks and aggregates via policy:batch", async () => {
  const calls = [];
  const sendCmd = async (item, value) => {
    calls.push({ item, value });
    return { delete: value.actions.delete.map(() => ({ deleted: true })) };
  };
  const pids = Array.from({ length: 60 }, (_, i) => i + 1);
  const res = await batchDeletePolicyIds(sendCmd, pids, { chunk: 25 });
  assert.equal(calls.length, 3, "60 pids / chunk 25 = 3 batch messages");
  assert.ok(calls.every(c => c.item === "policy:batch"));
  assert.deepEqual(calls[0].value.actions.delete.slice(0, 2), ["1", "2"], "pids stringified");
  assert.equal(res.deleted, 60);
  assert.equal(res.invalid, 0);
  assert.deepEqual(res.failedPids, []);
});

test("batchDeletePolicyIds counts box-reported invalid pids", async () => {
  const sendCmd = async (_item, value) => ({
    delete: value.actions.delete.map(p => (p === "7" ? "invalid policy" : { deleted: true })),
  });
  const res = await batchDeletePolicyIds(sendCmd, [6, 7, 8], { chunk: 25 });
  assert.equal(res.deleted, 2);
  assert.equal(res.invalid, 1);
  assert.deepEqual(res.failedPids, []);
});

test("batchDeletePolicyIds isolates a failing chunk (others proceed)", async () => {
  let n = 0;
  const sendCmd = async (_item, value) => {
    n++;
    if (n === 1) throw new Error("timeout");
    return { delete: value.actions.delete.map(() => ({ deleted: true })) };
  };
  const res = await batchDeletePolicyIds(sendCmd, Array.from({ length: 30 }, (_, i) => i + 1), { chunk: 15 });
  assert.equal(res.deleted, 15, "second chunk still lands");
  assert.deepEqual(res.failedPids.length, 15, "first chunk's pids reported for fallback");
  assert.deepEqual(res.failedPids.slice(0, 2), [1, 2]);
});

test("batchDeletePolicyIds empty input is a no-op", async () => {
  const res = await batchDeletePolicyIds(async () => { throw new Error("must not call"); }, []);
  assert.deepEqual(res, { deleted: 0, invalid: 0, failedPids: [] });
});

// ─── Tag/group management (columbo-v2 device grouping) ──────────────────────

test("validateTagName trims and accepts a normal group name", () => {
  assert.deepEqual(validateTagName("  Jordan  "), { ok: true, name: "Jordan" });
});

test("validateTagName rejects empty, whitespace, and non-string", () => {
  assert.equal(validateTagName("").ok, false);
  assert.equal(validateTagName("   ").ok, false);
  assert.equal(validateTagName(null).ok, false);
  assert.equal(validateTagName(42).ok, false);
});

test("validateTagName rejects over-long names (>128)", () => {
  assert.equal(validateTagName("x".repeat(128)).ok, true);
  assert.equal(validateTagName("x".repeat(129)).ok, false);
});

test("parseTagUids accepts integers and numeric strings", () => {
  assert.deepEqual(parseTagUids([28, "17", 0]), { ok: true, uids: [28, 17, 0] });
});

test("parseTagUids rejects empty array and non-array", () => {
  assert.equal(parseTagUids([]).ok, false);
  assert.equal(parseTagUids(null).ok, false);
  assert.equal(parseTagUids("28").ok, false);
});

test("parseTagUids rejects negatives, floats, and junk (reporting the bad tag)", () => {
  assert.deepEqual(parseTagUids([28, -1]), { ok: false, error: "Invalid tag uid", tag: -1 });
  assert.deepEqual(parseTagUids([1.5]), { ok: false, error: "Invalid tag uid", tag: 1.5 });
  assert.deepEqual(parseTagUids(["abc"]), { ok: false, error: "Invalid tag uid", tag: "abc" });
});

test("mergeHostTags is additive by default — unions with existing, dedupes, sorts", () => {
  // device already in group 26 (IoT); assign 28 (Jordan) -> keeps both
  assert.deepEqual(mergeHostTags([26], [28], false), [26, 28]);
  // assigning a group it already has is a no-op set
  assert.deepEqual(mergeHostTags([26, 28], [28], false), [26, 28]);
});

test("mergeHostTags replace=true sets the exact set (drops prior memberships)", () => {
  // the Mercer-Asus fix: was in junk group 23, replace -> exactly [28]
  assert.deepEqual(mergeHostTags([23], [28], true), [28]);
});

test("mergeHostTags coerces/filters junk in either list and stays stable", () => {
  assert.deepEqual(mergeHostTags(["26", null, 28], ["28", 17], false), [17, 26, 28]);
  assert.deepEqual(mergeHostTags(null, [5], false), [5]);
  assert.deepEqual(mergeHostTags([9], null, false), [9]);
});


// ── 2026-12-10: what a curfew switched on, a release switches back off ─────────

test("a disabled device block holds nothing", () => {
  const raw = { policies: [
    { pid: 1, type: "mac", action: "block", target: "aa:bb:cc:dd:ee:01", disabled: "1" },
    { pid: 2, type: "mac", action: "block", target: "AA:BB:CC:DD:EE:02", disabled: "0" },
    { pid: 3, type: "mac", action: "block", target: "AA:BB:CC:DD:EE:03" },
    { pid: 4, type: "mac", action: "block", target: "AA:BB:CC:DD:EE:04", disabled: 1 },
    { pid: 5, type: "mac", action: "block", target: "AA:BB:CC:DD:EE:05", disabled: true },
    { pid: 6, type: "mac", action: "block", target: "AA:BB:CC:DD:EE:06", disabled: "" },
  ] };
  assert.deepEqual([...blockedMacSet(raw)].sort(), ["AA:BB:CC:DD:EE:02", "AA:BB:CC:DD:EE:03", "AA:BB:CC:DD:EE:06"]);
  assert.equal(isDisabled({ disabled: " 1 " }), true);
  assert.equal(isDisabled({ disabled: "0" }), false);
  assert.equal(isDisabled({}), false);
  assert.equal(isDisabled(null), false);
});

test("a switched-on rule is restored only while it is unchanged", () => {
  const M = "AA:BB:CC:DD:EE:01";
  assert.equal(reenabledRuleUnchanged({ type: "mac", target: "aa:bb:cc:dd:ee:01" }, M, "pause"), true);
  assert.equal(reenabledRuleUnchanged({ type: "mac", target: "AA:BB:CC:DD:EE:02" }, M, "pause"), false);
  const dns = { type: "dns", target: "Example.com", scope: ["aa:bb:cc:dd:ee:01"] };
  assert.equal(reenabledRuleUnchanged(dns, M, "dns:example.com"), true);
  assert.equal(reenabledRuleUnchanged(dns, M, "dns:other.com"), false);
  assert.equal(reenabledRuleUnchanged(dns, M, "pause"), false);
  assert.equal(reenabledRuleUnchanged({ ...dns, scope: ["AA:BB:CC:DD:EE:02"] }, M, "dns:example.com"), false);
  assert.equal(reenabledRuleUnchanged({ type: "dns", target: "example.com" }, M, "dns:example.com"), false);
  assert.equal(reenabledRuleUnchanged(dns, M, "something-else"), false);
});

test("the ledger survives a restart and forgets what was restored", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "fw-ledger-"));
  const file = path.join(dir, "sub", "reenabled-rules.json");
  try {
    const a = createReenabledLedger(file);
    a.note(4242, "aa:bb:cc:dd:ee:01", "dns:reenabled.example");
    a.note(4343, "AA:BB:CC:DD:EE:01", "pause");
    a.note(4444, "AA:BB:CC:DD:EE:02", "dns:other.example");
    const b = createReenabledLedger(file); // a restart
    assert.deepEqual(b.forMac("aa:bb:cc:dd:ee:01", "dns:").map((r) => r.pid), [4242]);
    assert.deepEqual(b.forMac("AA:BB:CC:DD:EE:01", "pause").map((r) => [r.pid, r.mac]), [[4343, "AA:BB:CC:DD:EE:01"]]);
    assert.equal(b.forMac("AA:BB:CC:DD:EE:01", "").length, 2);
    b.forget(4242);
    b.forget(9999); // unknown: a no-op
    const c = createReenabledLedger(file);
    assert.deepEqual(c.forMac("AA:BB:CC:DD:EE:01", "dns:"), []);
    assert.equal(c.forMac("AA:BB:CC:DD:EE:02", "dns:").length, 1);
    assert.equal(JSON.parse(fs.readFileSync(file, "utf-8")).schema, 1);
    assert.equal(fs.statSync(file).mode & 0o777, 0o600);
    // An unreadable file starts empty rather than throwing.
    fs.writeFileSync(file, "{ not json");
    assert.deepEqual(createReenabledLedger(file).forMac("AA:BB:CC:DD:EE:02", ""), []);
    // null: memory only, nothing written.
    const mem = createReenabledLedger(null);
    mem.note(1, "AA:BB:CC:DD:EE:03", "pause");
    assert.equal(mem.forMac("AA:BB:CC:DD:EE:03", "pause").length, 1);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("restoreReenabled: the operator's rule goes back off, screen-time's own is released", async () => {
  const M = "AA:BB:CC:DD:EE:01";
  const ledger = createReenabledLedger(null);
  ledger.note(701, M, "dns:handmade.example");      // the operator's, switched on: disable
  ledger.note(702, M, "dns:legacy.example");        // screen-time's own: released (deleted)
  ledger.note(703, M, "dns:gone.example");          // no longer on the box
  ledger.note(704, M, "dns:moved.example");         // retargeted by hand during the curfew
  ledger.note(705, M, "dns:already.example");       // switched off again by hand
  ledger.note(706, M, "pause");                     // another kind: not this call's
  ledger.note(707, "AA:BB:CC:DD:EE:02", "dns:x.example"); // another device
  const dns = (pid, target, extra = {}) => ({ pid, type: "dns", target, action: "block", scope: [M], ...extra });
  const policies = [
    dns(701, "handmade.example"),
    dns(702, "legacy.example"),
    dns(704, "elsewhere.example"),
    dns(705, "already.example", { disabled: "1" }),
  ];
  const sel = {
    delete: [{ pid: 702, target: "legacy.example" }],
    kept: [{ pid: 701, reason: "unstamped, made after the cutoff" }, { pid: 705, reason: "x" }, { pid: 9, reason: "y" }],
    skipped: [],
  };
  const calls = [];
  const sendCmd = async (item, value) => { calls.push([item, value]); return {}; };
  const out = await restoreReenabled({ sendCmd, ledger, policies, mac: M, kind: "dns:", sel });
  assert.deepEqual(out.map((r) => [r.pid, r.action]).sort((a, b) => a[0] - b[0]), [
    [701, "disabled"], [702, "released"], [703, "gone"], [704, "changed"], [705, "already-disabled"],
  ]);
  assert.deepEqual(calls, [["policy:disable", { policyID: "701" }]]);
  assert.deepEqual(sel.delete.map((d) => d.pid), [702], "screen-time's own stays in the delete list");
  assert.deepEqual(sel.kept.map((k) => k.pid), [9], "restored rules are not reported as kept");
  assert.deepEqual(ledger.forMac(M, "").map((r) => r.pid), [706], "all handled entries forgotten");
  assert.equal(ledger.forMac("AA:BB:CC:DD:EE:02", "").length, 1);
});

test("restoreReenabled: a rule the box will not switch off stays remembered", async () => {
  const M = "AA:BB:CC:DD:EE:01";
  const ledger = createReenabledLedger(null);
  ledger.note(703, M, "pause");
  const sel = { delete: [], kept: [{ pid: 703 }], skipped: [] };
  const out = await restoreReenabled({
    sendCmd: async () => { throw new Error("invalid policy"); },
    ledger, policies: [{ pid: 703, type: "mac", action: "block", target: M }], mac: M, kind: "pause", sel,
  });
  assert.deepEqual(out, [{ pid: 703, what: "pause", action: "error", message: "invalid policy" }]);
  assert.equal(ledger.forMac(M, "pause").length, 1);
  assert.deepEqual(sel.kept, []);
});

test("cleanupScreenTimePauseRules with a ledger: a failed restore fails the release, never SSH", async () => {
  const M = "AA:BB:CC:DD:EE:01";
  const ledger = createReenabledLedger(null);
  ledger.note(703, M, "pause");
  const policies = [
    { pid: 703, type: "mac", action: "block", target: M, direction: "bidirection", timestamp: 5000 },
    { pid: 611, type: "mac", action: "block", target: M, direction: "bidirection", timestamp: 5000, sanctum_owner: "screen-time" },
  ];
  const deleted = [];
  const sendCmd = async (item, value) => {
    if (item === "policy:disable") throw new Error("invalid policy");
    deleted.push(value.policyID);
    return {};
  };
  const r = await cleanupScreenTimePauseRules({ sendCmd, policies, mac: M, cutoff: 1000, ledger });
  assert.deepEqual(deleted, ["611"]);
  assert.equal(r.cleaned, 1);
  assert.equal(r.restoreFailed, true);
  assert.equal(r.success, false);
  assert.deepEqual(r.errors, [{ pid: 703, message: "invalid policy", restore: true }]);
  assert.deepEqual(r.kept, [], "703 is not a rule the release keeps");

  // Without a ledger the pause cleanup is unchanged.
  const plain = await cleanupScreenTimePauseRules({ sendCmd: async () => ({}), policies, mac: M, cutoff: 1000 });
  assert.deepEqual(plain.restored, []);
  assert.equal(plain.restoreFailed, false);
  assert.deepEqual(plain.kept.map((k) => k.pid), [703]);
});
