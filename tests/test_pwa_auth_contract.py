"""Every /screen/* call in the PWA must carry the bearer token.

The PWA is served unauthenticated (it is just a page); only /screen/* is
guarded. So the page loads fine off-box and then its data calls fail — which is
the worst shape of failure, because a parent sees a rendered dashboard.

Scar (2026-09-13): nine call sites in pwa/ used a bare `fetch()` instead of the
page's own `authedFetch`/`fetchJSON`, and five of those also skipped the
`res.ok` check. The moment the tailnet forward became identity-carrying and
/screen/* started demanding a token, those five resolved the **401 body** as if
it were data:

  * `getHomeworkStatus()` read `.jordan.active` off `{"error":"unauthorized"}`,
    got `undefined`, and took the else branch — so tapping "Mode devoirs" to
    STOP homework mode started it for another 120 minutes.
  * `getSchedule()` failed, `data.schedules` was undefined, and the Schedule tab
    drew the module's hardcoded 21:30 default as though it were Jordan's real
    curfew.

index.html:1319-1322 already carried a comment saying ALL requests go through
the wrapper "(the bug class the Contracts-at-the-Boundary rule warns about: a
per-call header that one call forgets)". A comment is not a gate. This is.
"""
import re
from pathlib import Path

import pytest

PWA = Path(__file__).resolve().parent.parent / "pwa"

# A call is compliant when it goes through a wrapper that injects the header.
WRAPPERS = ("authedFetch", "fetchJSON")
# Any fetch-ish call whose URL literal starts a /screen/ path.
CALL = re.compile(r"""([A-Za-z_$][\w$]*)\s*\(\s*['"`](/screen/[^'"`]*)['"`]""")


def pwa_files():
    return sorted(p for p in PWA.glob("*.html"))


def test_pwa_dir_exists_and_has_pages():
    """A silent empty glob would make every test below vacuously pass."""
    files = pwa_files()
    assert files, f"no .html under {PWA}"
    assert any(p.name == "index.html" for p in files)


@pytest.mark.parametrize("path", pwa_files(), ids=lambda p: p.name)
def test_every_screen_call_goes_through_an_auth_wrapper(path):
    src = path.read_text()
    offenders = [
        (fn, url) for fn, url in CALL.findall(src) if fn not in WRAPPERS
    ]
    assert not offenders, (
        f"{path.name}: {len(offenders)} /screen/ call(s) bypass the auth wrapper "
        f"({', '.join(f'{fn}({url})' for fn, url in offenders)}). "
        f"Use one of {WRAPPERS} so the Authorization header is applied uniformly."
    )


@pytest.mark.parametrize("path", pwa_files(), ids=lambda p: p.name)
def test_a_page_that_calls_screen_defines_the_header(path):
    """A wrapper that forgets the header is the same bug one level up."""
    src = path.read_text()
    if not CALL.search(src):
        pytest.skip(f"{path.name} makes no /screen/ call")
    assert "Authorization" in src and "Bearer" in src, (
        f"{path.name} calls /screen/ but never sets an Authorization: Bearer header"
    )


def test_no_page_hardcodes_a_token():
    """The token is pasted by the parent and lives in localStorage, never in the page."""
    for path in pwa_files():
        src = path.read_text()
        # 'Bearer ' followed by anything other than a JS expression start
        bad = re.findall(r"""Bearer \+?\s*['"][A-Za-z0-9_\-]{8,}['"]""", src)
        assert not bad, f"{path.name} appears to embed a literal token: {bad}"
