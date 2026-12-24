"""Daily-frequency APPROXIMATION backtest for a long-gamma / delta-hedged book.

READ THIS BEFORE TRUSTING ANY NUMBER
  The public API cannot serve historical minute bars. A daily close-to-close
  simulation therefore CANNOT validate intraday gamma scalping: the gamma term
  is driven by the intraday path, not by the daily close. This module is useful
  for wiring checks, cost sensitivity and PnL attribution sanity, NOT for
  claiming that the strategy is profitable.
  For a defensible result, accumulate real minute points with IntradayRecorder
  (or use the AI client's min_1 capability) and replace `dt_days=1` steps with
  intraday steps.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional

from .data_feed import parkinson_vol, realized_vol
from .engine import EngineConfig, Leg, ScalpEngine
from .pricing import implied_vol

__all__ = ["run_daily_backtest", "summarize"]


def _iv_from_close(F: float, close: Optional[float], leg: Leg,
                   cfg: EngineConfig, elapsed_days: float) -> Optional[float]:
    """Invert BAW on the option daily close (a PROXY for the missing mid price)."""
    if close is None or close <= 0 or F <= 0:
        return None
    T = max(leg.spec.time_to_expiry - elapsed_days / 365.0, 1e-6)
    try:
        return implied_vol(close, F, leg.spec.strike, T, cfg.r,
                           leg.spec.option_type, cfg.model)
    except (ValueError, RuntimeError, OverflowError):
        return None


def run_daily_backtest(futures_bars: List[Dict], legs: List[Leg], cfg: EngineConfig,
                       option_close_by_leg: Optional[Dict[str, List[float]]] = None,
                       rv_window: int = 20) -> Dict:
    """Step through daily closes with an integer-lot delta hedge.

    `option_close_by_leg` maps leg.spec.thscode (or str(index)) to a close-price
    series aligned with futures_bars. When absent, implied vol falls back to a
    rolling realised vol -- and every such fallback is counted in the output.
    """
    bars = [b for b in futures_bars if b.get("close") and b["close"] > 0]
    if len(bars) < 3:
        raise ValueError("need at least 3 valid futures daily bars")
    engine = ScalpEngine(legs, cfg)
    main = legs[0]
    key = main.spec.thscode or "0"
    opt_series = (option_close_by_leg or {}).get(key) or []
    iv_fallbacks = 0
    iv_unavailable = 0

    def sigma_at(i: int, elapsed: float) -> float:
        nonlocal iv_fallbacks, iv_unavailable
        close = opt_series[i] if i < len(opt_series) else None
        iv = _iv_from_close(bars[i]["close"], close, main, cfg, elapsed)
        if iv is not None:
            return iv
        window = [b["close"] for b in bars[max(0, i - rv_window):i + 1]]
        rv = realized_vol(window)
        if math.isnan(rv) or rv <= 0:
            iv_unavailable += 1
            return 0.20                 # neutral placeholder, counted below
        iv_fallbacks += 1
        return rv

    sigma_prev = sigma_at(0, 0.0)
    elapsed = 0.0
    for i in range(1, len(bars)):
        # Calendar-day spacing from the Asia/Shanghai bar dates when available.
        dt_days = 1.0
        try:
            import datetime as _dt
            d0 = _dt.date.fromisoformat(bars[i - 1]["date"])
            d1 = _dt.date.fromisoformat(bars[i]["date"])
            dt_days = float(max((d1 - d0).days, 1))
        except (ValueError, KeyError, TypeError):
            pass
        elapsed += dt_days
        sigma_now = sigma_at(i, elapsed)
        engine.step(bars[i - 1]["close"], bars[i]["close"], sigma_prev, sigma_now,
                    dt_days=dt_days, elapsed_days=elapsed - dt_days)
        sigma_prev = sigma_now

    hist = engine.state.history
    closes = [b["close"] for b in bars]
    return {
        "mode": "daily-close approximation (NOT an intraday gamma-scalping validation)",
        "n_bars": len(bars),
        "window": [bars[0]["date"], bars[-1]["date"]],
        "iv_proxy": "option daily close used as mid-price proxy (no bid/ask in API)",
        "iv_fallback_to_rv": iv_fallbacks,
        "iv_unavailable_placeholder": iv_unavailable,
        "realised_vol_annual": realized_vol(closes),
        "parkinson_vol_annual_proxy": parkinson_vol(bars),
        "summary": summarize(hist),
        "history": hist,
    }


def summarize(hist: List[Dict]) -> Dict[str, float]:
    if not hist:
        return {}
    total = lambda k: sum(h[k] for h in hist)
    pnl = [h["cumulative_pnl"] for h in hist]
    peak, max_dd = 0.0, 0.0
    for v in pnl:
        peak = max(peak, v)
        max_dd = min(max_dd, v - peak)
    return {
        "net_pnl": total("net_pnl"),
        "option_pnl": total("option_pnl"),
        "futures_pnl": total("futures_pnl"),
        "gamma_pnl": total("gamma_pnl"),
        "theta_pnl": total("theta_pnl"),
        "vega_pnl": total("vega_pnl"),
        "residual_pnl": total("residual_pnl"),
        "cost": total("cost"),
        "hedged_lots_traded": sum(abs(h["hedge_trade"]) for h in hist),
        "max_abs_residual_delta": max(abs(h["delta1"] + h["futures_lots"]) for h in hist),
        "max_drawdown": max_dd,
    }
