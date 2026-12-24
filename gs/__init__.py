"""Gamma scalping research kit for American options on Chinese commodity futures."""

from .pricing import (OptionSpec, baw_price, black76_greeks, black76_price,
                      crr_price, implied_vol, model_price, numerical_greeks)
from .engine import EngineConfig, Leg, ScalpEngine, gamma_edge_per_day

__version__ = "0.1.0"
