"""Collect current-day intraday points into an append-only local minute archive.

The public API serves ONLY the current trading day's intraday points. Running
this collector every trading day (ideally via a scheduler near the close, or
repeatedly during the session) is the only way to build a local history of
minute-level paths with this data source.

Usage:
  export HITHINK_FINANCE_API_KEY=...
  python3 scripts/collect_intraday.py --codes M2705.DCE,M2705-C-3000.DCE \
      --asset mixed --root ./data/intraday --loop-minutes 1
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gs.api_client import HithinkClient, KEY_ENV  # noqa: E402
from gs.data_feed import IntradayRecorder  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--codes", required=True, help="comma-separated full thscodes")
    p.add_argument("--asset", choices=("futures", "options", "mixed"), default="mixed")
    p.add_argument("--root", default="./data/intraday")
    p.add_argument("--session", default="intraday")
    p.add_argument("--loop-minutes", type=float, default=0.0,
                   help="0 = one shot; >0 = repeat with this interval")
    args = p.parse_args()

    try:
        client = HithinkClient()
    except RuntimeError as exc:
        print(json.dumps({"error": str(exc), "env": KEY_ENV}, ensure_ascii=False))
        return 2
    rec = IntradayRecorder(args.root, client)
    codes = [c.strip() for c in args.codes.split(",") if c.strip()]

    def once() -> None:
        for code in codes:
            asset = "options" if ("-C-" in code or "-P-" in code) else "futures"
            if args.asset != "mixed":
                asset = args.asset
            try:
                out = rec.record(code, asset, args.session)
                print(json.dumps(out, ensure_ascii=False), flush=True)
            except Exception as exc:                  # keep other codes running
                print(json.dumps({"thscode": code,
                                  "error": f"{type(exc).__name__}: {exc}"},
                                 ensure_ascii=False), flush=True)

    once()
    if args.loop_minutes > 0:
        while True:
            time.sleep(args.loop_minutes * 60.0)
            once()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
