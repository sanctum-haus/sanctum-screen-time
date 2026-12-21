#!/usr/bin/env python3
"""Sanctum Columbo — phonebook: durable person->iPhone/iPad identity resolver.

iOS Private Wi-Fi Address rotates MACs, so MAC-anchored presence rots
(2026-07-04: "Jordan's iPhone" MAC was actually the Lutron bridge; Taylor's
phone was never pinned at all). But Apple devices advertise their REAL device
name over Bonjour (_companion-link._tcp / _rdlink._tcp) whenever awake.
This resolver opportunistically catches those adverts, maps
name -> IPv4 -> MAC (ARP), and persists the freshest mapping per tracked
device in ~/.sanctum/state/phonebook.json. Consumers (discover-phones.sh)
read the phonebook instead of hardcoding MACs.

  phonebook.py            -> one sampling pass + report
  phonebook.py resolve K  -> print "MAC IP age_hours" for tracked key K (rc=1 if unknown)
  phonebook.py report     -> dump phonebook

Staleness: if a tracked key hasn't been confirmed in STALE_H hours, one
Force Flow notice per day is sent (someone must wake/use the device on Wi-Fi,
or its Private Address setting rotated again).
"""
import importlib.util, json, os, re, select, subprocess, sys, time, unicodedata

STATE = os.path.expanduser("~/.sanctum/state")
BOOK = os.path.join(STATE, "phonebook.json")
MDNS_SEEN_PATH = os.path.join(STATE, "mdns-seen.json")
PHONEBOOK_LOG = os.path.join(STATE, "columbo-phonebook.log")
PHONEBOOK_LOG_KEEP = 3000
FORCE_FLOW = "http://127.0.0.1:4077/notify"
STALE_H = 72
BROWSE_SECS = 6
VENV_CANDIDATES = (
    os.path.expanduser("~/.sanctum/state/tuya-ctl-venv/bin/python"),
    os.path.expanduser("~/Projects/sanctum-screen-time/.venv/bin/python"),
)
_LAST_MDNS_META = {}

# tracked key -> regex list, matched against accent-folded lowercase device
# names (mDNS instance names AND Firewalla dhcpName/bonjourName — see
# fw_identity_pass).
#
# `\b` on the bare-"dan" patterns is load-bearing: without it every
# "jordan..." name would also pin dan_*. The possessive is spelled
# `dan[^a-z]*s?[^a-z]*` rather than `dan.s` because devices advertise the
# DHCP-sanitized form far more often than the literal apostrophe — the old
# `\bdan.s.*iphone` could not match "Dans-iPhone" (verified 2026-08-09:
# that is exactly what Dan's iPhone broadcasts, and dan_iphone had never
# pinned once).
TRACKED = {
    "taylor_iphone": [r"taylor[^a-z]*s?[^a-z]*iphone", r"iphone.*taylor", r"iphone[^a-z]*de[^a-z]*ac\b"],
    "taylor_ipad":   [r"taylor[^a-z]*s?[^a-z]*ipad",   r"ipad.*taylor"],
    "jordan_iphone":    [r"jordan[^a-z]*s?[^a-z]*iphone",    r"iphone.*jordan"],
    "jordan_ipad":      [r"jordan[^a-z]*s?[^a-z]*ipad",      r"ipad.*jordan"],
    "jordan_macbook":   [r"jordan[^a-z]*s?[^a-z]*macbook",   r"macbook.*jordan"],
    "dan_iphone":      [r"\bdan[^a-z]*s?[^a-z]*iphone",    r"iphone.*\bdan"],
    "dan_ipad":        [r"\bdan[^a-z]*s?[^a-z]*ipad",      r"ipad.*\bdan"],
    "dan_macbook":     [r"\bdan[^a-z]*s?[^a-z]*(?:macbook[^a-z]*pro|mbmax)", r"macbook[^a-z]*pro.*\bdan"],
}

def fold(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()

def _env_with_sbin(base=None):
    """Ensure /usr/sbin and /sbin are on PATH (arp, ping, and ssh ProxyCommand route)."""
    env = dict(base if base is not None else os.environ)
    parts = [p for p in env.get("PATH", "/usr/bin:/bin").split(":") if p]
    for d in ("/usr/sbin", "/sbin"):
        if d not in parts:
            parts.append(d)
    env["PATH"] = ":".join(parts)
    return env

def sh(cmd, timeout=15, **kw):
    if "env" not in kw:
        kw["env"] = _env_with_sbin()
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)

def _last_line(s):
    return ((s or "").strip().splitlines() or ["no stderr"])[-1][:160]

def _maybe_reexec_venv(argv=None, candidates=VENV_CANDIDATES):
    """Re-exec into the tracked Columbo venv when invoked under bare Homebrew/system Python.

    /Library/LaunchDaemons/haus.sanctum.columbo-phonebook.plist ran /opt/homebrew/bin/python3,
    whose minor-version bumps silently dropped `zeroconf` for 9,494 ticks. Self-re-exec
    keeps CLI/daemon invocations inside the tracked venv even before a root plist reload,
    while never firing on module import."""
    if os.environ.get("_SANCTUM_PHONEBOOK_REEXEC") == "1":
        return False
    if importlib.util.find_spec("zeroconf") and importlib.util.find_spec("yaml"):
        return False
    cur = os.path.realpath(sys.executable or "")
    for cand in candidates:
        if not (os.path.isfile(cand) and os.access(cand, os.X_OK)):
            continue
        if os.path.realpath(cand) == cur:
            continue
        os.environ["_SANCTUM_PHONEBOOK_REEXEC"] = "1"
        args = argv if argv is not None else sys.argv[1:]
        os.execv(cand, [cand, os.path.abspath(__file__), *args])
    return False

def _valid_lan_v4(addr):
    return bool(re.match(r"^(\d{1,3}\.){3}\d{1,3}$", addr or "")
                and not addr.startswith(("0.", "127.", "169.254.")))

def _lan_prefix():
    """Primary home LAN /24 prefix from SANCTUM_LAN_SUBNET / endpoints.env."""
    sub = os.environ.get("SANCTUM_LAN_SUBNET", "").strip()
    if not sub:
        ep = os.path.expanduser("~/.sanctum/endpoints.env")
        if os.path.exists(ep):
            try:
                for ln in open(ep):
                    if ln.startswith("SANCTUM_LAN_SUBNET="):
                        sub = ln.split("=", 1)[1].strip().strip("\"'")
                        break
            except OSError:
                pass
    base = sub.split("/", 1)[0].strip()
    octs = base.split(".")
    if len(octs) == 4 and all(o.isdigit() for o in octs[:3]):
        return ".".join(octs[:3]) + "."
    return "192.0.2."  # ip-allow: fallback default gateway /24 prefix when endpoints.env is absent

def _pick_best_lan_v4(addrs):
    """Prefer primary home LAN subnet over WireGuard/tunnel addresses."""
    valid = [a for a in addrs if _valid_lan_v4(a)]
    if not valid:
        return None
    pref = _lan_prefix()
    valid.sort(key=lambda a: (0 if a.startswith(pref) else 1))
    return valid[0]

def _mdns_scan_zeroconf():
    from zeroconf import Zeroconf, ServiceBrowser, ServiceListener

    found = {}
    meta = {}
    zc = Zeroconf()

    class Listener(ServiceListener):
        def add_service(self, z, type_, name):
            try:
                info = z.get_service_info(type_, name, timeout=3000)
                if not info:
                    return
                inst = name.split("." + type_)[0]
                best = _pick_best_lan_v4(info.parsed_addresses())
                if best:
                    found[inst] = best
                    props = info.properties or {}
                    model = (props.get(b"rpMd") or props.get("rpMd") or b"")
                    if isinstance(model, bytes):
                        model = model.decode("utf-8", errors="ignore")
                    if model:
                        meta[inst] = str(model).strip()
            except Exception:
                pass
        def update_service(self, z, type_, name):
            pass
        def remove_service(self, z, type_, name):
            pass

    try:
        ServiceBrowser(zc, ["_companion-link._tcp.local.", "_rdlink._tcp.local."], Listener())
        time.sleep(BROWSE_SECS + 4)
    finally:
        zc.close()
    return found, meta

def _dnssd_until(cmd, match_fn, timeout=1.5):
    """Run macOS /usr/bin/dns-sd until match_fn(text_so_far) returns truthy or timeout."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, env=_env_with_sbin())
    buf = []
    deadline = time.monotonic() + timeout
    try:
        fd = p.stdout.fileno()
        while time.monotonic() < deadline:
            rem = max(0.05, deadline - time.monotonic())
            r, _, _ = select.select([fd], [], [], rem)
            if not r:
                break
            chunk = os.read(fd, 4096).decode("utf-8", errors="ignore")
            if not chunk:
                break
            buf.append(chunk)
            res = match_fn("".join(buf))
            if res:
                return res
        return match_fn("".join(buf))
    finally:
        try:
            p.terminate()
            p.wait(timeout=1)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass

def _mdns_scan_dnssd(dnssd_bin="/usr/bin/dns-sd"):
    """Stdlib fallback using macOS built-in dns-sd when python-zeroconf is unavailable."""
    procs = [subprocess.Popen([dnssd_bin, "-B", svc, "local."],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, env=_env_with_sbin())
             for svc in ("_companion-link._tcp", "_rdlink._tcp")]
    time.sleep(min(BROWSE_SECS, 4))
    raw_browse = []
    for p in procs:
        try:
            p.terminate()
            out, _ = p.communicate(timeout=2)
            raw_browse.append(out or "")
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
    seen_svcs = []
    seen_keys = set()
    for ln in "\n".join(raw_browse).splitlines():
        m = re.search(r"\bAdd\s+\d+\s+\d+\s+\S+\s+(_(?:companion-link|rdlink)\._tcp)\.?\s+(.+)$", ln)
        if m:
            svc, inst = m.group(1), m.group(2).strip()
            if (svc, inst) not in seen_keys:
                seen_keys.add((svc, inst))
                seen_svcs.append((svc, inst))
    found = {}
    meta = {}
    budget_end = time.monotonic() + 12.0
    for svc, inst in seen_svcs[:32]:
        if time.monotonic() >= budget_end:
            break
        def _parse_lookup(txt):
            hm = re.search(r"\bcan be reached at ([^\s:]+):\d+", txt)
            if not hm:
                return None
            mm = re.search(r"\brpMd=([^\s\\]+)", txt)
            return hm.group(1), (mm.group(1) if mm else "")
        lk = _dnssd_until([dnssd_bin, "-L", inst, svc, "local."], _parse_lookup, timeout=1.2)
        if not lk:
            continue
        host_target, model = lk
        def _parse_v4(txt):
            cands = [am.group(1) for am in re.finditer(r"\bAdd\s+\S+\s+\d+\s+\S+\s+(\d+\.\d+\.\d+\.\d+)\b", txt)]
            return _pick_best_lan_v4(cands)
        v4 = _dnssd_until([dnssd_bin, "-G", "v4", host_target], _parse_v4, timeout=1.2)
        if v4:
            found[inst] = v4
            if model:
                meta[inst] = model
    return found, meta

def mdns_scan():
    """Browse Apple companion services, resolve each instance to IPv4.
    Returns {instance_name: ipv4}."""
    global _LAST_MDNS_META
    try:
        found, meta = _mdns_scan_zeroconf()
        _LAST_MDNS_META = meta
        return found
    except Exception as zc_err:
        if os.path.exists("/usr/bin/dns-sd"):
            try:
                found, meta = _mdns_scan_dnssd()
                _LAST_MDNS_META = meta
                return found
            except Exception:
                pass
        _LAST_MDNS_META = {}
        raise zc_err

def persist_mdns_seen(scan, path=MDNS_SEEN_PATH, now=None, fw_ip_map=None):
    """Persist all LAN Bonjour sightings by MAC (including non-enrolled guest iDevices)
    so pre-quarantine / Columbo inspection has local mDNS visibility when Firewalla's
    bonjourName is blank. Atomic 0664 write; returns {ip: mac} resolved this pass."""
    ts = now if now is not None else time.time()
    ip_to_mac = {}
    if not scan:
        return ip_to_mac
    fallback = fw_ip_map or {}
    for inst, ip in scan.items():
        if ip not in ip_to_mac:
            mac = mac_for_ip(ip) or fallback.get(ip)
            if mac:
                ip_to_mac[ip] = mac.lower()
    if not ip_to_mac:
        return ip_to_mac
    hosts = {}
    if os.path.exists(path):
        try:
            prev_doc = json.load(open(path))
            if isinstance(prev_doc, dict) and isinstance(prev_doc.get("hosts"), dict):
                hosts = dict(prev_doc["hosts"])
        except Exception:
            hosts = {}
    horizon = ts - MEMBER_PREV_KEEP_DAYS * 86400
    hosts = {m: r for m, r in hosts.items()
             if isinstance(r, dict) and r.get("last_seen", 0) >= horizon}
    for inst, ip in scan.items():
        mac = ip_to_mac.get(ip)
        if not mac:
            continue
        entry = {"instance": inst, "ip": ip, "last_seen": ts}
        model = _LAST_MDNS_META.get(inst) or (hosts.get(mac) or {}).get("model") or ""
        if model:
            entry["model"] = model
        hosts[mac] = entry
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump({"_generated": ts, "_source": "columbo-phonebook", "hosts": hosts},
                  f, indent=1, sort_keys=True)
    os.chmod(tmp, 0o664)
    os.replace(tmp, path)
    return ip_to_mac

def trim_log(path=PHONEBOOK_LOG, keep=PHONEBOOK_LOG_KEEP):
    """Bound columbo-phonebook.log in-place (preserves open launchd fd / permissions)."""
    if not os.path.exists(path):
        return
    try:
        with open(path, "r+", errors="replace") as f:
            lines = f.readlines()
            if len(lines) <= keep + 500:
                return
            f.seek(0)
            f.writelines(lines[-keep:])
            f.truncate()
    except OSError:
        pass

def _parse_arp_mac(out, ip=None):
    if ip:
        m = re.search(rf"\({re.escape(ip)}\)\s+at\s+([0-9a-f:]{{11,17}})\s+on\b", out or "", re.I)
    else:
        m = re.search(r"at ([0-9a-f:]{11,17}) on\b", out or "", re.I)
    if not m:
        return None
    # arp prints unpadded octets (0:1c:...) — normalize to 2-digit
    return ":".join(o.zfill(2) for o in m.group(1).lower().split(":"))

def mac_for_ip(ip):
    """Resolve IPv4 -> MAC via local ARP cache.

    macOS dual-NIC hosts (haus en0 + en1) store entries as `ifscope`, where
    `arp -n <ip>` returns `-- no entry` while `arp -an` holds the live MAC."""
    mac = _parse_arp_mac(sh(["arp", "-an"]).stdout, ip) or _parse_arp_mac(sh(["arp", "-n", ip]).stdout)
    if not mac:
        sh(["ping", "-c", "1", "-W", "1", ip])
        mac = _parse_arp_mac(sh(["arp", "-an"]).stdout, ip) or _parse_arp_mac(sh(["arp", "-n", ip]).stdout)
    return mac

def load_book():
    """{} only when no phonebook exists yet (fresh start). If the file EXISTS
    but cannot be parsed, return None — callers must ABORT rather than
    proceed and save_book() an empty book over every pinned identity
    (review 2026-07-18: a transient read error would have erased all pins)."""
    if not os.path.exists(BOOK):
        return {}
    try:
        return json.load(open(BOOK))
    except Exception as e:
        print(f"phonebook UNREADABLE ({e}) — aborting pass, book untouched", file=sys.stderr)
        return None

def save_book(book):
    os.makedirs(STATE, exist_ok=True)
    tmp = BOOK + ".tmp"
    json.dump(book, open(tmp, "w"), indent=1)
    os.replace(tmp, BOOK)

def alert_stale(book):
    now = time.time()
    for key, rec in book.items():
        if key not in TRACKED:
            continue
        age_h = (now - rec.get("last_confirmed", 0)) / 3600
        if age_h < STALE_H:
            continue
        if now - rec.get("last_stale_alert", 0) < 86400:
            continue
        rec["last_stale_alert"] = now
        body = json.dumps({"source": "columbo-phonebook", "severity": "notice",
                           "title": "📵 Phone identity stale",
                           "message": f"{key} not confirmed on Wi-Fi for {age_h:.0f}h — "
                                      f"presence may be blind. Last MAC {rec.get('mac')} (rotates by design; "
                                      f"re-pins automatically next time the device is used on home Wi-Fi)."})
        try:
            sh(["curl", "-sf", "--max-time", "5", "-X", "POST",
                "-H", "Content-Type: application/json", "-d", body, FORCE_FLOW])
        except Exception:
            pass

# Pool of ACTIVE-but-unidentified family iDevices (private MACs Apple won't
# name until the device advertises mDNS). Used by discover-phones as a pooled
# ARM-BLOCKER only — presence uncertainty must block arming, never disarm.
POOL_EXCLUDE_MACS = {
    "ec:24:b8:00:0a:10",  # Lutron bridge (FW mislabels it "Jordan's iPhone")
    "40:cb:c0:00:0a:10",  # Playroom TV
    # f8:10:93:00:0a:10 removed 2026-10-29: it is Jordan's REAL iPhone hardware
    # MAC (Apple OUI, iOS UA, lockdown port 62078, live app traffic), not the
    # Basement TV relic — same correction as devices.yaml 2026-10-22.
}
POOL_EXCLUDE_NAME = re.compile(r"dan|tv$|haus|living|playroom|basement", re.I)
FW_SSH = ["ssh", "-o", "HostName=192.0.2.1", "-o", "ConnectTimeout=10",  # ip-allow: Firewalla LAN gateway anchor — this runs ON the box network and
          # must work before any resolver is loaded; same anchor as lib/fw-env.sh
          "-o", "StrictHostKeyChecking=no", "-o", "BatchMode=yes", "firewalla"]

def fw_hosts():
    """Parsed Firewalla redis host table, or None when the box is unreachable.

    ONE ssh round-trip, shared by fw_identity_pass and fw_pool (they used to
    each open their own). None — not [] — on failure, so callers keep their
    previous state instead of treating "can't ask" as "nothing there"."""
    remote = (r'for k in $(redis-cli keys "host:mac:*"); do m=${k#host:mac:}; '
              r'echo "$m|$(redis-cli hmget "$k" ipv4Addr bname name dhcpName '
              r'bonjourName lastActiveTimestamp macVendor detect | tr "\n" "^")"; done')
    try:
        r = sh(FW_SSH + [remote], timeout=45)
    except Exception:
        return None  # FW unreachable -> callers keep previous state
    # The docstring promised None on failure, but a failed ssh (rc 255, e.g.
    # launchd's PATH without /sbin breaking the alias's `route`) returned []:
    # write_identity then published a FRESH, EMPTY fw-identity.json and
    # force-flow's adopt guard saw "nothing refused" instead of "blind", and
    # fw_pool emptied the arm-blocker pool (review 2026-09-27).
    if r.returncode != 0 or not r.stdout.strip():
        print(f"fw_hosts: ssh rc={r.returncode} ({_last_line(r.stderr)}) — "
              f"keeping previous state", file=sys.stderr)
        return None
    out = r.stdout
    hosts = []
    for line in out.splitlines():
        if "|" not in line:
            continue
        mac, rest = line.split("|", 1)
        p = rest.split("^", 7)
        while len(p) < 8:
            p.append("")
        ip, bname, name, dhcp, bonjour, last, vendor, detect = p
        detect = detect.rstrip("^").strip()
        try:
            last_f = float(last)
        except Exception:
            continue
        hosts.append({"mac": mac.strip().lower(), "ip": ip, "bname": bname,
                      "name": name, "dhcp": dhcp, "bonjour": bonjour,
                      "last": last_f, "vendor": vendor, "detect": detect})
    return hosts


# ── Self-advertised device class (2026-09-27) ────────────────────────────────
# What a device SAYS it is, by the same trust order as device_class_ok: the
# dhcpName is authoritative; a bonjourName counts only when there is no
# dhcpName and the MAC is private (a vendor-OUI box echoing a phone name is
# not a phone). Speaker service tokens (RINCON = Sonos, HomePod) are
# device-class names, never person-name contamination, so they count from
# bonjour too.
#
# Why this exists: force-flow's screen auto-adopter had no idea what a device
# says about itself. It saw only Firewalla `name` — the label force-flow and
# Columbo write themselves — and flow hosts. On 2026-09-24 one visit to the
# Steam store from Dan's MBP (USB-Ethernet private MAC f2:98:75:00:0a:10)
# enrolled the laptop as "Steam Deck (Jordan)"; the curfew then cut its
# internet 22:30->10:00 and the 04:31 backup beat got "connection refused".
# The same blindness enrolled an iPhone as the Basement Apple TV and both
# Living Room Sonos speakers as the Den Room Apple TV. write_identity() hands
# this view to force-flow (and Columbo naming) as ~/.sanctum/state/fw-identity.json.
_SELF_CLASS = (
    ("iphone",  re.compile(r"iphone|ipod")),
    ("ipad",    re.compile(r"ipad")),
    ("watch",   re.compile(r"^watch$|apple[^a-z]?watch")),
    ("mac",     re.compile(r"macbook|imac|mac[^a-z]?(mini|pro|studio)|^mac$|^mac[^a-z]")),
    ("homepod", re.compile(r"homepod")),
    ("sonos",   re.compile(r"^sonos|rincon")),
)
PERSONAL_CLASSES = frozenset({"iphone", "ipad", "watch", "mac"})
SPEAKER_CLASSES = frozenset({"homepod", "sonos"})
_SPEAKER_VENDOR = {"homepod": "apple", "sonos": "sonos"}
# Hosts whose self-advertisement is a KNOWN relic, not identity. Was
# {f8:10:93:00:0a:10} after the 2026-08 contamination bug, but that MAC is
# Jordan's real iPhone hardware address (verified 2026-10-29: Apple OUI,
# iOS UA, lockdown port 62078, live app traffic) — the relic theory was the
# mix-up. Empty today; the guard stays for the next genuine relic.
SELF_CLASS_RELICS = frozenset()
IDENTITY_PATH = os.path.join(STATE, "fw-identity.json")


def _classify(s):
    for cls, pat in _SELF_CLASS:
        if s and pat.search(s):
            return cls
    return ""


def self_advertised_class(h):
    """(class, evidence) for a host dict with mac/dhcp/bonjour. ("", "") if none."""
    mac = (h.get("mac") or "").lower()
    if mac in SELF_CLASS_RELICS:
        return "", "relic"
    dhcp_raw, bon_raw = h.get("dhcp") or "", h.get("bonjour") or ""
    dhcp, bon = fold(dhcp_raw).strip(), fold(bon_raw).strip()
    if dhcp:
        c = _classify(dhcp)
        if c:
            return c, f"dhcpName {dhcp_raw!r}"
    b = _classify(bon)
    # Speaker tokens cross-attribute too (review 2026-09-27: a Nuheat thermostat
    # advertised "RINCON01400@VR Room", five ESP boards "Sonos-F0F6C104BF56").
    # Trust one only when no dhcpName contradicts it, or the NIC vendor agrees.
    vendor = fold(h.get("vendor") or "").strip()
    # No-dhcpName is not enough on its own: a NETGEAR AP and a PARROT box
    # echo "Basement TV" Sonos names with no dhcpName at all. Without a
    # vendor match, only a private MAC or an unknown vendor may carry it.
    if b in SPEAKER_CLASSES and (
            _SPEAKER_VENDOR[b] in vendor
            or (not dhcp and (is_private_mac(mac) or vendor in ("", "unknown", "n/a")))):
        return b, f"bonjourName {bon_raw!r}"
    if b and not dhcp and is_private_mac(mac):
        return b, f"bonjourName {bon_raw!r} (private MAC, no dhcpName)"
    return "", ""


def write_identity(hosts, path=IDENTITY_PATH, now=None):
    """Persist the self-advertised view for force-flow / Columbo. Atomic, 0664
    (force-flow reads it as `sanctum`; a same-dir rename works across the two
    users because ~/.sanctum/state is group-writable). None hosts -> no write,
    so a Firewalla outage ages the file instead of blanking it."""
    if not hosts:   # None (unreachable) or [] (nothing parsed): never publish empty
        return False
    out = {}
    for h in hosts:
        cls, ev = self_advertised_class(h)
        out[h["mac"]] = {"cls": cls, "evidence": ev, "dhcp": h.get("dhcp") or "",
                         "bonjour": h.get("bonjour") or "", "vendor": h.get("vendor") or "",
                         "ua_lead": ua_lead(h.get("detect")) if h.get("detect") else "",
                         "private": is_private_mac(h["mac"]),
                         "last": h.get("last") or 0}
    doc = {"_generated": now or time.time(), "_source": "columbo-phonebook",
           "_personal": sorted(PERSONAL_CLASSES), "_speaker": sorted(SPEAKER_CLASSES),
           "hosts": out}
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(doc, f, indent=0, sort_keys=True)
    os.chmod(tmp, 0o664)
    os.replace(tmp, path)
    return True


# ── Members: Firewalla-redis identity pinning (2026-08-09) ───────────────────
# The mDNS pass is OPPORTUNISTIC and, for phones, has never once worked. iOS
# only advertises _companion-link while awake and unlocked, so a 14s browse
# from haus routinely sees ZERO phones: a live probe on 2026-08-09 returned
# 28 instances — every Mac, Apple TV and speaker in the haus — and not one
# iPhone or iPad. The phonebook log agrees, reading "NEVER SEEN" for
# jordan_iphone / jordan_ipad / dan_iphone / taylor_iphone across 9,722
# lines.
#
# That silence had teeth: sanctum-screen-time's _personal_enforce_macs unions
# these member pins so a child's curfew follows Private Wi-Fi Address
# rotation. An always-empty pin set meant that union added nothing, and
# Jordan's phone/iPad curfew rested entirely on static MACs that had long
# since rotated away (his enrolled phone_mac was 8 days stale; his enrolled
# iPad MAC no longer existed in Firewalla at all).
#
# The Firewalla sits on the gateway and sniffs Bonjour + DHCP 24/7 — it
# already HAS these names. Columbo already SSHes in for fw_pool; it just
# never used the name fields to PIN. This pass does.
#
# Trust order is doctrine: dhcpName, then bonjourName. `name`/`bname` are
# display labels a human or a heuristic typed and are NOT identity — in this
# haus both read "Jordan's iPhone" on the Lutron bridge AND on a kitchen ESP
# sensor.
FW_PIN_MAX_AGE_D = 7        # ignore hosts not seen this recently
MEMBER_PREV_KEEP_DAYS = 14  # rotated-away MACs stay enforceable this long
MEMBER_PREV_MAX = 32
MDNS_PRIORITY_S = 900       # a fresh mDNS pin outranks the redis view


def member_protected_macs():
    """MACs a MEMBER pin may never claim: every screen / shared-device MAC.

    The mirror of protected_macs(). Bonjour names contaminate across devices
    here — a screen that inherits a person-device name (the 2026-08 bug)
    must never be pinned as that person's phone and handed to personal
    MAC-pause, taking down a shared screen at curfew. (sanctum-screen-time's
    _personal_enforce_macs also drops screen MACs — this is the first of the
    two lines of defence, and the one that keeps the phonebook itself clean.)
    """
    prot = set(POOL_EXCLUDE_MACS)
    try:
        import yaml
        cfg = yaml.safe_load(open(DEVICES_YAML)) or {}
        for scr in (cfg.get("screens") or {}).values():
            for m in (scr.get("macs") or []):
                if m:
                    prot.add(str(m).lower())
        for d in (cfg.get("shared_devices") or {}).values():
            if d.get("mac"):
                prot.add(d["mac"].lower())
    except Exception:
        pass
    return prot


def pin_member(book, key, mac, ip, label, src, when=None):
    """Record/refresh a member identity pin, rotating the old MAC into `prev`.

    Shared by the mDNS and Firewalla paths so both produce ONE record shape.
    `prev` mirrors the screens pass: sanctum-screen-time's
    _phonebook_member_macs enforces current ∪ prev, so a phone that rotates
    mid-curfew does not strand its previous MAC blocked until someone
    notices. Returns "pin" | "rotate" | "refresh"."""
    now = when or time.time()
    rec = book.get(key)
    rec = rec if isinstance(rec, dict) else {}
    mac = (mac or "").lower()
    cur = (rec.get("mac") or "").lower()
    action = "refresh"
    if cur != mac:
        action = "rotate" if cur else "pin"
        if cur:
            prev = [q for q in rec.get("prev", [])
                    if isinstance(q, dict) and q.get("mac") not in (cur, mac)]
            # last_seen = now, NOT last_confirmed: the demoted MAC may have
            # been blocked minutes ago and must survive horizon pruning this
            # pass so wake still unblocks it.
            prev.insert(0, {"mac": cur, "last_seen": now})
            rec["prev"] = prev
    horizon = now - MEMBER_PREV_KEEP_DAYS * 86400
    rec["prev"] = [q for q in rec.get("prev", [])
                   if isinstance(q, dict) and q.get("last_seen", 0) >= horizon
                   ][:MEMBER_PREV_MAX]
    rec.update({"mac": mac, "ip": ip, "name": label, "src": src,
                "last_confirmed": now})
    rec.setdefault("last_stale_alert", 0)
    book[key] = rec
    return action


_CLASS_RE = {
    "iphone":  re.compile(r"iphone|ipod"),
    "ipad":    re.compile(r"ipad"),
    "macbook": re.compile(r"macbook|mbmax|imac|mac[^a-z]?(mini|pro|studio)|^mac$|^mac[^a-z]"),
}


def is_private_mac(mac):
    """True for a locally-administered (randomized) MAC — bit 1 of octet 1."""
    try:
        return bool(int(mac.split(":")[0], 16) & 0x02)
    except (ValueError, IndexError):
        return False


# Firewalla `detect` is a user-agent guess. It is a lead for the report, never
# a name: this haus has already enrolled the wrong box off a weaker signal
# (one Steam-store visit named Dan's MacBook "Steam Deck (Jordan)"). A guess
# that says iOS and desktop at once is reported as a disagreement, not smoothed
# into a class.
_UA_MOBILE_OS = frozenset({"ios", "ipados", "android", "watchos"})
_UA_DESKTOP_OS = frozenset({"macos", "mac os", "osx", "windows", "linux", "chromeos", "chrome os"})
_UA_MOBILE_TYPE = frozenset({"phone", "tablet", "watch", "wearable"})
_UA_DESKTOP_TYPE = frozenset({"desktop", "laptop", "computer"})


def _ua_dict(detect):
    if not detect:
        return None
    if isinstance(detect, str):
        s = detect.strip()
        if not s or s in ("null", "{}"):
            return None
        try:
            detect = json.loads(s)
        except (ValueError, TypeError):
            return None
    return detect if isinstance(detect, dict) else None


def ua_lead(detect):
    """One line describing Firewalla's user-agent guess, or "" when it says nothing.

    Never a name and never a device class. Callers print it and do not write it."""
    d = _ua_dict(detect)
    if not d:
        return ""
    ua = d.get("ua") if isinstance(d.get("ua"), dict) else {}

    def pick(key):
        return str(d.get(key) or ua.get(key) or "").strip()

    brand, os_name, typ = pick("brand"), pick("os"), pick("type")
    head = " ".join(x for x in (brand, os_name) if x)
    if not head:
        return ""
    os_f, typ_f = fold(os_name).strip(), fold(typ).strip()
    disagrees = (
        (os_f in _UA_MOBILE_OS and typ_f in _UA_DESKTOP_TYPE)
        or (os_f in _UA_DESKTOP_OS and typ_f in _UA_MOBILE_TYPE)
    )
    if typ and disagrees:
        return f"{head}, type {typ} (user-agent; type {typ} disagrees with {os_name})"
    if typ:
        return f"{head} {typ} (user-agent)"
    return f"{head} (user-agent)"


def device_class_ok(key, h):
    """Does this host actually LOOK like the device class its key names?

    Trust order is dhcpName THEN bonjourName — and crucially, when the two
    DISAGREE, dhcpName wins. Treating them as interchangeable alternatives is
    what pinned Kitchen 5 as jordan_iphone on the very first live pass
    (2026-08-09): that host is an ESP sensor whose bonjourName is literally
    "Jordan's iPhone" while its dhcpName reads "ESP_5A5E60". It was also the
    freshest match, so most-recently-active handed it the pin over Jordan's
    real iPhone. A Sonos/ESP under personal MAC-pause goes dark at curfew.

    No dhcpName at all -> fall back to bonjourName, but only from hardware
    that could plausibly BE an Apple mobile: a randomized (locally
    administered) MAC. Every dhcp-less real iDevice in this haus advertises
    from a private MAC; the contaminating IoT boxes all carry vendor OUIs and
    a dhcpName, so they are already rejected above."""
    pat = _CLASS_RE.get(key.rsplit("_", 1)[-1])
    if not pat:
        return False
    dhcp = fold(h.get("dhcp") or "")
    if dhcp:
        return bool(pat.search(dhcp))          # authoritative
    return bool(pat.search(fold(h.get("bonjour") or ""))) and is_private_mac(h["mac"])


def fw_identity_pass(book, hosts):
    """Pin member iPhone/iPad identities from Firewalla's always-on view.

    Returns [(key, mac, label, action), ...] for pins that changed."""
    if not hosts:
        return []
    prot = member_protected_macs()
    now = time.time()
    horizon = now - FW_PIN_MAX_AGE_D * 86400

    cands = {}   # key -> [(last_active, mac, ip, label)]
    for h in hosts:
        if h["last"] < horizon or h["mac"] in prot:
            continue
        # dhcpName first, then bonjourName. NEVER name/bname (display labels).
        for label in (h.get("dhcp"), h.get("bonjour")):
            if not label:
                continue
            f = fold(label)
            for key, pats in TRACKED.items():
                if not any(re.search(p, f) for p in pats):
                    continue
                if not device_class_ok(key, h):
                    continue
                cands.setdefault(key, []).append(
                    (h["last"], h["mac"], h["ip"], label.strip()))

    changed = []
    for key, lst in cands.items():
        rec = book.get(key) if isinstance(book.get(key), dict) else {}
        # A fresh mDNS pin is the stronger signal (direct resolve, this pass
        # is inference from a name the device broadcast) — don't fight it.
        if rec.get("src") == "mdns" and now - rec.get("last_confirmed", 0) < MDNS_PRIORITY_S:
            continue
        lst.sort(reverse=True)              # most-recently-active wins
        last, mac, ip, label = lst[0]
        action = pin_member(book, key, mac, ip, label, "fw", when=now)
        if action == "refresh":
            continue
        changed.append((key, mac, label, action))
        rec = book[key]
        if action == "pin" and _throttled(rec, "fwpin", mac):
            notify_screen("📱 Phone identity pinned",
                          f"{key}: '{label}' at {mac} (first pin, via Firewalla "
                          f"Bonjour/DHCP). Curfew enforcement follows automatically.")
        elif action == "rotate" and _throttled(rec, "fwrotate", mac):
            notify_screen("📱 Phone identity re-pinned",
                          f"{key}: '{label}' now at {mac} (Private Wi-Fi Address "
                          f"rotated). Enforcement follows.")
    return changed


def fw_pool(book, mdns_names_by_ip, hosts):
    """Active (<15 min) iPhone/iPad-class devices not identified or excluded."""
    if hosts is None:
        return None  # FW unreachable -> keep previous pool
    known_macs = {rec.get("mac") for k, rec in book.items() if k in TRACKED}
    pool = []
    for h in hosts:
        mac = h["mac"]
        label = (h.get("name") or h.get("bname") or h.get("dhcp") or "").strip()
        age_m = (time.time() - h["last"]) / 60
        if age_m > 15 or mac in POOL_EXCLUDE_MACS or mac in known_macs:
            continue
        if not re.search(r"iphone|ipad", fold(label)):
            continue
        mdns_name = mdns_names_by_ip.get(h["ip"], "")
        if POOL_EXCLUDE_NAME.search(fold(label)) or POOL_EXCLUDE_NAME.search(fold(mdns_name)):
            continue
        pool.append({"mac": mac, "ip": h["ip"], "label": label, "seen": time.time()})
    return pool[:6]


# ── Screens/consoles: DHCP-hostname pinning (2026-07-18, hardened same day) ──
# Consoles don't advertise mDNS device-info, but their DHCP lease hostnames
# are stable identities (XboxOne, PS5-FE3A2A, steamdeck) even when the MAC
# rotates (SteamOS randomization, extender re-translation, board swaps).
# Screens with a `hostname_patterns` list in devices.yaml get pinned here into
# book["_screens"][key]; sanctum-screen-time enforces static ∪ pinned MACs.
#
# Review-hardened invariants:
#  - parts[1] must BE a MAC (DHCPv6 lines carry an IAID blob there — skip).
#  - Multiple live leases for one key must NOT flip-flop the pin: if the
#    current pin is still among the matches it stays current; other matched
#    MACs merge quietly into prev (all enforceable, no rotation, no spam).
#  - prev is horizon-aged only (+ generous sanity cap); a rotation must never
#    prune the just-demoted MAC in the same pass (last_seen = now).
#  - Pin notifications throttle to one per (key, mac) per 6h.
#  - A pinned MAC colliding with a family phone pin or a parent/member static
#    device is REFUSED (a kid naming a laptop "XboxOne" must not curfew a
#    parent's device; enforcement stays on the static floor + real pins).
#  - Stale pins (>7d unconfirmed) alert daily like phones do.
DEVICES_YAML = os.path.expanduser("~/.sanctum/screen-time/devices.yaml")
SCREEN_PREV_KEEP_DAYS = 14   # rotated-away MACs stay listed (wake must still unblock them)
SCREEN_PREV_MAX = 32         # sanity cap only; horizon is the real bound
SCREEN_STALE_DAYS = 7
NOTIFY_THROTTLE_S = 6 * 3600
LEASES_PATH = "/home/pi/.router/run/dhcp/dnsmasq.leases"
MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")

def screen_patterns():
    """{screen_key: [folded glob, ...]} from devices.yaml. Missing yaml lib,
    file, or section -> {} (screens pass becomes a no-op, phones unaffected)."""
    try:
        import yaml
        cfg = yaml.safe_load(open(DEVICES_YAML)) or {}
    except Exception:
        return {}
    out = {}
    for key, scr in (cfg.get("screens") or {}).items():
        pats = scr.get("hostname_patterns") or []
        if pats:
            out[key] = [fold(str(g)) for g in pats]
    return out

def protected_macs(book):
    """MACs a screen pin may never claim: family phone pins + every static
    family/shared device MAC in devices.yaml (collision = spoof or extender
    aliasing — refuse and alert rather than curfew an innocent device)."""
    prot = set()
    for k, rec in book.items():
        if not k.startswith("_") and isinstance(rec, dict) and rec.get("mac"):
            prot.add(rec["mac"].lower())
    try:
        import yaml
        cfg = yaml.safe_load(open(DEVICES_YAML)) or {}
        for info in (cfg.get("family") or {}).values():
            if info.get("phone_mac"):
                prot.add(info["phone_mac"].lower())
            for d in info.get("personal_devices", []):
                if d.get("mac"):
                    prot.add(d["mac"].lower())
        for d in (cfg.get("shared_devices") or {}).values():
            if d.get("mac"):
                prot.add(d["mac"].lower())
        # ...but a screen's OWN static MAC may never protect itself out of its
        # own pin. When the same console sat in both `screens` and
        # `shared_devices` (a duplicate screen-time now dedupes at load), the
        # shared entry made the console's MAC "protected", every lease match was
        # refused as a collision, and the screen silently got NO pin at all —
        # verified 2026-07-25: `_screens` held no `ps5` key while the PS5 was
        # broadcasting PS5-FE3A2A on every lease renewal. Enrolled screen MACs
        # are the one category that must stay claimable.
        for scr in (cfg.get("screens") or {}).values():
            for m in (scr.get("macs") or []):
                prot.discard(m.lower())
    except Exception:
        pass
    return prot

def notify_screen(title, message):
    body = json.dumps({"source": "columbo-phonebook", "severity": "notice",
                       "title": title, "message": message})
    try:
        sh(["curl", "-sf", "--max-time", "5", "-X", "POST",
            "-H", "Content-Type: application/json", "-d", body, FORCE_FLOW])
    except Exception:
        pass

def _throttled(rec, slot, mac):
    """True (and stamps) if this (slot, mac) hasn't notified in NOTIFY_THROTTLE_S."""
    key = f"{slot}:{mac}"
    now = time.time()
    alerts = rec.setdefault("_alerts", {})
    if now - alerts.get(key, 0) < NOTIFY_THROTTLE_S:
        return False
    # keep the alert map tiny
    for k in [k for k, t in alerts.items() if now - t > 7 * 86400]:
        del alerts[k]
    alerts[key] = now
    return True

def screen_pass(book):
    """Pin screen/console identities from the Firewalla's DHCP leases.
    FW unreachable or no patterns -> keep existing pins untouched."""
    import fnmatch
    pats = screen_patterns()
    if not pats:
        return []
    try:
        out = sh(FW_SSH + ["cat " + LEASES_PATH], timeout=25).stdout
    except Exception:
        return []
    if not out.strip():
        return []
    prot = protected_macs(book)
    screens = book.setdefault("_screens", {})
    now = time.time()

    # Collect matches per screen key first (stability across multi-lease).
    matches = {}   # skey -> [(mac, ip, host), ...]
    mac_screens = {}  # mac -> set(skeys)  (cross-wire visibility)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        mac, ip, host = parts[1].lower(), parts[2], parts[3]
        if not MAC_RE.match(mac) or host in ("*", ""):
            continue  # DHCPv6 IAID lines / hostname-less leases
        fh = fold(host)
        for skey, globs in pats.items():
            if any(fnmatch.fnmatch(fh, g) for g in globs):
                matches.setdefault(skey, []).append((mac, ip, host))
                mac_screens.setdefault(mac, set()).add(skey)

    hits = []
    for skey, cand in matches.items():
        rec = screens.get(skey)
        rec = rec if isinstance(rec, dict) else {}
        # Collision guard: drop protected MACs from candidacy entirely.
        clean = [(m, i, h) for (m, i, h) in cand if m not in prot]
        for (m, i, h) in cand:
            if m in prot and _throttled(rec, "collision", m):
                notify_screen("⚠️ Console pin collision refused",
                              f"{skey}: lease '{h}' claims {m}, which belongs to "
                              f"a family phone/static device. Ignored — check for "
                              f"hostname spoofing or extender aliasing.")
        if not clean:
            screens[skey] = rec
            continue
        cur = (rec.get("mac") or "").lower()
        cur_live = [c for c in clean if c[0] == cur]
        if cur_live:
            chosen = cur_live[0]          # stability: keep current while live
        else:
            chosen = clean[0]             # rotate (or first pin)
            if cur:
                prev = [q for q in rec.get("prev", [])
                        if isinstance(q, dict) and q.get("mac") not in (cur, chosen[0])]
                # last_seen = now, NOT last_confirmed: the demoted MAC may have
                # been paused minutes ago; it must survive horizon pruning THIS
                # pass so wake/enforcement still covers it.
                prev.insert(0, {"mac": cur, "last_seen": now})
                rec["prev"] = prev
                if _throttled(rec, "rotate", chosen[0]):
                    notify_screen("🎮 Console identity re-pinned",
                                  f"{skey}: {chosen[2]} now at {chosen[0]} "
                                  f"(was {cur} — rotated). Enforcement follows.")
            elif _throttled(rec, "pin", chosen[0]):
                notify_screen("🎮 Console identity pinned",
                              f"{skey}: {chosen[2]} at {chosen[0]} (first pin). "
                              f"Curfew enforcement follows automatically.")
        # Other live matched MACs: quiet prev-merge — all enforceable.
        extra = [c for c in clean if c[0] != chosen[0]]
        if extra:
            prev = [q for q in rec.get("prev", []) if isinstance(q, dict)]
            have = {q.get("mac") for q in prev}
            for (m, i, h) in extra:
                if m in have:
                    for q in prev:
                        if q.get("mac") == m:
                            q["last_seen"] = now
                else:
                    prev.insert(0, {"mac": m, "last_seen": now})
            rec["prev"] = prev
        # Horizon aging + sanity cap (never touches entries stamped now).
        horizon = now - SCREEN_PREV_KEEP_DAYS * 86400
        rec["prev"] = [q for q in rec.get("prev", [])
                       if isinstance(q, dict) and q.get("last_seen", 0) >= horizon
                       ][:SCREEN_PREV_MAX]
        rec.update({"mac": chosen[0], "ip": chosen[1], "hostname": chosen[2],
                    "last_confirmed": now})
        screens[skey] = rec
        hits.append((skey, chosen[0], chosen[2]))

    # Cross-wire visibility: one MAC matched by several screens' globs.
    for m, keys in mac_screens.items():
        if len(keys) > 1:
            anyrec = screens.setdefault(sorted(keys)[0], {})
            if isinstance(anyrec, dict) and _throttled(anyrec, "crosswire", m):
                notify_screen("⚠️ Console patterns overlap",
                              f"{m} matches hostname_patterns of {sorted(keys)} — "
                              f"tighten the globs in devices.yaml.")
    return hits

def alert_stale_screens(book):
    now = time.time()
    for skey, rec in (book.get("_screens") or {}).items():
        if not isinstance(rec, dict) or not rec.get("mac"):
            continue
        age_d = (now - rec.get("last_confirmed", 0)) / 86400
        if age_d < SCREEN_STALE_DAYS:
            continue
        if now - rec.get("last_stale_alert", 0) < 86400:
            continue
        rec["last_stale_alert"] = now
        notify_screen("🎮 Console pin stale",
                      f"{skey} not seen on the network for {age_d:.0f}d — pin "
                      f"{rec.get('mac')} may be outdated. Re-pins automatically "
                      f"next time the console joins.")

def sample():
    book = load_book()
    if book is None:
        return []          # corrupt book: touch nothing, alert via stderr/launchd
    hits = []
    try:
        scan = mdns_scan()
    except Exception as e:
        # zeroconf/dns-sd failure must not kill the screens pass (review 2026-07-18),
        # but must alert once/24h instead of rotting silently for thousands of ticks.
        print(f"mdns_scan failed ({e}) — phones pass skipped this round", file=sys.stderr)
        mh = book.setdefault("_mdns_health", {})
        if isinstance(mh, dict) and time.time() - mh.get("last_fail_alert", 0) >= 86400:
            mh["last_fail_alert"] = time.time()
            notify_screen("⚠️ Phonebook mDNS scanner degraded",
                          f"mdns_scan failed ({e}) — local Bonjour browse skipped; "
                          f"relying on Firewalla cache only. Check columbo-phonebook venv.")
        scan = {}
    # Firewalla's 24/7 Bonjour/DHCP view — one ssh, shared across identity,
    # mdns-seen ARP fallback (Tag-18 isolated hosts), and the pool below.
    hosts = fw_hosts()
    now_ts = time.time()
    fw_ip_map = {
        h["ip"]: h["mac"]
        for h in (hosts or [])
        if h.get("ip") and h.get("mac") and now_ts - h.get("last", 0) < 3600
    }
    ip_to_mac = {}
    if scan:
        try:
            ip_to_mac = persist_mdns_seen(scan, fw_ip_map=fw_ip_map)
        except Exception as e:
            print(f"mdns-seen write failed ({e})", file=sys.stderr)
    names_by_ip = {ip: inst for inst, ip in scan.items()}
    mdns_prot = member_protected_macs()
    for inst, ip in scan.items():
        f = fold(inst)
        for key, pats in TRACKED.items():
            if any(re.search(p, f) for p in pats):
                mac = ip_to_mac.get(ip) or mac_for_ip(ip) or fw_ip_map.get(ip)
                # Same contamination guard as the redis pass: an Apple TV
                # advertising "Jordans-iPhone" must not become jordan_iphone.
                if mac and mac.lower() not in mdns_prot:
                    pin_member(book, key, mac, ip, inst, "mdns")
                    hits.append((key, inst, ip, mac))
    try:
        write_identity(hosts)
    except Exception as e:  # never let the oracle write kill the pinning pass
        print(f"fw-identity write failed ({e})", file=sys.stderr)
    for key, mac, label, action in fw_identity_pass(book, hosts):
        hits.append((f"fw:{key}", label, "", mac))
    pool = fw_pool(book, names_by_ip, hosts)
    if pool is not None:
        book["_pool"] = pool
    for skey, smac, shost in screen_pass(book):
        hits.append((f"screen:{skey}", shost, "", smac))
    alert_stale_screens(book)
    alert_stale(book)
    save_book(book)
    return hits

def main():
    _maybe_reexec_venv()
    if len(sys.argv) > 1 and sys.argv[1] == "resolve":
        book = load_book() or {}
        rec = book.get(sys.argv[2])
        if not rec:
            sys.exit(1)
        age_h = (time.time() - rec["last_confirmed"]) / 3600
        print(f"{rec['mac']} {rec['ip']} {age_h:.1f}")
        return
    if len(sys.argv) > 1 and sys.argv[1] == "report":
        print(json.dumps(load_book() or {"_error": "phonebook unreadable"}, indent=1))
        return
    hits = sample()
    print(f"phonebook: {len(hits)} identity confirmation(s) this pass")
    for key, inst, ip, mac in hits:
        print(f"  {key}: [{inst}] {ip} {mac}")
    book = load_book() or {}
    now = time.time()
    for key in TRACKED:
        rec = book.get(key)
        status = f"{(now - rec['last_confirmed'])/3600:.1f}h ago -> {rec['mac']}" if rec else "NEVER SEEN"
        print(f"  {key:20s} {status}")
    trim_log()

if __name__ == "__main__":
    main()
