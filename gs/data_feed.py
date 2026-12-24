"""Normalisation, contract metadata mapping and intraday recorder.

IMPORTANT DATA CONTRACT NOTES (from docs/api/options/options-prices.md and
docs/api/futures/futures-prices.md):
  * Outside the AI client, `prices/intraday` serves ONLY the current trading day.
  * Outside the AI client, `prices/daily` accepts ONLY day_1 (min_1 is client-only).
  * Neither endpoint exposes bid/ask, settlement price, IV or Greeks.
  * The option daily bar does carry open_interest; the futures daily bar does not.
Therefore IV inversion here uses the last traded / close price as a PROXY for
the mid price, and this is flagged explicitly in every derived field.
"""

from __future__ import annotations

import csv
import datetime as dt
import math
import os
from typing import Any, Dict, Iterable, List, Optional

from .api_client import HithinkClient
from .pricing import OptionSpec

__all__ = [
    "normalize_daily", "normalize_intraday", "option_spec_from_detail",
    "realized_vol", "parkinson_vol", "IntradayRecorder", "DATA_GAPS",
]

DATA_GAPS = {
    "historical_minute_bars": "outside public access; only current-day intraday points",
    "tick_and_level2": "outside public access",
    "bid_ask": "not exposed; close/last price used as mid proxy",
    "settlement_price": "not exposed on prices endpoints (basis endpoints partly carry it)",
    "option_greeks_and_iv": "not exposed; computed locally",
    "risk_free_rate": "macro data outside public access; supply externally",
    "market_dumps": "A-share daily K only; no futures/options dumps",
}


def _ms_to_date(ms: Optional[int]) -> str:
    if ms is None:
        return ""
    # Contract: timestamps are ms unix, dates interpreted in Asia/Shanghai (UTC+8).
    return dt.datetime.fromtimestamp(ms / 1000.0, dt.timezone(dt.timedelta(hours=8))).date().isoformat()


def normalize_daily(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Flatten a prices/daily response into bar dicts (empty list on missing data)."""
    out = []
    for row in (data or {}).get("item") or []:
        out.append({
            "thscode": (data or {}).get("thscode"),
            "interval": (data or {}).get("interval", "day_1"),
            "timestamp_ms": row.get("timestamp"),
            "date": _ms_to_date(row.get("timestamp")),
            "open": row.get("open_price"), "high": row.get("high_price"),
            "low": row.get("low_price"), "close": row.get("close_price"),
            "volume": row.get("volume"), "turnover": row.get("turnover"),
            "open_interest": row.get("open_interest"),
        })
    return out


def normalize_intraday(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Flatten a prices/intraday response; points are ~1-minute spacing (price only)."""
    out = []
    for row in (data or {}).get("item") or []:
        ts = row.get("timestamp")
        out.append({
            "thscode": (data or {}).get("thscode"),
            "date": (data or {}).get("date") or _ms_to_date(ts),
            "session": (data or {}).get("session"),
            "timestamp_ms": ts,
            "price": row.get("price"),
            "volume": row.get("volume"),
            "turnover": row.get("turnover"),
        })
    return out


def years_between(as_of: str, last_trade_date: str) -> float:
    """Calendar-day year fraction; DCE listing prices use calendar-day T."""
    d0 = dt.date.fromisoformat(as_of)
    d1 = dt.date.fromisoformat(last_trade_date)
    return max((d1 - d0).days, 0) / 365.0


def option_spec_from_detail(detail: Dict[str, Any], as_of: str,
                            default_multiplier: float = 10.0) -> OptionSpec:
    """Map /api/options/contracts/detail to a pricing-ready OptionSpec.

    exercise_style in ('american','european','bermudan') drives the model choice.
    underlying_code is not guaranteed to be a canonical thscode, so the futures
    leg must be resolved separately via meta/tickers/search.
    """
    T = years_between(as_of, detail["last_trade_date"])
    style = (detail.get("exercise_style") or "").lower()
    return OptionSpec(
        strike=float(detail["strike_price"]),
        time_to_expiry=T,
        option_type=(detail.get("option_type") or "call").lower(),
        american=(style == "american"),
        multiplier=float(detail.get("trade_amount") or default_multiplier),
        thscode=detail.get("thscode", ""),
    )


def realized_vol(closes: Iterable[float], annualisation: float = 252.0) -> float:
    """Annualised close-to-close realised vol from log returns."""
    vals = [c for c in closes if c is not None and c > 0]
    if len(vals) < 3:
        return float("nan")
    rets = [math.log(vals[i] / vals[i - 1]) for i in range(1, len(vals))]
    mu = sum(rets) / len(rets)
    var = sum((x - mu) ** 2 for x in rets) / (len(rets) - 1)
    return math.sqrt(var * annualisation)


def parkinson_vol(bars: List[Dict[str, Any]], annualisation: float = 252.0) -> float:
    """High-low range estimator.

    Used ONLY as a proxy for the intraday path when minute data is unavailable.
    It is not a substitute for a real intraday path in a gamma-scalping backtest.
    """
    terms = []
    for b in bars:
        h, l = b.get("high"), b.get("low")
        if h and l and h > 0 and l > 0 and h >= l:
            terms.append(math.log(h / l) ** 2)
    if not terms:
        return float("nan")
    return math.sqrt(sum(terms) / (4.0 * math.log(2.0) * len(terms)) * annualisation)


class IntradayRecorder:
    """Append-only CSV recorder for current-day intraday points.

    The public API cannot serve historical intraday data. Running this recorder
    on every trading day is the ONLY way to build a local minute-level history
    with this data source. Files are partitioned by (thscode, trade date) and
    deduplicated by timestamp on append.
    """

    HEADER = ["timestamp_ms", "price", "volume", "turnover", "session", "collected_at"]

    def __init__(self, root: str, client: HithinkClient):
        self.root = root
        self.client = client
        os.makedirs(root, exist_ok=True)

    def _path(self, thscode: str, date: str) -> str:
        safe = thscode.replace("/", "_").replace(".", "-")
        return os.path.join(self.root, f"{safe}_{date}.csv")

    def record(self, thscode: str, asset: str = "futures",
               session: str = "intraday") -> Dict[str, Any]:
        """Fetch one snapshot and append unseen points. Returns a small summary."""
        data = (self.client.futures_intraday(thscode, session)
                if asset == "futures" else self.client.option_intraday(thscode, session))
        points = normalize_intraday(data)
        if not points:
            return {"thscode": thscode, "date": "", "new_rows": 0, "total_rows": 0}
        date = points[0]["date"] or dt.date.today().isoformat()
        path = self._path(thscode, date)
        seen = set()
        if os.path.exists(path):
            with open(path, newline="", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    seen.add(row["timestamp_ms"])
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        fresh = [p for p in points if str(p["timestamp_ms"]) not in seen]
        is_new = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=self.HEADER)
            if is_new:
                w.writeheader()
            for p in fresh:
                w.writerow({"timestamp_ms": p["timestamp_ms"], "price": p["price"],
                            "volume": p["volume"], "turnover": p["turnover"],
                            "session": p["session"], "collected_at": now})
        return {"thscode": thscode, "date": date, "path": path,
                "new_rows": len(fresh), "total_rows": len(seen) + len(fresh)}
