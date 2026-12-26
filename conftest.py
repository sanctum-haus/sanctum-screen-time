"""Repo-root test guard: tests must NEVER send a real alert to a family.

On a Mac that runs Force Flow, a full run of the suite would post REAL
notifications to the live /notify (screen_time.FORCE_FLOW_URL defaults to the
production loopback), and a critical one would page a parent at night.

Default every test to an unroutable notify endpoint (connection refused in
<1ms, _notify_parents already swallows it). Tests that assert notification
behavior capture `_notify_parents` directly (the _capture_notify pattern) —
none should ever need the live daemon.
"""
import asyncio
import importlib
import json
import os
import re
import socket
import subprocess
import tempfile

import pytest

# ── tests get a home folder of their own ─────────────────────────────────
# The program builds most of its paths from the home folder, and many of them
# when it is imported. In the real home, a path that no fixture sets is a real
# file: a run of the suite would put its made-up TVs among the names of your
# devices. So this comes before the first import of the program, and only 1 time:
# tests read this file again.
_HOME_NAME = "screentime-home-"
if _HOME_NAME not in os.environ.get("HOME", ""):
    _HOME = tempfile.TemporaryDirectory(prefix=_HOME_NAME)
    os.environ["HOME"] = _HOME.name

# ── Process-wide network & subprocess boundary guard ─────────────────────
# Hermetic tests must NEVER transmit a packet to live local daemons (:4077
# Force Flow / pager, :1984 Firewalla bridge, :1969 Sonos TTS, :8080/:8081
# Signal) or to non-loopback hosts, regardless of config values, monkeypatch
# misses, importlib-loaded modules, or curl/ssh subprocesses.
FORBIDDEN_LIVE_PORTS = frozenset({4077, 1984, 1969, 8080, 8081})
FORBIDDEN_NET_BINS = frozenset({
    "curl", "wget", "ssh", "scp", "sftp", "nc", "ncat", "netcat", "osascript",
})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_LIVE_PORT_RE = re.compile(r"(?:://[^/\s]+|127\.0\.0\.1|localhost|\[::1\]):(?:4077|1984|1969|8080|8081)\b")
HERMETIC_BLOCKED_EVENTS: list[str] = []
socket._sanctum_hermetic_blocked_events = HERMETIC_BLOCKED_EVENTS


def _is_loopback_host(host: object) -> bool:
    if not isinstance(host, str):
        return False
    h = host.strip().lower()
    return h in _LOOPBACK_HOSTS or h.startswith("127.")


def _guard_tcp_target(host: object, port: object, origin: str) -> None:
    try:
        p = int(port) if port is not None else None
    except (TypeError, ValueError):
        p = None
    if p in FORBIDDEN_LIVE_PORTS:
        msg = f"HERMETIC TEST GUARD ({origin}): blocked connection to live port {host}:{p}"
        HERMETIC_BLOCKED_EVENTS.append(msg)
        raise ConnectionRefusedError(msg)
    if host is not None and not _is_loopback_host(host):
        msg = f"HERMETIC TEST GUARD ({origin}): blocked non-loopback connection to {host}:{p}"
        HERMETIC_BLOCKED_EVENTS.append(msg)
        raise ConnectionRefusedError(msg)


_ORIG_SOCKET_CONNECT = socket.socket.connect
_ORIG_SOCKET_CONNECT_EX = socket.socket.connect_ex
_ORIG_LOOP_CREATE_CONNECTION = asyncio.BaseEventLoop.create_connection
_ORIG_POPEN_INIT = subprocess.Popen.__init__
_ORIG_ASYNC_SUBPROC_EXEC = asyncio.create_subprocess_exec
_ORIG_ASYNC_SUBPROC_SHELL = asyncio.create_subprocess_shell


def _guarded_socket_connect(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple) and len(address) >= 2:
        _guard_tcp_target(address[0], address[1], "socket.connect")
    return _ORIG_SOCKET_CONNECT(self, address)


def _guarded_socket_connect_ex(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple) and len(address) >= 2:
        _guard_tcp_target(address[0], address[1], "socket.connect_ex")
    return _ORIG_SOCKET_CONNECT_EX(self, address)


async def _guarded_loop_create_connection(self, protocol_factory, host=None, port=None, *args, **kwargs):
    if host is not None or port is not None:
        _guard_tcp_target(host, port, "asyncio.create_connection")
    return await _ORIG_LOOP_CREATE_CONNECTION(self, protocol_factory, host=host, port=port, *args, **kwargs)


def _guard_subprocess_args(args, origin: str) -> None:
    if isinstance(args, (str, bytes, os.PathLike)):
        cmd_str = os.fsdecode(args)
        tokens = cmd_str.split()
    elif isinstance(args, (list, tuple)) and args:
        tokens = [os.fsdecode(a) for a in args]
        cmd_str = " ".join(tokens)
    else:
        return
    if not tokens:
        return
    cmd0 = os.path.basename(tokens[0]).lower()
    if cmd0 in FORBIDDEN_NET_BINS or _LIVE_PORT_RE.search(cmd_str):
        msg = f"HERMETIC TEST GUARD ({origin}): blocked network subprocess {tokens[:4]!r}"
        HERMETIC_BLOCKED_EVENTS.append(msg)
        raise PermissionError(msg)


def _guarded_popen_init(self, args, *pargs, **kwargs):
    _guard_subprocess_args(args, "subprocess.Popen")
    return _ORIG_POPEN_INIT(self, args, *pargs, **kwargs)


async def _guarded_async_subproc_exec(program, *args, **kwargs):
    _guard_subprocess_args([program, *args], "asyncio.create_subprocess_exec")
    return await _ORIG_ASYNC_SUBPROC_EXEC(program, *args, **kwargs)


async def _guarded_async_subproc_shell(cmd, *args, **kwargs):
    _guard_subprocess_args(cmd, "asyncio.create_subprocess_shell")
    return await _ORIG_ASYNC_SUBPROC_SHELL(cmd, *args, **kwargs)


socket.socket.connect = _guarded_socket_connect
socket.socket.connect_ex = _guarded_socket_connect_ex
asyncio.BaseEventLoop.create_connection = _guarded_loop_create_connection
subprocess.Popen.__init__ = _guarded_popen_init
asyncio.create_subprocess_exec = _guarded_async_subproc_exec
asyncio.create_subprocess_shell = _guarded_async_subproc_shell

# ── tests must never write into the repository they run from ─────────────
# A git hook exports GIT_DIR (and its relatives) to everything it starts, and
# git obeys them before it looks at the working directory. `make prepush` runs
# this suite from the pre-push hook. That would send the tests' own
# `git init` / `git add` / `git commit`, meant for a throwaway repository in
# tmp_path, into the REAL clone: core.bare becomes true (every command in the
# main checkout then fails with "must be run in a work tree") and a commit
# "one" by "t <t@t>" lands on the branch being pushed.
#
# So the variables that tell git WHERE the repository is are dropped here, at
# import, before any test module loads. This is the list `git rev-parse
# --local-env-vars` prints (git 2.56); tests/test_git_env_hermetic.py fails
# when a newer git adds one.
GIT_LOCAL_ENV_VARS = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT", "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE", "GIT_INDEX_FILE",
    "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX",
    "GIT_SHALLOW_FILE", "GIT_COMMON_DIR",
)
for _name in GIT_LOCAL_ENV_VARS:
    os.environ.pop(_name, None)


@pytest.fixture(autouse=True)
def _no_live_notifications(monkeypatch):
    # Soft import: mutmut isolates pure modules (holds/budgets) without
    # shipping the full screen_time daemon into the mutant sandbox. When the
    # module is present, pin notify URL to an unroutable loopback.
    try:
        import screen_time as st
    except ImportError:
        return
    monkeypatch.setattr(st, "FORCE_FLOW_URL", "http://127.0.0.1:1", raising=False)


@pytest.fixture(autouse=True)
def _no_live_enforcement(monkeypatch):
    """Tests must never reach the REAL Firewalla.

    `_bridge_post` reads module-level BRIDGE_URL, which points at
    127.0.0.1:1984 in tests exactly as it does in production. On a Mac that
    runs this program, a test that takes an enforcement path without patching
    the bridge would create real MAC-block policies on the box.

    The same is true for /notify above and for the phonebook
    below: the test suite inherits production's coordinates. Pin every
    outbound actuator to somewhere that cannot answer, so a forgotten
    monkeypatch fails the test instead of blocking a device.

    Tests that assert bridge behaviour patch `_bridge_post` / `_bridge_get`
    directly and are unaffected — this is the backstop for the ones that
    forget.
    """
    try:
        import screen_time as st
    except ImportError:
        return
    # Connection-refused in <1ms; the breaker/None paths already handle it.
    monkeypatch.setattr(st, "BRIDGE_URL", "http://127.0.0.1:1", raising=False)
    # The sovereign Parachute shells out over SSH to the box. TEST-NET-1
    # (RFC 5737) is guaranteed unroutable, so a stray call cannot reach a
    # real Firewalla, also not on a home network.
    monkeypatch.setattr(st, "FWBLOCK_BOX_IP", "192.0.2.1", raising=False)  # ip-allow: RFC 5737 TEST-NET-1, deliberately unroutable test sink
    monkeypatch.setattr(st, "_bridge_token", "test-token-not-real", raising=False)


@pytest.fixture(autouse=True)
def _no_live_sign_in(monkeypatch, tmp_path):
    """Tests must never read the REAL sign-in files of Nintendo, Xbox and PlayStation.

    On a Mac that runs this program they lie in the home folder, and only the
    network guard would stop a test that signs in with them."""
    for name in ("nintendo_parental", "xbox_family", "psn_family"):
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        monkeypatch.setattr(module, "TOKEN_PATH", tmp_path / "sign-in" / f"{name}.json")


@pytest.fixture(autouse=True)
def _no_live_phonebook(monkeypatch, tmp_path):
    """Tests must never read the REAL columbo phonebook.

    `_personal_enforce_macs` unions live pins from
    ~/.sanctum/state/phonebook.json into a member's enforce set, so on a
    Mac that runs Columbo the suite would read machine state, and a test would
    fail on a MAC that isn't in any fixture. Same class as the live-/notify leak
    above: pin the path to an empty per-test book and reset the module cache."""
    try:
        import screen_time as st
    except ImportError:
        return
    book = tmp_path / "phonebook.json"
    book.write_text(json.dumps({}))
    monkeypatch.setattr(st, "PHONEBOOK_PATH", book, raising=False)
    monkeypatch.setattr(st, "_phonebook_cache", {"ts": 0.0, "book": {}},
                        raising=False)


@pytest.fixture(autouse=True)
def _no_live_quarantine(monkeypatch, tmp_path):
    """Tests must never read the REAL ~/.sanctum/state/quarantine.json — a
    live quarantine would make every unblock test on that MAC 'kept'."""
    try:
        import screen_time as st
    except ImportError:
        return
    monkeypatch.setattr(st, "QUARANTINE_PATH", tmp_path / "quarantine.json", raising=False)


@pytest.fixture(autouse=True)
def _no_live_columbo_aux(monkeypatch, tmp_path):
    """Keep tests isolated from live Columbo correlations, Firewalla tag cache,
    stranger alert memory, and background phonebook subprocesses."""
    try:
        import screen_time as st
    except ImportError:
        return
    monkeypatch.setattr(st, "COLUMBO_CORRELATIONS_PATH", tmp_path / "columbo-correlations.json", raising=False)
    monkeypatch.setattr(st, "_columbo_corr_cache", {"mtime": None, "doc": None}, raising=False)
    monkeypatch.setattr(st, "_fw_tags_cache", {"ts": 0.0, "last_attempt": 0.0, "id_to_name": {}}, raising=False)
    monkeypatch.setattr(st, "_stranger_alert_cache", {}, raising=False)
    monkeypatch.setattr(st, "COLUMBO_SCRIPT", tmp_path / "no-columbo-phonebook.py", raising=False)
    monkeypatch.setattr(st, "HEARTBEAT_PATH", tmp_path / "heartbeat.json", raising=False)


@pytest.fixture(autouse=True)
def _no_live_apns(monkeypatch):
    """Tests must never send real APNs pushes to Apple."""
    try:
        import apple_push
    except ImportError:
        return
    monkeypatch.setattr(apple_push, "APNS_DISABLED", True, raising=False)
    monkeypatch.setattr(
        apple_push,
        "_jwt_cache",
        {"token": None, "issued_at": 0.0, "key_id": None},
        raising=False,
    )
