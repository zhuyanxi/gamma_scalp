"""Thin REST adapter for the Hithink (Tonghuashun) Financial Data Service.

Contract source: Financial-API/docs/api/README.md
  Base URL      https://fuyao.aicubes.cn
  Method        GET for all public endpoints
  Auth          X-api-key: <API_KEY>  (env HITHINK_FINANCE_API_KEY)
  Success       HTTP 200 AND response envelope code == 0
  Envelope      {code, message, request_id, data}
  Timezone      Asia/Shanghai; unix timestamps in milliseconds

No credentials are ever written to disk, logs or returned values.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

__all__ = ["HithinkClient", "HithinkAPIError", "RateLimited"]

BASE_URL = "https://fuyao.aicubes.cn"
KEY_ENV = "HITHINK_FINANCE_API_KEY"


class HithinkAPIError(RuntimeError):
    def __init__(self, code: int, message: str, request_id: str = ""):
        super().__init__(f"code={code} message={message} request_id={request_id}")
        self.code, self.message, self.request_id = code, message, request_id


class RateLimited(HithinkAPIError):
    pass


class HithinkClient:
    """Minimal GET client with bounded retry and rate-limit backoff."""

    def __init__(self, api_key: Optional[str] = None, base_url: str = BASE_URL,
                 timeout: float = 20.0, max_retries: int = 3):
        self._key = api_key or os.environ.get(KEY_ENV, "")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        if not self._key:
            raise RuntimeError(
                f"{KEY_ENV} is not set. Create a key at https://fuyao.aicubes.cn/admin/ "
                "and export it before calling the API."
            )

    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        """Return response.data, or raise a typed error. Never returns a fake value."""
        query = urllib.parse.urlencode(
            {k: v for k, v in (params or {}).items() if v is not None}, doseq=True
        )
        url = self.base_url + path + (("?" + query) if query else "")
        req = urllib.request.Request(url, headers={"X-api-key": self._key}, method="GET")
        backoff = 1.0
        for attempt in range(self.max_retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                return self._unwrap(payload)
            except RateLimited:
                raise
            except HithinkAPIError as exc:
                # 5xxx: upstream/server errors are worth a bounded retry.
                if exc.code in (5001, 5002, 5003) and attempt < self.max_retries:
                    time.sleep(backoff)
                    backoff *= 2.0
                    continue
                raise
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                if exc.code == 429:
                    # code=4001: read `message` to distinguish second vs daily limits.
                    msg = ""
                    try:
                        msg = json.loads(body).get("message", "")
                    except (ValueError, AttributeError):
                        pass
                    if "daily_limited" in msg:
                        raise RateLimited(4001, "daily_limited: quota exhausted, retry tomorrow")
                    if attempt < self.max_retries:
                        time.sleep(backoff)
                        backoff *= 2.0
                        continue
                    raise RateLimited(4001, "rate_limited: retries exhausted")
                raise HithinkAPIError(exc.code, f"HTTP {exc.code}: {body[:200]}")
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                if attempt < self.max_retries:
                    time.sleep(backoff)
                    backoff *= 2.0
                    continue
                raise HithinkAPIError(-1, f"transport error: {type(exc).__name__}")
        raise HithinkAPIError(-1, "unreachable retry state")

    @staticmethod
    def _unwrap(payload: Dict[str, Any]) -> Any:
        code = payload.get("code")
        msg = payload.get("message", "")
        rid = payload.get("request_id", "")
        if code != 0:
            if code == 4001:
                raise RateLimited(4001, msg, rid)
            raise HithinkAPIError(code, msg, rid)
        return payload.get("data")

    # -- meta -----------------------------------------------------------------
    def search_tickers(self, q: str, exchange: Optional[str] = None,
                       asset_type: Optional[str] = None, limit: int = 10) -> Any:
        return self.get("/api/meta/tickers/search",
                        {"q": q, "exchange": exchange, "asset_type": asset_type,
                         "limit": limit})

    # -- options --------------------------------------------------------------
    def option_varieties(self) -> Any:
        return self.get("/api/options/varieties/list")

    def option_contracts(self, limit: int = 1000, offset: int = 0) -> Any:
        return self.get("/api/options/contracts/list", {"limit": limit, "offset": offset})

    def option_detail(self, thscode: str) -> Any:
        return self.get("/api/options/contracts/detail", {"thscode": thscode})

    def option_daily(self, thscode: str, start_ms: Optional[int] = None,
                     end_ms: Optional[int] = None) -> Any:
        # Outside the AI client, time_period is fixed to day_1 by contract.
        return self.get("/api/options/prices/daily",
                        {"thscode": thscode, "start": start_ms, "end": end_ms})

    def option_intraday(self, thscode: str, session: str = "intraday",
                        trade_date: str = "0") -> Any:
        # Outside the AI client, trade_date must be 0 (current trading day only).
        return self.get("/api/options/prices/intraday",
                        {"thscode": thscode, "session": session, "trade_date": trade_date})

    def option_session_timeline(self, thscode: str) -> Any:
        return self.get("/api/options/calendar/session-timeline", {"thscode": thscode})

    # -- futures --------------------------------------------------------------
    def futures_varieties(self) -> Any:
        return self.get("/api/futures/varieties/list")

    def futures_contracts(self, **kwargs: Any) -> Any:
        return self.get("/api/futures/contracts/list", kwargs)

    def futures_detail(self, thscode: str) -> Any:
        return self.get("/api/futures/contracts/detail", {"thscode": thscode})

    def futures_daily(self, thscode: str, start_ms: Optional[int] = None,
                      end_ms: Optional[int] = None) -> Any:
        return self.get("/api/futures/prices/daily",
                        {"thscode": thscode, "start": start_ms, "end": end_ms})

    def futures_intraday(self, thscode: str, session: str = "intraday",
                         trade_date: str = "0") -> Any:
        return self.get("/api/futures/prices/intraday",
                        {"thscode": thscode, "session": session, "trade_date": trade_date})

    def futures_trading_schedule(self, thscode: str, start_date: str,
                                 end_date: str) -> Any:
        return self.get("/api/futures/calendar/trading-schedule",
                        {"thscode": thscode, "start_date": start_date,
                         "end_date": end_date})

    def futures_positions_variety_daily(self, **kwargs: Any) -> Any:
        return self.get("/api/futures/positions/variety-daily", kwargs)

    def futures_basis_historical(self, **kwargs: Any) -> Any:
        return self.get("/api/futures/basis/historical", kwargs)

    def warehouse_receipts_historical(self, **kwargs: Any) -> Any:
        return self.get("/api/futures/warehouse-receipts/historical", kwargs)
