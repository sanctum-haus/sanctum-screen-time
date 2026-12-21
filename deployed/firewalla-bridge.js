// Firewalla REST bridge: wraps node-firewalla SDK into a local HTTP API
// for use by sanctum-screen-time.
//
// Listens on 127.0.0.1:1984, bearer token auth.
// SDK keys loaded from ~/.sanctum/firewalla/keys/

const http = require("http");
const path = require("path");
const fs = require("fs");
const dns = require("dns");
const net = require("net");
const crypto = require("crypto");
const { execFile } = require("child_process");
const {
  OWNER_FIELD,
  OWNER_SCREEN_TIME,
  unstampedCutoff,
  selectDnsBlockRelease,
  bridgeOwned,
  batchDeletePolicyIds,
  cleanupScreenTimePauseRules,
  expireEpochToDuration,
  listWinddownQosPids,
  WINDDOWN_TAG,
  isAlreadyExistsError,
  normalizePid,
  policyList,
  blockedMacSet,
  validateTagName,
  parseTagUids,
  mergeHostTags,
  createReenabledLedger,
  restoreReenabled,
} = require("./firewalla-bridge-policy");

const LISTEN_PORT = parseInt(process.env.FIREWALLA_BRIDGE_PORT || "1984", 10);
const AUTH_TOKEN = process.env.FIREWALLA_BRIDGE_TOKEN || "";
const KEY_DIR = path.join(__dirname, "firewalla", "keys");
const NODE_MODULES = path.join(__dirname, "firewalla", "node_modules");
const TOPOLOGY_CACHE = path.join(KEY_DIR, "topology.json");
// Rules the box switched on for screen-time, remembered until the release (2026-12-10;
// see createReenabledLedger). Tests point FIREWALLA_BRIDGE_LEDGER_PATH at a temp file.
// Beside the topology cache, in KEY_DIR: at the satellite the bridge runs as `sanctum`,
// and KEY_DIR (sanctum:sanctum 0700) is the only folder of its tree that user owns.
// firewalla/ itself is dan's 0755, so a ledger there could never be written (it would
// live in memory only and be lost at a restart). The rest of the tree is the fleet
// receiver's, and a file `sanctum` writes there is what stopped every fleet apply from
// 2026-11-27 to 2026-12-09. The receiver never reads KEY_DIR.
const LEDGER_PATH = process.env.FIREWALLA_BRIDGE_LEDGER_PATH
  || path.join(KEY_DIR, "reenabled-rules.json");
const reenabledLedger = createReenabledLedger(LEDGER_PATH);

if (!AUTH_TOKEN) {
  console.error("FATAL: FIREWALLA_BRIDGE_TOKEN environment variable is required");
  process.exit(1);
}

// ─── Logging with timestamps ────────────────────────────────────
// Old log lines had no timestamps — debugging the 2026-04-25 outage
// required guessing time-of-failure from line position. Never again.
{
  const orig = { log: console.log, error: console.error, warn: console.warn };
  const ts = () => new Date().toISOString();
  console.log   = (...a) => orig.log(ts(), ...a);
  console.error = (...a) => orig.error(ts(), ...a);
  console.warn  = (...a) => orig.warn(ts(), ...a);
}

// ─── Adaptive Firewalla discovery ───────────────────────────────
// Discovery order (first responder wins):
//   1. FIREWALLA_LAN_IP env override (operator escape hatch)
//   2. Last-known-good from topology.json (≤7d old, must respond)
//   3. mDNS — firewalla.local / firewalla-purple.local / fwapc.local
//   4. group.json localIp (legacy default)
//
// Discovery state is exposed via /health so drift surfaces to the
// Holocron without requiring log scraping. Re-runs on N consecutive
// SDK send failures so a router reboot / IP change auto-recovers.

const DISCOVERY_TTL_DAYS  = 7;
const TCP_PROBE_TIMEOUT   = 1500;
const REDISCOVER_AFTER_FAILS = 3;

const fwState = {
  ip:            null,
  source:        null,
  lastDiscovery: 0,
  lastSuccess:   0,
  consecutiveFails: 0,
  lastError:     null,
};

function tcpProbe(host, port, timeoutMs = TCP_PROBE_TIMEOUT) {
  return new Promise((resolve) => {
    const sock = new net.Socket();
    let done = false;
    const finish = (ok) => { if (done) return; done = true; sock.destroy(); resolve(ok); };
    sock.setTimeout(timeoutMs);
    sock.once("connect", () => finish(true));
    sock.once("error",   () => finish(false));
    sock.once("timeout", () => finish(false));
    sock.connect(port, host);
  });
}

function mdnsLookup(name) {
  return new Promise((resolve) => {
    dns.lookup(name, { family: 4 }, (err, addr) => resolve(err ? null : addr));
  });
}

function readTopologyCache() {
  try {
    const t = JSON.parse(fs.readFileSync(TOPOLOGY_CACHE, "utf-8"));
    const ageMs = Date.now() - (t.last_seen_ms || 0);
    if (t.firewalla_ip && ageMs < DISCOVERY_TTL_DAYS * 86400 * 1000) return t;
  } catch (_) {}
  return null;
}

function writeTopologyCache(extra = {}) {
  try {
    const blob = {
      firewalla_ip: fwState.ip,
      source: fwState.source,
      last_seen_ms: Date.now(),
      ...extra,
    };
    fs.writeFileSync(TOPOLOGY_CACHE, JSON.stringify(blob, null, 2));
  } catch (e) {
    console.warn("[topology] cache write failed:", e.message);
  }
}

async function discoverFirewallaIp({ probePort = parseInt(process.env.FIREWALLA_DISCOVERY_PORT || "8833", 10) } = {}) {
  fwState.lastDiscovery = Date.now();

  if (process.env.FIREWALLA_LAN_IP) {
    return { ip: process.env.FIREWALLA_LAN_IP, source: "env" };
  }

  const cache = readTopologyCache();
  if (cache && await tcpProbe(cache.firewalla_ip, probePort)) {
    return { ip: cache.firewalla_ip, source: "cache" };
  }

  // Order matters: tailnet/local-DNS bare names first (Tailscale MagicDNS
  // and search-domain DNS often resolve "firewalla" / "firewalla.home"
  // even when "firewalla.local" mDNS doesn't propagate), then mDNS.
  // This matches the actual 2026-04-26 setup where firewalla.home was
  // the working name and firewalla.local returned no answer.
  // Model-agnostic discovery names — override via FIREWALLA_MDNS_NAMES (space-sep).
  // Defaults cover Purple/SE/Gold/Gold Pro mDNS + Tailscale/search-domain bare names.
  const candidates = (process.env.FIREWALLA_MDNS_NAMES ||
    "firewalla firewalla.home firewalla.local firewalla-purple.local firewalla-gold.local firewalla-goldpro.local fwapc.local")
    .split(/\s+/).filter(Boolean);
  for (const name of candidates) {
    const ip = await mdnsLookup(name);
    if (ip && await tcpProbe(ip, probePort)) {
      console.log(`[discovery] DNS ${name} → ${ip}`);
      return { ip, source: "dns:" + name };
    }
  }

  try {
    const g = JSON.parse(fs.readFileSync(path.join(KEY_DIR, "group.json"), "utf-8"));
    if (g.localIp && await tcpProbe(g.localIp, probePort)) {
      return { ip: g.localIp, source: "group.json" };
    }
  } catch (_) {}

  return null;
}

// --- SSH to Firewalla (for iptables fallback + DNS management) ---
const FW_SSH_KEY = path.join(KEY_DIR, "ssh_firewalla");
function fwSshHost() {
  // Resolve at-call rather than at-boot so the SSH path follows the
  // discovered IP. No hardcoded fallback: a wrong literal IP (e.g. a Purple-era
  // 192.168.1.1) would SSH whatever sits at that address on a re-IP'd LAN. (ip-allow: doc example of the hazard, not a literal in code)
  // If discovery hasn't located the box, callers skip SSH rather than guess.
  return fwState.ip ? "pi@" + fwState.ip : null;
}
const FW_DNS_CONF = "/home/pi/.firewalla/config/dnsmasq_local/custom_dns.conf";

let _sshExecOverride = null;
function sshExec(command) {
  if (_sshExecOverride) return _sshExecOverride(command);
  return new Promise((resolve, reject) => {
    const host = fwSshHost();
    if (!host) return reject(new Error("box IP not discovered — cannot SSH (no hardcoded fallback)"));
    execFile("ssh", [
      "-i", FW_SSH_KEY,
      "-o", "StrictHostKeyChecking=accept-new",
      "-o", "ConnectTimeout=10",
      "-o", "IdentityAgent=none",
      host,
      command
    ], { timeout: 15000 }, (err, stdout, stderr) => {
      if (err) return reject(new Error(stderr || err.message));
      resolve(stdout.trim());
    });
  });
}

/**
 * Fallback: remove iptables rules by rule comment (rule_{pid}) via SSH.
 * Used when Firewalla's policy:delete API fails ("invalid policy" bug).
 */
async function sshCleanupIptablesRule(pid) {
  const safePid = normalizePid(pid);
  if (safePid === null) {
    console.error(`[ssh-fallback] refusing non-integer pid: ${JSON.stringify(pid)}`);
    return false;
  }
  const cmd = `sudo iptables -S | grep 'rule_${safePid}' | sed 's/^-A/-D/' | while read rule; do sudo iptables $rule 2>/dev/null; done && echo CLEANED || echo FAILED`;
  try {
    const result = await sshExec(cmd);
    const ok = result.includes("CLEANED");
    if (ok) console.log(`[ssh-fallback] iptables rule_${safePid} removed`);
    else console.warn(`[ssh-fallback] iptables rule_${safePid} cleanup uncertain: ${result}`);
    return ok;
  } catch (e) {
    console.error(`[ssh-fallback] iptables rule_${safePid} failed: ${e.message}`);
    return false;
  }
}

/**
 * Batch-remove iptables rules for multiple PIDs in a single SSH call.
 * Much faster than one SSH per PID.
 *
 * 2026-05-18: added read-back verify per Principle 8 (Honest Health).
 * Previously this function reported all PIDs as `success: true` whenever
 * the SSH call returned at all — even when the iptables -D succeeded for
 * only some rules. Stuck rule_484 + rule_485 on first-floor Apple TV
 * (silently killing internet for ~28h) were a direct consequence: the
 * bridge's "1/2 rules cleaned" log was lying about success at the PID
 * level. Now: each PID's success flag reflects whether ANY rule with
 * that PID remains in iptables post-cleanup. Honest signal in, honest
 * signal out. the drift-sentinel will catch any orphans we still
 * miss within 5 minutes.
 */
async function sshCleanupIptablesRules(pids) {
  if (!pids || pids.length === 0) return [];
  const validPids = [];
  for (const rawPid of pids) {
    const safePid = normalizePid(rawPid);
    if (safePid === null) {
      console.error(`[ssh-fallback] batch cleanup: refusing non-integer pid ${JSON.stringify(rawPid)}`);
      return pids.map((pid) => ({ pid, success: false, method: "ssh-batch", error: "invalid pid" }));
    }
    validPids.push(safePid);
  }
  const grepPattern = validPids.map((p) => `rule_${p}`).join("\\|");
  // The read-back grep MUST run after the -D loop in the same SSH session
  // so we observe the actual post-cleanup state of iptables. We split the
  // two phases with a sentinel line so parsing is unambiguous.
  const cmd = `sudo iptables -S | grep '${grepPattern}' | sed 's/^-A/-D/' | while read rule; do sudo iptables $rule 2>/dev/null && echo "OK" || echo "FAIL"; done; echo "--RESIDUAL--"; sudo iptables -S | grep '${grepPattern}' || true`;
  try {
    const result = await sshExec(cmd);
    const sentinelIdx = result.indexOf("--RESIDUAL--");
    let cleanupLines, residualLines;
    if (sentinelIdx === -1) {
      // SSH command was truncated or shell errored; treat as all-failed
      console.error(`[ssh-fallback] batch cleanup: no --RESIDUAL-- sentinel — treating as failure`);
      return pids.map(pid => ({ pid, success: false, method: "ssh-batch",
                                error: "no sentinel in ssh output" }));
    }
    cleanupLines = result.slice(0, sentinelIdx).split("\n").filter(l => l.trim());
    residualLines = result.slice(sentinelIdx + "--RESIDUAL--".length)
                          .split("\n").filter(l => l.trim());
    const okCount = cleanupLines.filter(l => l === "OK").length;
    const failCount = cleanupLines.filter(l => l === "FAIL").length;
    // Identify which PIDs still have rules in iptables after the -D loop.
    const stuckPids = new Set();
    for (const line of residualLines) {
      const m = line.match(/rule_(\d+)/);
      if (m) stuckPids.add(parseInt(m[1], 10));
    }
    const honest = (stuckPids.size === 0)
      ? `${okCount}/${cleanupLines.length} rules cleaned, 0 residual`
      : `${okCount}/${cleanupLines.length} rules cleaned, ${residualLines.length} RESIDUAL for PIDs [${[...stuckPids].join(",")}] — partial cleanup, drift-sentinel will sweep within 5min`;
    if (stuckPids.size === 0) {
      console.log(`[ssh-fallback] batch cleanup: ${honest} for PIDs [${pids.join(",")}]`);
    } else {
      console.error(`[ssh-fallback] batch cleanup PARTIAL: ${honest} for PIDs [${pids.join(",")}]`);
    }
    return pids.map(pid => ({
      pid,
      success: !stuckPids.has(pid),
      method: "ssh-batch",
      error: stuckPids.has(pid) ? "residual iptables rule(s) survived -D" : undefined,
    }));
  } catch (e) {
    console.error(`[ssh-fallback] batch cleanup failed: ${e.message}`);
    return pids.map(pid => ({ pid, success: false, method: "ssh-batch", error: e.message }));
  }
}
/**
 * Delete a policy by PID with SSH iptables fallback.
 */
async function deletePolicyWithFallback(sendCmd, pid) {
  // Retry the encipher API (transient box busy / queue) before the SSH fallback.
  // The API is the model-agnostic path; SSH is the last-resort net (and is dead
  // on a box whose key we haven't authorized) — so exhaust the API first.
  let lastErr;
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      await sendCmd("policy:delete", { policyID: String(pid) });
      return { pid, method: "api", success: true, attempts: attempt + 1 };
    } catch (e) {
      lastErr = e;
      if (attempt < 2) await new Promise((r) => setTimeout(r, 250 * (attempt + 1)));
    }
  }
  console.warn(`[policy:delete] PID ${pid} API failed after 3 tries (${lastErr.message}), trying SSH fallback`);
  const ok = await sshCleanupIptablesRule(pid);
  return { pid, method: "ssh", success: ok, apiError: lastErr.message };
}

// Service-to-domain mapping (screen-time skill compatibility)
const SERVICE_DOMAINS = {
  youtube: ["youtube.com", "googlevideo.com", "ytimg.com", "youtube-nocookie.com"],
  tiktok: ["tiktok.com", "tiktokv.com", "musical.ly", "tiktokcdn.com"],
  instagram: ["instagram.com", "cdninstagram.com"],
  snapchat: ["snapchat.com", "snap.com", "sc-cdn.net"],
  twitter: ["twitter.com", "x.com", "twimg.com"],
  reddit: ["reddit.com", "redd.it", "redditstatic.com"],
  facebook: ["facebook.com", "fbcdn.net", "fb.com", "facebook.net"],
  pinterest: ["pinterest.com", "pinimg.com"],
  bluesky: ["bsky.app", "bsky.social"],
  tumblr: ["tumblr.com"],
  twitch: ["twitch.tv", "twitchcdn.net", "jtvnw.net"],
  discord: ["discord.com", "discordapp.com", "discord.gg", "discord.media"],
  whatsapp: ["whatsapp.com", "whatsapp.net"],
  telegram: ["telegram.org", "t.me", "telegram.me"],
  steam: ["steampowered.com", "steamcommunity.com", "steamstatic.com"],
  epicgames: ["epicgames.com", "unrealengine.com"],
  roblox: ["roblox.com", "rbxcdn.com"],
  minecraft: ["minecraft.net", "mojang.com"],
  fortnite: ["fortnite.com", "epicgames.com"],
  tinder: ["tinder.com", "gotinder.com"],
  onlyfans: ["onlyfans.com"],
  // Streaming services (for screen-time service-level blocking)
  netflix: ["netflix.com", "nflxvideo.net", "nflximg.net", "nflxext.com", "nflxso.net"],
  disney: ["disneyplus.com", "disney-plus.net", "bamgrid.com", "dssott.com", "disney.io", "disneystreaming.com"],
  amazon_prime: ["primevideo.com", "amazonvideo.com", "aiv-cdn.net", "aiv-delivery.net", "atv-ps.amazon.com"],
  apple_tv_plus: ["tv.apple.com", "play.itunes.apple.com", "hls.itunes.apple.com", "uts-api.itunes.apple.com"],
  crave: ["crave.ca"]  /* 2026-05-17: removed 9c9media + akamaized — they are Bell Media SHARED CDN (Crave+Bell Fibe+TSN+CTV all use them). Blocking under crave inadvertently killed Bell Fibe 2026-05-16 23:30 curfew. crave.ca is enough since Crave app needs it to auth. */,
  hulu: ["hulu.com", "hulustream.com", "huluim.com", "hbonow.com", "hbomax.com", "max.com"],
  paramount: ["paramountplus.com", "cbsi.com", "cbsaavideo.com", "pplusstatic.com"],
  spotify: ["spotify.com", "scdn.co", "spotifycdn.com", "audio-ak-spotify-com.akamaized.net"],
  peacock: ["peacocktv.com", "nbcuni.com"],
  plex: ["plex.tv", "plex.direct"],
  crunchyroll: ["crunchyroll.com", "crunchyrollcdn.com", "vrv.co", "cr-unblocker.com"],
  /* sanctum-suspects-2026-07-24: usual-suspect streamers (Dan). First-party
     domains only — never shared CDNs (see crave note above, 2026-05-16 Bell Fibe kill). */
  max: ["max.com", "hbomax.com", "hbo.com"],
  tubi: ["tubitv.com", "adrise.tv"],
  hidive: ["hidive.com"],
  funimation: ["funimation.com"],
  pluto_tv: ["pluto.tv"],
  crackle: ["crackle.com"],
  vudu: ["vudu.com"],
  dailymotion: ["dailymotion.com"],
  vimeo: ["vimeo.com", "vimeocdn.com"],
  kick: ["kick.com"],
  viki: ["viki.com"],
  discovery_plus: ["discoveryplus.com"],
  tou_tv: ["tou.tv"],
  noovo: ["noovo.ca"],

  // 2026-05-16: Bell Fibe TV — Canadian IPTV. Whitelisted on Apple TVs during
  // curfew so the operator can watch hockey games while other streaming apps
  // (Netflix/YouTube/Disney/etc.) stay blocked.
  //
  // First-floor TVs had stale 2026-04-18 streaming policies that included
  // capi.9c9media.com + pe-ak-vp01a-9c9media.akamaized.net — Bell Media's
  // video pipeline (TSN/RDS/Fibe TV live + VOD). They broke Bell Fibe on
  // 2026-05-15 hockey night. FW MSP delete is degraded so we cannot remove
  // the blocks; instead we issue action=allow rules using this list, which
  // takes precedence over the blocks.
  //
  // bell.ca (broad) covers auth/EPG; subdomains pinned for clarity.
  // 9c9media + akamaized entries are exact hostnames seen blocked in the
  // wild; add more as new failure modes surface.
  bell_fibe: [
    // Bell auth + EPG + general
    "bell.ca",
    "bellcdn.com",
    "bellnetcdn.com",
    "fibe.bell.ca",
    "ott.bell.ca",
    "epg.bell.ca",
    "sl.bell.ca",
    "sl.fibe.bell.ca",
    "tvaccess.bell.ca",
    "mss.bell.ca",
    "mobile-tv.bell.ca",
    // Bell Media video pipeline (9c9media powers Fibe TV live + VOD)
    "9c9media.com",
    "capi.9c9media.com",
    "pe-ak-vp01a-9c9media.akamaized.net",
    // Bell sports brands (hockey content sources)
    "tsn.ca",
    "rds.ca",
    "ctv.ca",
    "noovo.ca",
  ],
};


// ─── HomeKit Safety Doctrine — 2026-05-17 ──────────────────────────────
// HARD GUARANTEE: no service-block rule may ever interfere with HomeKit
// local-network functionality. Service-block uses DNS rules only; LAN-local
// traffic (mDNS, AirPlay, HAP) bypasses DNS entirely. Enforced BOTH at bridge
// startup (for SERVICE_DOMAINS) AND dynamically on POST /host/:mac/rules and
// POST /rules so raw domain targets can never bypass HomeKit/LAN safety.
const HOMEKIT_FORBIDDEN_PATTERNS = [
  // Private IPv4 ranges (RFC 1918) — would constitute LAN-internal block
  /^10\./,
  /^192\.168\./,
  /^172\.(1[6-9]|2\d|3[0-1])\./,
  // Multicast — mDNS / Bonjour / SSDP
  /^224\./,
  /^FF02:/i,
  // .local TLD — mDNS
  /\.local$/i,
  // HomeKit-specific endpoints ONLY — these are the ones HomeKit
  // local + remote auth + push depend on. Broad apple.com is NOT here
  // because legitimate streaming services (Apple TV+ at tv.apple.com)
  // need to be blockable. Same logic for icloud.com — only HomeKit-
  // adjacent subdomains are sacred.
  /(^|\.)homekit\./i,
  /(^|\.)gateway\.icloud\.com$/i,
  /(^|\.)push\.apple\.com$/i,  // APNS — HomeKit notifications
  /(^|\.)courier\.push\.apple\.com$/i,
  /(^|\.)mesu\.apple\.com$/i,   // HomeKit hub firmware
  /(^|\.)hkfact\.apple\.com$/i,
  /(^|\.)hap\./i,                    // HomeKit Accessory Protocol
];

function findHomeKitViolation(domain) {
  if (typeof domain !== "string") return "non-string domain";
  for (const pat of HOMEKIT_FORBIDDEN_PATTERNS) {
    if (pat.test(domain)) return String(pat);
  }
  return null;
}

function isValidDnsTarget(target) {
  return (
    typeof target === "string" &&
    target.length >= 1 &&
    target.length <= 253 &&
    !/^\.|\.$|\.\./.test(target) &&
    /^[a-z0-9*][a-z0-9.*-]*$/i.test(target)
  );
}

(function validateNoHomeKitImpact() {
  const violations = [];
  for (const [service, domains] of Object.entries(SERVICE_DOMAINS)) {
    if (!Array.isArray(domains)) continue;
    for (const d of domains) {
      if (typeof d !== "string") continue;
      const hit = findHomeKitViolation(d);
      if (hit) {
        violations.push(`${service}: "${d}" matches ${hit}`);
      }
    }
  }
  if (violations.length > 0) {
    console.error("FATAL: HomeKit-safety violation in SERVICE_DOMAINS:");
    for (const v of violations) console.error("  - " + v);
    console.error("Refusing to start bridge. Edit deployed/firewalla-bridge.js " +
                  "to remove the offending entries, then restart.");
    process.exit(2);
  }
  console.log(`[startup] HomeKit-safety check: ${Object.keys(SERVICE_DOMAINS).length} services validated, no LAN/mDNS/Apple/iCloud/HomeKit collisions`);
})();

// --- SDK initialization ---

let fwGroup = null;
let sdkReady = false;
let sdkError = null;

async function initSDK() {
  try {
    // Dynamic import for ESM node-firewalla from the firewalla project's node_modules
    const { FWGroupApi } = await import(
      path.join(NODE_MODULES, "node-firewalla", "lib", "esm", "api", "index.js")
    );
    const { FWGroup } = await import(
      path.join(NODE_MODULES, "node-firewalla", "lib", "esm", "models", "index.js")
    );
    const { SecureUtil } = await import(
      path.join(NODE_MODULES, "node-firewalla", "lib", "esm", "utils", "index.js")
    );

    // Load keys
    const pubKeyPath = path.join(KEY_DIR, "etp.public.pem");
    const privKeyPath = path.join(KEY_DIR, "etp.private.pem");
    SecureUtil.importKeyPair(pubKeyPath, privKeyPath);
    console.log("[sdk] Keys loaded from", KEY_DIR);

    // Reconstruct FWGroup. localIp is discovered, NOT read from group.json
    // — that's the field that drifted on 2026-04-25 when the LAN moved
    // from 192.168.1.0/24 to 192.168.2.0/24. (ip-allow: historical incident note)
    const groupData = JSON.parse(fs.readFileSync(path.join(KEY_DIR, "group.json"), "utf-8"));
    const discovered = await discoverFirewallaIp();
    if (discovered) {
      fwState.ip = discovered.ip;
      fwState.source = discovered.source;
      writeTopologyCache();
      console.log(`[discovery] Firewalla at ${discovered.ip} (via ${discovered.source})`);
    } else {
      console.warn(`[discovery] Firewalla unreachable on every path — bridge will run in degraded mode and re-discover every 60s`);
      fwState.source = "none";
      // Use group.json localIp as a placeholder so SDK ctor doesn't blow up;
      // calls will fail until rediscovery succeeds.
      fwState.ip = groupData.localIp;
    }
    fwGroup = new FWGroup(
      groupData.gid,
      groupData.eid,
      groupData.aid,
      groupData.symmetricKeyCipher,
      groupData.name,
      fwState.ip
    );
    console.log("[sdk] FWGroup reconstructed, IP:", fwGroup.localIp);

    // Store references for later use
    global._fw = { FWGroupApi, SecureUtil, FWGroup, fwGroup };

    // Import message types
    const models = await import(
      path.join(NODE_MODULES, "node-firewalla", "lib", "esm", "models", "index.js")
    );
    global._fwModels = models;

    // Import services
    const services = await import(
      path.join(NODE_MODULES, "node-firewalla", "lib", "esm", "services", "index.js")
    );
    global._fwServices = services;

    // Login to cloud API to get auth token (needed for encrypted P2P).
    //
    // 2026-07-29: Firewalla's cloud accepted TCP on :443 in 75ms and then never
    // answered HTTP. A bare `await FWGroupApi.login()` hung forever, so initSDK
    // never returned: sdkReady stayed false, sdkError stayed null (nothing threw,
    // it was still waiting), and every SDK call failed with "SDK not ready" and
    // no stated reason. Worse, init only ever ran once at startup — so the bridge
    // could not recover when their cloud came back, and a restart during someone
    // else's outage became our unrecoverable outage.
    //
    // Bounded attempt, then heal in the background. The bridge now says WHY it is
    // degraded and comes back on its own the moment the cloud answers.
    const email = process.env.FIREWALLA_SDK_EMAIL || "bridge@sanctum.local";
    const LOGIN_TIMEOUT_MS = 20000;
    const LOGIN_RETRY_MS = 60000;

    const tryLogin = () => Promise.race([
      FWGroupApi.login(email),
      new Promise((_, rej) =>
        setTimeout(() => rej(new Error(`cloud login timed out after ${LOGIN_TIMEOUT_MS}ms`)),
                   LOGIN_TIMEOUT_MS)),
    ]);

    try {
      await tryLogin();
      console.log("[sdk] Authenticated with Firewalla cloud");
      sdkReady = true;
      sdkError = null;
      console.log("[sdk] SDK initialized successfully");
    } catch (e) {
      sdkError = `cloud login unavailable: ${e.message} (retrying every ${LOGIN_RETRY_MS / 1000}s)`;
      console.warn(`[sdk] ${sdkError}`);
      const retry = setInterval(async () => {
        if (sdkReady) return clearInterval(retry);
        try {
          await tryLogin();
          sdkReady = true;
          sdkError = null;
          clearInterval(retry);
          console.log("[sdk] cloud login recovered — SDK ready");
          refreshBoxInfo().catch(() => {});
        } catch (err) {
          sdkError = `cloud login unavailable: ${err.message} (retrying)`;
        }
      }, LOGIN_RETRY_MS);
      if (retry.unref) retry.unref();
    }
    // Warm the box-info cache (model/mode/firmware) in the background — never
    // blocks init; /health + /info read whatever's cached.
    refreshBoxInfo().then(
      () => console.log("[sdk] box-info:", boxInfo ? `${boxInfo.modelDisplay || boxInfo.model} ${boxInfo.version} mode=${boxInfo.mode}` : "unavailable"),
      (e) => console.warn("[sdk] box-info refresh failed:", e.message),
    );
  } catch (err) {
    sdkError = err.message;
    console.error("[sdk] Init failed:", err.message, err.stack);
  }
}

// --- Helper: send command to Firewalla, with adaptive rediscovery ---

async function rebuildFwGroup(newIp) {
  const { FWGroup } = global._fw;
  const groupData = JSON.parse(fs.readFileSync(path.join(KEY_DIR, "group.json"), "utf-8"));
  fwGroup = new FWGroup(
    groupData.gid,
    groupData.eid,
    groupData.aid,
    groupData.symmetricKeyCipher,
    groupData.name,
    newIp
  );
  global._fw.fwGroup = fwGroup;
  fwState.ip = newIp;
  writeTopologyCache();
  console.log(`[discovery] FWGroup re-pointed at ${newIp}`);
}

async function rediscoverIfStale(reason) {
  const found = await discoverFirewallaIp();
  if (!found) {
    console.warn(`[discovery] ${reason} — no Firewalla path found this round`);
    return;
  }
  // Always refresh the source field on success — the discovered IP may
  // match our current one (e.g., bootstrap fallback turned out to work),
  // in which case we still want /health to report the real path rather
  // than a stale "none". Then rebuild the SDK group only if the IP changed.
  fwState.source = found.source;
  writeTopologyCache();
  if (found.ip !== fwState.ip) {
    await rebuildFwGroup(found.ip);
    console.log(`[discovery] auto-recovery: ${reason} → ${found.ip} (via ${found.source})`);
  } else {
    console.log(`[discovery] confirmed: ${reason} → ${found.ip} (via ${found.source})`);
  }
}

// Generic SDK-call health tracker. Any async path that ultimately reaches
// Firewalla (sendMessageToBox, HostService, NetworkService, …) goes through
// this so /health.discovery.last_success is the truth, not just sendWithHealth's
// view. Apple-like ergonomics for callers, military-grade observability for ops.
async function trackedSdkCall(fn, kind) {
  try {
    const result = await fn();
    fwState.lastSuccess = Date.now();
    fwState.consecutiveFails = 0;
    fwState.lastError = null;
    return result;
  } catch (err) {
    fwState.consecutiveFails += 1;
    fwState.lastError = `${kind}: ${err.message}`;
    if (fwState.consecutiveFails >= REDISCOVER_AFTER_FAILS) {
      await rediscoverIfStale(`${fwState.consecutiveFails} consecutive ${kind} failures`);
      fwState.consecutiveFails = 0;  // fresh budget after rediscovery
    }
    throw err;
  }
}

// Box-side blips that used to 500 the whole request and page "enforcement
// DOWN" (nightly 22:30 winddown + 2026-08-20 09:23 path flap):
//   "Initializing Firewalla Device, please try later" — FireMain restarting
//   ECONNRESET / ETIMEDOUT / ENETUNREACH — encipher path to the box
function isRetryableBoxError(err) {
  const msg = String((err && (err.message || err.msg || err.error)) || err || "");
  return /initializing firewalla device/i.test(msg)
      || /please try later/i.test(msg)
      || /econnreset/i.test(msg)
      || /etimedout/i.test(msg)
      || /enetunreach/i.test(msg)
      || /socket hang up/i.test(msg);
}

async function withBoxRetry(fn, kind) {
  const tries = Math.max(1, parseInt(process.env.FIREWALLA_BOX_RETRY_TRIES || "3", 10) || 3);
  const delayMs = Math.max(0, parseInt(process.env.FIREWALLA_BOX_RETRY_DELAY_MS || "1500", 10) || 0);
  let last;
  for (let i = 0; i < tries; i++) {
    try {
      return await fn();
    } catch (e) {
      last = e;
      if (!isRetryableBoxError(e) || i === tries - 1) throw e;
      console.warn(`[retry] ${kind} ${i + 1}/${tries}: ${e && e.message || e}`);
      if (delayMs) await new Promise((r) => setTimeout(r, delayMs * (i + 1)));
    }
  }
  throw last;
}

// Last-good GET /hosts inventory. Served with stale:true when getAll fails
// so presence/reconcile keep a picture instead of HTTP 500 → breaker.
const HOSTS_CACHE_MAX_AGE_MS = parseInt(process.env.FIREWALLA_HOSTS_CACHE_MS || String(10 * 60 * 1000), 10) || 0;
let hostsCache = { at: 0, payload: null };

function clearHostsCache() {
  hostsCache = { at: 0, payload: null };
}

async function sendWithHealth(buildMsg, kind) {
  const { FWGroupApi } = global._fw;
  return trackedSdkCall(
    () => withBoxRetry(() => FWGroupApi.sendMessageToBox(fwGroup, buildMsg()), kind),
    kind,
  );
}

async function sendCmd(item, value = {}, target = "0.0.0.0") {
  const { FWCmdMessage } = global._fwModels;
  return sendWithHealth(() => new FWCmdMessage(item, value, target), `cmd:${item}`);
}

async function sendGet(item, value = {}) {
  const { FWGetMessage } = global._fwModels;
  return sendWithHealth(() => new FWGetMessage(item, value), `get:${item}`);
}

async function sendSet(item, value = {}, target = "0.0.0.0") {
  const { FWMessage } = global._fwModels;
  return sendWithHealth(() => new FWMessage("set", { item, value }, target), `set:${item}`);
}

// ─── Block-state derivation (model-agnostic, no acl inversion) ──────────────
// In Firewalla, `acl:false` EXEMPTS a device from enforcement (a bypass set) —
// it is NOT "blocked". The real, cross-model block primitive is a policy of
// {type:"mac", action:"block", target:<MAC>}. So "is this device blocked?" is
// answered by the presence of such a policy, never by the acl field.
// Cache the box policy list briefly so a burst of /host reads (the screen-time
// reconciler probes every managed device) shares one box round-trip.
let _polCache = { at: 0, data: null };
async function getPoliciesCached(maxAgeMs = 3000) {
  const now = Date.now();
  if (_polCache.data && now - _polCache.at < maxAgeMs) return _polCache.data;
  const raw = await sendGet("policies", {});
  _polCache = { at: now, data: raw };
  return raw;
}
// policyList + blockedMacSet now live in firewalla-bridge-policy.js
// (pure, unit-tested in tests/test_firewalla_bridge_policy.js).
async function macIsBlocked(mac) {
  try {
    _polCache.data = null; // fresh read for closed-loop verification
    return blockedMacSet(await getPoliciesCached()).has(mac.toUpperCase());
  } catch (_) {
    return null; // unknown — caller decides how to treat
  }
}

// ─── Box capability awareness (model-agnostic; "knows what box it's on") ─────
// The box exposes its identity over encipher: FWInitMessage → mode/model/
// version/branch; sysInfo → human Model/Version. Cached (5 min) so /health
// stays fast; refreshed in the background, never on the hot path.
const BOXINFO_TTL_MS = 5 * 60 * 1000;
let boxInfo = null;
let boxInfoAt = 0;
async function refreshBoxInfo() {
  if (!sdkReady || !fwGroup) return null;
  const { FWGroupApi } = global._fw;
  const { FWInitMessage } = global._fwModels;
  const init = await FWGroupApi.sendMessageToBox(fwGroup, new FWInitMessage("0.0.0.0"));
  // Stash the feature/tag/network/policy slices for the projection routes
  // (GET /features, /tags, /network-profiles) — the init message is the ONLY
  // bridge-readable source of feature state (the /raw get verbs for
  // features/sysFeatures/init are all "unsupported action" on the box).
  stashInitCache(init);
  let release = {};
  try { release = (await sendGet("sysInfo")).releaseInfo || {}; } catch (_) {}
  boxInfo = {
    model: init && init.model || null,                 // e.g. "goldpro"
    modelDisplay: release.Model || (init && init.model) || null, // "Gold Pro"
    mode: init && init.mode || null,                   // router | dhcp | spoof | ...
    version: init && init.version || release.Version || null,
    branch: init && init.branch || null,
    releaseType: init && init.releaseType || null,
    buildVersion: release.Version || null,
    buildDate: release.BuildDate || null,
    routerMode: !!(init && init.mode === "router"),
  };
  boxInfoAt = Date.now();
  return boxInfo;
}
async function getBoxInfo() {
  if (boxInfo && Date.now() - boxInfoAt < BOXINFO_TTL_MS) return boxInfo;
  try { await refreshBoxInfo(); } catch (e) { /* keep stale; report what we have */ }
  return boxInfo;
}

// ─── Init-payload cache (dns-floor additive, 2026-06-10) ────────────────────
// The init payload is heavy (~484KB / 0.6s observed live), so every projection
// route serves from this 5-min cache; only `?fresh=1`, TTL expiry, or a
// mutation-driven invalidation triggers a re-init. Never let every caller
// force fresh.
let initCache = null;
function stashInitCache(init) {
  if (!init || typeof init !== "object") return;
  initCache = {
    at: Date.now(),
    runtimeFeatures: init.runtimeFeatures || {},
    runtimeDynamicFeatures: init.runtimeDynamicFeatures || {},
    policy: init.policy || {},
    tags: init.tags || {},
    networkProfiles: init.networkProfiles || [],
    policyRules: init.policyRules || [],
    dohConfig: init.dohConfig || null,
    safeSearchConfig: init.safeSearchConfig || null,
  };
}
function invalidateInitCache(reason) {
  initCache = null;
  // System policy rides the same init payload — keep the two caches coherent.
  _sysPolicyCache = { at: 0, data: null };
  if (reason) console.log(`[init-cache] invalidated: ${reason}`);
}
async function getInitCache({ fresh = false } = {}) {
  if (!fresh && initCache && Date.now() - initCache.at < BOXINFO_TTL_MS) return initCache;
  await refreshBoxInfo(); // stashes initCache as a side effect
  return initCache;
}
// Observed feature state from the init cache: a dynamic flag wins over the
// static runtimeFeatures bool (dynamic flags are how enableFeature lands).
// Returns true/false, or null when the cache simply doesn't carry the name —
// "can't check" must never masquerade as "off".
function observedFeatureState(cache, name) {
  if (!cache) return null;
  const dyn = cache.runtimeDynamicFeatures || {};
  if (Object.prototype.hasOwnProperty.call(dyn, name)) {
    const v = dyn[name];
    return v === true || v === 1 || v === "1" || v === "on" || v === "true";
  }
  const stat = (cache.runtimeFeatures || {})[name];
  return typeof stat === "boolean" ? stat : null;
}

// ─── Policy-write boundary validation (dns-floor additive) ──────────────────
// Allowlist for /policy/system, /network/:uuid/policy, /tag/:uid/policy.
// app/dnsmasq/vpn are deliberately EXCLUDED until their write shapes are
// verified (processorMap side-effect risk); __proto__ and any other hostile
// key dies here too, BEFORE any SDK call.
const SYSTEM_POLICY_KEY_ALLOWLIST = new Set(["safeSearch", "family", "adblock", "doh", "unbound"]);
function validatePolicyBody(body) {
  if (!body || typeof body !== "object" || Array.isArray(body)) {
    return { error: "JSON object body required" };
  }
  const keys = Object.keys(body);
  if (keys.length === 0) {
    return { error: "at least one policy key required", allowed: [...SYSTEM_POLICY_KEY_ALLOWLIST] };
  }
  for (const k of keys) {
    if (!SYSTEM_POLICY_KEY_ALLOWLIST.has(k)) {
      return { error: `policy key not allowed: ${JSON.stringify(k)}`, allowed: [...SYSTEM_POLICY_KEY_ALLOWLIST] };
    }
    const v = body[k];
    const isPlainObject = typeof v === "object" && v !== null && !Array.isArray(v);
    if (typeof v !== "boolean" && !isPlainObject) {
      return { error: `policy value for ${JSON.stringify(k)} must be a boolean or object` };
    }
  }
  return { updates: keys.map((k) => [k, body[k]]) };
}
const NETWORK_UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
// Known network uuids from the cached init payload — shape-defensive (array
// of profiles or object keyed by uuid), lowercased for comparison.
function cachedNetworkUuids(cache) {
  const out = new Set();
  const nps = cache && cache.networkProfiles;
  if (Array.isArray(nps)) {
    for (const p of nps) {
      if (p && typeof p.uuid === "string") out.add(p.uuid.toLowerCase());
    }
  } else if (nps && typeof nps === "object") {
    for (const [k, v] of Object.entries(nps)) {
      if (NETWORK_UUID_RE.test(k)) out.add(k.toLowerCase());
      if (v && typeof v.uuid === "string") out.add(v.uuid.toLowerCase());
    }
  }
  return out;
}
// `monitored` (spoof on) per host — in router mode all LAN traffic is forced
// through the box so blocks enforce regardless; only meaningful in spoof/simple.
function hostMonitored(h) {
  const m = h && h.policy && h.policy.monitor;
  return typeof m === "undefined" ? null : m === true;
}
const QOS_MODELS = new Set(["purple", "navy", "gold", "goldpro", "gse", "pse"]);

// System policy (the box-wide Smart Queue switch lives at policy:system.qos).
// With the engine OFF the box silently DROPS per-device qos rules at create
// time (observed 2026-06-10: pids assigned then vanished) — so wind-down
// callers must gate on qos_engine, and /system/qos flips it deliberately.
let _sysPolicyCache = { at: 0, data: null };
async function getSystemPolicy(maxAgeMs = 60000) {
  // netbot's GET "policy" fetches a RULE by pid; the box-wide policy object
  // (qos/vpn/dns toggles) rides in the init payload, same call refreshBoxInfo
  // uses. Init is heavy — cache it.
  if (!_sysPolicyCache.data || Date.now() - _sysPolicyCache.at > maxAgeMs) {
    const { FWGroupApi } = global._fw;
    const { FWInitMessage } = global._fwModels;
    const init = await FWGroupApi.sendMessageToBox(fwGroup, new FWInitMessage("0.0.0.0"));
    _sysPolicyCache = { at: Date.now(), data: (init && init.policy) || {} };
  }
  return _sysPolicyCache.data || {};
}
async function getQosEngineState() {
  try {
    const q = (await getSystemPolicy()).qos;
    return q && typeof q.state === "boolean" ? q.state : null;
  } catch (_) {
    return null; // unknown — never guess
  }
}

function capabilities() {
  return {
    dns_block_api: true,            // domain/device blocks via encipher policy API
    qos: boxInfo ? QOS_MODELS.has(boxInfo.model) : null, // wind-down throttle support
    custom_dns_ssh_required: true,  // arbitrary A-records have no encipher verb (documented residual)
    box_mode: boxInfo ? boxInfo.mode : null,
    router_mode: boxInfo ? boxInfo.mode === "router" : null,
    // In router mode, enforcement does not depend on per-device spoof.
    enforcement_ready: boxInfo ? boxInfo.mode === "router" : null,
  };
}

// --- Auth middleware ---

// Constant-time string compare. Guards length first (crypto.timingSafeEqual
// throws on length mismatch) so it may leak the *length* of the expected value
// but never the byte-position of the first mismatch — closes the early-return
// timing side channel that `a === b` opens on the bearer token (2026-06-28
// bridge-harden).
function timingSafeEqualStr(a, b) {
  const ab = Buffer.from(String(a));
  const bb = Buffer.from(String(b));
  if (ab.length !== bb.length) return false;
  return crypto.timingSafeEqual(ab, bb);
}

function authenticate(req) {
  const authHeader = req.headers["authorization"] || "";
  return timingSafeEqualStr(authHeader, `Bearer ${AUTH_TOKEN}`);
}

// ── Auth-failure rate-limit + lockout (in-memory) ───────────────────────────
// Brute-forcing a 401 should not be free. Per-peer counter: AUTH_FAIL_LIMIT
// failures inside AUTH_FAIL_WINDOW_MS arms an AUTH_LOCKOUT_MS lockout. Network
// peers are then hard-locked with 429 + Retry-After; loopback peers keep 401
// (see the auth gate for the rationale) but are still counted + alerted. Force-
// Flow tails the bridge log for the "[auth][lockout]" warning and can escalate.
// State is process-local (single bridge process) and self-cleans on success +
// on a size-cap sweep, so it cannot grow unbounded. (2026-06-28 bridge-harden.)
const AUTH_FAIL_LIMIT   = 5;
const AUTH_FAIL_WINDOW_MS = 60 * 1000;
const AUTH_LOCKOUT_MS   = 5 * 60 * 1000;
const authFailures = new Map(); // peerIp -> { fails, firstAt, lockedUntil }

// --- Route helpers ---
const MAX_BODY_BYTES = 1024 * 1024; // 1 MiB cap to prevent unbounded memory DoS

function parseBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    let settled = false;
    req.on("data", (chunk) => {
      if (settled) return;
      const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
      total += buf.length;
      if (total > MAX_BODY_BYTES) {
        settled = true;
        const err = new Error("Request body too large");
        err.statusCode = 413;
        req.resume();
        return reject(err);
      }
      chunks.push(buf);
    });
    req.on("end", () => {
      if (settled) return;
      settled = true;
      if (total === 0) return resolve({});
      try {
        resolve(JSON.parse(Buffer.concat(chunks, total).toString("utf8")));
      } catch (e) {
        const err = new Error("Invalid JSON body");
        err.statusCode = 400;
        reject(err);
      }
    });
    req.on("error", (e) => {
      if (settled) return;
      settled = true;
      reject(e);
    });
  });
}

function sendJSON(res, status, data) {
  res.writeHead(status, { "Content-Type": "application/json" });
  res.end(JSON.stringify(data));
}

function matchRoute(pathname, pattern) {
  // Simple route matcher: /host/:mac/policy → regex
  const paramNames = [];
  const regex = new RegExp(
    "^" +
      pattern.replace(/:([^/]+)/g, (_, name) => {
        paramNames.push(name);
        return "([^/]+)";
      }) +
      "$"
  );
  const match = pathname.match(regex);
  if (!match) return null;
  const params = {};
  paramNames.forEach((name, i) => (params[name] = decodeURIComponent(match[i + 1])));
  return params;
}

// --- Request handler ---

function parseRequestUrl(rawUrl) {
  const u = new URL(String(rawUrl || "/"), "http://bridge.local");
  const query = Object.create(null);
  for (const [k, v] of u.searchParams.entries()) {
    if (k in query) {
      query[k] = Array.isArray(query[k]) ? [...query[k], v] : [query[k], v];
    } else {
      query[k] = v;
    }
  }
  return { pathname: u.pathname, query };
}

async function handleRequest(req, res) {
  let parsed;
  try {
    parsed = parseRequestUrl(req.url);
  } catch (_) {
    return sendJSON(res, 400, { error: "Invalid request URL" });
  }
  const pathname = parsed.pathname;
  const method = req.method;

  // Health check. UNAUTHENTICATED callers get a minimal, non-disclosive
  // liveness signal only ({status}) — no GID / firmware / internal IP /
  // discovery topology, which the old unauth payload leaked to anyone who
  // could reach the port (2026-06-28 bridge-harden). AUTHENTICATED callers
  // still get the full diagnostic payload — the Holocron drift panel and the
  // /health contract test depend on sdkReady + discovery, so detail is kept
  // behind the bearer rather than removed.
  if (pathname === "/health" && method === "GET") {
    const healthy = sdkReady && fwState.consecutiveFails < REDISCOVER_AFTER_FAILS;
    if (!authenticate(req)) {
      return sendJSON(res, healthy ? 200 : 503, { status: healthy ? "ok" : "degraded" });
    }
    // Authenticated: full diagnostics. Non-blocking box-info refresh — never
    // blocks the health poll, and only an authenticated caller can trigger it.
    if (sdkReady && (!boxInfo || Date.now() - boxInfoAt > BOXINFO_TTL_MS)) {
      refreshBoxInfo().catch(() => {});
    }
    return sendJSON(res, healthy ? 200 : 503, {
      status: healthy ? "ok" : "degraded",
      sdkReady,
      sdkError,
      firewalla: fwGroup ? { ip: fwGroup.localIp, gid: fwGroup.gid } : null,
      // Model-agnostic box identity (cached; null until first refresh).
      box: boxInfo ? { ...boxInfo, ip: fwState.ip, gid: fwGroup ? fwGroup.gid : null } : null,
      capabilities: capabilities(),
      discovery: {
        ip: fwState.ip,
        source: fwState.source,
        last_discovery_iso: fwState.lastDiscovery ? new Date(fwState.lastDiscovery).toISOString() : null,
        last_success_iso:   fwState.lastSuccess   ? new Date(fwState.lastSuccess).toISOString()   : null,
        seconds_since_success: fwState.lastSuccess ? Math.round((Date.now() - fwState.lastSuccess) / 1000) : null,
        consecutive_fails: fwState.consecutiveFails,
        last_error: fwState.lastError,
      },
    });
  }

  // All other endpoints require auth — with a per-peer auth-failure counter so
  // a bearer brute-force is not free. (2026-06-28 bridge-harden.)
  //
  // A VALID token is checked first and always proceeds (clearing the peer's
  // failure record), so a legitimate client is NEVER locked out — only wrong/
  // missing tokens accrue failures. Once a peer crosses AUTH_FAIL_LIMIT within
  // AUTH_FAIL_WINDOW_MS we (a) emit a "[auth][lockout]" warning that the Force-
  // Flow log tail escalates, and (b) hard-lock NETWORK peers with 429 +
  // Retry-After for AUTH_LOCKOUT_MS. Loopback peers keep the plain 401 (the
  // bridge binds 127.0.0.1; a loopback caller is already on the box and can
  // read the token file regardless — a 429 there protects nothing) but are
  // still counted + alerted, so a local brute-force still pages Force-Flow.
  const _peerIp = req.socket.remoteAddress || "unknown";
  const _isLoopback = _peerIp === "127.0.0.1" || _peerIp === "::1" || _peerIp === "::ffff:127.0.0.1";
  if (!authenticate(req)) {
    const now = Date.now();
    let rec = authFailures.get(_peerIp);
    if (!rec || (now - rec.firstAt > AUTH_FAIL_WINDOW_MS && rec.lockedUntil < now)) {
      rec = { fails: 0, firstAt: now, lockedUntil: 0 }; // fresh window
    }
    rec.fails += 1;
    if (rec.fails >= AUTH_FAIL_LIMIT && rec.lockedUntil < now) {
      rec.lockedUntil = now + AUTH_LOCKOUT_MS;
    }
    const locked = rec.lockedUntil > now;
    if (locked) {
      console.warn(`[auth][lockout] ${_peerIp} locked out (${rec.fails} failed attempts) — Force-Flow alert; ${method} ${pathname}`);
    } else {
      console.warn(`[auth] rejected ${method} ${pathname} from ${_peerIp} (fail ${rec.fails}/${AUTH_FAIL_LIMIT})`);
    }
    authFailures.set(_peerIp, rec);
    // Opportunistic prune so the map can never grow without bound.
    if (authFailures.size > 512) {
      for (const [k, v] of authFailures) {
        if (v.lockedUntil < now && now - v.firstAt > AUTH_FAIL_WINDOW_MS) authFailures.delete(k);
      }
    }
    if (locked && !_isLoopback) {
      res.setHeader("Retry-After", Math.ceil((rec.lockedUntil - now) / 1000));
      return sendJSON(res, 429, { error: "Too many failed auth attempts; locked out" });
    }
    return sendJSON(res, 401, { error: "Unauthorized" });
  }
  // Auth OK — clear any prior failure record for this peer.
  if (authFailures.has(_peerIp)) authFailures.delete(_peerIp);

  if (!sdkReady) {
    return sendJSON(res, 503, { error: "Firewalla SDK not ready", detail: sdkError });
  }

  // Boundary validation: any /host/:mac path segment MUST be a canonical MAC.
  // A MAC flows into shell (sshExec iptables fallbacks) and the box API, so we
  // reject crafted values ONCE here rather than hand-escaping at each call site
  // — closes the path-parameter injection class for every /host/:mac route.
  {
    const seg = pathname.match(/^\/host\/([^/]+)/);
    if (seg) {
      let m;
      try { m = decodeURIComponent(seg[1]).toUpperCase(); } catch (_) { m = ""; }
      if (!/^[0-9A-F]{2}(:[0-9A-F]{2}){5}$/.test(m)) {
        return sendJSON(res, 400, { error: "Invalid MAC address", mac: seg[1] });
      }
    }
  }

  try {
    // GET /info — full box identity + capabilities + canonical service-domain map.
    // Consumers (screen_time, confgen-sentinel) read SERVICE_DOMAINS from here
    // instead of duplicating a hardcoded copy.
    if (pathname === "/info" && method === "GET") {
      const info = await getBoxInfo();
      const caps = capabilities();
      caps.qos_engine = await getQosEngineState(); // true|false|null(unknown)
      return sendJSON(res, 200, {
        box: info ? { ...info, ip: fwState.ip, gid: fwGroup ? fwGroup.gid : null } : null,
        discovery: { ip: fwState.ip, source: fwState.source },
        capabilities: caps,
        serviceDomains: SERVICE_DOMAINS,
      });
    }

    // GET /hosts — list all devices
    if (pathname === "/hosts" && method === "GET") {
      const { HostService } = global._fwServices;
      const hostService = new HostService(fwGroup);
      // includeRaw=1 attaches the raw SDK host (raw.flowsummary.outbytes) for
      // the bandwidth monitor — one getAll() per poll, opt-in only.
      const includeRaw = !!(parsed.query && parsed.query.includeRaw);
      const shape = (raw, blockedMacs) => {
        const hostList = Array.isArray(raw) ? raw : (raw && raw.hosts) || [];
        return hostList.map((h) => {
          // SDK field rename: older builds used `lastActiveTimestamp`, current
          // builds use `lastActive`. Accept either; if neither is present the
          // device is treated as offline.
          const lastActive = h.lastActive || h.lastActiveTimestamp;
          return {
            mac: h.mac || "",
            ip: h.ipv4Addr || h.ipv4 || h.ip || "",
            name: h.name || h.bname || h.hostname || "",
            online: !!lastActive && (Date.now() / 1000 - lastActive) < 600,
            policy: h.policy || {},
            // Truthful block state, derived from mac-block policy presence
            // (NOT the inverted acl field). See blockedMacSet() above.
            blocked: blockedMacs.has((h.mac || "").toUpperCase()),
            // Spoof/monitor state. In router mode (see /health capabilities) all
            // LAN traffic is forced through the box, so blocks enforce regardless.
            monitored: hostMonitored(h),
            ...(includeRaw ? { raw: h } : {}),
          };
        });
      };
      try {
        const raw = await trackedSdkCall(
          () => withBoxRetry(() => hostService.getAll(), "HostService.getAll"),
          "HostService.getAll",
        );
        // One cached box round-trip → which MACs are mac-block'd right now.
        let blockedMacs = new Set();
        try { blockedMacs = blockedMacSet(await getPoliciesCached()); } catch (_) {}
        const result = shape(raw, blockedMacs);
        const payload = { hosts: result, count: result.length };
        hostsCache = { at: Date.now(), payload };
        return sendJSON(res, 200, payload);
      } catch (e) {
        const age = hostsCache.at ? Date.now() - hostsCache.at : Infinity;
        if (hostsCache.payload && age < HOSTS_CACHE_MAX_AGE_MS) {
          console.warn(`[hosts] serving stale inventory (${Math.round(age / 1000)}s old) after: ${e && e.message || e}`);
          return sendJSON(res, 200, {
            ...hostsCache.payload,
            stale: true,
            stale_ms: age,
          });
        }
        throw e;
      }
    }

    // GET /host/:mac — single device
    let params = matchRoute(pathname, "/host/:mac");
    if (params && method === "GET") {
      const mac = params.mac.toUpperCase();
      const { HostService } = global._fwServices;
      const hostService = new HostService(fwGroup);
      const raw = await trackedSdkCall(
          () => withBoxRetry(() => hostService.getAll(), "HostService.getAll"),
          "HostService.getAll",
        );
      const hostList = Array.isArray(raw) ? raw : (raw && raw.hosts) || [];
      const host = hostList.find(
        (h) => (h.mac || "").toUpperCase() === mac
      );
      if (!host) {
        // Device absent from the box host inventory — it is asleep/offline,
        // NOT necessarily unblocked. The mac-block policy is BOX-level; its
        // truth is the policy list, independent of host presence. The old
        // bare 404 here read as "not blocked" upstream and fueled the
        // 2026-06-09 every-tick false-DRIFT/ESCALATION storm (kids' devices
        // sleep during curfew — the common case, not the edge case).
        let offBlocked = null; // null = policy list unreadable → UNKNOWN
        try { offBlocked = blockedMacSet(await getPoliciesCached()).has(mac); } catch (_) {}
        return sendJSON(res, 200, {
          mac,
          present: false,
          online: false,
          name: null,
          policy: {},
          blocked: offBlocked,
        });
      }
      const lastActive = host.lastActive || host.lastActiveTimestamp;
      // Derive truthful block state from mac-block policy presence (cached).
      // null (not false) when the policy list is unreadable — "can't check"
      // must never masquerade as "not blocked".
      let blocked = null;
      try { blocked = blockedMacSet(await getPoliciesCached()).has(mac); } catch (_) {}
      return sendJSON(res, 200, {
        mac: host.mac,
        present: true,
        ip: host.ipv4Addr || host.ipv4 || host.ip || "",
        name: host.name || host.bname || host.hostname || "",
        online: !!lastActive && (Date.now() / 1000 - lastActive) < 600,
        policy: host.policy || {},
        // `blocked` is the canonical block signal (mac-block policy present),
        // replacing the inverted `policy.acl` reads in screen_time.py.
        blocked,
        monitored: hostMonitored(host),
        raw: host,
      });
    }

    // POST /host/:mac/name — rename a device, and PROVE the name took.
    //
    // Why this exists (2026-07-29): Columbo wrote names straight into the box's
    // redis, and for any ACTIVE device DeviceHook's reconcile quietly undid it —
    // FireMain's in-memory Host.o never learned the name and saved the old one
    // back over it. Columbo's own source says the only guaranteed persist is a
    // FireMain restart; a restart is also what preceded seven household devices
    // being wrongly quarantined that morning, so we do not restart on a timer.
    //
    // netbot has no `host:rename`. It has `host:create`, an UPSERT whose
    // savingKeysMap includes `name` (netbot.js:3368). Routing through it means
    // FireMain performs the write itself, so its in-memory copy is correct and
    // reconcile has nothing stale to save back. util/util.js getPreferredName()
    // returns hostObject.name first, so this is the field the box displays.
    params = matchRoute(pathname, "/host/:mac/name");
    if (params && method === "POST") {
      const mac = params.mac.toUpperCase();
      const body = await parseBody(req);
      const name = typeof body.name === "string" ? body.name.trim() : "";
      if (!name) {
        return sendJSON(res, 400, { error: "name is required (non-empty string)" });
      }
      if (name.length > 64) {
        return sendJSON(res, 400, { error: `name too long (${name.length} > 64)` });
      }

      const { HostService } = global._fwServices;
      const hostService = new HostService(fwGroup);
      const findHost = async () => {
        const raw = await trackedSdkCall(
          () => withBoxRetry(() => hostService.getAll(), "HostService.getAll"),
          "HostService.getAll",
        );
        const list = Array.isArray(raw) ? raw : (raw && raw.hosts) || [];
        return list.find((h) => (h.mac || "").toUpperCase() === mac);
      };

      const before = await findHost();
      if (!before) {
        // Refuse to name a device the box has never seen. Creating a host record
        // from a typo'd MAC would pollute the inventory we are trying to clean.
        return sendJSON(res, 404, { error: "device not found in box inventory", mac });
      }
      const previous = before.name || "";
      if (previous === name) {
        return sendJSON(res, 200, {
          success: true, mac, name, previous, changed: false, verified: true,
          note: "already named this — no write issued",
        });
      }

      await sendCmd("host:create", { host: { mac, name } });
      invalidateInitCache(`POST /host/${mac}/name`);

      // Honest verify. A rename that reports success without reading the value
      // back is indistinguishable from the silent-revert bug this replaces.
      let observed = null;
      let verified = false;
      for (let attempt = 0; attempt < 3 && !verified; attempt++) {
        await new Promise((r) => setTimeout(r, 400 * (attempt + 1)));
        const after = await findHost();
        observed = after ? (after.name || "") : null;
        verified = observed === name;
      }
      return sendJSON(res, verified ? 200 : 502, {
        success: verified,
        mac,
        previous,
        name,
        observed,
        verified,
        changed: true,
        ...(verified ? {} : { error: "write did not read back — treat as NOT renamed" }),
      });
    }

    // POST /host/:mac/policy — set per-device policy
    params = matchRoute(pathname, "/host/:mac/policy");
    if (params && method === "POST") {
      const mac = params.mac.toUpperCase();
      const body = await parseBody(req);

      // Build policy object from body fields
      const policyUpdates = {};
      if ("family" in body) policyUpdates.family = body.family ? 1 : 0;
      if ("adblock" in body) policyUpdates.adblock = body.adblock ? 1 : 0;
      if ("safeSearch" in body) {
        policyUpdates.safeSearch = typeof body.safeSearch === "object"
          ? body.safeSearch
          : { state: !!body.safeSearch };
      }
      if ("ipAllocation" in body) policyUpdates.ipAllocation = body.ipAllocation;

      // Send each policy change as a "set" message to the device
      const results = [];
      for (const [key, value] of Object.entries(policyUpdates)) {
        const result = await sendSet(
          "policy",
          { [key]: value },
          mac
        );
        results.push({ key, value, result });
      }

      // Host policy rides the init payload — keep GET /features et al. honest.
      invalidateInitCache(`POST /host/${mac}/policy`);
      return sendJSON(res, 200, { success: true, mac, policies: results });
    }

    // POST /host/:mac/rules — create domain blocking rules per device
    params = matchRoute(pathname, "/host/:mac/rules");
    if (params && method === "POST") {
      const mac = params.mac.toUpperCase();
      const body = await parseBody(req);
      if ("services" in body && !Array.isArray(body.services)) {
        return sendJSON(res, 400, { error: "services must be an array of strings" });
      }
      const services = body.services || [];
      const action = body.action || "block"; // block or allow
      if (action !== "block" && action !== "allow") {
        return sendJSON(res, 400, { error: "action must be 'block' or 'allow'" });
      }
      const expireAt = Number.isFinite(body.expire) ? Math.floor(body.expire) : null;

      // Expand service names to domains — validate every raw domain against both
      // DNS charset rules and HomeKit/LAN forbidden patterns BEFORE any SDK call.
      const domains = [];
      for (const svc of services) {
        if (typeof svc !== "string" || !svc.trim()) {
          return sendJSON(res, 400, { error: "Invalid service or domain entry", entry: svc });
        }
        const trimmed = svc.trim();
        const svcDomains = Object.prototype.hasOwnProperty.call(SERVICE_DOMAINS, trimmed.toLowerCase())
          ? SERVICE_DOMAINS[trimmed.toLowerCase()]
          : null;
        if (svcDomains) {
          domains.push(...svcDomains);
        } else {
          if (!isValidDnsTarget(trimmed)) {
            return sendJSON(res, 400, { error: "Invalid dns target", target: svc });
          }
          const hkHit = findHomeKitViolation(trimmed);
          if (hkHit) {
            return sendJSON(res, 400, { error: "Forbidden HomeKit/LAN target", target: svc });
          }
          domains.push(trimmed);
        }
      }

      // Create blocking rules for each domain scoped to this device.
      // expire (unix seconds) bounds the rule's lifetime on Firewalla so
      // crashed/restarted enforcers can never leak permanent blocks.
      const results = [];
      let existedCount = 0;
      for (const domain of domains) {
        const policy = {
          type: "dns",
          target: domain,
          action,
          direction: "bidirection",
          dnsmasq_only: true,
          scope: [mac],
          // Provenance: a release deletes only stamped rules (firewalla-bridge-policy.js).
          [OWNER_FIELD]: OWNER_SCREEN_TIME,
        };
        const expireDur = expireAt ? expireEpochToDuration(expireAt) : null;
        if (expireDur) {
          // expire is a DURATION on the box — see expireEpochToDuration.
          // autoDelete: without it the row fossilizes in redis forever
          // (2,014-corpse pile, 2026-06-09); with it AND a mis-sent epoch the
          // delete timer overflowed and fired instantly (2026-06-10).
          policy.expire = expireDur;
          policy.autoDeleteWhenExpires = "1";
        }
        try {
          const result = await sendCmd("policy:create", policy);
          if (result && result.updated === true) {
            // The box had the same rule DISABLED and enabled it instead of creating ours
            // (PolicyManager2.checkAndSave). Since 2026-12-10 the bridge remembers it, and a
            // release of this device puts the operator's rule back to disabled (until then
            // it stayed enabled) or deletes screen-time's own.
            const pid = normalizePid(result.pid);
            if (pid) reenabledLedger.note(pid, mac, `dns:${domain}`);
            console.warn(`[rules] the box re-enabled an existing disabled rule for ${mac} (${domain}, pid ${result.pid}); a release puts it back to disabled`);
            results.push({ domain, pid: result.pid, reenabled: true });
          } else {
            results.push({ domain, pid: result && result.pid });
          }
        } catch (e) {
          if (isAlreadyExistsError(e)) {
            // Idempotent: the box already carries this dns-block (a re-enforce
            // of an active curfew). One conflicting domain used to 500 the
            // WHOLE batch, locking the reconciler into an eternal re-enforce
            // loop (first_floor_appletv, 2026-06-09).
            existedCount += 1;
            results.push({ domain, existed: true });
          } else if (isRetryableBoxError(e)) {
            // Box initializing / encipher path blip after retries. Do not
            // 500 the whole batch (that opened the enforcement breaker every
            // night at 22:30). Report the domain as failed; HTTP stays 200.
            console.warn(`[rules] ${mac} ${domain}: giving up after retries: ${e && e.message || e}`);
            results.push({ domain, error: String((e && e.message) || e), retryable: true });
          } else {
            throw e; // real failures still surface as a 500
          }
        }
      }
      if (existedCount) {
        console.log(`[rules] ${existedCount}/${domains.length} dns-blocks already on the box for ${mac} — idempotent`);
      }

      const retryableErrors = results.filter((r) => r.error).length;
      return sendJSON(res, 200, {
        success: retryableErrors === 0,
        mac,
        services,
        domainsBlocked: domains.length,
        action,
        expire: expireAt,
        results,
        retryable_errors: retryableErrors,
      });
    }


    // POST /policies/purge — bulk-delete policies by pid via the box's
    // policy:batch verb (one encipher message per chunk, proper
    // disableAndDeletePolicy bookkeeping — never raw redis surgery).
    // Built 2026-06-09 to clear 2,014 expired dns-block corpses created
    // before /rules set autoDeleteWhenExpires. Body: {pids: [...], chunk?: 25}.
    if (pathname === "/policies/purge" && method === "POST") {
      const body = await parseBody(req);
      const pids = Array.isArray(body.pids) ? body.pids.map(String) : [];
      if (!pids.length) return sendJSON(res, 400, { error: "pids[] required" });
      const chunkSize = Math.max(1, Math.min(parseInt(body.chunk, 10) || 25, 200));
      const batch = await batchDeletePolicyIds(sendCmd, pids, { chunk: chunkSize });
      const errors = batch.failedPids.length;
      _polCache.data = null; // policy set changed — drop the read cache
      console.log(`[purge] requested=${pids.length} deleted=${batch.deleted} invalid=${batch.invalid} errors=${errors}`);
      return sendJSON(res, 200, { success: errors === 0, requested: pids.length,
        deleted: batch.deleted, invalid: batch.invalid, errors });
    }

    // GET /policies -- list all active policies (optional ?mac= filter)
    if (pathname === "/policies" && method === "GET") {
      const rawMac = parsed.query.mac;
      let upperMac = null;
      if (rawMac !== undefined && rawMac !== "") {
        if (typeof rawMac !== "string" || !/^[0-9A-F]{2}(:[0-9A-F]{2}){5}$/i.test(rawMac)) {
          return sendJSON(res, 400, { error: "Invalid MAC address", mac: rawMac });
        }
        upperMac = rawMac.toUpperCase();
      }
      const raw = await sendGet("policies", {});
      let policies = Array.isArray(raw) ? raw : (raw && raw.policies) || [];
      if (upperMac) {
        policies = policies.filter((p) => {
          // A device is affected if it's in `scope` (dns/category/domain blocks)
          // OR it's the `target` of a device-level rule — mac-type blocks carry
          // the MAC in `target`, not `scope`, so a scope-only filter misses them.
          const scope = p.scope || [];
          if (scope.some((s) => (s || "").toUpperCase() === upperMac)) return true;
          return p.type === "mac" && (p.target || "").toUpperCase() === upperMac;
        });
        // `bridge_owned`: would a release of this MAC (/unrules, /unpause) delete the
        // rule? Computed here, never stored on the box. Lets screen-time tell its own
        // leftovers from rules someone made by hand.
        const cutoff = unstampedCutoff();
        // `restores_disabled`: the box switched this rule of the operator's on for
        // screen-time, and a release puts it back to disabled (`bridge_owned` false: it is
        // never deleted). Screen-time's own rules keep `bridge_owned: true`.
        const switchedOn = new Set(reenabledLedger.forMac(upperMac, "").map((r) => r.pid));
        policies = policies.map((p) => {
          const owned = bridgeOwned(p, upperMac, cutoff);
          if (switchedOn.has(normalizePid(p && p.pid)) && owned !== true) {
            return { ...p, bridge_owned: false, restores_disabled: true };
          }
          return owned === null ? p : { ...p, bridge_owned: owned };
        });
      }
      // Server-side type/action filters so consumers (screen_time conf-present,
      // confgen-sentinel canary) verify via the API without client-side sifting.
      const ptype = parsed.query.type;
      if (ptype) policies = policies.filter((p) => p && p.type === ptype);
      const paction = parsed.query.action;
      if (paction) policies = policies.filter((p) => p && p.action === paction);
      return sendJSON(res, 200, { policies, count: policies.length });
    }

    // DELETE /policy/:pid -- delete a specific policy by ID (with SSH fallback)
    params = matchRoute(pathname, "/policy/:pid");
    if (params && method === "DELETE") {
      const pid = normalizePid(params.pid);
      if (pid === null) return sendJSON(res, 400, { error: "Invalid pid" });
      const result = await deletePolicyWithFallback(sendCmd, pid);
      const status = result.success ? 200 : 500;
      return sendJSON(res, status, { success: result.success, pid, action: "deleted", method: result.method, ...result });
    }

    // POST /host/:mac/pause — block all internet for a device.
    // Block = a {type:mac, action:block} policy. We deliberately do NOT touch
    // `acl`: in Firewalla acl:false EXEMPTS a device from ALL enforcement (it
    // adds the device to acl_off_set, a RETURN in the FW_DROP chain) — the
    // OPPOSITE of blocking, and it would defeat the mac-block below. The
    // mac-block primitive is identical across every Firewalla model.
    params = matchRoute(pathname, "/host/:mac/pause");
    if (params && method === "POST") {
      const mac = params.mac.toUpperCase();
      // Create a MAC-level block rule (drops ALL packets, including existing connections)
      let ruleResult = null;
      let ruleMethod = "api";
      try {
        // Provenance: the stamp, not `tag` (the box deletes a string tag, so the old
        // `tag: "screen-time-pause"` never got there and unpause took every device block).
        ruleResult = await sendCmd("policy:create", {
          type: "mac",
          target: mac,
          action: "block",
          direction: "bidirection",
          [OWNER_FIELD]: OWNER_SCREEN_TIME,
        });
        if (ruleResult && ruleResult.updated === true) {
          // The box switched on a whole-device block made by hand and switched off,
          // instead of creating ours: remember it, so the unpause puts it back to
          // disabled rather than leaving the device blocked (2026-12-10).
          const pid = normalizePid(ruleResult.pid);
          if (pid) reenabledLedger.note(pid, mac, "pause");
          console.warn(`[pause] the box re-enabled an existing disabled device block on ${mac} (pid ${ruleResult.pid}); the unpause puts it back to disabled`);
        }
      } catch (e) {
        if (isAlreadyExistsError(e)) {
          // The box already carries this mac-block — a re-enforce of an active
          // curfew (the COMMON case every tick while a blocked device sleeps).
          // Idempotent success; the closed-loop verify below stays authoritative.
          // Burning the SSH fallback here spammed Permission-denied noise all
          // night on 2026-06-09 (box key dead since the cutover).
          console.log("[pause] mac-block already on the box for", mac, "— idempotent");
          ruleResult = { method: "api", success: true, alreadyExisted: true };
        } else {
        console.warn("[pause] MAC block rule API failed:", e.message, "— using SSH iptables fallback");
        // SSH fallback: add DROP rules directly to iptables to kill existing connections
        ruleMethod = "ssh";
        try {
          const ipsetName = `c_${mac.replace(/:/g, ":")}_set`;
          await sshExec(`sudo iptables -I FW_FIREWALL_DEV_BLOCK -m set --match-set ${ipsetName} src -m set ! --match-set monitored_net_set dst,dst -m comment --comment rule_screen_time_${mac.replace(/:/g, "")} -j DROP 2>/dev/null && sudo iptables -I FW_FIREWALL_DEV_BLOCK -m set ! --match-set monitored_net_set src,src -m set --match-set ${ipsetName} dst -m comment --comment rule_screen_time_${mac.replace(/:/g, "")} -j DROP 2>/dev/null && echo OK || echo FAIL`);
          ruleResult = { method: "ssh", success: true };
          console.log("[pause] SSH iptables DROP rules added for", mac);
        } catch (sshErr) {
          console.error("[pause] SSH fallback also failed:", sshErr.message);
          ruleResult = { method: "ssh", success: false, error: sshErr.message };
        }
        }
      }
      // Closed-loop verify: trust the box state, not the ACK. `success` and
      // `blocked` reflect whether the device is ACTUALLY mac-block'd now.
      const verified = await macIsBlocked(mac);
      return sendJSON(res, 200, {
        success: verified === true,
        mac,
        action: "paused",
        blocked: verified === true,
        verified,
        ruleResult,
        ruleMethod,
      });
    }

    // POST /system/qos {state: true|false} — flip the box-wide Smart Queue
    // engine (prerequisite for wind-down throttles). Merge-preserving: only
    // `state` changes; mode/qdisc/directions keep the box's current values.
    // This is a NETWORK-WIDE toggle — callers surface it to the operator.
    if (pathname === "/system/qos" && method === "POST") {
      const body = await parseBody(req);
      if (typeof body.state !== "boolean") {
        return sendJSON(res, 400, { error: "body.state (boolean) required" });
      }
      let current = {};
      try {
        current = (await getSystemPolicy(0)).qos || {};
      } catch (_) { /* fall through with defaults */ }
      const qos = Object.assign(
        { mode: "adaptive", download: true, upload: true, qdisc: "fq_codel" },
        current,
        { state: body.state }
      );
      await sendSet("policy", { qos });
      invalidateInitCache("POST /system/qos"); // also resets _sysPolicyCache
      const readback = await getQosEngineState();
      console.log(`[system-qos] state=${body.state} readback=${readback}`);
      return sendJSON(res, 200, { success: readback === body.state, qos_engine: readback, applied: qos });
    }

    // POST /host/:mac/throttle — bedtime wind-down: rate-limit instead of
    // hard-cut. Tagged mac-level QoS policy, download direction (streaming/
    // gaming degrade gracefully; messaging stays usable). Body:
    // {mbit?: 1, expire?: unixSeconds}. Requires the platform QoS engine
    // (capabilities.qos) — callers must gate on it.
    params = matchRoute(pathname, "/host/:mac/throttle");
    if (params && method === "POST") {
      const mac = params.mac.toUpperCase();
      const body = await parseBody(req);
      const engineOn = await getQosEngineState();
      if (engineOn === false) {
        // Without the engine the box drops the rule silently — refuse loudly
        // instead of pretending (the box assigns a pid, then deletes it).
        return sendJSON(res, 409, {
          error: "box QoS engine (Smart Queue) is OFF — throttle rules cannot enforce",
          fix: "enable via POST /system/qos {\"state\": true} or the Firewalla app",
        });
      }
      const mbitNum = Number(body.mbit);
      const mbit = Number.isFinite(mbitNum) && mbitNum > 0 ? mbitNum : 1;
      const expireAt = Number.isFinite(Number(body.expire)) && body.expire ? Math.floor(Number(body.expire)) : null;
      const policy = {
        type: "mac",
        target: mac,
        action: "qos",
        trafficDirection: "download",
        rateLimit: mbit,
        qdisc: "fq_codel",
        direction: "bidirection",
        // `tag` must be an array of group refs on Firewalla (Policy.js:69
        // deletes string tags) — app_name is the inert metadata field that
        // actually persists (verified on live category-qos rules).
        app_name: WINDDOWN_TAG,
      };
      const expireDur = expireAt ? expireEpochToDuration(expireAt) : null;
      if (expireDur) {
        policy.expire = expireDur; // DURATION seconds — see expireEpochToDuration
        policy.autoDeleteWhenExpires = "1";
      }
      let result = null;
      let existed = false;
      try {
        result = await sendCmd("policy:create", policy);
      } catch (e) {
        if (!isAlreadyExistsError(e)) throw e;
        existed = true; // re-assert inside the window — idempotent
      }
      _polCache.data = null;
      console.log(`[throttle] ${mac} -> ${mbit}mbit expire=${expireAt} existed=${existed}`);
      return sendJSON(res, 200, {
        success: true, mac, action: "throttled", mbit, expire: expireAt,
        pid: result && result.pid, existed,
      });
    }

    // POST /host/:mac/unthrottle — remove OUR wind-down throttle(s) only.
    // Tag-matched: a parent's hand-made QoS rule on the device is never swept.
    params = matchRoute(pathname, "/host/:mac/unthrottle");
    if (params && method === "POST") {
      const mac = params.mac.toUpperCase();
      let policies = [];
      try {
        _polCache.data = null;
        policies = policyList(await getPoliciesCached());
      } catch (e) {
        return sendJSON(res, 502, { error: "policy list unreadable: " + e.message });
      }
      const { deletions, skipped } = listWinddownQosPids(policies, mac);
      let cleaned = 0;
      const errors = [];
      for (const pid of deletions) {
        try {
          await sendCmd("policy:delete", { policyID: String(pid) });
          cleaned += 1;
        } catch (e) {
          errors.push({ pid, message: e.message || String(e) });
        }
      }
      _polCache.data = null;
      return sendJSON(res, 200, {
        success: errors.length === 0, mac, action: "unthrottled", cleaned, skipped, errors,
      });
    }

    // GET /host/:mac/app-usage?begin=&end= — per-app time usage from the box's
    // native AppTimeUsage tracker (weekly-report analytics). Defaults to the
    // box's own window (current hour) when begin/end are omitted.
    params = matchRoute(pathname, "/host/:mac/app-usage");
    if (params && method === "GET") {
      const mac = params.mac.toUpperCase();
      const opts = { mac };
      const begin = parseInt(parsed.query.begin, 10);
      const end = parseInt(parsed.query.end, 10);
      if (Number.isFinite(begin)) opts.begin = begin;
      if (Number.isFinite(end)) opts.end = end;
      const result = await sendGet("appTimeUsage", opts);
      return sendJSON(res, 200, Object.assign({ mac }, result));
    }

    // POST /host/:mac/unpause — restore internet for a device
    // Removes screen-time's own MAC-level block and DNS rules, and switches back off the
    // operator's rules a curfew switched on (restoredDisabled).
    // Falls back to SSH iptables cleanup if policy:delete fails.
    params = matchRoute(pathname, "/host/:mac/unpause");
    if (params && method === "POST") {
      const mac = params.mac.toUpperCase();
      // 1. The device's host policy (acl, family) is left as it is (2026-12-10). This step
      //    wrote {acl: true, family: 0} on every unpause, a reset from when a pause was an
      //    ACL flip. Screen-time sets neither field today, acl:false exempts a device from
      //    enforcement rather than blocking it, and the write switched off Family Protect
      //    set by hand at every release. Its "Unknow target" error for a device asleep could
      //    also make a failed release read as already clear to the engine
      //    (_unblock_result_is_already_clear searches the reply for it).
      const aclResult = { skipped: true, reason: "unpause leaves the device's host policy (acl, family) as it is" };
      // 2. Remove screen-time's pauses: stamped, or the pre-stamp shape before the
      //    cutoff. A whole-device block made by hand in the app stays (keptRules).
      const cutoff = unstampedCutoff();
      let cleanup = { cleaned: 0, skipped: [], kept: [], errors: [], restored: [], restoreFailed: false, success: true };
      let sshFallbackResults = [];
      try {
        const raw = await sendGet("policies", {});
        const policies = Array.isArray(raw) ? raw : (raw && raw.policies) || [];
        cleanup = await cleanupScreenTimePauseRules({ sendCmd, policies, mac, cutoff, ledger: reenabledLedger });
      } catch (e) {
        cleanup = { cleaned: cleanup.cleaned, skipped: cleanup.skipped, kept: cleanup.kept || [], errors: [{ message: e.message }], restored: cleanup.restored || [], restoreFailed: Boolean(cleanup.restoreFailed), success: false };
      }
      // 3. SSH fallback for any failed MAC-level policy deletes (batch)
      if (cleanup.errors.length > 0) {
        // A rule that could not be switched back off is the operator's: never SSH-cleaned.
        const failedPids = cleanup.errors.filter(e => e.pid && !e.restore).map(e => e.pid);
        if (failedPids.length > 0) {
          console.warn("[unpause] API cleanup failed, trying SSH batch fallback for", failedPids.length, "rules");
          const results = await sshCleanupIptablesRules(failedPids);
          sshFallbackResults = results;
          const fixedCount = results.filter(r => r.success).length;
          cleanup.cleaned += fixedCount;
        }
        // Re-evaluate success
        const allFixed = sshFallbackResults.every(r => r.success);
        if (allFixed && cleanup.skipped.length === 0) cleanup.success = true;
      }
      // 3b. Also clean up SSH-added iptables rules (rule_screen_time_* comment tag)
      try {
        const macTag = mac.replace(/:/g, "");
        await sshExec(`sudo iptables -S | grep 'rule_screen_time_${macTag}' | sed 's/^-A/-D/' | while read rule; do sudo iptables $rule 2>/dev/null; done`);
        // Also clean generic rule_screen_time (no MAC suffix — legacy format)
        await sshExec(`sudo iptables -S | grep 'rule_screen_time ' | grep '${mac.replace(/:/g, ":")}' | sed 's/^-A/-D/' | while read rule; do sudo iptables $rule 2>/dev/null; done`);
        console.log("[unpause] SSH iptables screen_time rules cleaned for", mac);
      } catch (e) {
        console.warn("[unpause] SSH screen_time rule cleanup:", e.message);
      }
      // 4. Remove screen-time's DNS blocks on this MAC (wind-down leftovers), with the
      //    same ownership test as /unrules: hand-made and alarm rules stay.
      let dnsCleanup = { cleaned: 0, errors: [] };
      let keptDns = [];
      let restoredDns = [];
      try {
        const raw = await sendGet("policies", {});
        const policies = Array.isArray(raw) ? raw : (raw && raw.policies) || [];
        const sel = selectDnsBlockRelease(policies, mac, cutoff);
        // Best-effort like the rest of this step: an error stays in restoredDisabled.
        restoredDns = await restoreReenabled({ sendCmd, ledger: reenabledLedger, policies, mac, kind: "dns:", sel });
        keptDns = sel.kept;
        const dnsPids = sel.delete.map((d) => d.pid);
        if (dnsPids.length > 0) {
          // Try API first, batch SSH fallback for failures
          const sshNeeded = [];
          for (const pid of dnsPids) {
            try {
              await sendCmd("policy:delete", { policyID: String(pid) });
              dnsCleanup.cleaned++;
            } catch (e) {
              sshNeeded.push(pid);
            }
          }
          if (sshNeeded.length > 0) {
            const results = await sshCleanupIptablesRules(sshNeeded);
            dnsCleanup.cleaned += results.filter(r => r.success).length;
          }
        }
      } catch (e) {
        console.warn("[unpause] DNS cleanup error:", e.message);
      }
      // Closed-loop verify: device must no longer carry a mac-block. `success`
      // reflects the real box state, not just that the delete calls returned. A device
      // still blocked by a whole-device rule screen-time did not make is screen-time's
      // unpause done: `heldByKeptRule` says who holds it.
      const stillBlocked = await macIsBlocked(mac);
      const keptPauses = cleanup.kept || [];
      const heldByKept = stillBlocked === true && keptPauses.length > 0;
      if (heldByKept) {
        console.log(`[unpause] ${mac} stays blocked by ${keptPauses.length} rule(s) screen-time did not make`);
      }
      return sendJSON(res, 200, {
        // A switched-on device block that could not be switched back off still blocks the
        // device: the unpause has failed, whatever the SSH fallback fixed.
        success: cleanup.success && !cleanup.restoreFailed && (stillBlocked === false || heldByKept),
        mac,
        action: "unpaused",
        blocked: stillBlocked === true,
        verified: stillBlocked === false,
        heldByKeptRule: heldByKept,
        aclResult,
        restoredDisabled: [...(cleanup.restored || []), ...restoredDns],
        rulesRemoved: cleanup.cleaned,
        dnsRulesRemoved: dnsCleanup.cleaned,
        cleanupSkipped: cleanup.skipped,
        cleanupErrors: cleanup.errors,
        keptRules: [...keptPauses, ...keptDns],
        sshFallbackResults,
      });
    }


    // POST /host/:mac/unrules — remove screen-time's DNS block rules on a device
    // (stamped, or the pre-stamp shape made before the cutoff). Rules made by hand in
    // the app or from an alarm stay, reported in `kept` with a reason.
    // Used by screen_time.py _unblock_services() to clean up wind-down/curfew blocks.
    // Tries API delete first, batches SSH iptables fallback for speed.
    params = matchRoute(pathname, "/host/:mac/unrules");
    if (params && method === "POST") {
      const mac = params.mac.toUpperCase();
      let cleaned = 0;
      const errors = [];
      const removed = [];
      const sshFallbackPids = [];
      let kept = [];
      let skipped = [];
      let restored = [];
      try {
        const raw = await sendGet("policies", {});
        const policies = Array.isArray(raw) ? raw : (raw && raw.policies) || [];
        const sel = selectDnsBlockRelease(policies, mac, unstampedCutoff());
        // The operator's rules the box switched on for the curfew go back to disabled.
        restored = await restoreReenabled({ sendCmd, ledger: reenabledLedger, policies, mac, kind: "dns:", sel });
        for (const r of restored) {
          if (r.action === "error") errors.push({ pid: r.pid, message: r.message, restore: true });
        }
        kept = sel.kept;
        skipped = sel.skipped;
        if (kept.length > 0) {
          console.log(`[unrules] kept ${kept.length} rule(s) on ${mac} that screen-time did not make`);
        }
        const targets = sel.delete;
        // ONE policy:batch message per chunk instead of one round-trip per
        // rule — the per-pid loop was the 07:00 wake stampede (2026-06-11).
        const batch = await batchDeletePolicyIds(sendCmd, targets.map(t => t.pid));
        const failedSet = new Set(batch.failedPids);
        for (const t of targets) {
          if (!failedSet.has(t.pid)) {
            cleaned++;
            removed.push({ pid: t.pid, target: t.target, method: "batch" });
          } else {
            sshFallbackPids.push({ pid: t.pid, target: t.target });
          }
        }
        // Batch SSH fallback for all failed API deletes
        if (sshFallbackPids.length > 0) {
          console.log(`[unrules] ${sshFallbackPids.length} policies need SSH fallback for ${mac}`);
          const pids = sshFallbackPids.map(p => p.pid);
          const results = await sshCleanupIptablesRules(pids);
          for (let i = 0; i < sshFallbackPids.length; i++) {
            const r = results[i] || { success: false };
            if (r.success) {
              cleaned++;
              removed.push({ pid: sshFallbackPids[i].pid, target: sshFallbackPids[i].target, method: "ssh" });
            } else {
              errors.push({ pid: sshFallbackPids[i].pid, target: sshFallbackPids[i].target });
            }
          }
        }
      } catch (e) {
        errors.push({ message: e.message });
      }
      return sendJSON(res, 200, {
        success: errors.length === 0,
        mac,
        cleaned,
        removed,
        errors,
        kept,
        skipped,
        restoredDisabled: restored,
      });
    }

    // ─── DNS-floor additive routes (2026-06-10) ──────────────────────────
    // Seven additive items for the fw-dns-floor suite. All writes go through
    // the proven raw-FWMessage sendSet (do NOT "fix" to the SDK's
    // FWSetMessage — that class sends mtype 'cmd'). Targets per upstream
    // netbot.js setHandler: '0.0.0.0'=system, 'network:<uuid>', 'tag:<uid>'.

    // GET /features — feature state projection of the cached init payload.
    // {features, dynamicFeatures, systemPolicy}; ?fresh=1 forces a re-init.
    if (pathname === "/features" && method === "GET") {
      const fresh = parsed.query.fresh === "1" || parsed.query.fresh === "true";
      let cache = null;
      try {
        cache = await getInitCache({ fresh });
      } catch (e) {
        return sendJSON(res, 503, { error: "init payload unavailable", detail: e.message });
      }
      if (!cache) return sendJSON(res, 503, { error: "init payload unavailable" });
      return sendJSON(res, 200, {
        features: cache.runtimeFeatures,
        dynamicFeatures: cache.runtimeDynamicFeatures,
        systemPolicy: cache.policy,
        cachedAt: new Date(cache.at).toISOString(),
        fresh,
      });
    }

    // GET /network-profiles — projection of the same cache; resolves the LAN
    // uuid without a 484KB init parse on the consumer side.
    if (pathname === "/network-profiles" && method === "GET") {
      const fresh = parsed.query.fresh === "1" || parsed.query.fresh === "true";
      let cache = null;
      try {
        cache = await getInitCache({ fresh });
      } catch (e) {
        return sendJSON(res, 503, { error: "init payload unavailable", detail: e.message });
      }
      if (!cache) return sendJSON(res, 503, { error: "init payload unavailable" });
      const nps = cache.networkProfiles;
      const count = Array.isArray(nps) ? nps.length : Object.keys(nps || {}).length;
      return sendJSON(res, 200, {
        networkProfiles: nps,
        uuids: [...cachedNetworkUuids(cache)],
        count,
        cachedAt: new Date(cache.at).toISOString(),
      });
    }

    // GET /tags — projection of the same cache (tag-registry gap: names like
    // 17='TV', 18='Quarantine' become resolvable without an init parse).
    if (pathname === "/tags" && method === "GET") {
      const fresh = parsed.query.fresh === "1" || parsed.query.fresh === "true";
      let cache = null;
      try {
        cache = await getInitCache({ fresh });
      } catch (e) {
        return sendJSON(res, 503, { error: "init payload unavailable", detail: e.message });
      }
      if (!cache) return sendJSON(res, 503, { error: "init payload unavailable" });
      const tags = cache.tags;
      const count = Array.isArray(tags) ? tags.length : Object.keys(tags || {}).length;
      return sendJSON(res, 200, {
        tags,
        count,
        cachedAt: new Date(cache.at).toISOString(),
      });
    }

    // ─── Tag/group management (2026-07-14) ───────────────────────────────
    // Native device-group create/assign over the SAME encipher cmd/set channel
    // the Firewalla mobile app uses — no app or emulator needed. `tag:create`
    // and the host policy `tags` set are the exact messages the app sends
    // (netbot.js cmd switch: case "tag:create"/"tag:remove"; hostManager
    // .setPolicy tags). Group-scoped rules already exist via POST /rules {tag}.

    // POST /tags — create a device group. Body: {name, type?}
    if (pathname === "/tags" && method === "POST") {
      const body = await parseBody(req);
      const nameCheck = validateTagName(body.name);
      if (!nameCheck.ok) return sendJSON(res, 400, { error: nameCheck.error });
      const name = nameCheck.name;
      const obj = { type: (body.type && String(body.type)) || "group" };
      let result = null;
      let existed = false;
      try {
        result = await sendCmd("tag:create", { name, obj });
      } catch (e) {
        if (!isAlreadyExistsError(e)) throw e;
        existed = true; // box already carries a tag by this name — idempotent
      }
      invalidateInitCache("POST /tags");
      const uid = result && (result.uid || result.tagUid || (result.tag && result.tag.uid));
      console.log(`[tags] create name="${name}" uid=${uid} existed=${existed}`);
      return sendJSON(res, 200, {
        success: true, name,
        uid: uid != null ? String(uid) : null,
        existed, tag: result || null,
      });
    }

    // DELETE /tags/:uid — remove a device group. Does NOT delete rules scoped
    // to it; delete those first (GET /policies to find them).
    params = matchRoute(pathname, "/tags/:uid");
    if (params && method === "DELETE") {
      const uid = String(params.uid);
      if (!/^\d+$/.test(uid)) return sendJSON(res, 400, { error: "uid must be numeric" });
      await sendCmd("tag:remove", { uid: Number(uid) });
      invalidateInitCache("DELETE /tags");
      console.log(`[tags] remove uid=${uid}`);
      return sendJSON(res, 200, { success: true, uid, removed: true });
    }

    // POST /host/:mac/tags — assign a device to group(s). Body: {tags:[uid,...]}
    // ADDITIVE by default (unions with the device's existing tags so we never
    // silently drop another membership); pass {tags:[...], replace:true} to set
    // the exact set.
    params = matchRoute(pathname, "/host/:mac/tags");
    if (params && method === "POST") {
      const mac = params.mac.toUpperCase();
      if (!/^[0-9A-F]{2}(:[0-9A-F]{2}){5}$/.test(mac)) return sendJSON(res, 400, { error: "Invalid MAC" });
      const body = await parseBody(req);
      const uidCheck = parseTagUids(body.tags);
      if (!uidCheck.ok) return sendJSON(res, 400, uidCheck.tag !== undefined
        ? { error: uidCheck.error, tag: uidCheck.tag } : { error: uidCheck.error });
      const wantUids = uidCheck.uids;
      // Read the device's current tags so assignment is additive.
      let current = [];
      try {
        const { HostService } = global._fwServices;
        const hostService = new HostService(fwGroup);
        const raw = await trackedSdkCall(
          () => withBoxRetry(() => hostService.getAll(), "HostService.getAll"),
          "HostService.getAll",
        );
        const hostList = Array.isArray(raw) ? raw : (raw && raw.hosts) || [];
        const host = hostList.find((h) => (h.mac || "").toUpperCase() === mac);
        if (!host) return sendJSON(res, 404, { error: "device not found in host inventory", mac });
        const ct = host.policy && host.policy.tags;
        current = Array.isArray(ct) ? ct.map(Number).filter(Number.isInteger) : [];
      } catch (e) {
        return sendJSON(res, 502, { error: "could not read current tags", detail: e.message });
      }
      const finalTags = mergeHostTags(current, wantUids, body.replace === true);
      const result = await sendSet("policy", { tags: finalTags }, mac);
      invalidateInitCache(`POST /host/${mac}/tags`);
      console.log(`[tags] assign mac=${mac} tags=${finalTags.join(",")} (was ${current.join(",") || "-"})`);
      return sendJSON(res, 200, { success: true, mac, tags: finalTags, previous: current, result });
    }

    // POST /policy/system — system-scope policy write ('0.0.0.0' target).
    // Key allowlist enforced at the boundary BEFORE any SDK call.
    if (pathname === "/policy/system" && method === "POST") {
      const body = await parseBody(req);
      const v = validatePolicyBody(body);
      if (v.error) return sendJSON(res, 400, v);
      const results = [];
      for (const [key, value] of v.updates) {
        const result = await sendSet("policy", { [key]: value }, "0.0.0.0");
        results.push({ key, value, result });
      }
      invalidateInitCache("POST /policy/system");
      return sendJSON(res, 200, { success: true, target: "system", policies: results });
    }

    // POST /network/:uuid/policy — network-scope policy write.
    // uuid validated by shape AND against the cached network profiles.
    params = matchRoute(pathname, "/network/:uuid/policy");
    if (params && method === "POST") {
      const uuid = String(params.uuid || "").toLowerCase();
      if (!NETWORK_UUID_RE.test(uuid)) {
        return sendJSON(res, 400, { error: "Invalid network uuid", uuid: params.uuid });
      }
      let cache = null;
      try {
        cache = await getInitCache();
      } catch (e) {
        return sendJSON(res, 503, { error: "cannot validate uuid — init payload unavailable", detail: e.message });
      }
      const known = cachedNetworkUuids(cache);
      if (!known.has(uuid)) {
        return sendJSON(res, 400, { error: "Unknown network uuid (not in cached network profiles)", uuid, known: [...known] });
      }
      const body = await parseBody(req);
      const v = validatePolicyBody(body);
      if (v.error) return sendJSON(res, 400, v);
      const results = [];
      for (const [key, value] of v.updates) {
        const result = await sendSet("policy", { [key]: value }, "network:" + uuid);
        results.push({ key, value, result });
      }
      invalidateInitCache(`POST /network/${uuid}/policy`);
      return sendJSON(res, 200, { success: true, target: "network:" + uuid, policies: results });
    }

    // POST /tag/:uid/policy — tag-scope policy write. uid digits-only.
    params = matchRoute(pathname, "/tag/:uid/policy");
    if (params && method === "POST") {
      const uid = String(params.uid || "");
      if (!/^\d+$/.test(uid)) {
        return sendJSON(res, 400, { error: "Invalid tag uid (digits only)", uid: params.uid });
      }
      const body = await parseBody(req);
      const v = validatePolicyBody(body);
      if (v.error) return sendJSON(res, 400, v);
      const results = [];
      for (const [key, value] of v.updates) {
        const result = await sendSet("policy", { [key]: value }, "tag:" + uid);
        results.push({ key, value, result });
      }
      invalidateInitCache(`POST /tag/${uid}/policy`);
      return sendJSON(res, 200, { success: true, target: "tag:" + uid, policies: results });
    }

    // POST /rules — generalized policy:create.
    // {type:'dns'|'category', target, action?, scope?:[MACs],
    //  tag?:['intf:<uuid>'|'tag:<uid>'], expire?: unixSeconds}.
    // dnsmasq_only stays true; expiring rules get autoDeleteWhenExpires:'1'
    // (expire is a DURATION on the box — expireEpochToDuration, same as
    // /host/:mac/rules); isAlreadyExistsError = idempotent success.
    if (pathname === "/rules" && method === "POST") {
      const body = await parseBody(req);
      const type = body.type;
      if (type !== "dns" && type !== "category") {
        return sendJSON(res, 400, { error: "type must be 'dns' or 'category'" });
      }
      const target = body.target;
      if (typeof target !== "string" || !target) {
        return sendJSON(res, 400, { error: "target (string) required" });
      }
      if (type === "dns") {
        if (!isValidDnsTarget(target)) {
          return sendJSON(res, 400, { error: "Invalid dns target", target });
        }
        if (findHomeKitViolation(target)) {
          return sendJSON(res, 400, { error: "Forbidden HomeKit/LAN target", target });
        }
      }
      if (type === "category" && !/^[a-z0-9_-]+$/i.test(target)) {
        return sendJSON(res, 400, { error: "Invalid category target", target });
      }
      const action = body.action || "block";
      if (action !== "block" && action !== "allow") {
        return sendJSON(res, 400, { error: "action must be 'block' or 'allow'" });
      }
      let scope;
      if ("scope" in body) {
        if (!Array.isArray(body.scope) || body.scope.length === 0) {
          return sendJSON(res, 400, { error: "scope must be a non-empty array of MACs" });
        }
        scope = [];
        for (const s of body.scope) {
          const m = String(s || "").toUpperCase();
          if (!/^[0-9A-F]{2}(:[0-9A-F]{2}){5}$/.test(m)) {
            return sendJSON(res, 400, { error: "Invalid MAC in scope", mac: s });
          }
          scope.push(m);
        }
      }
      let tag;
      if ("tag" in body) {
        if (!Array.isArray(body.tag) || body.tag.length === 0) {
          return sendJSON(res, 400, { error: "tag must be a non-empty array" });
        }
        tag = [];
        for (const t of body.tag) {
          const ts = String(t || "");
          const isIntf = /^intf:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(ts);
          const isTag = /^tag:\d+$/.test(ts);
          if (!isIntf && !isTag) {
            return sendJSON(res, 400, { error: "Invalid tag ref (want 'intf:<uuid>' or 'tag:<uid>')", tag: t });
          }
          tag.push(ts);
        }
      }
      const expireAt = Number.isFinite(Number(body.expire)) && body.expire ? Math.floor(Number(body.expire)) : null;
      const policy = { type, target, action, direction: "bidirection", dnsmasq_only: true };
      if (scope) policy.scope = scope;
      if (tag) policy.tag = tag;
      const expireDur = expireAt ? expireEpochToDuration(expireAt) : null;
      if (expireDur) {
        policy.expire = expireDur;
        policy.autoDeleteWhenExpires = "1";
      }
      let result = null;
      let existed = false;
      try {
        result = await sendCmd("policy:create", policy);
      } catch (e) {
        if (!isAlreadyExistsError(e)) throw e;
        existed = true; // the box already carries this rule — idempotent
      }
      _polCache.data = null;
      invalidateInitCache("POST /rules");
      console.log(`[rules] ${type}/${target} action=${action} scope=${scope ? scope.join(",") : "-"} tag=${tag ? tag.join(",") : "-"} expire=${expireAt} existed=${existed}`);
      return sendJSON(res, 200, {
        success: true, type, target, action,
        scope: scope || null, tag: tag || null, expire: expireAt,
        pid: result && result.pid, existed,
      });
    }

    // POST /feature/:name/enable|disable — hardened global feature toggle.
    //  * :name validated against cached runtimeFeatures/runtimeDynamicFeatures
    //    keys BEFORE the SDK call — a typo ('safesearch') must 400, not
    //    silently mint a junk dynamic flag on the box.
    //  * routed through trackedSdkCall (the old path bypassed fail-accounting).
    //  * closed-loop verify via a fresh init read — success reflects the
    //    OBSERVED post-write state, never just the ACK.
    {
      let featureAction = null;
      params = matchRoute(pathname, "/feature/:name/enable");
      if (params) {
        featureAction = "enable";
      } else {
        params = matchRoute(pathname, "/feature/:name/disable");
        if (params) featureAction = "disable";
      }
      if (params && featureAction && method === "POST") {
        const featureName = params.name;
        if (!/^[a-z0-9_]+$/.test(featureName)) {
          return sendJSON(res, 400, { error: "Invalid feature name", feature: featureName });
        }
        let cache = null;
        try {
          cache = await getInitCache();
        } catch (e) {
          return sendJSON(res, 503, { error: "cannot validate feature name — init payload unavailable", detail: e.message });
        }
        if (!cache) {
          return sendJSON(res, 503, { error: "cannot validate feature name — init payload unavailable" });
        }
        const knownNames = new Set([
          ...Object.keys(cache.runtimeFeatures || {}),
          ...Object.keys(cache.runtimeDynamicFeatures || {}),
        ]);
        if (!knownNames.has(featureName)) {
          return sendJSON(res, 400, { error: "Unknown feature (not in box runtimeFeatures)", feature: featureName });
        }
        const { FeatureService } = global._fwServices;
        const featureService = new FeatureService(fwGroup);
        const result = await trackedSdkCall(
          () => (featureAction === "enable"
            ? featureService.enableFeature(featureName)
            : featureService.disableFeature(featureName)),
          `feature:${featureAction}:${featureName}`
        );
        invalidateInitCache(`POST /feature/${featureName}/${featureAction}`);
        // Closed-loop verify: re-read init, observe the actual state.
        // verified=null means "could not re-read" — unknown, never fabricated.
        let observed = null;
        let verified = null;
        try {
          const post = await getInitCache({ fresh: true });
          observed = observedFeatureState(post, featureName);
          if (observed !== null) verified = observed === (featureAction === "enable");
        } catch (_) { /* verified stays null */ }
        return sendJSON(res, 200, {
          success: verified === true,
          feature: featureName,
          action: featureAction === "enable" ? "enabled" : "disabled",
          observed,
          verified,
          result,
        });
      }
    }

    // GET /stats — network stats (monthly data usage + recent flow summary)
    if (pathname === "/stats" && method === "GET") {
      const { NetworkService } = global._fwServices;
      const networkService = new NetworkService(fwGroup);
      const monthly = await networkService.getMonthlyDataUsage();
      return sendJSON(res, 200, { monthlyDataUsage: monthly });
    }

    // GET /flows — recent flow logs (replaces AdGuard query_log)
    if (pathname === "/flows" && method === "GET") {
      const rawLimit = typeof parsed.query.limit === "string" ? parseInt(parsed.query.limit, 10) : 50;
      const limit = Number.isFinite(rawLimit) ? Math.max(1, Math.min(rawLimit, 1000)) : 50;
      const rawMac = parsed.query.mac;
      let upperMac = "";
      if (rawMac !== undefined && rawMac !== "") {
        if (typeof rawMac !== "string" || !/^[0-9A-F]{2}(:[0-9A-F]{2}){5}$/i.test(rawMac)) {
          return sendJSON(res, 400, { error: "Invalid MAC address", mac: rawMac });
        }
        upperMac = rawMac.toUpperCase();
      }

      const value = { count: limit };
      if (upperMac) value.mac = upperMac;

      const flows = await sendGet("flows", value);
      return sendJSON(res, 200, { flows: flows || [], count: (flows || []).length });
    }

    // GET /alarms — list recent alarms
    if (pathname === "/alarms" && method === "GET") {
      const { AlarmService } = global._fwServices;
      const alarmService = new AlarmService(fwGroup);
      const raw = await alarmService.getAll();
      // SDK returns { alarms: [...], count: N }
      const alarmList = Array.isArray(raw) ? raw : (raw && raw.alarms) || [];
      const count = Array.isArray(raw) ? raw.length : (raw && raw.count) || alarmList.length;
      return sendJSON(res, 200, { alarms: alarmList, count });
    }

    // GET /speedtest — get recent speedtest results
    if (pathname === "/speedtest" && method === "GET") {
      const { NetworkService } = global._fwServices;
      const networkService = new NetworkService(fwGroup);
      const begin = parsed.query.since ? new Date(parsed.query.since) : new Date(Date.now() - 86400000);
      const results = await networkService.getSpeedtestResults(begin);
      return sendJSON(res, 200, { results: results || [] });
    }

    // POST /speedtest — run a new speedtest
    if (pathname === "/speedtest" && method === "POST") {
      const { NetworkService } = global._fwServices;
      const networkService = new NetworkService(fwGroup);
      const result = await networkService.runSpeedtest();
      return sendJSON(res, 200, { success: true, result });
    }

    // GET /ping — ping the Firewalla box
    if (pathname === "/ping" && method === "GET") {
      const { NetworkService } = global._fwServices;
      const networkService = new NetworkService(fwGroup);
      const result = await networkService.ping();
      return sendJSON(res, 200, { success: true, result });
    }

    // GET /export — full config export for migration to new Firewalla
    if (pathname === "/export" && method === "GET") {
      const hosts = await sendGet("hosts", {});
      const rawPolicies = await sendGet("policies", {});
      const policies = Array.isArray(rawPolicies) ? rawPolicies : (rawPolicies && rawPolicies.policies) || [];
      let dnsRecords = [];
      try {
        const raw = await sshExec(`cat ${FW_DNS_CONF} 2>/dev/null || echo ""`);
        const lines = raw.split("\n").filter((l) => l.startsWith("address="));
        dnsRecords = lines.map((l) => {
          const match = l.match(/^address=\/([^/]+)\/(.+)$/);
          return match ? { hostname: match[1], ip: match[2] } : null;
        }).filter(Boolean);
      } catch (e) {
        console.warn("[export] DNS read failed:", e.message);
      }
      // Per-device policies (family, acl, adblock, etc.)
      const hostList = Array.isArray(hosts) ? hosts : (hosts && hosts.hosts) || [];
      const devicePolicies = hostList.map(h => ({
        mac: h.mac,
        name: h.name || h.raw?.bname || "",
        ip: h.ip || "",
        policy: h.policy || {},
      }));
      return sendJSON(res, 200, {
        exportedAt: new Date().toISOString(),
        // Model-agnostic: report the discovered box, not a hardcoded Purple IP.
        box: { ip: fwState.ip || null, gid: fwGroup ? fwGroup.gid : null, source: fwState.source || null },
        hosts: devicePolicies,
        policies,
        dnsRecords,
        serviceDomains: SERVICE_DOMAINS,
      });
    }

    // --- Local DNS management via dnsmasq (SSH to Firewalla) ---
    // SSH config and sshExec are defined at module level (used by iptables fallback too).

    // GET /dns — list all custom DNS records
    if (pathname === "/dns" && method === "GET") {
      let raw = "";
      try {
        raw = await sshExec(`cat ${FW_DNS_CONF} 2>/dev/null || echo ""`);
      } catch (e) {
        // File doesn't exist yet, that's fine
        raw = "";
      }
      const lines = raw.split("\n").filter((l) => l.startsWith("address="));
      const records = lines.map((l) => {
        // address=/hostname/ip
        const match = l.match(/^address=\/([^/]+)\/(.+)$/);
        return match ? { hostname: match[1], ip: match[2] } : null;
      }).filter(Boolean);
      return sendJSON(res, 200, { records, raw: lines });
    }

    // POST /dns — add a DNS record { hostname, ip }
    if (pathname === "/dns" && method === "POST") {
      const body = await parseBody(req);
      const { hostname, ip } = body;
      if (typeof hostname !== "string" || typeof ip !== "string" || !hostname || !ip) {
        return sendJSON(res, 400, { error: "hostname and ip required" });
      }
      if (!net.isIPv4(ip)) return sendJSON(res, 400, { error: "Invalid IP" });
      if (hostname.length > 253 || /^\.|\.$|\.\./.test(hostname) || !/^[a-zA-Z0-9._-]+$/.test(hostname)) {
        return sendJSON(res, 400, { error: "Invalid hostname" });
      }

      // Read existing entries and keep ONLY strictly valid address=/host/ipv4 lines
      // so tainted lines on disk can never be re-emitted or cause shell injection.
      let existing = "";
      try { existing = await sshExec(`cat ${FW_DNS_CONF} 2>/dev/null || echo ""`); } catch { existing = ""; }

      const lowerHost = hostname.toLowerCase();
      const entry = `address=/${hostname}/${ip}`;
      const canonicalLines = [];
      let alreadyExact = false;
      for (const rawLine of existing.split("\n")) {
        const trimmed = rawLine.trim();
        if (!trimmed) continue;
        const m = trimmed.match(/^address=\/([a-zA-Z0-9._-]+)\/(\d{1,3}(?:\.\d{1,3}){3})$/);
        if (!m || !net.isIPv4(m[2])) continue;
        if (m[1].toLowerCase() === lowerHost) {
          if (trimmed === entry) alreadyExact = true;
          continue; // replace existing record for this hostname
        }
        canonicalLines.push(`address=/${m[1]}/${m[2]}`);
      }
      if (alreadyExact) {
        return sendJSON(res, 200, { success: true, message: "Already exists", hostname, ip });
      }
      canonicalLines.push(entry);
      const newContent = canonicalLines.join("\n") + "\n";
      const b64 = Buffer.from(newContent, "utf8").toString("base64");

      // Write config atomically via base64 (zero shell metacharacter expansion) and reload dnsmasq.
      await sshExec(`printf '%s' '${b64}' | base64 -d > '${FW_DNS_CONF}.tmp' && mv '${FW_DNS_CONF}.tmp' '${FW_DNS_CONF}'`);
      const restart = await sshExec("sudo kill -HUP $(pgrep -f dnsmasq.dns.br0) 2>/dev/null && echo 'hup-ok' || (sudo systemctl restart firerouter_dns 2>&1 && echo 'restart-ok' || echo 'restart-failed')");
      return sendJSON(res, 200, { success: true, hostname, ip, restart });
    }

    // DELETE /dns/:hostname — remove a DNS record
    params = matchRoute(pathname, "/dns/:hostname");
    if (params && method === "DELETE") {
      const target = params.hostname.toLowerCase();
      if (!target || target.length > 253 || /^\.|\.$|\.\./.test(target) || !/^[a-zA-Z0-9._-]+$/.test(target)) {
        return sendJSON(res, 400, { error: "Invalid hostname" });
      }

      let existing = "";
      try { existing = await sshExec(`cat ${FW_DNS_CONF} 2>/dev/null || echo ""`); } catch { existing = ""; }

      const canonicalLines = [];
      let removedAny = false;
      for (const rawLine of existing.split("\n")) {
        const trimmed = rawLine.trim();
        if (!trimmed) continue;
        const m = trimmed.match(/^address=\/([a-zA-Z0-9._-]+)\/(\d{1,3}(?:\.\d{1,3}){3})$/);
        if (!m || !net.isIPv4(m[2])) continue;
        if (m[1].toLowerCase() === target) {
          removedAny = true;
          continue;
        }
        canonicalLines.push(`address=/${m[1]}/${m[2]}`);
      }

      if (!removedAny) {
        return sendJSON(res, 404, { error: "Record not found", hostname: target });
      }

      const newContent = canonicalLines.length ? canonicalLines.join("\n") + "\n" : "";
      const b64 = Buffer.from(newContent, "utf8").toString("base64");
      await sshExec(`printf '%s' '${b64}' | base64 -d > '${FW_DNS_CONF}.tmp' && mv '${FW_DNS_CONF}.tmp' '${FW_DNS_CONF}'`);
      const restart = await sshExec("sudo kill -HUP $(pgrep -f dnsmasq.dns.br0) 2>/dev/null && echo 'hup-ok' || (sudo systemctl restart firerouter_dns 2>&1 && echo 'restart-ok' || echo 'restart-failed')");
      return sendJSON(res, 200, { success: true, hostname: target, removed: true, restart });
    }

    // GET /alarm/:id — single alarm lookup
    params = matchRoute(pathname, "/alarm/:id");
    if (params && method === "GET" && !pathname.includes("/detail")) {
      const alarmId = params.id;
      const { AlarmService } = global._fwServices;
      const alarmService = new AlarmService(fwGroup);
      const alarm = await alarmService.getById(alarmId);
      if (!alarm) return sendJSON(res, 404, { error: "Alarm not found", id: alarmId });
      return sendJSON(res, 200, { alarm });
    }

    // GET /alarm/:id/detail — alarm with full detail (device info, flow data)
    params = matchRoute(pathname, "/alarm/:id/detail");
    if (params && method === "GET") {
      const alarmId = params.id;
      const { AlarmService } = global._fwServices;
      const alarmService = new AlarmService(fwGroup);
      const detail = await alarmService.getDetailsById(alarmId);
      if (!detail) return sendJSON(res, 404, { error: "Alarm not found", id: alarmId });
      return sendJSON(res, 200, { alarm: detail });
    }

    // POST /alarm/ignore-all — dismiss all alarms
    if (pathname === "/alarm/ignore-all" && method === "POST") {
      const { AlarmService } = global._fwServices;
      const alarmService = new AlarmService(fwGroup);
      const result = await alarmService.ignoreAll();
      return sendJSON(res, 200, { success: true, action: "all_ignored", result });
    }

    // POST /alarm/:id/ignore — acknowledge/dismiss an alarm
    params = matchRoute(pathname, "/alarm/:id/ignore");
    if (params && method === "POST") {
      const alarmId = params.id;
      const { AlarmService } = global._fwServices;
      const alarmService = new AlarmService(fwGroup);
      const result = await alarmService.ignoreById(alarmId);
      return sendJSON(res, 200, { success: true, id: alarmId, action: "ignored", result });
    }

    // POST /host/:mac/wake — Wake-on-LAN
    params = matchRoute(pathname, "/host/:mac/wake");
    if (params && method === "POST") {
      const mac = params.mac.toUpperCase();
      const { HostService } = global._fwServices;
      const hostService = new HostService(fwGroup);
      const result = await hostService.wakeHost(mac);
      return sendJSON(res, 200, { success: true, mac, action: "wol_sent", result });
    }

    // GET /live-stats — real-time throughput and active connections
    // Uses init + liveStats flow; may not work on all Firewalla models
    if (pathname === "/live-stats" && method === "GET") {
      try {
        const { FWInitMessage } = global._fwModels;
        const { FWGroupApi } = global._fw;
        const initMsg = new FWInitMessage("0.0.0.0");
        await trackedSdkCall(() => FWGroupApi.sendMessageToBox(fwGroup, initMsg), "init");
        const result = await sendGet("liveStats", {
          type: "system",
          target: "",
          queries: { throughput: {}, activeConn: {} },
        });
        return sendJSON(res, 200, { stats: result });
      } catch (err) {
        return sendJSON(res, 501, {
          error: "liveStats not supported",
          detail: err.message || String(err),
          hint: "This feature requires an init handshake that may not be available via the P2P SDK",
        });
      }
    }

    // GET /stats/yearly — last 12 months bandwidth usage
    if (pathname === "/stats/yearly" && method === "GET") {
      const { NetworkService } = global._fwServices;
      const networkService = new NetworkService(fwGroup);
      const result = await trackedSdkCall(() => networkService.getLast12MonthlyDateUsage(), "NetworkService.yearly");
      return sendJSON(res, 200, { monthlyUsage: result });
    }

    // GET /network-monitor — network health monitoring data
    if (pathname === "/network-monitor" && method === "GET") {
      const { NetworkService } = global._fwServices;
      const networkService = new NetworkService(fwGroup);
      const result = await trackedSdkCall(() => networkService.getNetworkMonitorData(), "NetworkService.monitor");
      return sendJSON(res, 200, { monitor: result });
    }

    // GET /data-plan — data cap/plan info
    if (pathname === "/data-plan" && method === "GET") {
      const { NetworkService } = global._fwServices;
      const networkService = new NetworkService(fwGroup);
      const result = await trackedSdkCall(() => networkService.getDataPlan(), "NetworkService.dataPlan");
      return sendJSON(res, 200, { dataPlan: result });
    }

    // GET /pubkey — Firewalla box public key
    if (pathname === "/pubkey" && method === "GET") {
      const { NetworkService } = global._fwServices;
      const networkService = new NetworkService(fwGroup);
      const result = await trackedSdkCall(() => networkService.getMyPublicKey(), "NetworkService.pubkey");
      return sendJSON(res, 200, { pubkey: result });
    }

    // POST /box/shutdown — shut down the Firewalla box
    // WARNING: takes down all network security until physically restarted
    if (pathname === "/box/shutdown" && method === "POST") {
      const { FWGetMessage } = global._fwModels;
      const { FWGroupApi } = global._fw;
      const msg = new FWGetMessage("shutdown");
      const result = await trackedSdkCall(() => FWGroupApi.sendMessageToBox(fwGroup, msg), "shutdown");
      return sendJSON(res, 200, { success: true, action: "shutdown", result });
    }

    // POST /box/shutdown/cancel — cancel a pending shutdown
    if (pathname === "/box/shutdown/cancel" && method === "POST") {
      const { FWGetMessage } = global._fwModels;
      const { FWGroupApi } = global._fw;
      const msg = new FWGetMessage("shutdownCancel");
      const result = await trackedSdkCall(() => FWGroupApi.sendMessageToBox(fwGroup, msg), "shutdownCancel");
      return sendJSON(res, 200, { success: true, action: "shutdown_cancelled", result });
    }

    // POST /box/reboot — reboot the Firewalla box
    // WARNING: network security down for 2-3 minutes
    if (pathname === "/box/reboot" && method === "POST") {
      const result = await sendCmd("reboot");
      return sendJSON(res, 200, { success: true, action: "reboot", result });
    }

    // POST /box/upgrade — trigger firmware upgrade
    if (pathname === "/box/upgrade" && method === "POST") {
      const result = await sendCmd("sys:upgrade");
      return sendJSON(res, 200, { success: true, action: "upgrade", result });
    }

    // POST /raw — arbitrary box-message passthrough. HARD-GATED, OFF in prod
    // (2026-06-28 bridge-harden). This is an arbitrary-command primitive (any
    // {type,item,value,target} the SDK accepts), so bearer auth alone is NOT
    // sufficient. It is enabled ONLY when BOTH hold:
    //   (a) FIREWALLA_BRIDGE_DEBUG === "1"            (env opt-in), AND
    //   (b) a SEPARATE box-admin scope token is presented in the
    //       X-Box-Admin-Scope header matching FIREWALLA_BRIDGE_ADMIN_TOKEN
    //       (constant-time compare; distinct from the bearer).
    // When either is absent the route behaves as if it does not exist (404),
    // so prod has no arbitrary-command surface. Every hit (refused OR invoked)
    // is logged for Force-Flow.
    if (pathname === "/raw" && method === "POST") {
      const debugOn = process.env.FIREWALLA_BRIDGE_DEBUG === "1";
      const adminToken = process.env.FIREWALLA_BRIDGE_ADMIN_TOKEN || "";
      const scopeOk = !!adminToken && timingSafeEqualStr(req.headers["x-box-admin-scope"] || "", adminToken);
      if (!debugOn || !scopeOk) {
        console.warn(`[raw][refused] /raw blocked (debug=${debugOn}, scope=${scopeOk}) from ${req.socket.remoteAddress}`);
        return sendJSON(res, 404, { error: "Not found" });
      }
      const body = await parseBody(req);
      const { type, item, value, target } = body;
      if (!type || !item) return sendJSON(res, 400, { error: "type and item required" });
      console.warn(`[raw][invoked] type=${type} item=${item} target=${target || "0.0.0.0"} from ${req.socket.remoteAddress}`);
      const { FWMessage } = global._fwModels;
      const { FWGroupApi } = global._fw;
      const msg = new FWMessage(type, { item, value: value || {} }, target || "0.0.0.0");
      const result = await trackedSdkCall(() => FWGroupApi.sendMessageToBox(fwGroup, msg), `raw:${type}/${item}`);
      return sendJSON(res, 200, { result });
    }

    // Not found
    sendJSON(res, 404, { error: "Not found" });
  } catch (err) {
    if (err && (err.statusCode === 413 || err.statusCode === 400)) {
      return sendJSON(res, err.statusCode, { error: err.message });
    }
    // SDK / node-firewalla sometimes throws non-Error values (or Errors with
    // empty .message). Logging only err.message produced "[error] GET /hosts:
    // undefined" and a 500 body of {"error":null-ish} — useless for ops
    // (2026-07-30). Always surface a string.
    const msg = (err && (err.message || err.msg || err.error))
      || (typeof err === "string" ? err : null)
      || (err && err.stack ? String(err.stack).split("\n")[0] : null)
      || String(err);
    console.error(`[error] ${method} ${pathname}:`, msg);
    if (err && err.stack) console.error(err.stack.split("\n").slice(0, 6).join("\n"));
    sendJSON(res, 500, { error: msg });
  }
}

// --- Server ---

const server = http.createServer(handleRequest);

const LISTEN_HOST = process.env.FIREWALLA_BRIDGE_HOST || "127.0.0.1";
server.listen(LISTEN_PORT, LISTEN_HOST, () => {
  console.log(`Firewalla bridge listening on http://${LISTEN_HOST}:${LISTEN_PORT}`);
  console.log(`SDK keys: ${KEY_DIR}`);
});

// Init SDK after server starts (non-blocking)
const initSdkPromise = initSDK().catch((err) => {
  console.error("[startup] SDK init failed:", err);
});

// Re-authenticate every 30 minutes to prevent token expiry
const tokenRefreshInterval = setInterval(async () => {
  try {
    const { FWGroupApi } = global._fw || {};
    if (FWGroupApi) {
      await FWGroupApi.login("bridge@sanctum.local");
      console.log("[sdk] Token refreshed");
    }
  } catch (err) {
    console.error("[sdk] Token refresh failed:", err.message);
  }
}, 30 * 60 * 1000);

// Periodic adaptive rediscovery — kicks in when no successful contact for 60s.
// Pulls Firewalla back automatically after a router reboot / IP shift without
// any operator intervention. Cheap (mDNS + 1 TCP probe) so 60s is fine.
const rediscoveryInterval = setInterval(async () => {
  if (!global._fw) return;
  const sinceSuccessMs = fwState.lastSuccess ? Date.now() - fwState.lastSuccess : Infinity;
  if (sinceSuccessMs > 60_000) {
    await rediscoverIfStale("periodic check (60s without successful op)");
  } else if (fwState.source === "none" || fwState.source === null) {
    // Calls are succeeding but the source label is still the boot-time
    // fallback ("none"). Run discovery once to lock in the real path so
    // /health reports honestly.
    await rediscoverIfStale("source unconfirmed but calls succeeding");
  }
}, 60 * 1000);

// ─── Test exports (dns-floor contract tests, 2026-06-10) ────────────────────
// Purely additive: the bridge is normally launched as a script (`node
// firewalla-bridge.js`) and never require()'d, so attaching module.exports
// changes NOTHING at runtime. tests/dns-floor-bridge.contract.test.mjs
// imports these handles to drive the REAL handler over real HTTP with the
// SDK stubbed at the FWMessage/transport boundary (global._fw/_fwModels/
// _fwServices), per design §8 — route logic itself is never mocked.
module.exports = {
  server,
  handleRequest,
  _test: {
    initSdkPromise,                              // await settle before stubbing globals
    timers: [tokenRefreshInterval, rediscoveryInterval], // clear in test teardown
    setSdkReady(v) { sdkReady = !!v; },          // initSDK can't succeed under stub
    setFwGroup(g) { fwGroup = g; },              // refreshBoxInfo gates on a truthy group
    invalidateInitCache,
    peekInitCache: () => initCache,
    clearHostsCache,
    peekHostsCache: () => hostsCache,
    isRetryableBoxError,
    setSshExec(fn) { _sshExecOverride = fn || null; },
    sshCleanupIptablesRule,
    sshCleanupIptablesRules,
    findHomeKitViolation,
    reenabledLedger,                             // the switched-on rules (2026-12-10)
  },
};
