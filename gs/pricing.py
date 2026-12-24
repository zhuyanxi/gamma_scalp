"""Option pricing engines for American-style options on commodity futures.

Pure standard library. Prices and Greeks are quoted PER UNIT OF THE UNDERLYING
(for DCE soybean meal: yuan per ton, since 1 option lot = 1 futures lot = 10 tons).

Models
  black76 : closed form European futures option (baseline and Greek sanity check)
  baw     : Barone-Adesi-Whaley quadratic approximation, cost of carry b = 0
  crr     : Cox-Ross-Rubinstein binomial tree with early exercise (numerical check)

Design rule from the reference case: price and Greeks must come from the SAME
model. numerical_greeks() differentiates whichever model is selected.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Dict

__all__ = [
    "OptionSpec",
    "norm_cdf",
    "norm_pdf",
    "black76_price",
    "black76_greeks",
    "baw_price",
    "crr_price",
    "model_price",
    "implied_vol",
    "numerical_greeks",
]

_EPS = 1e-12
_DAYS_PER_YEAR = 365.0


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


@dataclass(frozen=True)
class OptionSpec:
    strike: float
    time_to_expiry: float          # in years
    option_type: str               # "call" or "put"
    american: bool = True
    multiplier: float = 10.0       # tons per lot; used by the trading layer only
    thscode: str = ""


def _check_inputs(F: float, K: float, T: float, r: float, sigma: float, kind: str) -> None:
    if F <= 0 or K <= 0 or sigma <= 0:
        raise ValueError("F, K and sigma must be positive")
    if T < 0 or r < 0:
        raise ValueError("T and r must be non-negative")
    if kind not in ("call", "put"):
        raise ValueError("option_type must be 'call' or 'put'")


def _d1_d2(F: float, K: float, T: float, sigma: float) -> tuple[float, float]:
    # Futures convention: cost of carry b = 0, so d1 has no (r) drift term.
    vol_t = sigma * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sigma * sigma * T) / vol_t
    return d1, d1 - vol_t


def black76_price(F: float, K: float, T: float, r: float, sigma: float,
                  option_type: str = "call") -> float:
    """European option on a futures price (Barone-Adesi-Whaley's b=0 case)."""
    _check_inputs(F, K, T, r, sigma, option_type)
    if T <= _EPS:
        return max(F - K, 0.0) if option_type == "call" else max(K - F, 0.0)
    disc = math.exp(-r * T)
    d1, d2 = _d1_d2(F, K, T, sigma)
    if option_type == "call":
        return disc * (F * norm_cdf(d1) - K * norm_cdf(d2))
    return disc * (K * norm_cdf(-d2) - F * norm_cdf(-d1))


def black76_greeks(F: float, K: float, T: float, r: float, sigma: float,
                   option_type: str = "call") -> Dict[str, float]:
    """Analytic Black-76 Greeks; used as an independent check on BAW Greeks."""
    _check_inputs(F, K, T, r, sigma, option_type)
    if T <= _EPS:
        return {"delta": 0.0, "gamma": 0.0, "vega": 0.0, "theta": 0.0}
    disc = math.exp(-r * T)
    d1, d2 = _d1_d2(F, K, T, sigma)
    pdf = norm_pdf(d1)
    delta = disc * norm_cdf(d1) if option_type == "call" else -disc * norm_cdf(-d1)
    gamma = disc * pdf / (F * sigma * math.sqrt(T))
    vega = disc * F * pdf * math.sqrt(T)          # per 1.00 change in sigma
    # Theta per calendar day (negative for a long option).
    if option_type == "call":
        theta_year = -disc * F * pdf * sigma / (2.0 * math.sqrt(T)) \
                     + r * disc * (F * norm_cdf(d1) - K * norm_cdf(d2))
    else:
        theta_year = -disc * F * pdf * sigma / (2.0 * math.sqrt(T)) \
                     + r * disc * (K * norm_cdf(-d2) - F * norm_cdf(-d1))
    return {"delta": delta, "gamma": gamma, "vega": vega,
            "theta": theta_year / _DAYS_PER_YEAR}


def _european(F: float, K: float, T: float, r: float, sigma: float, kind: str) -> float:
    return black76_price(F, K, T, r, sigma, kind)


def _q_roots(T: float, r: float, sigma: float) -> tuple[float, float]:
    """Roots of the BAW characteristic equation for b = 0 (futures underlying)."""
    M = 2.0 * r / (sigma * sigma)
    N = 0.0                                  # N = 2b/sigma^2, b = 0
    kappa = 1.0 - math.exp(-r * T)
    disc = math.sqrt((N - 1.0) ** 2 + 4.0 * M / kappa)
    q_call = (-(N - 1.0) + disc) / 2.0     # positive root
    q_put = (-(N - 1.0) - disc) / 2.0      # negative root
    return q_put, q_call


def _bisect(func: Callable[[float], float], lo: float, hi: float,
            iterations: int = 200) -> float:
    f_lo, f_hi = func(lo), func(hi)
    if f_lo * f_hi > 0:
        raise RuntimeError("BAW critical price root is not bracketed")
    for _ in range(iterations):
        mid = 0.5 * (lo + hi)
        f_mid = func(mid)
        if abs(f_mid) < 1e-11 or hi - lo < 1e-9:
            return mid
        if f_lo * f_mid <= 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return 0.5 * (lo + hi)


def baw_critical_price(K: float, T: float, r: float, sigma: float,
                       option_type: str) -> float:
    """Solve the early-exercise boundary F* (call) or F** (put) by bisection."""
    q_put, q_call = _q_roots(T, r, sigma)
    disc = math.exp(-r * T)

    if option_type == "call":
        q = q_call

        def f_call(Fs: float) -> float:
            d1, _ = _d1_d2(Fs, K, T, sigma)
            early = (Fs / q) * (1.0 - disc * norm_cdf(d1))
            return _european(Fs, K, T, r, sigma, "call") + early - (Fs - K)

        hi = max(K * 4.0, K + 1000.0)
        for _ in range(30):
            if f_call(hi) < 0:
                break
            hi *= 2.0
        return _bisect(f_call, K * (1.0 + 1e-9), hi)

    q = q_put

    def f_put(Fs: float) -> float:
        d1, _ = _d1_d2(Fs, K, T, sigma)
        early = -(Fs / q) * (1.0 - disc * norm_cdf(-d1))
        return _european(Fs, K, T, r, sigma, "put") + early - (K - Fs)

    lo = K * 1e-6
    return _bisect(f_put, lo, K * (1.0 - 1e-9))


def baw_price(F: float, K: float, T: float, r: float, sigma: float,
              option_type: str = "call") -> float:
    """BAW quadratic approximation for an American option on a futures price.

    With b = 0 < r there is always a positive early-exercise premium. When
    r = 0 the premium vanishes and the European price is returned.
    """
    _check_inputs(F, K, T, r, sigma, option_type)
    if T <= _EPS:
        return max(F - K, 0.0) if option_type == "call" else max(K - F, 0.0)
    euro = _european(F, K, T, r, sigma, option_type)
    intrinsic = max(F - K, 0.0) if option_type == "call" else max(K - F, 0.0)
    if r <= _EPS or sigma <= _EPS:
        return max(euro, intrinsic)
    q_put, q_call = _q_roots(T, r, sigma)
    disc = math.exp(-r * T)

    try:
        if option_type == "call":
            Fs = baw_critical_price(K, T, r, sigma, "call")
            if F >= Fs:
                return F - K
            d1, _ = _d1_d2(Fs, K, T, sigma)
            A2 = (Fs / q_call) * (1.0 - disc * norm_cdf(d1))
            return euro + A2 * (F / Fs) ** q_call
        Fs = baw_critical_price(K, T, r, sigma, "put")
        if F <= Fs:
            return K - F
        d1, _ = _d1_d2(Fs, K, T, sigma)
        A1 = -(Fs / q_put) * (1.0 - disc * norm_cdf(-d1))
        return euro + A1 * (F / Fs) ** q_put
    except (RuntimeError, OverflowError, ZeroDivisionError):
        # Degenerate parameters (very short T / tiny vol): fall back to the
        # no-arbitrage floor instead of returning a numerically invalid price.
        return max(euro, intrinsic)


def crr_price(F: float, K: float, T: float, r: float, sigma: float,
              option_type: str = "call", american: bool = True,
              steps: int = 400) -> float:
    """CRR binomial tree for a futures option.

    With cost of carry b = 0 the risk-neutral up probability is
    p = (1 - d) / (u - d); each node takes max(intrinsic, continuation).
    """
    _check_inputs(F, K, T, r, sigma, option_type)
    if T <= _EPS or steps <= 0:
        return max(F - K, 0.0) if option_type == "call" else max(K - F, 0.0)
    dt = T / steps
    u = math.exp(sigma * math.sqrt(dt))
    d = 1.0 / u
    p = (1.0 - d) / (u - d)
    disc = math.exp(-r * dt)
    sign = 1.0 if option_type == "call" else -1.0

    # Terminal payoffs, indexed by number of up moves j.
    values = []
    for j in range(steps + 1):
        Ft = F * (u ** j) * (d ** (steps - j))
        values.append(max(sign * (Ft - K), 0.0))
    for i in range(steps - 1, -1, -1):
        nxt = []
        for j in range(i + 1):
            cont = disc * (p * values[j + 1] + (1.0 - p) * values[j])
            if american:
                Ft = F * (u ** j) * (d ** (i - j))
                cont = max(cont, sign * (Ft - K))
            nxt.append(cont)
        values = nxt
    return values[0]


def model_price(F: float, K: float, T: float, r: float, sigma: float,
                option_type: str = "call", model: str = "baw") -> float:
    if model == "black76":
        return black76_price(F, K, T, r, sigma, option_type)
    if model == "baw":
        return baw_price(F, K, T, r, sigma, option_type)
    if model.startswith("crr"):
        steps = int(model.split(":")[1]) if ":" in model else 400
        return crr_price(F, K, T, r, sigma, option_type, True, steps)
    raise ValueError(f"unknown model: {model}")


def implied_vol(target_price: float, F: float, K: float, T: float, r: float,
                option_type: str = "call", model: str = "baw",
                lo: float = 1e-4, hi: float = 5.0) -> float:
    """Invert the chosen model for sigma using bracketed bisection (Brent-style)."""
    intrinsic = max(F - K, 0.0) if option_type == "call" else max(K - F, 0.0)
    if target_price <= intrinsic + 1e-10 or T <= _EPS:
        raise ValueError("target price below intrinsic value; IV undefined")
    f_lo = model_price(F, K, T, r, lo, option_type, model) - target_price
    f_hi = model_price(F, K, T, r, hi, option_type, model) - target_price
    if f_lo > 0:
        return lo
    if f_hi < 0:
        raise ValueError("IV above upper bound; widen the bracket")
    for _ in range(160):
        mid = 0.5 * (lo + hi)
        f_mid = model_price(F, K, T, r, mid, option_type, model) - target_price
        if abs(f_mid) < 1e-9:
            return mid
        if f_lo * f_mid <= 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return 0.5 * (lo + hi)


def numerical_greeks(F: float, K: float, T: float, r: float, sigma: float,
                     option_type: str = "call", model: str = "baw") -> Dict[str, float]:
    """Central-difference Greeks from the SAME model used for pricing.

    delta, gamma : w.r.t. futures price F
    vega         : per 1.00 change in sigma (divide by 100 for 1 vol point)
    theta        : one calendar day of decay (negative for long options)
    """
    price = lambda f, s, t: model_price(f, K, t, r, s, option_type, model)
    h = max(F * 1e-4, 1e-4)
    eps = 1e-4
    dt = 1.0 / _DAYS_PER_YEAR
    v0 = price(F, sigma, T)
    v_up, v_dn = price(F + h, sigma, T), price(F - h, sigma, T)
    s_up = price(F, sigma + eps, T)
    s_dn = price(F, max(sigma - eps, 1e-6), T)
    t_dn = price(F, sigma, max(T - dt, 0.0))
    return {
        "price": v0,
        "delta": (v_up - v_dn) / (2.0 * h),
        "gamma": (v_up - 2.0 * v0 + v_dn) / (h * h),
        "vega": (s_up - s_dn) / (2.0 * eps),
        "theta": t_dn - v0,
    }
