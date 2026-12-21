#!/usr/bin/env python3
"""Parse mutmut 2 progress log and enforce a minimum kill rate.

mutmut 2 prints progress with \\r; the last complete snapshot looks like:
  100/100  🎉 71  ⏰ 0  🤔 0  🙁 29  🔇 0
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

SUMMARY = re.compile(r"(\d+)/(\d+)\s+🎉\s+(\d+).*?🙁\s+(\d+)")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"usage: {argv[0]} <mutmut-run.log> <min-kill-pct>", file=sys.stderr)
        return 2
    log_path = Path(argv[1])
    min_pct = int(argv[2])
    text = log_path.read_text(errors="replace").replace("\r", "\n")
    matches = SUMMARY.findall(text)
    if not matches:
        print("FAIL: could not parse mutmut summary", file=sys.stderr)
        return 1
    done, total, killed, surv = map(int, matches[-1])
    checked = killed + surv
    if checked == 0:
        print("FAIL: mutmut produced no results", file=sys.stderr)
        return 1
    pct = killed * 100 // checked
    print(
        f"mutmut kill rate: {killed}/{checked} = {pct}% "
        f"(floor {min_pct}%; last progress {done}/{total})"
    )
    if pct < min_pct:
        print(f"FAIL: kill rate {pct}% < {min_pct}%", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
