# iOS Shortcuts — Screen Time Control

Siri-compatible shortcuts for controlling Screen Time from your iPhone.
Each shortcut uses the **Get Contents of URL** action to call Force Flow.

<!-- ip-allow: MagicDNS name is the canonical durable URL for this end-user iOS guide -->
**Base URL:** `http://haus.haus.tailnet.ts.net:4077` <!-- ip-allow: MagicDNS --> (Mac Mini via Tailscale)

**Every shortcut needs the parent token (since 2026-09-12).** Tailnet requests
used to be treated as on-box callers and needed no token; they no longer are.
In each **Get Contents of URL** action, add the header:

- `Authorization` = `Bearer <parent control token>`

The token lives in `~/.sanctum/secrets/screen-control-token` on the Mac Mini.
Paste it into the Shortcut on your phone only; never into this guide, a chat or
a commit. Without the header a shortcut gets **401 unauthorized** — and a call
that sends no token counts as a failed attempt exactly like a wrong one: six
failures in a minute lock that phone out with **429** for five minutes. Use the
MagicDNS name above, not the tailnet IP address: the proxy answers by name only.

---

## Start here (once, 5 minutes)

1. **Get the token.** On the Mac Mini: `cat ~/.sanctum/secrets/screen-control-token`.
   Send it to yourself somehow you trust and paste it into the phone once, in step 3.
2. **Check the phone can reach the Mini.** Tailscale must be on. In Safari open
   `http://haus.haus.tailnet.ts.net:4077/screen/liveness` <!-- ip-allow: MagicDNS --> — you should see a short
   JSON with `"stale": false`. That page needs no token; everything else does.
3. **Make one shortcut that holds the token,** so you never paste it again:
   - Shortcuts → New Shortcut → add **Text**, paste the token as its only content.
   - Rename the shortcut **Screen Token**. Do not add it to Siri or the Home Screen.
   - In every shortcut below, the Authorization header value is
     `Bearer ` followed by **Shortcuts → Screen Token** (insert it as a variable via
     *Run Shortcut → Screen Token*, or simply paste the token again if variables feel fiddly).
4. Build the shortcuts you actually want from the list below. Each one is
   **Get Contents of URL** with Method, Headers and Request Body set as shown.

**Every call needs two headers:**

| Header | Value |
|---|---|
| `Content-Type` | `application/json` (only for POSTs) |
| `Authorization` | `Bearer <token>` |

**If a shortcut misbehaves:** `401` means the token is missing or wrong; `429`
means six failed tries in a minute from this phone — a shortcut you forgot to
give the header counts the same as a wrong token — and the five-minute lockout
refuses even the correct token, so wait it out rather than retrying. The
lockout follows the caller, so one phone locked out does not lock out the
other phones or the Mini itself. A spinner that never ends usually means
Tailscale is off. Use the name
`haus.haus.tailnet.ts.net` <!-- ip-allow: MagicDNS -->, never the tailnet IP address — the proxy on the Mini
answers by name only.

### Prefer one shortcut instead of six?

Make a single **Screen Time** shortcut: add **Choose from Menu** with items
*Prolonge*, *Bloque*, *Statut*, *Devoirs*, *Crédit*. Under each item put that
action's **Get Contents of URL** from below. One Siri phrase — "Screen Time" —
then pick the action by voice or tap.

---

## 1. "Prolonge le dodo d'Jordan" (Extend Bedtime +30 min)

1. Open Shortcuts → New Shortcut
2. Add **Get Contents of URL**
   - URL: `http://haus.haus.tailnet.ts.net:4077/screen/override` <!-- ip-allow: MagicDNS -->
   - Method: POST
   - Headers: Content-Type = application/json
   - Request Body (JSON): `{"target":"shared","minutes":30}`
3. Add **Show Result** → `Extended 30 minutes`
4. Name: **Prolonge le dodo**
5. Add to Siri: "Prolonge le dodo d'Jordan"

## 1b. "PS5 jusqu'à 1h" (keep one screen open until a clock time)

Minute grants stop at 2 hours. A clock time does not: `until` is tonight's
hour, up to 10 hours ahead. `01:00` asked in the evening means 1:00am.

1. Add **Get Contents of URL**
   - URL: `http://haus.haus.tailnet.ts.net:4077/screen/override` <!-- ip-allow: MagicDNS -->
   - Method: POST
   - Headers: Content-Type = application/json, plus the parent token header the other shortcuts use
   - Request Body (JSON): `{"target":"ps5","until":"01:00"}`
2. Add **Show Result** → `PS5 ouvert jusqu'à 1h`
3. Name: **PS5 jusqu'à 1h**
4. Siri phrase: "PS5 jusqu'à une heure"

The same call works for any screen key (`first_floor_appletv`, `xbox`, …).
`1am` and `1:00 am` mean the same thing. The screen goes back to its normal
curfew when that time arrives. Nothing else in the house changes.

## 2. "Bloque Jordan maintenant" (Block Now)

1. Add **Get Contents of URL**
   - URL: `http://haus.haus.tailnet.ts.net:4077/screen/block` <!-- ip-allow: MagicDNS -->
   - Method: POST
   - Body: `{"target":"shared"}`
2. Add **Show Result** → `Appareils bloqués`
3. Name: **Bloque Jordan**
4. Siri phrase: "Bloque Jordan maintenant"

## 3. "Statut écrans" (Screen Time Status)

1. Add **Get Contents of URL**
   - URL: `http://haus.haus.tailnet.ts.net:4077/screen/status` <!-- ip-allow: MagicDNS -->
   - Method: GET
2. Add **Get Dictionary Value** (key: `children`) → **Get Dictionary Value** (Index: 1)
3. Add **Show Result**:
   ```
   Couvre-feu: [curfew] ([schedule_type])
   Téléphone: [phone_on_wifi ? "en ligne" : "hors ligne"]
   Minutes restantes: [minutes_until_curfew]
   ```
4. Name: **Statut écrans**
5. Siri: "Statut écrans"

## 4. "Mode devoirs" (Homework Mode Toggle)

1. Add **Get Contents of URL**
   - URL: `http://haus.haus.tailnet.ts.net:4077/screen/homework` <!-- ip-allow: MagicDNS -->
   - Method: POST
   - Body: `{"target":"jordan","action":"start","minutes":120}`
2. Add **Show Result** → `Mode devoirs activé (2h)`
3. Name: **Mode devoirs**
4. Siri: "Mode devoirs"

## 5. "Donne du crédit à Jordan" (Grant Credit)

1. Add **Ask for Input** → Type: Number, Prompt: "Combien de minutes?"
2. Add **Get Contents of URL**
   - URL: `http://haus.haus.tailnet.ts.net:4077/screen/credit` <!-- ip-allow: MagicDNS -->
   - Method: POST
   - Body: `{"target":"jordan","reason":"Bon comportement","minutes":[Input],"granted_by":"parent"}`
3. Add **Show Result** → `[Input] minutes de crédit accordé`
4. Name: **Crédit Jordan**
5. Siri: "Donne du crédit à Jordan"

## 6. "Utilise le crédit d'Jordan" (Redeem Credit)

1. Add **Ask for Input** → Type: Number, Prompt: "Combien de minutes?"
2. Add **Get Contents of URL**
   - URL: `http://haus.haus.tailnet.ts.net:4077/screen/credit/redeem` <!-- ip-allow: MagicDNS -->
   - Method: POST
   - Body: `{"target":"jordan","minutes":[Input]}`
3. Add **Show Result** → `[Input] minutes de crédit utilisé`
4. Name: **Utilise crédit**

---

## Quick Setup: Add PWA to Home Screen

1. Open Safari on iPhone
2. Go to `http://haus.haus.tailnet.ts.net:4077/pwa/` <!-- ip-allow: MagicDNS -->
   (the name, not the tailnet IP address — same rule as the shortcuts)
3. Tap Share → **Add to Home Screen**
4. Name it "Screen Time"
5. It appears as a standalone app with the shield icon
6. **Open it and paste the token once.** The page greets a new phone with
   *Configuration parent requise* → **Jeton d'accès** → **Activer**. Paste the
   same parent token as the shortcuts (step 1 of *Start here*); the app
   remembers it and sends it on every call after that. Until it is pasted every
   control 401s, so a kid who finds the icon gets the wall, not the dashboard.
   The token is kept in that phone's own browser storage, so each phone needs
   its own paste.

This gives Taylor a full control dashboard without needing Shortcuts —
one token paste instead of six shortcuts to build.
