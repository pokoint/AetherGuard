"""Official SteamDT Open API client (https://open.steamdt.com)."""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

BASE_URL = "https://open.steamdt.com"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
SINGLE_MIN_INTERVAL = 1.1
_SINGLE_WINDOW_LIMIT = 55
KLINE_MIN_INTERVAL = 0.6
_KLINE_WINDOW_LIMIT = 100
BATCH_MIN_INTERVAL = 62.0
_BACKOFF_SECONDS = 60.0
CACHE_TTL = 180.0
_KLINE_CACHE_TTL = 300.0

_single_lock = threading.Lock()
_kline_lock = threading.Lock()
_batch_lock = threading.Lock()
_last_single_ts = 0.0
_last_kline_ts = 0.0
_last_batch_ts = 0.0
_single_window: deque[float] = deque()
_kline_window: deque[float] = deque()
_backoff_until = 0.0

_cache_lock = threading.Lock()
_price_cache: Dict[str, tuple[float, dict]] = {}
_kline_cache: Dict[tuple, tuple[float, dict]] = {}


def clear_price_cache(names: Optional[set] = None) -> None:
    """Clear SteamDT in-memory price & K-line caches (all or selected hash names)."""
    with _cache_lock:
        if not names:
            _price_cache.clear()
            _kline_cache.clear()
            return
        clean = {str(n or "").strip() for n in names if str(n or "").strip()}
        for n in clean:
            _price_cache.pop(n, None)
        for k in list(_kline_cache.keys()):
            if len(k) > 0 and str(k[0]).strip() in clean:
                _kline_cache.pop(k, None)


class SteamDTOpenError(RuntimeError):
    def __init__(self, msg: str, *, status_code: int = 0, error_code: int = 0) -> None:
        super().__init__(msg)
        self.status_code = status_code
        self.error_code = error_code


def _to_float(val: Any) -> float:
    if val is None or val == "":
        return 0.0
    try:
        f = float(val)
        return f if f > 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def _to_int(val: Any) -> int:
    if val is None or val == "":
        return 0
    try:
        i = int(float(val))
        return i if i >= 0 else 0
    except (TypeError, ValueError):
        return 0


def _normalize_platform_prices(raw_item: Any) -> dict:
    """Support both list-style (`dataList`/`list`) and dict-style (`platforms`) SteamDT Open API responses."""
    out = {
        "buff_sell_price": 0.0,
        "buff_buy_price": 0.0,
        "buff_item_id": 0,
        "steam_sell_price": 0.0,
        "steam_buy_price": 0.0,
        "steam_sell_count": 1,
    }
    if not isinstance(raw_item, dict):
        return out

    entries: List[tuple[str, dict]] = []
    for key in ("dataList", "list", "platformList", "platforms"):
        val = raw_item.get(key)
        if isinstance(val, list):
            for row in val:
                if isinstance(row, dict):
                    plat = str(row.get("platform") or row.get("platformName") or "").strip().lower()
                    entries.append((plat, row))
        elif isinstance(val, dict):
            for plat_key, row in val.items():
                if isinstance(row, dict):
                    entries.append((str(plat_key).strip().lower(), row))

    for plat, row in entries:
        sell_p = _to_float(row.get("sellPrice") or row.get("sell_price") or row.get("price"))
        buy_p = _to_float(row.get("biddingPrice") or row.get("bidingPrice") or row.get("buyPrice") or row.get("buy_price"))
        cnt = _to_int(row.get("sellCount") or row.get("sell_count") or row.get("sellNum"))
        pid = _to_int(row.get("platformItemId") or row.get("itemId") or row.get("goodsId"))
        if plat in ("buff", "buff163", "netease_buff"):
            if sell_p > 0:
                out["buff_sell_price"] = sell_p
            if buy_p > 0:
                out["buff_buy_price"] = buy_p
            if pid > 0:
                out["buff_item_id"] = pid
        elif plat == "steam":
            if sell_p > 0:
                out["steam_sell_price"] = sell_p
            if buy_p > 0:
                out["steam_buy_price"] = buy_p
            if cnt > 0:
                out["steam_sell_count"] = cnt
    return out


def get_steamdt_rate_status() -> dict:
    """Return SteamDT Open API official rate-limit consumption state."""
    now = time.monotonic()
    with _single_lock:
        while _single_window and (now - _single_window[0]) >= 60.0:
            _single_window.popleft()
        single_used = len(_single_window)
        backoff_rem = max(0.0, _backoff_until - now)
    with _kline_lock:
        while _kline_window and (now - _kline_window[0]) >= 60.0:
            _kline_window.popleft()
        kline_used = len(_kline_window)
    with _batch_lock:
        batch_cd = max(0.0, BATCH_MIN_INTERVAL - (now - _last_batch_ts)) if _last_batch_ts > 0 else 0.0
    return {
        "single_used_60s": single_used,
        "single_limit_per_min": 60,
        "kline_used_60s": kline_used,
        "kline_limit_per_min": 120,
        "batch_cooldown_seconds": round(batch_cd, 1),
        "batch_limit_per_min": 1,
        "backoff_seconds": round(backoff_rem, 1),
        "can_call_single": backoff_rem <= 0.0 and single_used < _SINGLE_WINDOW_LIMIT,
        "can_call_kline": backoff_rem <= 0.0 and kline_used < _KLINE_WINDOW_LIMIT,
        "can_call_batch": backoff_rem <= 0.0 and batch_cd <= 0.0,
        "rule": "官方限流: single 60次/分 · batch 1次/分(≤100件) · kline 120次/分 · base 1次/天",
    }


class SteamDTOpenClient:
    """Client for official SteamDT Open Platform (https://open.steamdt.com)."""

    def __init__(self, api_key: str = "", *, timeout: float = 15.0, use_proxy: bool = False) -> None:
        self.api_key = (api_key or "").strip()
        self.timeout = float(timeout or 15.0)
        self.use_proxy = bool(use_proxy)

    def _proxies(self) -> Optional[dict]:
        if not self.use_proxy:
            return None
        try:
            from utils.proxy_manager import get_proxy_manager
            return get_proxy_manager().get_proxies_for_request()
        except Exception:
            return None

    def _throttle_single(self) -> None:
        global _last_single_ts
        with _single_lock:
            now = time.monotonic()
            if _backoff_until > now:
                rem = _backoff_until - now
                raise SteamDTOpenError(
                    f"SteamDT 限流冷却中，剩余 {rem:.1f}s（single 限 60次/分）",
                    status_code=429,
                    error_code=429,
                )
            while _single_window and (now - _single_window[0]) >= 60.0:
                _single_window.popleft()
            wait = SINGLE_MIN_INTERVAL - (now - _last_single_ts)
            if len(_single_window) >= _SINGLE_WINDOW_LIMIT:
                win_wait = 60.05 - (now - _single_window[0])
                if win_wait > wait:
                    wait = win_wait
            if wait > 0:
                time.sleep(wait)
            ts = time.monotonic()
            _last_single_ts = ts
            while _single_window and (ts - _single_window[0]) >= 60.0:
                _single_window.popleft()
            _single_window.append(ts)

    def _throttle_kline(self) -> None:
        global _last_kline_ts
        with _kline_lock:
            now = time.monotonic()
            if _backoff_until > now:
                rem = _backoff_until - now
                raise SteamDTOpenError(
                    f"SteamDT 限流冷却中，剩余 {rem:.1f}s（kline 限 120次/分）",
                    status_code=429,
                    error_code=429,
                )
            while _kline_window and (now - _kline_window[0]) >= 60.0:
                _kline_window.popleft()
            wait = KLINE_MIN_INTERVAL - (now - _last_kline_ts)
            if len(_kline_window) >= _KLINE_WINDOW_LIMIT:
                win_wait = 60.05 - (now - _kline_window[0])
                if win_wait > wait:
                    wait = win_wait
            if wait > 0:
                time.sleep(wait)
            ts = time.monotonic()
            _last_kline_ts = ts
            while _kline_window and (ts - _kline_window[0]) >= 60.0:
                _kline_window.popleft()
            _kline_window.append(ts)

    def _request(self, method: str, path: str, *, payload: Optional[dict] = None) -> dict:
        global _backoff_until
        if not self.api_key:
            raise SteamDTOpenError(
                "未填写 SteamDT 官方 ApiKey（请在 https://www.steamdt.com 登录后进入个人中心 → API 管理免费申请）",
                status_code=401,
                error_code=4002,
            )
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": DEFAULT_UA,
        }
        url = f"{BASE_URL}{path}"
        if "/kline" in path:
            self._throttle_kline()
        elif "/price/batch" not in path:
            self._throttle_single()
        try:
            if method.upper() == "GET":
                resp = requests.get(url, headers=headers, proxies=self._proxies(), timeout=self.timeout)
            else:
                resp = requests.post(
                    url,
                    headers=headers,
                    data=json.dumps(payload or {}, ensure_ascii=False),
                    proxies=self._proxies(),
                    timeout=self.timeout,
                )
        except requests.RequestException as exc:
            raise SteamDTOpenError(f"SteamDT 官方 API 网络失败: {type(exc).__name__}: {exc}") from exc

        if resp.status_code == 429:
            with _single_lock:
                _backoff_until = time.monotonic() + _BACKOFF_SECONDS
            raise SteamDTOpenError("SteamDT 官方 API HTTP 429 限流（single ≤ 60次/分，batch ≤ 1次/分）", status_code=429, error_code=429)

        try:
            body = resp.json()
        except ValueError as exc:
            raise SteamDTOpenError(
                f"SteamDT 官方 API 返回非 JSON (HTTP {resp.status_code})",
                status_code=resp.status_code,
            ) from exc

        if not isinstance(body, dict):
            raise SteamDTOpenError("SteamDT 官方 API 响应格式异常", status_code=resp.status_code)

        if not body.get("success"):
            err_code = _to_int(body.get("errorCode") or body.get("code"))
            err_msg = str(body.get("errorMsg") or body.get("message") or body.get("msg") or "未知错误")
            if err_code == 429 or "频繁" in err_msg or "limit" in err_msg.lower():
                with _single_lock:
                    _backoff_until = time.monotonic() + _BACKOFF_SECONDS
            if err_code in (4002, 2007):
                err_msg = f"SteamDT ApiKey 无效或未开通 ({err_code}): {err_msg}"
            raise SteamDTOpenError(err_msg, status_code=resp.status_code, error_code=err_code)
        return body

    def test_connection(self) -> dict:
        sample_name = "AK-47 | Redline (Field-Tested)"
        try:
            body = self._request("GET", f"/open/cs2/v1/price/single?marketHashName={quote(sample_name, safe='')}")
            data = body.get("data")
            first = data[0] if isinstance(data, list) and data else data
            norm = _normalize_platform_prices(first if isinstance(first, dict) else {"dataList": data} if isinstance(data, list) else {})
            sp = norm.get("steam_sell_price") or 0.0
            bp = norm.get("buff_sell_price") or 0.0
            return {
                "ok": True,
                "message": f"SteamDT 官方 ApiKey 验证通过（测试样例 AK-47 红线 · BUFF ¥{bp:.2f} / Steam ¥{sp:.2f}）",
                "sample": norm,
                "rate_status": get_steamdt_rate_status(),
            }
        except SteamDTOpenError as exc:
            return {"ok": False, "message": str(exc), "sample": None}
        except Exception as exc:
            return {"ok": False, "message": f"{type(exc).__name__}: {exc}", "sample": None}

    def get_single_price(self, market_hash_name: str, *, force: bool = False) -> Optional[dict]:
        name = (market_hash_name or "").strip()
        if not name or not self.api_key:
            return None
        now = time.monotonic()
        if not force:
            with _cache_lock:
                cached = _price_cache.get(name)
                if cached and (now - cached[0]) < CACHE_TTL:
                    return dict(cached[1])
        body = self._request("GET", f"/open/cs2/v1/price/single?marketHashName={quote(name, safe='')}")
        data = body.get("data")
        raw_obj = (
            {"dataList": data} if isinstance(data, list)
            else (data if isinstance(data, dict) else {})
        )
        norm = _normalize_platform_prices(raw_obj)
        with _cache_lock:
            _price_cache[name] = (time.monotonic(), dict(norm))
        return norm

    def get_batch_prices(self, names: List[str], *, force: bool = False) -> Dict[str, dict]:
        global _last_batch_ts
        clean = [str(n).strip() for n in (names or []) if str(n).strip()]
        if not clean or not self.api_key:
            return {}
        now = time.monotonic()
        out: Dict[str, dict] = {}
        missing: List[str] = []
        if force:
            missing = list(dict.fromkeys(clean))
        else:
            with _cache_lock:
                for n in clean:
                    entry = _price_cache.get(n)
                    if entry and (now - entry[0]) < CACHE_TTL:
                        out[n] = dict(entry[1])
                    else:
                        missing.append(n)
        if not missing:
            return out

        with _batch_lock:
            now_b = time.monotonic()
            if not force and _backoff_until > now_b:
                return out
            if not force and _last_batch_ts > 0 and (now_b - _last_batch_ts) < BATCH_MIN_INTERVAL:
                return out
            _last_batch_ts = now_b

        batch = missing[:100]
        body = self._request(
            "POST",
            "/open/cs2/v1/price/batch",
            payload={"marketHashNames": batch},
        )
        data = body.get("data")
        if isinstance(data, list):
            for rec in data:
                if not isinstance(rec, dict):
                    continue
                mhn = str(rec.get("marketHashName") or rec.get("market_hash_name") or "").strip()
                if not mhn:
                    continue
                norm = _normalize_platform_prices(rec)
                out[mhn] = norm
                with _cache_lock:
                    _price_cache[mhn] = (time.monotonic(), dict(norm))
        return out

    def get_avg_price(self, market_hash_name: str) -> Optional[dict]:
        name = (market_hash_name or "").strip()
        if not name or not self.api_key:
            return None
        body = self._request("GET", f"/open/cs2/v1/price/avg?marketHashName={quote(name, safe='')}")
        data = body.get("data")
        return data if isinstance(data, dict) else None

    def get_kline_as_steam_format(self, market_hash_name: str, days: int = 30) -> Optional[dict]:
        """Fetch CNY daily K-line via SteamDT Open API (/open/cs2/item/v1/kline, 120 req/min)."""
        from datetime import datetime, timedelta, timezone
        name = (market_hash_name or "").strip()
        if not name or not self.api_key:
            return None
        d_count = max(7, min(365, int(days or 30)))
        cache_key = (name, d_count)
        now = time.monotonic()
        with _cache_lock:
            cached = _kline_cache.get(cache_key)
            if cached and (now - cached[0]) < _KLINE_CACHE_TTL:
                return dict(cached[1])

        body = self._request(
            "POST",
            "/open/cs2/item/v1/kline",
            payload={"marketHashName": name, "type": 2, "platform": "STEAM"},
        )
        raw_bars = body.get("data")
        if not isinstance(raw_bars, list):
            return None
        cutoff = datetime.now(timezone.utc) - timedelta(days=d_count + 1)
        rows: List[list] = []
        for bar in raw_bars:
            if not isinstance(bar, (list, tuple)) or len(bar) < 3:
                continue
            try:
                ts_num = float(bar[0])
                if ts_num > 1e12:
                    ts_num /= 1000.0
                dt = datetime.fromtimestamp(ts_num, tz=timezone.utc)
                if dt < cutoff:
                    continue
                close_p = float(bar[2]) if float(bar[2]) > 0 else float(bar[1])
                if close_p <= 0:
                    continue
                stamp = dt.strftime("%b %d %Y %H: +0")
                rows.append([stamp, round(close_p, 4), "10"])
            except (TypeError, ValueError, OSError, OverflowError):
                continue
        if len(rows) < 5:
            return None
        res = {
            "history": rows,
            "currency": "CNY",
            "source": "steamdt_kline",
            "is_aggregated": True,
        }
        with _cache_lock:
            _kline_cache[cache_key] = (time.monotonic(), dict(res))
        return res
