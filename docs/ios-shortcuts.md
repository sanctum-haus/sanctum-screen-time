# Siri and iPhone

Say "30 minutes more" to your phone, and bedtime moves. You need no app for this: the Shortcuts app of your iPhone calls the program.

## Before the first shortcut

1. **Make a token.** The program reads it from the setting `SCREEN_CONTROL_TOKEN`, or from the file `~/.sanctum/secrets/screen-control-token`. A long random text is good: `openssl rand -hex 32`.
2. **Let your phone reach the computer.** We use [Tailscale](https://tailscale.com), so nothing is open to the internet. Start the program with `--host` and the address that your phone uses.
3. **Try it.** Open `http://YOUR-COMPUTER:4077/screen/liveness` in Safari on the phone. You see a short text. This page needs no token.

Write the token into the shortcut on your own phone, and nowhere else.

## Make a shortcut

1. Open **Shortcuts**, and make a new shortcut.
2. Add the action **Get Contents of URL**, with an address and a text from the table below. The method is POST.
3. Add 2 headers: `Content-Type` is `application/json`, and `Authorization` is `Bearer ` with your token.
4. Add **Show Result**, and give the shortcut the name that you want to say.

## 6 useful shortcuts

`jordan` is a child, and `shared` is the screens that everybody uses. Take the names from your own `devices.yaml`.

| You want | Address | Text (JSON) |
|---|---|---|
| 30 minutes more | `/screen/override` | `{"target":"jordan","minutes":30}` |
| Open until an hour | `/screen/override` | `{"target":"shared","until":"01:00"}` |
| Pause now | `/screen/block` | `{"target":"shared"}` |
| 2 hours of homework mode | `/screen/homework` | `{"target":"jordan","action":"start","minutes":120}` |
| Give a credit of 20 minutes | `/screen/credit` | `{"target":"jordan","minutes":20,"reason":"well done","granted_by":"parent"}` |
| Use 20 minutes of the credit | `/screen/credit/redeem` | `{"target":"jordan","minutes":20}` |

For "how much time is left?", call `/screen/status` with the method GET.

`minutes` goes up to 120. `until` goes up to 10 hours from now, and `01:00` in the evening means the coming night.

## When it does not work

| You see | Reason |
|---|---|
| `401` | The token is missing or wrong |
| `429` | More than 5 wrong tries in 1 minute. The right token works at once, a wrong one gets this answer for 5 minutes |
| `502` | A device did not obey. The answer names it |
| Nothing, for a long time | The phone does not reach the computer |
