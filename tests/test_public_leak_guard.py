"""Tests of the leak guard. Run them with: python3 -m unittest discover -s tests

The private-looking values are put together here, piece by piece, so that the
guard does not find them in this file.
"""
import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "public-leak-guard.py"
spec = importlib.util.spec_from_file_location("public_leak_guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

PRIVATE = {
    "tailnet CGNAT IP": ".".join(["100", "101", "5", "6"]),
    "tailnet MagicDNS hostname": "mac." + "tail" + "0a1b2c" + ".ts.net",
    "non-synthetic MAC address": ":".join(["3C", "22", "FB", "12", "34", "56"]),
    "real macOS user path": "/" + "Users" + "/somebody/",
    "non-fictional phone number": "+1 " + "514" + " 234 " + "5678",
    "credential pattern (github-token)": "ghp" + "_" + "a1B2" * 9,
    "credential pattern (anthropic-api-key)": "sk" + "-ant-" + "a1B2" * 9,
}
PUBLIC = [
    "02:00:00:12:34:56",
    "FA:CE:DE:CA:CA:01",
    "/Users/example/notes",
    "192.0.2.7",
    "the range 100.64.0.0/10",
]


class LeakGuard(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def run_guard(self) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["guard", str(self.root)]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = guard.main()
        return code, out.getvalue()

    def test_it_finds_each_kind_and_never_repeats_it(self) -> None:
        for kind, value in PRIVATE.items():
            with self.subTest(kind=kind):
                (self.root / "notes.md").write_text(f"first line\nhere: {value} \n", encoding="utf-8")
                code, out = self.run_guard()
                self.assertEqual(code, 1)
                self.assertIn(f"notes.md:2: {kind}", out)
                self.assertNotIn(value.lower(), out.lower())

    def test_it_lets_the_values_for_examples_pass(self) -> None:
        (self.root / "notes.md").write_text("\n".join(PUBLIC), encoding="utf-8")
        code, out = self.run_guard()
        self.assertEqual(code, 0, out)

    def test_it_stops_a_database(self) -> None:
        (self.root / "usage.db").write_bytes(b"")
        code, out = self.run_guard()
        self.assertEqual(code, 1)
        self.assertIn("usage.db: forbidden file artifact", out)


if __name__ == "__main__":
    unittest.main()
