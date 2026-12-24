"""Portfolio Greeks, delta-neutral futures hedging and PnL attribution.

Units
  * Option prices / Greeks: yuan per ton, per 1 option lot basis.
  * Because 1 DCE soybean-meal option lot maps to 1 futures lot (10 tons),
    portfolio delta is directly measured in FUTURES LOTS: N_F = -sum(N_i * Delta_i).
  * Cash PnL multiplies per-ton values by `tons_per_lot` (10 for M / m option).

Cost parameters are placeholders (zero by default). They must be supplied from
the exchange/futures-company fee schedule; they are never inferred from data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from .pricing import OptionSpec, model_price, numerical_greeks

__all__ = ["Leg", "EngineConfig", "ScalpEngine", "gamma_edge_per_day"]


@dataclass(frozen=True)
class Leg:
    spec: OptionSpec
    quantity: int                 # signed number of option lots; long > 0
    entry_price: float = 0.0      # yuan/ton, for reference only


@dataclass
class EngineConfig:
    tons_per_lot: float = 10.0          # DCE soybean meal: 10 tons per lot
    model: str = "baw"                  # baw | black76 | crr:600
    r: float = 0.015                    # supply externally (1Y deposit benchmark)
    delta_band: float = 0.50            # futures lots; deadband before re-hedging
    max_futures_lots: int = 50
    option_fee_per_lot: float = 0.0     # placeholder, external fee schedule
    futures_fee_per_lot: float = 0.0    # placeholder, external fee schedule
    slippage_ticks: float = 0.0         # placeholder, in futures tick units
    futures_tick_size: float = 1.0      # DCE M futures tick size, confirm externally
    iv_rv_entry_edge: float = 0.02      # annualised vol edge required to open gamma


@dataclass
class EngineState:
    futures_lots: int = 0
    cumulative_pnl: float = 0.0
    cumulative_cost: float = 0.0
    hedge_trades: int = 0
    history: List[Dict] = field(default_factory=list)


class ScalpEngine:
    def __init__(self, legs: List[Leg], config: EngineConfig):
        self.legs = legs
        self.cfg = config
        self.state = EngineState()
        if any(l.spec.american for l in legs) and config.model == "black76":
            # Design rule: American options must not be hedged with European Greeks.
            raise ValueError("American legs require model='baw' (or crr), not black76")

    def greeks(self, F: float, sigma: float, t_offset_days: float = 0.0) -> Dict[str, float]:
        """Aggregate Greeks, cash-scaled where noted."""
        agg = {"price": 0.0, "delta": 0.0, "gamma": 0.0,
               "vega": 0.0, "theta": 0.0, "value": 0.0}
        for leg in self.legs:
            s = leg.spec
            T = max(s.time_to_expiry - t_offset_days / 365.0, 1e-8)
            g = numerical_greeks(F, s.strike, T, self.cfg.r, sigma,
                                 s.option_type, self.cfg.model)
            q = leg.quantity
            for k in ("delta", "gamma", "vega", "theta"):
                agg[k] += q * g[k]
            agg["value"] += q * g["price"] * self.cfg.tons_per_lot
        return agg

    def target_futures(self, F: float, sigma: float,
                       t_offset_days: float = 0.0) -> Tuple[int, float]:
        """Integer futures lots for delta neutrality and the residual delta."""
        delta = self.greeks(F, sigma, t_offset_days)["delta"]
        target = -int(round(delta))
        target = max(-self.cfg.max_futures_lots, min(self.cfg.max_futures_lots, target))
        return target, delta + target

    def hedge_decision(self, F: float, sigma: float,
                       t_offset_days: float = 0.0) -> Dict[str, float]:
        """Deadband rule: rebalance only when residual delta exceeds the band."""
        target, _ = self.target_futures(F, sigma, t_offset_days)
        delta = self.greeks(F, sigma, t_offset_days)["delta"]
        residual = delta + self.state.futures_lots
        if abs(residual) <= self.cfg.delta_band:
            return {"target": self.state.futures_lots, "trade": 0,
                    "residual": residual, "action": "hold"}
        trade = target - self.state.futures_lots
        return {"target": target, "trade": trade,
                "residual": delta + target, "action": "rebalance"}

    def step(self, F0: float, F1: float, sigma0: float, sigma1: float,
             dt_days: float = 1.0, elapsed_days: float = 0.0,
             rehedge: bool = True) -> Dict[str, float]:
        """Advance one observation interval and attribute the PnL.

        `elapsed_days` is the cumulative calendar time since the legs were
        opened, so repeated steps keep shortening T consistently.
        The futures hedge earns N_F * dF * tons_per_lot. Attribution uses
        dPi = 0.5*Gamma*(dF)^2 + Theta*dt + Vega*dsigma - Cost.
        """
        tons = self.cfg.tons_per_lot
        elapsed_end = elapsed_days + dt_days
        g0 = self.greeks(F0, sigma0, elapsed_days)
        g1 = self.greeks(F1, sigma1, elapsed_end)

        # Mark-to-model change of the option book (cash, yuan).
        option_pnl = sum(
            leg.quantity * tons * (
                model_price(F1, leg.spec.strike,
                            max(leg.spec.time_to_expiry - elapsed_end / 365.0, 1e-8),
                            self.cfg.r, sigma1, leg.spec.option_type, self.cfg.model)
                - model_price(F0, leg.spec.strike,
                              max(leg.spec.time_to_expiry - elapsed_days / 365.0, 1e-8),
                              self.cfg.r, sigma0, leg.spec.option_type, self.cfg.model)
            ) for leg in self.legs
        )
        futures_pnl = self.state.futures_lots * (F1 - F0) * tons

        dF = F1 - F0
        gamma_pnl = 0.5 * g0["gamma"] * tons * dF * dF
        theta_pnl = g0["theta"] * tons * dt_days
        vega_pnl = g0["vega"] * tons * (sigma1 - sigma0)
        residual_pnl = option_pnl + futures_pnl - (gamma_pnl + theta_pnl + vega_pnl)

        decision = (self.hedge_decision(F1, sigma1, elapsed_end) if rehedge
                    else {"target": self.state.futures_lots, "trade": 0,
                          "residual": g1["delta"] + self.state.futures_lots,
                          "action": "hold"})
        trade_lots = abs(int(decision["trade"]))
        cost = trade_lots * (
            self.cfg.futures_fee_per_lot
            + self.cfg.slippage_ticks * self.cfg.futures_tick_size * tons
        )
        self.state.futures_lots = int(decision["target"])
        self.state.hedge_trades += trade_lots
        self.state.cumulative_cost += cost
        net = option_pnl + futures_pnl - cost
        self.state.cumulative_pnl += net

        result = {
            "F0": F0, "F1": F1, "sigma0": sigma0, "sigma1": sigma1,
            "delta0": g0["delta"], "delta1": g1["delta"], "gamma": g0["gamma"],
            "theta": g0["theta"], "vega": g0["vega"],
            "option_pnl": option_pnl, "futures_pnl": futures_pnl,
            "gamma_pnl": gamma_pnl, "theta_pnl": theta_pnl, "vega_pnl": vega_pnl,
            "residual_pnl": residual_pnl, "cost": cost, "net_pnl": net,
            "futures_lots": self.state.futures_lots, "hedge_trade": int(decision["trade"]),
            "cumulative_pnl": self.state.cumulative_pnl,
        }
        self.state.history.append(result)
        return result


def gamma_edge_per_day(F: float, sigma_implied: float, sigma_realised: float,
                      gamma_cash: float, cost_per_day: float = 0.0) -> float:
    """Expected daily long-gamma edge before costs (vol-arbitrage identity).

    E[dPi] ~ 0.5 * Gamma_cash * F^2 * (sigma_real^2 - sigma_implied^2) / 252 - Cost.
    Positive means realised vol is expected to exceed the vol paid for.
    """
    return (0.5 * gamma_cash * F * F
            * (sigma_realised ** 2 - sigma_implied ** 2) / 252.0 - cost_per_day)
