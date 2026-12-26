<p align="center">
  <a href="https://sanctum.haus">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/sanctum-haus/.github/main/assets/le-sanctum-banner-dark.png">
      <img alt="Sanctum. A private AI council on a Mac that you own. Built in Québec." src="https://raw.githubusercontent.com/sanctum-haus/.github/main/assets/le-sanctum-banner-light.png" width="100%">
    </picture>
  </a>
</p>

<h1 align="center">sanctum-screen-time</h1>

<p align="center">
  <strong>Screen time for a family, on a computer that you own.</strong>
</p>

<p align="center">
  <a href="https://github.com/sanctum-haus/sanctum-screen-time/actions/workflows/ci.yml"><img alt="The state of the tests" src="https://github.com/sanctum-haus/sanctum-screen-time/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="LICENSE"><img alt="License: FSL-1.1-ALv2" src="https://img.shields.io/badge/license-FSL--1.1--ALv2-blue"></a>
  <a href="#what-you-need"><img alt="Python 3.11 or newer" src="https://img.shields.io/badge/python-3.11%2B-blue"></a>
</p>

<p align="center">
  <a href="#try-it">Try it</a> ·
  <a href="docs/ENFORCEMENT-MODEL.md">What it can and cannot stop</a> ·
  <a href="docs/ios-shortcuts.md">Siri and iPhone</a>
</p>

You set the times. This program pauses the consoles, the TVs and the computers of your family at bedtime, and gives them back in the morning. It runs in our own house every day.

## What it does

- **Bedtime for each screen.** It pauses the device on your network, then looks again if the pause took.
- **A school calendar.** Weekdays, weekends, holidays and exam days have their own times. A day off is open from the holiday morning to the evening, also the last one.
- **More time, with an end.** A parent gives up to 120 minutes more, or a later hour.
- **Time budgets.** A daily number of minutes for a child.
- **Play time from the consoles.** It reads PlayStation, Nintendo and Xbox, if you connect them.

## What it does not do

- **It cannot stop a phone on mobile data.** No box in your house can. Keep Apple Screen Time on for that.
- **It works only while your computer runs.** A small [second check](tools/liveness-pager/README.md) can tell you when it stops.
- **It is not a ready-made app.** You edit 2 text files, and you should like to build things.

[What it can and cannot stop](docs/ENFORCEMENT-MODEL.md) says this for each kind of device. Read it before you rely on it.

## What you need

- A Mac or a Linux computer that stays on, with Python 3.11 or newer.
- A [Firewalla](https://firewalla.com) box, for the pause on the network. The bridge to it is in [`deployed/`](deployed/). It needs a key pair from your own Firewalla app. We have no guide for that step yet: [ask us](https://github.com/sanctum-haus/sanctum-screen-time/issues/new/choose).

Without a Firewalla you can still try the rules, the calendar and the web address.

## Try it

```sh
git clone https://github.com/sanctum-haus/sanctum-screen-time.git
cd sanctum-screen-time
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/sanctum-screen-time --config-dir ./my-home --init --check
```

This writes `devices.yaml` and `holidays.yaml` into `my-home/`, and checks them. Put your devices and your school calendar into them, then start the program:

```sh
.venv/bin/sanctum-screen-time --config-dir ./my-home
curl http://127.0.0.1:4077/screen/liveness     # in a second terminal
```

Want the consoles too? Install with `.venv/bin/pip install -e ".[consoles]"`.

## Where the data of your family goes

The rules, the devices and the history stay in 1 folder on your computer. We get nothing.

Some parts talk to the maker of a device: Firewalla for the pause, and Sony, Nintendo or Microsoft for the play time. They already have that data.

## Which rule wins

1. What a parent says now: a block, a pause, or more time.
2. Homework mode. More time does not open what it closes.
3. A holiday or an exam day from `holidays.yaml`.
4. The normal times for a weekday or a weekend.

More time does not open a spent limit either. A credit does, and so does an unblock.

## The web address

The program answers on `http://127.0.0.1:4077`. A call from another computer needs `Authorization: Bearer <token>`.

| Call | What it does |
|---|---|
| `GET /screen/liveness` | Is it alive? The only call without a token, and it says nothing about your family |
| `GET /screen/status` | Each device, what is paused, what a limit closes, and the next bedtime |
| `GET /screen/coverage` | For each device: a real pause, a best effort, or only seen |
| `POST /screen/override` | More time: `minutes` (up to 120) or `until` an hour |
| `POST /screen/block`, `/screen/unblock` | Pause a device now, or give it back |
| `GET`, `POST`, `DELETE /screen/holidays` | The school calendar |
| `POST /screen/reload` | Read `devices.yaml` again, after a change by hand |

## How it is built

| Part | Files |
|---|---|
| The rules, without any network code | `holds.py`, `budgets.py`, `house_schedule.py` |
| The program and its web address | `screen_time.py`, `cli.py` |
| The Firewalla | `firewalla_bridge_client.py`, `firewalla_baseline.py`, `deployed/` |
| The consoles | `psn_family.py`, `nintendo_parental.py`, `xbox_family.py`, `console_grant.py` |
| iPhone and iPad | `apple_screen.py`, `apple_push.py`, `ios/` |
| Home Assistant | `ha-screen-time.template.yaml`, `generate-ha-screentime.py` |

## Develop

```sh
make install-dev
make check
```

The tests need no router and no network. [CONTRIBUTING.md](CONTRIBUTING.md) has the rest.

## License

FSL-1.1-Apache-2.0, the [Functional Source License](LICENSE) (SPDX: `FSL-1.1-ALv2`). You can use, read, change, and share the program for any purpose, except to make a competing product. 2 years after its release, each version also has the Apache License, Version 2.0.

This project has no connection with Firewalla, Apple, Sony, Nintendo or Microsoft.
