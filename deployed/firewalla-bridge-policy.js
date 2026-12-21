"use strict";

function normalizePid(value) {
  if (typeof value === "number" && Number.isInteger(value) && value > 0) {
    return value;
  }
  if (typeof value === "string" && /^\d+$/.test(value)) {
    const parsed = Number.parseInt(value, 10);
    return parsed > 0 ? parsed : null;
  }
  return null;
}

// ── Release ownership (2026-12-09) ──────────────────────────────────────────
// The same rule as the hub's bridge (sanctum-rs services/sanctum-firewalla/src/
// policy.rs, PR #53). A release (/unrules, /unpause) used to delete every DNS block
// and every whole-device block on the device: rules made by hand in the Firewalla
// app and rules made from an alarm went with screen-time's. The pause rule's string
// tag "screen-time-pause" never reached the box (Policy.js deletes a tag that is not
// a non-empty array), so the old tag test matched any mac block.
//
// Now every rule this bridge creates carries OWNER_FIELD = OWNER_SCREEN_TIME (the box
// keeps unknown fields), and a release deletes:
//   - a stamped rule still scoped to exactly this device, no group added by hand;
//   - an unstamped rule (made before the stamp) only with exactly the fields this
//     bridge sends plus the box's bookkeeping, direction bidirection, DNS-only and
//     scoped to exactly this device for a DNS block, made before the cutoff
//     (UNSTAMPED_CUTOFF_DEFAULT, 2026-12-17 00:00 EST; SANCTUM_FW_UNSTAMPED_CUTOFF
//     overrides it, 0 = never release an unstamped rule).
// Everything else is kept and named with a reason.
const OWNER_FIELD = "sanctum_owner";
const OWNER_SCREEN_TIME = "screen-time";
const UNSTAMPED_CUTOFF_DEFAULT = 1797483600;

// Fields the box adds to a rule by itself: bookkeeping, hit statistics, and the
// defaults it fills in (dnsmasq_only: false on a rule that does not set it; every one
// of the hub box's 38 live device blocks carried it on 2026-12-09).
const BOX_ADDED_FIELDS = new Set([
  "dnsmasq_only", "timestamp", "activatedTime", "lastActivatedTime", "updatedTime", "statsResetTs",
  "hitCount", "lastHitTs", "lastHitFlow", "idleTs", "seq", "disabled", "trust", "upnp",
]);
// What /host/:mac/rules sends for a DNS block, and /host/:mac/pause for a pause (the
// stamp aside).
const BRIDGE_DNS_FIELDS = new Set([
  "pid", "type", "target", "action", "direction", "dnsmasq_only", "scope", "expire",
  "autoDeleteWhenExpires",
]);
const BRIDGE_PAUSE_FIELDS = new Set(["pid", "type", "target", "action", "direction"]);

const hasOwn = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

function unstampedCutoff(env) {
  const raw = String(((env || process.env).SANCTUM_FW_UNSTAMPED_CUTOFF) || "").trim();
  return /^\+?\d+$/.test(raw) ? Number.parseInt(raw, 10) : UNSTAMPED_CUTOFF_DEFAULT;
}

function truthy(v) {
  return v === true || v === "true" || v === "1" || v === 1;
}

// The box's creation time (`timestamp`, unix seconds, a number or a string), or null.
function creationTime(p) {
  let t = NaN;
  if (typeof p.timestamp === "number") {
    t = p.timestamp;
  } else if (typeof p.timestamp === "string"
      && /^\s*[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?\s*$/.test(p.timestamp)) {
    t = Number(p.timestamp.trim());
  }
  return Number.isFinite(t) && t > 0 ? t : null;
}

function scopeMacs(p) {
  return Array.isArray(p.scope) ? p.scope.filter((x) => typeof x === "string") : [];
}

function onlyThisMac(p, mac) {
  const macs = scopeMacs(p);
  return macs.length === 1 && macs[0].toUpperCase() === mac.toUpperCase();
}

const OURS_STAMPED = Object.freeze({ owned: true, kind: "stamped" });
const OURS_LEGACY = Object.freeze({ owned: true, kind: "legacy" });
const notOurs = (reason) => ({ owned: false, kind: "not_ours", reason });

function unstampedOwnership(p, sent, cutoff) {
  const extra = Object.keys(p).sort().find((k) => !sent.has(k) && !BOX_ADDED_FIELDS.has(k));
  if (extra !== undefined) {
    if (extra === "tag" || extra === "guids") return notOurs("unstamped, scoped to a group or network");
    if (["aid", "alarm_type", "reason", "category", "if"].includes(extra)) {
      return notOurs("unstamped, made from an alarm");
    }
    if (extra === "purpose") return notOurs("unstamped, carries a purpose");
    if (extra === "notes") return notOurs("unstamped, carries notes");
    return notOurs("unstamped, has a field the bridge never sends");
  }
  if (p.direction !== "bidirection") return notOurs("unstamped, direction is not the bridge's");
  const t = creationTime(p);
  if (t === null) return notOurs("unstamped, no creation time");
  if (t >= cutoff) return notOurs("unstamped, made after the cutoff");
  return OURS_LEGACY;
}

// A per-device DNS block a release of `mac` could touch: null when the rule is not a
// DNS block whose scope names `mac`, else {owned, kind, reason?}.
function dnsBlockOwnership(p, mac, cutoff) {
  if (!p || typeof p !== "object" || p.type !== "dns" || p.action !== "block") return null;
  const upper = (mac || "").toUpperCase();
  if (!scopeMacs(p).some((x) => x.toUpperCase() === upper)) return null;
  if (hasOwn(p, OWNER_FIELD)) {
    if (p[OWNER_FIELD] !== OWNER_SCREEN_TIME) return notOurs("stamped by another owner");
    if (!onlyThisMac(p, upper)) return notOurs("stamped, but its scope was widened by hand");
    if (hasOwn(p, "tag") || hasOwn(p, "guids")) return notOurs("stamped, but a group was added by hand");
    return OURS_STAMPED;
  }
  if (!onlyThisMac(p, upper)) return notOurs("unstamped, scoped to several devices");
  if (!truthy(p.dnsmasq_only)) return notOurs("unstamped, not a DNS-only block");
  return unstampedOwnership(p, BRIDGE_DNS_FIELDS, cutoff);
}

// A whole-device block (a pause) an unpause of `mac` could touch: null when the rule
// is not a mac block whose target is `mac`.
function pauseRuleOwnership(p, mac, cutoff) {
  if (!p || typeof p !== "object" || p.type !== "mac" || p.action !== "block") return null;
  if (typeof p.target !== "string" || p.target.toUpperCase() !== (mac || "").toUpperCase()) return null;
  if (hasOwn(p, OWNER_FIELD)) {
    if (p[OWNER_FIELD] !== OWNER_SCREEN_TIME) return notOurs("stamped by another owner");
    if (hasOwn(p, "scope") || hasOwn(p, "tag") || hasOwn(p, "guids")) {
      return notOurs("stamped, but changed by hand");
    }
    return OURS_STAMPED;
  }
  // The box fills in dnsmasq_only=false; a device block set to DNS-only is not a pause
  // this bridge made.
  if (truthy(p.dnsmasq_only)) return notOurs("unstamped, a DNS-only device block");
  return unstampedOwnership(p, BRIDGE_PAUSE_FIELDS, cutoff);
}

// {delete: [{pid, target}], kept: [{pid, target, reason}], skipped: [{pid, target}]}
function selectWith(policies, mac, cutoff, judge) {
  const sel = { delete: [], kept: [], skipped: [] };
  for (const p of Array.isArray(policies) ? policies : []) {
    const own = judge(p, mac, cutoff);
    if (!own) continue;
    const target = typeof p.target === "string" ? p.target : "";
    const pidRaw = hasOwn(p, "pid") ? p.pid : null;
    if (!own.owned) {
      sel.kept.push({ pid: pidRaw, target, reason: own.reason });
      continue;
    }
    const pid = normalizePid(p.pid);
    if (pid) sel.delete.push({ pid, target });
    else sel.skipped.push({ pid: pidRaw, target });
  }
  return sel;
}

function selectDnsBlockRelease(policies, mac, cutoff = unstampedCutoff()) {
  return selectWith(policies, mac, cutoff, dnsBlockOwnership);
}

function selectPauseRelease(policies, mac, cutoff = unstampedCutoff()) {
  return selectWith(policies, mac, cutoff, pauseRuleOwnership);
}

// For GET /policies?mac=: would a release of `mac` delete this rule? null for a rule
// no release of `mac` looks at.
function bridgeOwned(p, mac, cutoff = unstampedCutoff()) {
  const own = dnsBlockOwnership(p, mac, cutoff) || pauseRuleOwnership(p, mac, cutoff);
  return own ? own.owned : null;
}

function isScreenTimePauseRule(policy, mac, cutoff = unstampedCutoff()) {
  const own = pauseRuleOwnership(policy, mac, cutoff);
  return Boolean(own && own.owned);
}

function listScreenTimePauseRulePids(policies, mac, cutoff = unstampedCutoff()) {
  const sel = selectPauseRelease(policies, (mac || "").toUpperCase(), cutoff);
  return { deletions: sel.delete.map((d) => d.pid), skipped: sel.skipped, kept: sel.kept };
}

// A rule the box holds disabled (`policy:disable`, or switched off in the app). The box
// stores `disabled` as the string "1" (PolicyManager2), and a disabled rule enforces
// nothing.
function isDisabled(p) {
  if (!p || !hasOwn(p, "disabled")) return false;
  const d = p.disabled;
  if (typeof d === "boolean") return d;
  if (typeof d === "number") return d === 1;
  if (typeof d === "string") {
    const s = d.trim().toLowerCase();
    return s === "1" || s === "true";
  }
  return false;
}

// Is `p` still the rule the box switched on for `what` on `mac` (see the ledger below)?
// "pause": a whole-device block on `mac`. "dns:<domain>": a DNS rule on <domain> whose
// scope names `mac`. A rule the operator retargeted or rescoped during the curfew is theirs.
function reenabledRuleUnchanged(p, mac, what) {
  if (!p) return false;
  const m = String(mac || "").toUpperCase();
  const target = typeof p.target === "string" ? p.target : "";
  if (what === "pause") return p.type === "mac" && target.toUpperCase() === m;
  if (typeof what !== "string" || !what.startsWith("dns:")) return false;
  const domain = what.slice(4).toLowerCase();
  return p.type === "dns" && target.toLowerCase() === domain
    && scopeMacs(p).some((s) => s.toUpperCase() === m);
}

// Rules the box switched on for screen-time (2026-12-10). Asked for a rule that already
// exists but is DISABLED, the box enables that rule and answers with it plus
// `updated: true` (PolicyManager2.checkAndSave, "duplicated_and_updated"); the stamp is
// not compared, so a rule made by hand in the app and switched off is a twin of
// screen-time's. A release kept such a rule (no stamp) and left it ENABLED, so the domain
// or the whole device stayed blocked after the curfew. The bridge remembers each such pid
// in `file` ({pid: {mac, what, at}}, the field name the Rust bridge uses in its
// state.json), so a restart between the curfew and the release loses nothing. `file`
// null keeps the ledger in memory only.
function createReenabledLedger(file, fsImpl = require("fs"), pathImpl = require("path")) {
  let rules = {};
  if (file) {
    try {
      const parsed = JSON.parse(fsImpl.readFileSync(file, "utf-8"));
      if (parsed && parsed.reenabled_rules && typeof parsed.reenabled_rules === "object") {
        rules = parsed.reenabled_rules;
      }
    } catch (e) {
      if (e.code !== "ENOENT") console.warn(`[ledger] ${file} unreadable (${e.message}); starting empty`);
    }
  }
  function save() {
    if (!file) return;
    try {
      fsImpl.mkdirSync(pathImpl.dirname(file), { recursive: true });
      const tmp = `${file}.tmp`;
      fsImpl.writeFileSync(tmp, JSON.stringify({ schema: 1, reenabled_rules: rules }, null, 2), { mode: 0o600 });
      fsImpl.renameSync(tmp, file);
    } catch (e) {
      console.warn(`[ledger] save to ${file} failed (continuing): ${e.message}`);
    }
  }
  return {
    note(pid, mac, what) {
      rules[String(pid)] = { mac: String(mac).toUpperCase(), what, at: new Date().toISOString() };
      save();
    },
    // The remembered rules of `mac` whose `what` starts with `kind` ("dns:", "pause", or "").
    forMac(mac, kind) {
      const m = String(mac || "").toUpperCase();
      return Object.entries(rules)
        .filter(([, r]) => r && r.mac === m && typeof r.what === "string" && r.what.startsWith(kind))
        .map(([pid, r]) => ({ pid: Number(pid), mac: r.mac, what: r.what, at: r.at }));
    },
    forget(pid) {
      if (hasOwn(rules, String(pid))) {
        delete rules[String(pid)];
        save();
      }
    },
  };
}

// A release never leaves on a rule the box switched on for screen-time on `mac`. One that
// is screen-time's own (stamped, or the pre-stamp shape: it is in sel.delete) is deleted as
// before. The operator's goes back to disabled, as it was before the curfew, and leaves
// sel.kept. One entry per remembered rule, {pid, what, action}: `disabled`,
// `already-disabled`, `released`, `gone`, `changed`, or `error` (with `message`; still
// remembered, so the next release tries again). Same contract as the Rust bridge's
// restore_reenabled.
async function restoreReenabled({ sendCmd, ledger, policies, mac, kind, sel }) {
  const out = [];
  if (!ledger) return out;
  const m = String(mac || "").toUpperCase();
  for (const rec of ledger.forMac(m, kind)) {
    const { pid, what } = rec;
    const live = (Array.isArray(policies) ? policies : []).find((p) => p && normalizePid(p.pid) === pid);
    if (!live) {
      ledger.forget(pid);
      out.push({ pid, what, action: "gone" });
    } else if (!reenabledRuleUnchanged(live, m, what)) {
      ledger.forget(pid);
      out.push({ pid, what, action: "changed" });
    } else if (sel.delete.some((d) => d.pid === pid)) {
      ledger.forget(pid);
      out.push({ pid, what, action: "released" });
    } else {
      sel.kept = sel.kept.filter((k) => normalizePid(k.pid) !== pid);
      if (isDisabled(live)) {
        ledger.forget(pid);
        out.push({ pid, what, action: "already-disabled" });
      } else {
        try {
          await sendCmd("policy:disable", { policyID: String(pid) });
          ledger.forget(pid);
          out.push({ pid, what, action: "disabled" });
        } catch (error) {
          out.push({ pid, what, action: "error", message: (error && error.message) || String(error) });
        }
      }
    }
  }
  return out;
}

// With a ledger, a whole-device block the box switched on for this curfew goes back to
// disabled first (`restored`); one it cannot switch off is an error (`restoreFailed`, the
// device stays blocked by it), never a pid for the SSH fallback.
async function cleanupScreenTimePauseRules({ sendCmd, policies, mac, cutoff, ledger }) {
  const m = (mac || "").toUpperCase();
  const sel = selectPauseRelease(policies, m, cutoff === undefined ? unstampedCutoff() : cutoff);
  const restored = await restoreReenabled({ sendCmd, ledger, policies, mac: m, kind: "pause", sel });
  const errors = restored
    .filter((r) => r.action === "error")
    .map((r) => ({ pid: r.pid, message: r.message, restore: true }));
  const restoreFailed = errors.length > 0;
  let cleaned = 0;

  for (const { pid } of sel.delete) {
    try {
      // Firewalla box expects `policyID` (string), NOT `pid`. Sending {pid}
      // makes netbot.js read value.policyID === undefined → getPolicy(undefined)
      // → "invalid policy" throw. This shape works on every model (Purple→Gold Pro).
      await sendCmd("policy:delete", { policyID: String(pid) });
      cleaned += 1;
    } catch (error) {
      errors.push({ pid, message: error.message || String(error) });
    }
  }

  return {
    cleaned,
    skipped: sel.skipped,
    kept: sel.kept,
    errors,
    restored,
    restoreFailed,
    success: errors.length === 0 && sel.skipped.length === 0,
  };
}

// ── Shared pure helpers (unit-tested in tests/test_firewalla_bridge_policy.js) ─

// The box's policy:create rejects a duplicate {type,target,action} with
// "Policy already exists". That is IDEMPOTENT SUCCESS for an enforcer
// re-asserting an active curfew — never a reason to SSH-fallback or 500.
// (2026-06-09 storm: every tick re-created the active mac-block, "failed",
// then burned a dead SSH key on the fallback.)
function isAlreadyExistsError(err) {
  const msg = err && err.message ? String(err.message) : "";
  return /already exists/i.test(msg);
}

// Firewalla's policy.expire is a DURATION in seconds since activatedTime
// (Policy.js isExpired: activatedTime + expire < now) — NOT an absolute
// epoch. An epoch (~1.78e9) never expires naturally, and with
// autoDeleteWhenExpires it overflows PM2's setTimeout (epoch*1000 ms >
// 2^31-1) so Node fires the delete timer IMMEDIATELY — the rule vanishes at
// creation (root-caused 2026-06-10; also the true origin of the corpse
// pile). The bridge API keeps accepting absolute epochs from callers and
// converts here. Values <= 1e9 are passed through as durations.
function expireEpochToDuration(expireAt) {
  const n = Number(expireAt);
  if (!Number.isFinite(n) || n <= 0) return null;
  const dur = n > 1e9 ? Math.floor(n - Date.now() / 1000) : Math.floor(n);
  return dur > 0 ? dur : null;
}

// Unwrap the box's two policy-list shapes (raw array | {policies: [...]}).
function policyList(raw) {
  return Array.isArray(raw) ? raw : (raw && raw.policies) || [];
}

// Set of MACs with an active mac-level block policy. This is the
// host-presence-INDEPENDENT block truth: a sleeping device drops out of the
// box host inventory while its mac-block policy stays active.
function blockedMacSet(raw) {
  const s = new Set();
  for (const p of policyList(raw)) {
    // A disabled block holds nothing (2026-12-10: the box does not enforce it).
    if (p && p.type === "mac" && p.action === "block" && p.target && !isDisabled(p)) {
      s.add(String(p.target).toUpperCase());
    }
  }
  return s;
}

// Wind-down throttles are OURS only when carrying the exact marker — a
// parent's hand-made QoS rule on the same device must never be swept by
// unthrottle. The marker rides in `app_name`: Firewalla's Policy.js DELETES
// non-array `tag` fields (tag = group-targeting semantics), while app_name is
// inert persisted metadata (verified on live category-qos rules 2026-06-10).
// Fail-safe: a markerless qos rule is left to its own expire.
const WINDDOWN_TAG = "screen-time-winddown";

function listWinddownQosPids(policies, mac) {
  const upperMac = (mac || "").toUpperCase();
  const deletions = [];
  const skipped = [];
  for (const policy of Array.isArray(policies) ? policies : []) {
    if (!policy || policy.type !== "mac" || policy.action !== "qos") continue;
    if ((policy.target || "").toUpperCase() !== upperMac) continue;
    if (policy.app_name !== WINDDOWN_TAG) continue;
    const pid = normalizePid(policy.pid);
    if (pid) {
      deletions.push(pid);
    } else {
      skipped.push({
        pid: Object.prototype.hasOwnProperty.call(policy, "pid") ? policy.pid : null,
        target: policy.target || "",
        tag: policy.app_name || "",
      });
    }
  }
  return { deletions, skipped };
}

// Batch policy deletion via the box's policy:batch verb — one encipher
// message per chunk instead of one per pid. Built 2026-06-11 after the
// 07:00 wake stampede (~33 sequential policy:delete round-trips per screen)
// overwhelmed the box API every morning. A failing chunk surrenders its pids
// to `failedPids` for the caller's per-pid/SSH fallback; other chunks proceed.
async function batchDeletePolicyIds(sendCmd, pids, { chunk = 25 } = {}) {
  const out = { deleted: 0, invalid: 0, failedPids: [] };
  const clean = (Array.isArray(pids) ? pids : []).map(normalizePid).filter(Boolean);
  for (let i = 0; i < clean.length; i += chunk) {
    const slice = clean.slice(i, i + chunk);
    try {
      const result = await sendCmd("policy:batch", { actions: { delete: slice.map(String) } });
      const arr = (result && result.delete) || [];
      out.deleted += arr.filter((r) => r && r !== "invalid policy").length;
      out.invalid += arr.filter((r) => r === "invalid policy").length;
    } catch (_) {
      out.failedPids.push(...slice);
    }
  }
  return out;
}

// ─── Tag/group management helpers (2026-07-14) ──────────────────────────────
// Pure logic behind POST /tags, POST /host/:mac/tags. Extracted so the exact
// code the bridge runs is unit-testable (see test_firewalla_bridge_policy.js).

// Validate + normalize a group name. Returns {ok, name} or {ok:false, error}.
function validateTagName(raw) {
  const name = typeof raw === "string" ? raw.trim() : "";
  if (!name) return { ok: false, error: "name (non-empty string) required" };
  if (name.length > 128) return { ok: false, error: "name too long (max 128)" };
  return { ok: true, name };
}

// Validate a tags array of group uids. Returns {ok, uids} or {ok:false, error, tag?}.
// Accepts numeric strings ("28") and integers; rejects negatives, non-integers, empties.
function parseTagUids(tags) {
  if (!Array.isArray(tags) || tags.length === 0) {
    return { ok: false, error: "tags must be a non-empty array of uids" };
  }
  const uids = [];
  for (const t of tags) {
    const n = Number(t);
    if (!Number.isInteger(n) || n < 0) return { ok: false, error: "Invalid tag uid", tag: t };
    uids.push(n);
  }
  return { ok: true, uids };
}

// Compute a device's final tag set. Additive by default (union with existing so
// we never silently drop another membership); replace=true sets the exact set.
// Always deduped and integer-sorted for a stable, comparable result. Null/empty
// entries are dropped BEFORE coercion so they can't become a bogus tag 0
// (Number(null) === 0), and negatives are rejected.
function mergeHostTags(currentTags, wantUids, replace) {
  const clean = (arr) => (Array.isArray(arr) ? arr : [])
    .filter((v) => v !== null && v !== undefined && v !== "")
    .map(Number)
    .filter((n) => Number.isInteger(n) && n >= 0);
  const cur = clean(currentTags);
  const want = clean(wantUids);
  const set = replace === true ? new Set(want) : new Set([...cur, ...want]);
  return Array.from(set).sort((a, b) => a - b);
}

module.exports = {
  OWNER_FIELD,
  OWNER_SCREEN_TIME,
  UNSTAMPED_CUTOFF_DEFAULT,
  unstampedCutoff,
  dnsBlockOwnership,
  pauseRuleOwnership,
  selectDnsBlockRelease,
  selectPauseRelease,
  bridgeOwned,
  isScreenTimePauseRule,
  batchDeletePolicyIds,
  expireEpochToDuration,
  cleanupScreenTimePauseRules,
  isDisabled,
  reenabledRuleUnchanged,
  createReenabledLedger,
  restoreReenabled,
  listWinddownQosPids,
  WINDDOWN_TAG,
  listScreenTimePauseRulePids,
  normalizePid,
  isAlreadyExistsError,
  policyList,
  blockedMacSet,
  validateTagName,
  parseTagUids,
  mergeHostTags,
};
