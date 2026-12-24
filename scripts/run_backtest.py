"""Daily-close APPROXIMATION backtest wired to the public REST endpoints.

This is a wiring / cost-sensitivity harness, NOT a validation of intraday gamma
scalping (the public API has no historical minute bars). See FEASIBILITY.md.

Usage:
  export HITHINK_FINANCE_API_KEY=...
  python3 scripts/run_backtest.py \
      --futures-code M2705.DCE --option-codes M2705-C-3000.DCE,M2705-P-3000.DCE \
      --as-of 2026-12-22 --lookback-days 120 --qty 10 --out ./out.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from typing import Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from gs.api_client import HithinkClient, KEY_ENV  # noqa: E402
from gs.backtest import run_daily_backtest  # noqa: E402
from gs.data_feed import normalize_daily, option_spec_from_detail  # noqa: E402
from gs.engine import EngineConfig, Leg  # noqa: E402

TZ = dt.timezone(dt.timedelta(hours=8))


def to_ms(d: dt.date) -> int:
    return int(dt.datetime(d.year, d.month, d.day, tzinfo=TZ).timestamp() * 1000)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--futures-code", required=True)
    p.add_argument("--option-codes", required=True, help="comma-separated full thscodes")
    p.add_argument("--as-of", default=dt.datetime.now(TZ).date().isoformat())
    p.add_argument("--lookback-days", type=int, default=120)
    p.add_argument("--qty", type=int, default=10,
                   help="synthetic example size in option lots; set your own")
    p.add_argument("--r", type=float, default=0.015,
                   help="supply externally; macro data is outside public access")
    p.add_argument("--delta-band", type=float, default=0.5)
    p.add_argument("--model", default="baw")
    p.add_argument("--out", default="")
    args = p.parse_args()

    try:
        client = HithinkClient()
    except RuntimeError as exc:
        print(json.dumps({"error": str(exc), "env": KEY_ENV}, ensure_ascii=False))
        return 2

    as_of = dt.date.fromisoformat(args.as_of)
    start, end = to_ms(as_of - dt.timedelta(days=args.lookback_days)), to_ms(as_of)
    codes = [c.strip() for c in args.option_codes.split(",") if c.strip()]

    # Step 1: disambiguate the futures thscode before any pricing request.
    try:
        found = client.search_tickers(args.futures_code, asset_type="futures", limit=5)
        verified = [x["thscode"] for x in (found or {}).get("item", [])]
    except Exception as exc:
        return _fail("ticker verification failed", exc)

    # Step 2: contract metadata -> OptionSpec (exercise_style, strike, expiry).
    details, specs = [], []
    for code in codes:
        try:
            detail = client.option_detail(code)
        except Exception as exc:
            return _fail(f"option detail failed for {code}", exc)
        if not detail or not detail.get("strike_price") or not detail.get("last_trade_date"):
            return _fail(f"incomplete contract metadata for {code}", "missing key fields")
        details.append(detail)
        specs.append(option_spec_from_detail(detail, args.as_of))

    # Step 3: daily bars (day_1 only outside the AI client).
    try:
        fb = normalize_daily(client.futures_daily(args.futures_code, start, end))
        ob = {c: normalize_daily(client.option_daily(c, start, end)) for c in codes}
    except Exception as exc:
        return _fail("daily bars failed", exc)
    if not fb:
        return _fail("no futures daily bars returned", "empty data")

    dates = [b["date"] for b in fb]
    option_close_by_leg: Dict[str, List[float]] = {}
    for i, code in enumerate(codes):
        by_date = {b["date"]: b["close"] for b in ob[code]}
        option_close_by_leg[specs[i].thscode or str(i)] = [by_date.get(d) for d in dates]

    legs = [Leg(spec, args.qty) for spec in specs]
    cfg = EngineConfig(model=args.model, r=args.r, delta_band=args.delta_band)
    result = run_daily_backtest(fb, legs, cfg, option_close_by_leg)
    payload = {
        "as_of": args.as_of,
        "futures_code": args.futures_code,
        "ticker_verification": verified,
        "contracts": [{k: d.get(k) for k in ("thscode", "strike_price", "exercise_style",
                                              "option_type", "last_trade_date",
                                              "trade_amount", "underlying_code")}
                      for d in details],
        "n_futures_bars": len(fb),
        "n_option_bars": {c: len(ob[c]) for c in codes},
        "realised_vol_annual": result["realised_vol_annual"],
        "parkinson_vol_annual_proxy": result["parkinson_vol_annual_proxy"],
        "iv_proxy": result["iv_proxy"],
        "iv_fallback_to_rv": result["iv_fallback_to_rv"],
        "iv_unavailable_placeholder": result["iv_unavailable_placeholder"],
        "mode": result["mode"],
        "summary": result["summary"],
        "caveat": "Daily closes cannot validate intraday gamma scalping. "
                  "Collect minute points with collect_intraday.py before drawing "
                  "any conclusion about strategy profitability.",
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(json.dumps({"out": args.out, "mode": result["mode"],
                          "summary": result["summary"]}, ensure_ascii=False, indent=2))
    else:
        print(text)
    return 0


def _fail(msg: str, exc: object) -> int:
    print(json.dumps({"error": msg, "detail": str(exc)}, ensure_ascii=False))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
