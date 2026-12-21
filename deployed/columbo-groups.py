#!/usr/bin/env python3
"""
columbo-groups  —  columbo-v2 identity + group resolver  (DRY RUN by default)

Rotation-immune device identity. Keys on what a device BROADCASTS ABOUT ITSELF
(bonjourName / dhcpName / DHCP lease name) rather than its MAC, so identity
survives iOS "Private Wi-Fi Address", Xbox, and Android MAC randomization.

Signal priority (highest first):
  1. manual override (columbo-overrides.json)
  2. self-advertised OWNER name  (bonjourName/dhcpName -> person)   <- rotation-immune
  3. device-CLASS from name/vendor (Sonos, ESP, Ring, Watch, ...)
  4. Firewalla `detect` (used only as a weak hint; its _sonos records are
     cross-contaminated from the old 192.168.1.x subnet, so NEVER let a
     "smart speaker" detect override a self-advertised person-phone).

Prints proposed  MAC -> identity -> GROUP.  No writes unless run with `apply`
(apply wiring is intentionally not enabled yet — review the dry run first).
"""
import json, os, re, subprocess, sys, time, urllib.request
from collections import Counter

STATE   = os.path.expanduser("~/.sanctum/state")
SSH_KEY = os.environ.get("FIREWALLA_SSH_KEY") or os.path.expanduser("~/.sanctum/secrets/firewalla-parachute-ssh-key")
BOX     = "pi@192.0.2.1"  # ip-allow: Firewalla LAN gateway anchor (192.0.2.1)
FIELDS  = ["ipv4Addr","macVendor","bname","name","bonjourName","dhcpName",
           "dnsmasq.dhcp.leaseName","detect","lastActiveTimestamp"]

def norm(m): return (m or "").lower().replace("-", ":").strip()

def fw_devices():
    remote = (r'for k in $(redis-cli keys "host:mac:*"); do m=${k#host:mac:}; '
              r'printf "%s|" "$m"; '
              r'redis-cli hmget "$k" ' + " ".join(FIELDS) + r' | tr "\n" "^"; '
              r'printf "\n"; done')
    out = subprocess.run(
        ["ssh","-i",SSH_KEY,"-o","StrictHostKeyChecking=no","-o","ConnectTimeout=10",
         "-o","IdentityAgent=none",BOX,remote],
        capture_output=True, text=True, timeout=90).stdout
    devs=[]
    for line in out.splitlines():
        if "|" not in line: continue
        mac, rest = line.split("|", 1)
        p = rest.split("^")
        if len(p) < len(FIELDS): continue
        d={"mac":norm(mac)}
        for i,f in enumerate(FIELDS): d[f]=p[i]
        devs.append(d)
    return devs

# ── people ────────────────────────────────────────────────────────────────
# canonical person -> group name ; only Jordan is under curfew
PERSON_GROUP = {"Jordan":"Jordan","Dan":"Dan","Taylor":"AC","Alex":"Alex",
                "Felix":"Guests","Maxime":"Guests","Hugo":"Guests","Louis-Philippe":"Guests"}
CURFEW = {"Jordan"}
# Shared Dan+Jordan devices that are under Jordan's curfew (screen_time.py treats
# them as "screens"). MAC-keyed override so they group as curfewed, not as Dan's.
CURFEW_SHARED = {"58:1c:f8:00:0a:10":"Mercer-Asus (shared·curfew)",
                 "3c:8c:f8:00:0a:10":"VRVANA-PC (shared·curfew)"}
# alias token (lowercased, seen in device names) -> canonical person
ALIAS = {"jordan":"Jordan","jordans":"Jordan",
         "dan":"Dan","dans":"Dan","daniel":"Dan","mercer":"Dan",
         "ac":"Taylor","taylor":"Taylor","taylor":"Taylor",
         "alex":"Alex","parker":"Alex",
         "felix":"Felix","maxime":"Maxime","hugo":"Hugo",
         "louis":"Louis-Philippe"}
# high-confidence self-advertised patterns: capture the owner token
PATTERNS = [re.compile(p, re.I) for p in [
    r"i?phone[-\s]?de[-\s]?([a-zàâéèêîôûç]+)",     # iPhone-de-AC / IPhone-de-Maxime
    r"ipad\s+de\s+([a-zàâéèêîôûç]+)",              # iPad de Alex
    r"([a-zàâéèêîôûç]+?)['’]?s[-\s]?(?:iphone|ipad|macbook|mac\b|air|watch|avp|echo|bedroom|library)",
    r"([a-zàâéèêîôûç]+)[-\s]?vrvana",              # DAN-VRVANA-PC
]]

def _multi_owner(text):
    """True if the text names two or more distinct people (a shared device)."""
    found=set()
    for tok in re.findall(r"[a-zàâéèêîôûç]+", text):
        if len(tok)>=4 and tok in ALIAS: found.add(ALIAS[tok])
    return len(found)>=2

def owner_from(*names):
    joined = " ".join(n for n in names if n)
    low = joined.lower()
    # explicit patterns (most reliable, capture the possessor)
    for pat in PATTERNS:
        m = pat.search(low)
        if m:
            tok = m.group(1).strip("-_ ")
            if tok in ALIAS: return ALIAS[tok], f"self-adv:{joined[:24]}"
            for k,v in ALIAS.items():
                if len(k) >= 4 and tok.startswith(k): return v, f"self-adv:{joined[:24]}"
    # 2) whole-word scan for the longer, unambiguous person tokens
    for tok in re.findall(r"[a-zàâéèêîôûç]+", low):
        if len(tok) >= 4 and tok in ALIAS:
            return ALIAS[tok], f"name-scan:{joined[:24]}"
    return None, None

# ── device classes (non-person) ─────────────────────────────────────────────
# STRONG self-advertised device hostnames: these WIN over any person-name that
# may be cross-contaminated onto the device (e.g. a Sonos in "Jordan's Bedroom",
# or an ESP gadget Firewalla merged an "Jordan's iPhone" mDNS record onto).
# ── consoles: identity that survives a NAMELESS NIC ─────────────────────────
# A console has TWO NICs (Wi-Fi + Ethernet) with adjacent factory MACs. Usually
# only the one currently carrying traffic takes a DHCP lease and gets a
# hostname; the idle one advertises NOTHING and Firewalla labels it with the
# raw OUI vendor ("Microsoft Corporation"). Name-based classification therefore
# cannot see half of every console in the house — 2026-07-25: the Xbox's second
# NIC and a self-advertising "PS5-FE3A2A" both resolved to Review/unidentified,
# so neither was ever auto-tagged Console.
#
# OUI is the rotation-immune signal here: a console cannot randomize away from
# its own vendor block, and unlike a hostname it is present even when the NIC
# is silent. Mirrors devices.yaml `oui_categories.gaming` + `valve` — keep both
# lists in step when a new console generation ships.
CONSOLE_OUI = {
    # Sony PlayStation
    "00:d9:d1", "a8:e3:ee", "f8:46:1c", "28:3f:69", "00:04:1f", "fc:0f:e7",
    "28:0d:fc", "bc:60:a7", "78:c8:81", "2c:9e:00", "48:f1:eb",
    # Microsoft Xbox
    "58:82:a8", "b4:09:31", "7c:ed:8d", "c8:3f:26", "60:45:bd", "2c:54:91",
    "98:5f:d3",
    # Nintendo
    "7c:bb:8a", "98:b6:e9", "d8:6b:f7", "58:2f:40", "e8:4e:ce", "04:03:d6",
    "dc:68:eb",
    # Valve
    "2c:a1:f2",
}
# Vendor strings that mean "console" on their own. Deliberately NOT bare
# "microsoft" or "sony": those also ship Surface laptops and TVs/phones, which
# must not be swept into Console. The Xbox/PlayStation OUI blocks above carry
# those two vendors precisely enough.
CONSOLE_VENDOR = ("sony interactive", "nintendo", "valve corp")
CONSOLE_TOKENS = ("xbox", "xsx", "playstation", "ps5", "ps4", "ps3",
                  "nintendo", "switch", "steamdeck", "steam deck", "wiiu")

# The same discipline, widened to every class of hardware a haus SHARES. Each
# entry is (identity, group, vendor-substrings, hostname-tokens). Consoles keep
# their own OUI table above because a silent console NIC emits nothing else;
# for the rest the vendor string is reliable and far easier to keep current
# than per-generation OUI blocks.
#
# Why this matters beyond tidiness: a shared device columbo cannot name lands in
# Review, and Review is not in APPLY_GROUPS — so it is never grouped, never
# curfewed, and (on the screen-time side) an unrecognised device appearing
# during curfew is auto-paused as a presumed friend's phone. Nameless family
# hardware therefore oscillated between ungoverned and wrongly-blocked.
SHARED_HARDWARE = (
    ("TV/AV", "TV",
     ("d&m holdings", "denon", "marantz", "yamaha", "onkyo", "vizio",
      "hisense", "tcl", "skyworth", "lg electronics", "samsung electronics"),
     ("googletv", "appletv", "apple-tv", "roku", "firetv", "fire-tv",
      "chromecast", "shield", "bravia", "webos", "smarttv", "smart-tv")),
    ("Streaming", "TV",
     ("roku", "amazon technologies"),
     ("amazon-", "aftv")),
    ("Sonos", "IoT",
     ("sonos",),
     ("rincon", "sonoszp")),
    ("Printer", "Tools",
     ("brother", "seiko epson", "canon", "hewlett", "lexmark"),
     ("printer", "mfc", "laserjet", "officejet")),
    ("VR headset", "VR",
     ("oculus", "meta platforms"),
     ("quest", "vive")),  # realitydevice = Apple Vision Pro, not Meta
)

# Groups that must NOT preempt a self-advertised owner name. A console or an AV
# receiver is furniture — nobody carries it, so hardware identity always wins.
# A headset is not: "Jordans-Quest" is Jordan's, and letting the VR class win
# would lift it out of Jordan's group and out of his curfew with it. For these,
# hardware identity is the FALLBACK, used only when no owner is advertised.
PERSONAL_CAPABLE_GROUPS = {"VR"}


def hardware_class(d):
    """(identity, group) for shared household hardware, else (None, None).

    Consoles first (they carry the OUI table), then the widened vendor/token
    map. Every check is name-independent where it can be, because the whole
    point is identifying devices that advertise nothing useful."""
    blob = " ".join([str(d.get(k) or "") for k in
                     ("dhcpName", "bonjourName", "bname", "name",
                      "dnsmasq.dhcp.leaseName")]).lower()
    vend = (d.get("macVendor") or "").lower()

    # 1. consoles — hostname token, vendor, or OUI (the silent-NIC signal)
    if any(t in blob for t in CONSOLE_TOKENS) \
            or any(v in vend for v in CONSOLE_VENDOR) \
            or norm(d.get("mac"))[:8] in CONSOLE_OUI:
        return "Console", "Console"

    # 2. everything else a haus shares — vendor beats hostname here, because a
    #    shared box's name is the thing most likely to be contaminated (a TCL
    #    panel in this haus reports vendor "Ring LLC" from a merged mDNS record,
    #    and the Xbox's main NIC reports the name "Alex Parker's iPhone").
    for ident, grp, vendors, tokens in SHARED_HARDWARE:
        if vend and any(v in vend for v in vendors):
            return ident, grp
        if any(t in blob for t in tokens):
            return ident, grp
    return None, None


# Back-compat alias: console_class was the original entry point and is still
# the clearest name for the console-only question.
def console_class(d):
    ident, grp = hardware_class(d)
    return (ident, grp) if grp == "Console" else (None, None)


def strong_device_class(d):
    dhcp = (d.get("dhcpName","") or "").lower()
    bonj = (d.get("bonjourName","") or "").lower()
    blob = dhcp + " " + bonj
    if "rincon" in blob or "sonoszp" in dhcp or "sonos" in blob: return "Sonos","IoT"
    if dhcp.startswith("esp_") or re.match(r"esp[-_]", dhcp):     return "Espressif IoT","IoT"
    if dhcp.startswith("wiz_"):                                   return "WiZ light","IoT"
    if dhcp.startswith("winc-") or dhcp.startswith("adb-"):       return "IoT module","IoT"
    return None, None

def classify(d):
    name = " ".join([d.get("bname",""),d.get("bonjourName",""),d.get("dhcpName",""),
                     d.get("name",""),d.get("dnsmasq.dhcp.leaseName","")]).lower()
    vend = (d.get("macVendor","") or "").lower()
    dhcp = (d.get("dhcpName","") or "").lower()
    if "firewalla" in name or "homeassistant" in name or re.search(r"\bmanoir\b", name) or "axe11000" in name:
        return "Infrastructure","Infra"
    if "espressif" in vend:                                            return "Espressif IoT","IoT"
    if any(k in name for k in ["ring","withings","nuheat","ecoflow","briiv","lutron","brilliant",
                                "tuya","shelly","nest","hue","wiz","molekule","bridge",
                                "june oven","oven","dishwasher","bosch","sonos","echo","thermostat",
                                "camera","doorbell","plug","sensor","light","vacuum","roomba","somneo"]):
        return "Smart home","IoT"
    if "watch" in name:                                               return "Apple Watch","Wearables"
    if any(k in name for k in ["xbox","playstation","nintendo","switch"]): return "Console","Console"
    if any(k in name for k in ["quest","oculus","vive","vrvana"]): return "VR headset","VR"
    if any(k in name for k in ["realitydevice","avp","vision pro"]): return "Apple Vision Pro","Personal"
    if any(k in name for k in ["brother","canon","epson","printer","mfc","laserjet"]): return "Printer","Tools"
    if any(k in name for k in ["googletv","appletv","roku","chromecast","marantz","denon","tv"]): return "TV/AV","TV"
    # personal-device classes with NO owner signal -> needs manual/behavioural ID
    if any(k in name for k in ["iphone","ipad","macbook","imac","mac ","android","pixel","galaxy",
                                "oneplus","laptop","-pc","surface","desktop"]):
        return "Personal (owner?)","Review"
    return None, None

def active(d, days=14):
    try: la=float(d.get("lastActiveTimestamp") or 0)
    except: la=0
    return la>0 and (time.time()-la) < days*86400

def resolve_one(d, ov):
    mac=d["mac"]; ovname=ov.get(mac)
    owner=None; grp=None; ident=None; src=None
    # 0. shared Dan+Jordan devices under Jordan's curfew (group with the curfew)
    if mac in CURFEW_SHARED:
        return "Jordan", CURFEW_SHARED[mac], "Jordan", "curfew-shared"
    cls,g = strong_device_class(d)
    if cls: ident,grp,src = cls,g,"self-adv-class"
    if not grp and ovname:
        o,_ = owner_from(ovname)
        if o: owner,src = o,"override"
    # Shared hardware before the person-name scan: "Jordan's PS5" is a Console,
    # not an Jordan phone — grouping it as a person would put a shared
    # living-room box under one kid's personal enforcement. This ordering is
    # also what rescues contaminated names: the Xbox's main NIC currently
    # reports bname "Alex Parker's iPhone" in the box's redis, and only the
    # vendor/OUI check keeps it a Console. A manual override still wins (above).
    hw_ident, hw_grp = (None, None)
    if not grp and not owner:
        hw_ident, hw_grp = hardware_class(d)
        if hw_grp and hw_grp not in PERSONAL_CAPABLE_GROUPS:
            ident,grp,src = hw_ident,hw_grp,"hw-vendor"
    if not grp and not owner:
        o,ev = owner_from(d.get("dhcpName",""))
        if not o: o,ev = owner_from(d.get("bonjourName",""), d.get("dnsmasq.dhcp.leaseName",""))
        if o: owner,src = o,ev
    # personal-capable hardware (headsets): only now, with no owner advertised
    if not grp and not owner and hw_grp:
        ident,grp,src = hw_ident,hw_grp,"hw-vendor-fallback"
    if owner:
        # shared-family guard: a name carrying "library"/"family" or TWO people's
        # names (e.g. "Jordan & Taylor's Library Mac") is communal — never curfew it.
        blob=" ".join([str(ovname or ""),d.get("dhcpName",""),d.get("bonjourName",""),
                       d.get("dnsmasq.dhcp.leaseName","")]).lower()
        if any(w in blob for w in ["library","famil","shared","commun","maison","salon"]) or _multi_owner(blob):
            grp,ident,src = "Shared","Shared (family)","shared-guard"
        else:
            grp   = PERSON_GROUP.get(owner,"Guests")
            ident = owner + (" (CURFEW)" if owner in CURFEW else "")
    if not grp:
        dd=dict(d)
        if ovname: dd["name"]=ovname
        cls,g = classify(dd)
        if cls: ident,grp,src = cls,g,("override" if ovname else "class")
    if not grp:
        ident,grp,src = "unidentified","Review","-"
    return grp, ident, owner, src

def load_resolved():
    ovp = os.path.join(STATE,"columbo-overrides.json")
    ov = {norm(k):v for k,v in json.load(open(ovp)).items()} if os.path.exists(ovp) else {}
    return [(d,)+resolve_one(d, ov) for d in fw_devices()]

def report(resolved):
    rows=[]
    for d,grp,ident,owner,src in resolved:
        adv=(d.get("bonjourName") or d.get("dhcpName") or "-")[:24]
        rows.append((grp,ident,d["mac"],adv,src or "-",active(d)))
    rows.sort(key=lambda r:(r[0],r[1]))
    print(f"{'GROUP':10} {'IDENTITY':20} {'MAC':18} {'BONJOUR/DHCP':24} A SRC")
    print("-"*100)
    for grp,ident,mac,adv,src,act in rows:
        print(f"{grp:10} {ident[:20]:20} {mac:18} {adv:24} {'*' if act else ' '} {src[:22]}")
    print("\n── per group (active only) ──")
    for g,c in sorted(Counter(r[0] for r in rows if r[5]).items(), key=lambda x:-x[1]):
        print(f"  {g:12} {c}")
    print(f"\nTOTAL {len(rows)}  active {sum(1 for r in rows if r[5])}")

# ── apply: create groups + tag devices via firewalla-bridge ──────────────────
BRIDGE="http://127.0.0.1:1984"
def _tok(): return open(os.path.expanduser("~/.sanctum/secrets/firewalla-bridge-token")).read().strip()
def bget(ep):
    r=urllib.request.Request(BRIDGE+ep, headers={"Authorization":"Bearer "+_tok()})
    return json.load(urllib.request.urlopen(r, timeout=25))
def bpost(ep, body):
    r=urllib.request.Request(BRIDGE+ep, data=json.dumps(body).encode(),
        headers={"Authorization":"Bearer "+_tok(),"Content-Type":"application/json"}, method="POST")
    return json.load(urllib.request.urlopen(r, timeout=25))

# groups columbo-v2 manages. Review/unresolved is intentionally NOT applied.
APPLY_GROUPS={"Jordan","AC","Dan","Alex","Guests","Shared","IoT","Wearables","TV","Console","Tools","Infra"}

HARDWARE_IOT_VENDORS = (
    "philips", "signify", "sonos", "espressif", "lutron", "ring",
    "withings", "shelly", "tuya", "ecoflow", "brilliant", "bosch",
)

def _is_private_mac(mac):
    try:
        return bool(int(norm(mac).split(":")[0], 16) & 0x02)
    except (ValueError, IndexError):
        return False

def _load_phonebook_confirmed_macs(path=None, max_age_days=30):
    """MACs currently pinned by phonebook.py (verified via mDNS/Firewalla class guard)."""
    p = path or os.path.join(STATE, "phonebook.json")
    confirmed = set()
    try:
        book = json.load(open(p))
        if not isinstance(book, dict):
            return confirmed
        horizon = time.time() - max_age_days * 86400
        for key, rec in book.items():
            if key.startswith("_") or not isinstance(rec, dict):
                continue
            m = norm(rec.get("mac") or "")
            if m and rec.get("last_confirmed", 0) >= horizon:
                confirmed.add(m)
        for srec in (book.get("_screens") or {}).values():
            if isinstance(srec, dict):
                m = norm(srec.get("mac") or "")
                if m and srec.get("last_confirmed", 0) >= horizon:
                    confirmed.add(m)
    except Exception:
        pass
    return confirmed

def can_promote_from_quarantine(d, grp, src, phonebook_macs=None):
    """True when evidence is strong enough to move a host out of Firewalla tag 18 (Quarantine).

    Spoof-safe: never promotes an unnamed private MAC off weak heuristics.
    """
    mac = norm(d.get("mac") or "")
    priv = _is_private_mac(mac)
    if src in ("tuya(mac)", "tuya(ip)", "override", "curfew-shared"):
        return True
    if src in ("hw-vendor", "self-adv-class") and not priv:
        return True
    if phonebook_macs and mac in phonebook_macs:
        return True
    if grp == "Wearables":
        dhcp = (d.get("dhcpName") or "").strip().lower()
        det = str(d.get("detect") or "").lower()
        if dhcp == "watch" and "apple" in det:
            return True
    if grp == "IoT" and not priv:
        vend = (d.get("macVendor") or "").lower()
        if any(v in vend for v in HARDWARE_IOT_VENDORS):
            return True
    return False


def apply(resolved, commit=False):
    tags=bget("/tags").get("tags",{})
    name2uid={(v.get("name") or ""):int(u) for u,v in tags.items()}
    label2uid={}
    print("── groups ──")
    for lab in sorted(APPLY_GROUPS):
        if lab in name2uid:
            label2uid[lab]=name2uid[lab]; print(f"  {lab:10} uid={name2uid[lab]} (exists)")
        elif commit:
            r=bpost("/tags",{"name":lab}); uid=int(r.get("uid") or (r.get("tag") or {}).get("uid"))
            label2uid[lab]=uid; print(f"  {lab:10} uid={uid} (CREATED)")
        else:
            label2uid[lab]=None; print(f"  {lab:10} (would create)")
    # current membership — so steady-state ticks skip already-correct devices (quiet daemon)
    cur={}
    try:
        hs=bget("/hosts"); hs=hs if isinstance(hs,list) else hs.get("hosts",[])
        for h in hs:
            m=(h.get("mac") or "").upper()
            if m: cur[m]=set(int(x) for x in ((h.get("policy") or {}).get("tags") or []))
    except Exception as e:
        print(f"  (could not prefetch memberships: {str(e)[:50]})")
    print("── assignments (active devices only) ──")
    pb_macs=_load_phonebook_confirmed_macs()
    changed=0
    for d,grp,ident,owner,src in sorted(resolved,key=lambda r:(r[1],r[2])):
        if grp not in APPLY_GROUPS or not active(d): continue
        uid=label2uid.get(grp); mac=d["mac"].upper()
        # Quarantine promotion (2026-07-18): the box's new-device flow parks
        # unknowns in tag 18 ("Quarantine"). Once columbo identifies a device
        # from an AUTHORITATIVE source (tuya keyset / manual override), leaving
        # it quarantined defeats the triage bucket — promote it: replace the
        # tag set, but ONLY when current tags are a subset of {18, target}
        # (never silently drop a real membership someone set by hand).
        QUARANTINE_UID=18
        cur_tags=cur.get(mac,set())
        authoritative=can_promote_from_quarantine(d, grp, src, phonebook_macs=pb_macs)
        promote=(authoritative and QUARANTINE_UID in cur_tags
                 and uid is not None and cur_tags <= {QUARANTINE_UID, uid})
        if uid is not None and uid in cur_tags and not promote: continue   # already correct
        if cur and mac not in cur: continue   # not in live host table; can't tag it
        if not commit:
            print(f"  would tag {mac} {ident[:20]:20} -> {grp}{' (promote from Quarantine)' if promote else ''}"); continue
        if uid is None: continue
        try:
            r=bpost(f"/host/{mac}/tags",{"tags":[uid],"replace":True} if promote else {"tags":[uid]})
            prev=[int(x) for x in (r.get("previous") or [])]
            if uid not in prev or (promote and QUARANTINE_UID in prev):
                changed+=1; print(f"  tagged {mac} {ident[:20]:20} -> {grp}{' (promoted from Quarantine)' if promote else ''} {r.get('tags')}")
        except Exception as e:
            print(f"  SKIP  {mac} -> {grp}: {str(e)[:70]}")
    print(f"\n{'COMMITTED' if commit else 'preview'}: {changed} device(s) newly tagged")

def main():
    resolved=load_resolved()
    if   "commit" in sys.argv: apply(resolved, commit=True)
    elif "apply"  in sys.argv: apply(resolved, commit=False)
    else:                      report(resolved)

if __name__ == "__main__":
    main()
