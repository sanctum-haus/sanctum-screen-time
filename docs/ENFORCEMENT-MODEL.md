# What it can stop, and what it cannot

A tool that quietly misses the 1 device your child reaches for is worse than no tool. So this page says where the control ends.

## In short

- **Consoles, TVs and shared computers: strong.** They are paused on your network, and the pause is checked.
- **A phone or a tablet on your Wi-Fi: strong.** It loses the Wi-Fi at bedtime.
- **A phone on mobile data: nothing.** Only Apple Screen Time, on the phone itself, can do that. Use both.

## Each kind of device

`GET /screen/coverage` gives you this list for your own devices. Look at it before you trust a bedtime.

| Class | Which devices | How sure |
|---|---|---|
| `hard-pause` | Consoles, computers, phones and tablets of a child on Wi-Fi | The whole device is paused on the network. The program reads the state back, tries again, and reports a failure |
| `services-dns` | A TV or a streaming box that you share | Best effort. It blocks names, not the device. A child who can change its settings can get around it |
| `presence-only` | A device that you only want to see | Not blocked |
| `cellular-invisible` | Anything that is not on your network | Not blocked, and not seen |

A device that must stop belongs in `hard-pause`.

## How it keeps its word

- **It looks every 30 seconds** if the real state is the state you wanted.
- **It says so when it fails.** A block, an unblock or a slow lane answers `200` only when each device obeyed, and `502` with the list when 1 did not. A pause or its end answers `207` with the list when only some obeyed, and `502` when none did.
- **What still holds comes back.** The end of a pause, of a curfew or of homework mode opens a device completely. Then the program closes again what a spent limit, the wind-down or the homework mode of another child still closes there.
- **Not knowing is not the same as open.** When the Firewalla does not answer, the state is `unknown`. The program does not guess.
- **An unknown device during bedtime is paused,** until you say whose it is. That is a device with a name that says nothing, or a VR headset.
- **A phone, a tablet or a computer on nobody's list is not paused.** You get 1 message about it. See [Devices on nobody's list](#devices-on-nobodys-list).
- **A block of names ends by itself, a pause does not.** The router removes a block of names at its time. The program gives a paused device back, so a device waits when your Mac is off in the morning.

## What you change, and what it does then

- **More time counts at once.** So do homework mode and a used credit. They answer `200`, and `failures` names each device that did not obey yet. The program asks that device again.
- **More time moves the bedtime, not a limit.** A spent limit stays closed until the child uses a credit or you unblock the child.
- **A credit gives all of its minutes.** They count from now on, also when a second limit or the time budget is nearly used up. 2 credits add up. A credit that waits is still there on another day.
- **An unblock lasts for the day.** It lifts a daily limit until midnight, and a time budget until noon. That stays so when you give more minutes in between. On a tablet for 2 children, the limit of the other child still counts. A device that did not obey yet does not hold back the others, and the program asks it again.
- **A change in the app counts with the next look.** After a change by hand in `devices.yaml`, send `POST /screen/reload` or start the program again. A limit with new minutes opens, and closes again when they are used. A device that leaves the list of a child opens. When you move the bedtime, the wind-down moves too.

A limit that is no number of minutes closes nothing. The log says so when the program reads the file, and the other limits go on.

## Phones and tablets

The program pauses the Wi-Fi of a child's phone at bedtime. You can turn that off for a child with `enforce_personal: off` in `devices.yaml`.

| What you use | Reaches mobile data | Needs an Apple account |
|---|---|---|
| This program | No | No |
| Apple Screen Time | Yes | Yes, with Family Sharing |
| Both, which we recommend | Yes | Yes |

An iPhone can hide behind a private Wi-Fi address. It keeps the same one for your network, so enter that one. When it changes, a phone with a name like "Alex's iPhone" is entered again by itself. A phone that only says "iPhone" is on nobody's list.

## Devices on nobody's list

A phone, a tablet or a computer that belongs to nobody gives you 1 message without a sound. It comes after 15 minutes on the Wi-Fi during bedtime, and at most every 7 days for the same device.

The program does not pause it, because your own new phone also only says "iPhone". If you want the pause, put this into `devices.yaml`:

```yaml
guest_rules:
  pause_phones_and_computers: true
```

- **Your visitors are paused too,** also in the daytime while the school times count.
- **To let a device in,** move it to the group "Parents" in the Firewalla app. The groups "Guests" and "Quarantine" do not let it in.
- **No message** comes for a watch, for a guest that you approved, and for a device in the group "Parents", "Adults", "IoT", "Infra", "Tools" or "Wearables".

## What a child will try

| The child | What happens |
|---|---|
| Uses mobile data or a hotspot | It works for them. Apple Screen Time is the only answer |
| Changes the DNS, or turns on a VPN | It gets around `services-dns`. It does not get around `hard-pause` |
| Gives the phone a new name and a new address | With a name that says nothing, it is paused at bedtime. With a name like "iPhone", you get 1 message. Enter it for your child, or ask for the pause |
| Turns off the computer that runs this program | Nothing is enforced any more. The [second check](../tools/liveness-pager/README.md) tells you |

## What you do

1. Enter each device in `devices.yaml`, with its child and its times.
2. Turn on Apple Screen Time on each phone and tablet.
3. Put the devices that matter in `hard-pause`.
4. Run the [second check](../tools/liveness-pager/README.md) on another computer.
