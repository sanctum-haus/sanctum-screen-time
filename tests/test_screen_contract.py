"""Release contract — what a deploy must never break (bone, 2026-09-12).

Three on-box guardians grep the RAW liveness body for `"stale": false` and
`"enforcement_ready": true`; deploy-screen-time.sh and screen-time-sentinel.sh
compare `build` to the tracked manifest; the UI and HA readers depend on the
route table. Pinned here so `make test` refuses a commit that would page the
haus after a deploy.
"""
import hashlib
import json
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
from aiohttp import web

REPO = Path(__file__).resolve().parents[1]


def _git(*args, cwd):
    return subprocess.check_output(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, text=True, stderr=subprocess.STDOUT,
    ).strip()


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ── build stamp ──────────────────────────────────────────────────────


def test_build_stamp_matches_this_checkout(patched_module):
    st = patched_module
    assert st.BUILD["tree"] == str(REPO)
    assert st.BUILD["git_sha"] == _git("rev-parse", "HEAD", cwd=REPO)
    assert st.BUILD["src_sha256"]["screen_time"] == _sha256(REPO / "screen_time.py")
    assert st.BUILD["src_sha256"]["holds"] == _sha256(REPO / "holds.py")
    assert st.BUILD["src_sha256"]["budgets"] == _sha256(REPO / "budgets.py")
    datetime.fromisoformat(st.BUILD["loaded_at"])  # parses


def test_build_stamp_declines_without_git(patched_module, tmp_path):
    st = patched_module
    stamp = st._build_stamp(str(tmp_path))
    assert stamp["git_sha"] is None
    assert stamp["src_sha256"] == {"screen_time": None, "holds": None, "budgets": None}
    assert stamp["tree"] == str(tmp_path)
    assert stamp["loaded_at"]  # still stamped: declined, not failed


def test_git_head_sha_loose_packed_detached_and_linked_worktree(patched_module, tmp_path):
    st = patched_module
    repo = tmp_path / "r"
    repo.mkdir()
    _git("init", "-q", "-b", "main", cwd=repo)
    (repo / "f").write_text("1\n")
    _git("add", "f", cwd=repo)
    _git("commit", "-qm", "one", cwd=repo)
    sha1 = _git("rev-parse", "HEAD", cwd=repo)
    # loose ref
    assert st._git_head_sha(str(repo)) == sha1
    # packed ref
    _git("pack-refs", "--all", cwd=repo)
    assert not (repo / ".git" / "refs" / "heads" / "main").exists()
    assert st._git_head_sha(str(repo)) == sha1
    # linked worktree (.git is a `gitdir:` file; refs live in commondir)
    (repo / "f").write_text("2\n")
    _git("commit", "-qam", "two", cwd=repo)
    sha2 = _git("rev-parse", "HEAD", cwd=repo)
    wt = tmp_path / "wt"
    _git("worktree", "add", "-q", "-b", "side", str(wt), "HEAD", cwd=repo)
    assert (wt / ".git").is_file()
    assert st._git_head_sha(str(wt)) == sha2
    # detached HEAD
    _git("checkout", "-q", "--detach", sha1, cwd=wt)
    assert st._git_head_sha(str(wt)) == sha1
    # not a repo
    assert st._git_head_sha(str(tmp_path)) is None


# ── route table (53 routes, HEAD twins excluded) ─────────────────────
# Canonical paths: aiohttp drops the regex from `{path:.*}` → `{path}`.
ROUTES = frozenset({
    ("DELETE", "/screen/devices/{mac}"),
    ("DELETE", "/screen/holidays/{name}"),
    ("DELETE", "/screen/slowlane/{target}"),
    ("GET", "/"),
    ("GET", "/app"),
    ("GET", "/app/"),
    ("GET", "/app/{path}"),
    ("GET", "/pwa/"),
    ("GET", "/pwa/{filename}"),
    ("GET", "/screen/activity"),
    ("GET", "/screen/activity/evaluate"),
    ("GET", "/screen/agent/policy"),
    ("GET", "/screen/app-usage"),
    ("GET", "/screen/audit"),
    ("GET", "/screen/compat"),
    ("GET", "/screen/coverage"),
    ("GET", "/screen/credits"),
    ("GET", "/screen/devices"),
    ("GET", "/screen/devices/classify"),
    ("GET", "/screen/digest"),
    ("GET", "/screen/flow"),
    ("GET", "/screen/guests"),
    ("GET", "/screen/holidays"),
    ("GET", "/screen/homework/status"),
    ("GET", "/screen/limits"),
    ("GET", "/screen/liveness"),
    ("GET", "/screen/apple"),
    ("GET", "/screen/nintendo"),
    ("GET", "/screen/psn"),
    ("GET", "/screen/xbox"),
    ("GET", "/screen/report"),
    ("GET", "/screen/schedule"),
    ("GET", "/screen/status"),
    ("POST", "/screen/activity/steps"),
    ("POST", "/screen/agent/beat"),
    ("POST", "/screen/agent/pairing"),
    ("POST", "/screen/agent/register"),
    ("POST", "/screen/apple/push"),
    ("POST", "/screen/assign"),
    ("POST", "/screen/block"),
    ("POST", "/screen/credit"),
    ("POST", "/screen/credit/redeem"),
    ("POST", "/screen/devices/add"),
    ("POST", "/screen/guest/approve"),
    ("POST", "/screen/guest/remove"),
    ("POST", "/screen/holidays"),
    ("POST", "/screen/homework"),
    ("POST", "/screen/mirror/{target}"),
    ("POST", "/screen/override"),
    ("POST", "/screen/pause"),
    ("POST", "/screen/reload"),
    ("POST", "/screen/resume"),
    ("POST", "/screen/schedule/{target}"),
    ("POST", "/screen/screens/{screen}/macs"),
    ("POST", "/screen/slowlane"),
    ("POST", "/screen/study-mode/{child}"),
    ("POST", "/screen/unblock"),
    ("POST", "/screen/winddown"),
})

LIVENESS_KEYS = {"now", "last_tick", "age_seconds", "stale", "active_curfews",
                 "stale_after_seconds", "enforcement_ready"}


@pytest.fixture
def app(patched_module):
    application = web.Application()
    patched_module.register_screen_routes(application)
    return application


@pytest.fixture
async def client(app, aiohttp_client):
    return await aiohttp_client(app)


def _route_table(app):
    return {(r.method, r.resource.canonical)
            for r in app.router.routes() if r.method != "HEAD"}


def test_route_table_frozen(app):
    got = _route_table(app)
    missing = sorted(ROUTES - got)
    extra = sorted(got - ROUTES)
    assert not missing and not extra, (
        f"route table changed — a release must not break consumers.\n"
        f"missing: {missing}\nextra: {extra}\n"
        f"If deliberate, update ROUTES in this file in the SAME commit.")
    assert len(ROUTES) == 58


@pytest.mark.asyncio
async def test_liveness_contract(client, patched_module, tmp_path, monkeypatch):
    st = patched_module
    hb = tmp_path / "heartbeat.json"
    hb.write_text(json.dumps({"last_tick": datetime.now().isoformat(),
                              "active_curfews": 1, "enforcement_ready": True}))
    monkeypatch.setattr(st, "HEARTBEAT_PATH", hb)
    resp = await client.get("/screen/liveness")
    assert resp.status == 200
    raw = await resp.text()
    data = json.loads(raw)
    assert LIVENESS_KEYS <= set(data), f"liveness lost keys: {LIVENESS_KEYS - set(data)}"
    # the three on-box guardians grep the RAW body — separators are contract
    assert '"stale": false' in raw
    assert '"enforcement_ready": true' in raw
    # provenance lives on the token-gated status route, never on this
    # unauthenticated view (test_liveness_pager::test_no_pii_in_view)
    assert "build" not in data


@pytest.mark.asyncio
async def test_liveness_never_raises_on_garbage_heartbeat(client, patched_module, tmp_path, monkeypatch):
    st = patched_module
    hb = tmp_path / "heartbeat.json"
    hb.write_text("{not json")
    monkeypatch.setattr(st, "HEARTBEAT_PATH", hb)
    resp = await client.get("/screen/liveness")
    assert resp.status == 200
    data = await resp.json()
    assert data["stale"] is True
    assert data["enforcement_ready"] is False
    assert "build" not in data


@pytest.mark.asyncio
async def test_status_shape(client):
    resp = await client.get("/screen/status")
    assert resp.status == 200
    data = await resp.json()
    assert {"timestamp", "children", "shared_devices", "screens"} <= set(data)
    assert data["build"]["git_sha"] == _git("rev-parse", "HEAD", cwd=REPO)
    assert data["build"]["src_sha256"]["screen_time"] == _sha256(REPO / "screen_time.py")
    for s in data["screens"]:
        assert {"key", "curfew_active", "blocked"} <= set(s)
    for c in data["children"]:
        assert {"name", "curfew_active", "personal_blocked"} <= set(c)
