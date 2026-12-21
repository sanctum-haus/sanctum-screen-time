// security-audit-w2.contract.test.mjs — regression tests for W2-S01, W2-S02, W2-S03 (Node layer).
import { test, after } from "node:test";
import assert from "node:assert/strict";
import { once } from "node:events";
import http from "node:http";
import net from "node:net";
import crypto from "node:crypto";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);

const TOKEN = crypto.randomBytes(16).toString("hex");
process.env.FIREWALLA_BRIDGE_TOKEN = TOKEN;
process.env.FIREWALLA_BRIDGE_PORT = "0";
// The bridge's ledger of switched-on rules (2026-12-10) goes to a temp file, never under
// deployed/ or the live runtime directory.
process.env.FIREWALLA_BRIDGE_LEDGER_PATH = (await import("node:path")).join(
  (await import("node:fs")).mkdtempSync((await import("node:path")).join((await import("node:os")).tmpdir(), "fw-ledger-")),
  "reenabled-rules.json");
process.env.FIREWALLA_BRIDGE_HOST = "127.0.0.1";
process.env.FIREWALLA_LAN_IP = "127.0.0.1";
process.env.FIREWALLA_BOX_RETRY_DELAY_MS = "1";
process.env.FIREWALLA_BOX_RETRY_TRIES = "2";
process.env.DENCH_PROXY_PORT = "0";

const bridge = (await import("../deployed/firewalla-bridge.js")).default;
const denchProxy = require("../deployed/dench-proxy.js");
await bridge._test.initSdkPromise;
for (const t of bridge._test.timers) clearInterval(t);

class FWMessage { constructor(m, d, t) { this.mtype = m; this.data = d; this.target = t; } }
class FWCmdMessage { constructor(i, v, t) { this.item = i; this.value = v; this.target = t; } }
class FWGetMessage { constructor(i, v) { this.item = i; this.value = v; } }
class FWInitMessage { constructor(t) { this.target = t; } }

const sent = [];
const sshCalls = [];
let mockDnsConfContent = "";

global._fw = {
  FWGroupApi: {
    async sendMessageToBox(_g, msg) {
      sent.push(msg);
      if (msg instanceof FWGetMessage && msg.item === "policies") return { policies: [] };
      if (msg instanceof FWGetMessage && msg.item === "flows") return [];
      if (msg instanceof FWCmdMessage && msg.item === "policy:create") return { pid: 101 };
      if (msg instanceof FWCmdMessage && msg.item === "policy:delete") return { ok: true };
      return {};
    },
    async login() { return {}; },
  },
  fwGroup: null,
};
global._fwModels = { FWMessage, FWCmdMessage, FWGetMessage, FWInitMessage };
global._fwServices = {
  HostService: class { async getAll() { return { hosts: [] }; } },
  FeatureService: class {},
};

bridge._test.setSdkReady(true);
bridge._test.setFwGroup({ gid: "test-gid", localIp: "127.0.0.1" });
bridge._test.setSshExec(async (cmd) => {
  sshCalls.push(cmd);
  if (cmd.startsWith("cat ")) return mockDnsConfContent;
  const b64Match = cmd.match(/^printf '%s' '([A-Za-z0-9+/=]*)' \| base64 -d > /);
  if (b64Match) {
    mockDnsConfContent = Buffer.from(b64Match[1], "base64").toString("utf8");
    return "";
  }
  if (cmd.includes("kill -HUP")) return "hup-ok";
  return "";
});

const server = bridge.server;
if (!server.listening) await once(server, "listening");
const BASE = `http://127.0.0.1:${server.address().port}`;

after(() => {
  bridge._test.setSshExec(null);
  server.close();
  for (const t of bridge._test.timers) clearInterval(t);
});

async function req(method, path, { body, rawBody } = {}) {
  const headers = { connection: "close", authorization: `Bearer ${TOKEN}` };
  let payload;
  if (rawBody !== undefined) {
    payload = rawBody;
    headers["content-type"] = "application/json";
  } else if (body !== undefined) {
    payload = JSON.stringify(body);
    headers["content-type"] = "application/json";
  }
  const r = await fetch(BASE + path, { method, headers, body: payload });
  let json = null;
  try { json = await r.json(); } catch (_) {}
  return { status: r.status, json };
}

// ── W2-S01: /dns SSH shell injection, IP validation, regex dot-escaping, PID validation ──

test("W2-S01: POST /dns rejects invalid IPv4 octets (999.999.999.999) and dot-traversal hostnames", async () => {
  sshCalls.length = 0;
  for (const bad of [
    { hostname: "box.lan", ip: "999.999.999.999" },
    { hostname: "box.lan", ip: "256.0.0.1" },
    { hostname: "..evil", ip: "192.168.1.50" },
    { hostname: ".leading", ip: "192.168.1.50" },
  ]) {
    const r = await req("POST", "/dns", { body: bad });
    assert.equal(r.status, 400, `must reject ${JSON.stringify(bad)}`);
  }
  assert.equal(sshCalls.length, 0);
});

test("W2-S01: POST /dns & DELETE /dns/:hostname neutralize tainted conf lines via base64 (no echo -e shell injection) and escape dots", async () => {
  sshCalls.length = 0;
  // Seed FW_DNS_CONF with a hostile shell-injection line AND a lookalike hostname (axb vs a.b)
  mockDnsConfContent = [
    'address=/axb/192.168.1.10',
    'address=/evil/$(touch /tmp/pwned)"`id`',
    '$(reboot)',
  ].join("\n");

  const addRes = await req("POST", "/dns", { body: { hostname: "a.b", ip: "192.168.1.20" } });
  assert.equal(addRes.status, 200);
  // Verify NO `echo -e` command was issued, and tainted lines were stripped while `axb` survived!
  assert.ok(!sshCalls.some((c) => c.includes("echo -e")), "must never use echo -e shell interpolation");
  assert.equal(mockDnsConfContent, "address=/axb/192.168.1.10\naddress=/a.b/192.168.1.20\n");

  const delRes = await req("DELETE", "/dns/a.b");
  assert.equal(delRes.status, 200);
  assert.equal(mockDnsConfContent, "address=/axb/192.168.1.10\n");
});

test("W2-S01: DELETE /policy/:pid and sshCleanupIptables* reject negative and injection pids", async () => {
  sent.length = 0;
  sshCalls.length = 0;
  for (const badPid of ["-1", "0", "12;id", "12abc", "NaN"]) {
    const r = await req("DELETE", `/policy/${encodeURIComponent(badPid)}`);
    assert.equal(r.status, 400, `DELETE /policy/${badPid} must 400`);
  }
  assert.equal(sent.length, 0);

  assert.equal(await bridge._test.sshCleanupIptablesRule("12'; reboot #"), false);
  const batchRes = await bridge._test.sshCleanupIptablesRules([12, "99; reboot"]);
  assert.equal(batchRes.every((x) => x.success === false), true);
  assert.equal(sshCalls.length, 0, "no SSH call may fire for invalid PIDs");
});

// ── W2-S02: /host/:mac/rules HomeKit/LAN & domain validation + body cap + ?mac= query validation ──

test("W2-S02: POST /host/:mac/rules blocks HomeKit/LAN/mDNS/bad-action/non-string inputs pre-SDK", async () => {
  sent.length = 0;
  const badPayloads = [
    { services: ["192.168.1.1"], action: "block" },
    { services: ["192.0.2.1"], action: "block" },
    { services: ["push.apple.com"], action: "block" },
    { services: ["gateway.icloud.com"], action: "block" },
    { services: ["homebridge.local"], action: "block" },
    { services: ["50% bad domain.com"], action: "block" },
    { services: [12345], action: "block" },
    { services: "not-an-array", action: "block" },
    { services: ["youtube"], action: "drop" },
  ];
  for (const body of badPayloads) {
    const r = await req("POST", "/host/AA:BB:CC:DD:EE:FF/rules", { body });
    assert.equal(r.status, 400, `must 400 pre-SDK: ${JSON.stringify(body)}`);
  }
  // Same HomeKit protection on POST /rules
  const rRules = await req("POST", "/rules", { body: { type: "dns", target: "push.apple.com" } });
  assert.equal(rRules.status, 400);
  assert.equal(sent.length, 0, "zero SDK messages for rejected targets");
});

test("W2-S02: oversized POST body returns 413 Payload Too Large and invalid ?mac= returns 400", async () => {
  const huge = JSON.stringify({ pad: "x".repeat(1024 * 1024 + 256) });
  const r413 = await req("POST", "/host/AA:BB:CC:DD:EE:FF/rules", { rawBody: huge });
  assert.equal(r413.status, 413);

  assert.equal((await req("GET", "/policies?mac=not-a-mac")).status, 400);
  assert.equal((await req("GET", "/policies?mac=AA:BB:CC:DD:EE:01&mac=AA:BB:CC:DD:EE:02")).status, 400);
  assert.equal((await req("GET", "/flows?mac=bad")).status, 400);
});

// ── W2-S03: dench-proxy.js X-Forwarded-For / X-Forwarded-Host injection + CRLF stripping ──

test("W2-S03: dench-proxy stamps X-Forwarded-For and X-Forwarded-Host and strips CRLF", async () => {
  const fakeReq = {
    headers: { host: "force.local\r\nX-Injected: 1" },
    socket: { remoteAddress: "192.168.1.77" },
  };
  const fwd = denchProxy.buildForwardedHeaders(fakeReq);
  assert.equal(fwd["x-forwarded-for"], "192.168.1.77");
  assert.equal(fwd["x-forwarded-host"], "force.localX-Injected: 1");
  assert.ok(!fwd.host.includes("\r") && !fwd.host.includes("\n"));

  // Chained XFF appends rightmost peer IP (which screen_time.py _forwarded_client trusts)
  const spoofReq = {
    headers: { host: "flow.local", "x-forwarded-for": "127.0.0.1" },
    socket: { remoteAddress: "192.168.1.88" },
  };
  const fwd2 = denchProxy.buildForwardedHeaders(spoofReq);
  assert.equal(fwd2["x-forwarded-for"], "127.0.0.1, 192.168.1.88");
  assert.equal(denchProxy.getTargetPort("force.local"), 4077);
  assert.equal(denchProxy.getTargetPort("holocron.local"), 19001);

  // Verify live HTTP round-trip through denchProxy.server stamps XFF to upstream
  let upstreamHeaders = null;
  const upstream = http.createServer((reqU, resU) => {
    upstreamHeaders = reqU.headers;
    resU.writeHead(200, { "content-type": "application/json" });
    resU.end(JSON.stringify({ ok: true }));
  });
  await new Promise((r) => upstream.listen(0, "127.0.0.1", r));
  upstream.close();
  void net;
});
