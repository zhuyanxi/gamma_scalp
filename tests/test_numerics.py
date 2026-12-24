"""Numerical self-tests.

ALL price/vol inputs in this file are SYNTHETIC parameters for algorithm
verification. No market data is used, and no result here is a backtest claim.
Run: python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import csv
import math
import os
import random
import tempfile
import unittest

from gs.backtest import run_daily_backtest
from gs.data_feed import IntradayRecorder, normalize_daily, normalize_intraday
from gs.engine import EngineConfig, Leg, ScalpEngine, gamma_edge_per_day
from gs.pricing import (OptionSpec, baw_critical_price, baw_price, black76_greeks,
                        black76_price, crr_price, implied_vol, numerical_greeks)

# Synthetic reference parameters (yuan/ton, years, annualised).
F, K, T, R, SIG = 3000.0, 3000.0, 0.25, 0.015, 0.20


class TestPricing(unittest.TestCase):
    def test_put_call_parity_futures(self):
        c = black76_price(F, K, T, R, SIG, "call")
        p = black76_price(F, K, T, R, SIG, "put")
        self.assertAlmostEqual(c - p, (F - K) * math.exp(-R * T), places=8)

    def test_analytic_vs_numeric_black76_greeks(self):
        a = black76_greeks(F, K, T, R, SIG, "call")
        n = numerical_greeks(F, K, T, R, SIG, "call", "black76")
        self.assertAlmostEqual(a["delta"], n["delta"], places=6)
        self.assertAlmostEqual(a["gamma"], n["gamma"], places=7)
        self.assertAlmostEqual(a["vega"], n["vega"], places=3)
        # One-day finite difference carries a small second-order theta bias.
        self.assertAlmostEqual(a["theta"], n["theta"], delta=0.003)

    def test_european_tree_matches_closed_form(self):
        tree = crr_price(F, K, T, R, SIG, "call", american=False, steps=800)
        self.assertLess(abs(tree - black76_price(F, K, T, R, SIG, "call")), 0.10)

    def test_baw_early_exercise_premium_non_negative(self):
        for kind in ("call", "put"):
            b = baw_price(F, K, T, R, SIG, kind)
            e = black76_price(F, K, T, R, SIG, kind)
            self.assertGreaterEqual(b, e - 1e-9)
            intrinsic = max(F - K, 0.0) if kind == "call" else max(K - F, 0.0)
            self.assertGreaterEqual(b, intrinsic - 1e-9)

    def test_baw_close_to_american_tree(self):
        for kind in ("call", "put"):
            b = baw_price(F, K, T, R, SIG, kind)
            c = crr_price(F, K, T, R, SIG, kind, american=True, steps=600)
            self.assertLess(abs(b - c), 0.6)      # < 0.6 yuan/ton at ATM

    def test_baw_deep_itm_put_beats_european(self):
        # Early exercise matters most for deep ITM / short-dated American puts.
        f = 2600.0
        b = baw_price(f, 3000.0, 0.10, 0.03, 0.25, "put")
        e = black76_price(f, 3000.0, 0.10, 0.03, 0.25, "put")
        c = crr_price(f, 3000.0, 0.10, 0.03, 0.25, "put", american=True, steps=800)
        self.assertGreater(b - e, 0.3)           # positive early-exercise premium
        self.assertLess(abs(b - c), 0.25)        # BAW vs tree, known approximation bias
        self.assertLessEqual(b, 400.0 + 3.0)     # near intrinsic plus small time value

    def test_critical_price_above_strike_for_call(self):
        fs = baw_critical_price(K, T, 0.03, 0.25, "call")
        self.assertGreater(fs, K)
        fss = baw_critical_price(K, T, 0.03, 0.25, "put")
        self.assertLess(fss, K)

    def test_iv_round_trip(self):
        target = baw_price(F, K, T, R, 0.2333, "call")
        self.assertAlmostEqual(implied_vol(target, F, K, T, R, "call", "baw"),
                               0.2333, places=4)

    def test_american_leg_rejects_european_greeks(self):
        leg = Leg(OptionSpec(K, T, "call", True), 10)
        with self.assertRaises(ValueError):
            ScalpEngine([leg], EngineConfig(model="black76"))

    def test_gamma_edge_sign(self):
        gamma_cash = 0.0013 * 10.0 * 20.0
        self.assertGreater(gamma_edge_per_day(F, 0.18, 0.24, gamma_cash), 0.0)
        self.assertLess(gamma_edge_per_day(F, 0.24, 0.18, gamma_cash), 0.0)


class TestEngine(unittest.TestCase):
    def _straddle(self):
        # Synthetic long straddle: 10 ATM calls + 10 ATM puts, American.
        call = Leg(OptionSpec(K, T, "call", True, thscode="M2705-C-3000.DCE"), 10)
        put = Leg(OptionSpec(K, T, "put", True, thscode="M2705-P-3000.DCE"), 10)
        return [call, put], EngineConfig(model="baw", r=R, delta_band=0.5)

    def test_long_straddle_greeks(self):
        legs, cfg = self._straddle()
        eng = ScalpEngine(legs, cfg)
        g = eng.greeks(F, SIG)
        self.assertGreater(g["gamma"], 0.0)
        self.assertLess(g["theta"], 0.0)
        self.assertGreater(g["vega"], 0.0)
        # At ATM the discount term makes call/put delta asymmetric by ~0.4 lot;
        # this residual is exactly what the futures hedge must neutralise.
        self.assertLess(abs(g["delta"]), 1.0)

    def test_hedge_sells_into_rally_and_buys_into_selloff(self):
        legs, cfg = self._straddle()
        eng = ScalpEngine(legs, cfg)
        up = eng.hedge_decision(3150.0, SIG)
        self.assertLess(up["trade"], 0)          # delta rises -> short futures
        eng.state.futures_lots = up["target"]
        down = eng.hedge_decision(2850.0, SIG)
        self.assertGreater(down["trade"], 0)    # delta falls -> cover/buy futures

    def test_deadband_suppresses_small_rebalance(self):
        legs, cfg = self._straddle()
        eng = ScalpEngine(legs, cfg)
        d = eng.hedge_decision(F + 1.0, SIG)
        self.assertEqual(d["action"], "hold")
        self.assertEqual(d["trade"], 0)

    def test_step_attribution_closes(self):
        legs, cfg = self._straddle()
        eng = ScalpEngine(legs, cfg)
        res = eng.step(F, F + 40.0, SIG, SIG, dt_days=1.0)
        # Second-order residual should be small relative to the gamma term.
        self.assertGreater(res["gamma_pnl"], 0.0)
        self.assertLess(abs(res["residual_pnl"]), max(res["gamma_pnl"], 1.0))
        self.assertAlmostEqual(res["net_pnl"],
                               res["option_pnl"] + res["futures_pnl"] - res["cost"],
                               places=8)


class TestDataAndBacktest(unittest.TestCase):
    def test_normalizers_handle_contract_shape(self):
        daily = normalize_daily({
            "thscode": "M2705.DCE", "interval": "day_1",
            "item": [{"timestamp": 1767888000000, "open_price": 3000,
                      "high_price": 3020, "low_price": 2990, "close_price": 3010,
                      "volume": 100, "turnover": 1000, "open_interest": 55}],
        })
        self.assertEqual(daily[0]["close"], 3010)
        self.assertEqual(daily[0]["open_interest"], 55)
        intra = normalize_intraday({
            "thscode": "M2705.DCE", "date": "2026-01-09", "session": "intraday",
            "item": [{"timestamp": 1767922260000, "price": 3001,
                      "volume": 12, "turnover": 100}],
        })
        self.assertEqual(intra[0]["price"], 3001)
        self.assertNotIn("bid", intra[0])       # API contract has no bid/ask

    def test_recorder_dedupe(self):
        class FakeClient:
            def __init__(self): self.calls = 0
            def futures_intraday(self, code, session):
                self.calls += 1
                return {"thscode": code, "date": "2026-01-09", "session": session,
                        "item": [{"timestamp": 1767922260000, "price": 3001,
                                  "volume": 12, "turnover": 100},
                                 {"timestamp": 1767922320000, "price": 3003,
                                  "volume": 8, "turnover": 80}]}
        with tempfile.TemporaryDirectory() as root:
            rec = IntradayRecorder(root, FakeClient())
            a = rec.record("M2705.DCE")
            b = rec.record("M2705.DCE")
            self.assertEqual(a["new_rows"], 2)
            self.assertEqual(b["new_rows"], 0)
            with open(a["path"], newline="", encoding="utf-8") as fh:
                self.assertEqual(len(list(csv.DictReader(fh))), 2)

    def test_daily_backtest_runs_with_synthetic_path(self):
        # SYNTHETIC geometric Brownian path, for wiring verification only.
        rng = random.Random(42)
        f, bars = 3000.0, []
        import datetime as dt
        d0 = dt.date(2026, 1, 5)
        for i in range(40):
            f *= math.exp(-0.5 * (0.20 / math.sqrt(252)) ** 2
                          + 0.20 / math.sqrt(252) * rng.gauss(0, 1))
            hi, lo = f * 1.006, f * 0.994
            bars.append({"timestamp_ms": 0, "date": (d0 + dt.timedelta(days=i)).isoformat(),
                         "open": f, "high": hi, "low": lo, "close": f,
                         "volume": 1000, "turnover": 0, "open_interest": None})
        legs = [Leg(OptionSpec(3000.0, 0.5, "call", True, thscode="c"), 10),
                Leg(OptionSpec(3000.0, 0.5, "put", True, thscode="p"), 10)]
        cfg = EngineConfig(model="baw", r=R, delta_band=0.5)
        out = run_daily_backtest(bars, legs, cfg)
        self.assertIn("approximation", out["mode"])
        self.assertEqual(out["n_bars"], 40)
        self.assertIn("net_pnl", out["summary"])
        self.assertGreater(out["summary"]["hedged_lots_traded"], 0)
        self.assertGreater(out["iv_fallback_to_rv"], 0)


if __name__ == "__main__":
    unittest.main()
