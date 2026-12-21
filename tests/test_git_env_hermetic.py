"""Tests must never write into the repository they run from.

The scar (2026-12-11): `git push` runs scripts/prepush_verify.sh from the
pre-push hook, and git exports GIT_DIR to a hook. With GIT_DIR set, git ignores
the working directory. test_screen_contract.py builds a throwaway repository
in tmp_path with `git init`, `git add`, `git commit`; under the hook those
three commands acted on the real clone. core.bare became true, and a commit
"one" by "t <t@t>" was added to the branch being pushed.

Two guards, each tested here:
- conftest.py drops the variables that locate a repository, at import;
- scripts/prepush_verify.sh unsets them before it starts anything.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _root_conftest():
    """The repo-root conftest.py. `import conftest` would give tests/conftest.py."""
    spec = importlib.util.spec_from_file_location("_root_conftest_under_test", REPO / "conftest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


root_conftest = _root_conftest()
THROWAWAY_REPO_TEST = (
    "tests/test_screen_contract.py::"
    "test_git_head_sha_loose_packed_detached_and_linked_worktree")


def _snapshot(git_dir: Path) -> dict:
    """Every file under a git directory with its content hash."""
    return {
        str(f.relative_to(git_dir)): hashlib.sha256(f.read_bytes()).hexdigest()
        for f in sorted(git_dir.rglob("*")) if f.is_file()
    }


def test_the_list_covers_every_variable_this_git_knows():
    known = subprocess.check_output(
        ["git", "rev-parse", "--local-env-vars"], cwd=REPO, text=True).split()
    assert known, "git printed no local env vars: the check would be empty"
    missing = sorted(set(known) - set(root_conftest.GIT_LOCAL_ENV_VARS))
    assert not missing, (
        f"this git also obeys {missing}: add them to GIT_LOCAL_ENV_VARS in conftest.py")


def test_no_repository_variable_survives_into_the_test_process():
    left = sorted(v for v in root_conftest.GIT_LOCAL_ENV_VARS if v in os.environ)
    assert not left, f"still set while tests run: {left}"


def test_a_hook_environment_cannot_send_the_tests_git_into_another_repository(tmp_path):
    # Stand in for the real clone with a decoy, and run the test that builds a
    # throwaway repository the way the pre-push hook runs it: with GIT_DIR,
    # GIT_WORK_TREE and GIT_INDEX_FILE pointing somewhere else.
    decoy = tmp_path / "decoy.git"
    subprocess.check_call(["git", "init", "-q", "--bare", str(decoy)], cwd=tmp_path)
    work = tmp_path / "decoy-work"
    work.mkdir()
    before = _snapshot(decoy)
    assert before, "the decoy repository is empty: the check would be empty"

    env = dict(os.environ)
    env.update({
        "GIT_DIR": str(decoy),
        "GIT_WORK_TREE": str(work),
        "GIT_INDEX_FILE": str(decoy / "index"),
    })
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", THROWAWAY_REPO_TEST],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=180)

    assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]
    assert "1 passed" in run.stdout, run.stdout[-500:]
    assert _snapshot(decoy) == before, "the tests wrote into the repository GIT_DIR named"
    assert list(work.iterdir()) == []


def test_the_prepush_script_unsets_them_before_it_starts_anything():
    lines = (REPO / "scripts" / "prepush_verify.sh").read_text().splitlines()
    code = [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]
    unset_at = code.index("unset $(git rev-parse --local-env-vars)")
    assert unset_at < code.index("make prepush")


def test_the_prepush_script_really_clears_a_hook_environment(tmp_path):
    # Run the script's own unset line under bash with a hook-like environment
    # and read what a child process would inherit.
    script = (REPO / "scripts" / "prepush_verify.sh").read_text()
    head = script.split("if [[ ! -x .venv-test/bin/python ]]")[0]
    assert "unset" in head and "make" not in head
    probe = tmp_path / "probe.sh"
    probe.write_text(head.replace('cd "$(dirname "$0")/.."', f'cd "{REPO}"')
                     + "\nenv | grep -c '^GIT_DIR=\\|^GIT_WORK_TREE=\\|^GIT_INDEX_FILE=' || true\n")
    env = dict(os.environ)
    env.update({"GIT_DIR": str(REPO / ".git"), "GIT_WORK_TREE": str(REPO),
                "GIT_INDEX_FILE": str(tmp_path / "index")})
    out = subprocess.run(["bash", str(probe)], env=env, capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "0", out.stdout
