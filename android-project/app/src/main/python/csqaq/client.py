"""HTTP client and parsers for CSQAQ (https://api.csqaq.com/api/v1)."""
from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import requests
import urllib3

from app.paths import get_config_dir
from steamdt.models import SteamDTRow
from utils.money import evaluate_arbitrage_suitability, normalize_steam_price_to_cny

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

BASE_URL = "https://api.csqaq.com/api/v1"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MIN_REQUEST_INTERVAL = 1.35
_MAX_REQUESTS_PER_MINUTE = 45
BIND_IP_COOLDOWN = 31.0
_GLOBAL_BACKOFF_SECONDS = 15.0
STEAM_FEE_FACTOR = 1.15

_rate_lock = threading.Lock()
_last_request_ts = 0.0
_req_window: deque[float] = deque()
_global_backoff_until = 0.0

_bind_lock = threading.Lock()
_ip_bound_tokens: set[str] = set()
_last_bind_ts: Dict[str, float] = {}
_bound_ip_by_token: Dict[str, str] = {}

_good_id_lock = threading.Lock()
_good_id_map: Dict[str, int] = {}
_good_id_loaded = False

_price_cache_lock = threading.Lock()
_price_cache: Dict[str, tuple[float, dict]] = {}
_PRICE_CACHE_TTL = 180.0


def clear_price_cache(names: Optional[set] = None) -> None:
    """Clear CSQAQ in-memory price cache (all or selected hash names)."""
    with _price_cache_lock:
        if not names:
            _price_cache.clear()
            return
        for n in names:
            key = str(n or "").strip()
            if key:
                _price_cache.pop(key, None)


def _good_id_file() -> Path:
    return get_config_dir() / "csqaq_good_ids.json"


def _load_good_id_map() -> None:
    global _good_id_loaded
    if _good_id_loaded:
        return
    with _good_id_lock:
        if _good_id_loaded:
            return
        _good_id_loaded = True
        fp = _good_id_file()
        if fp.exists():
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for k, v in data.items():
                        try:
                            if int(v) > 0:
                                _good_id_map[str(k)] = int(v)
                        except (TypeError, ValueError):
                            pass
            except Exception:
                pass


def _save_good_id_entries(entries: Dict[str, int]) -> None:
    if not entries:
        return
    _load_good_id_map()
    changed = False
    with _good_id_lock:
        for k, v in entries.items():
            if k and v > 0 and _good_id_map.get(k) != v:
                _good_id_map[k] = v
                changed = True
        if changed:
            try:
                fp = _good_id_file()
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(json.dumps(_good_id_map, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass


def convert_chart_to_steam_history(chart_data: dict) -> List[list]:
    """Convert CSQAQ `/info/chart` arrays into Steam `pricehistory` rows."""
    if not isinstance(chart_data, dict):
        return []
    timestamps = chart_data.get("timestamp") or []
    prices = chart_data.get("main_data") or []
    volumes = chart_data.get("num_data") or []
    rows: List[list] = []
    for idx, ts in enumerate(timestamps):
        if idx >= len(prices):
            break
        try:
            ts_num = float(ts)
            if ts_num > 1e12:
                ts_num /= 1000.0
            dt = datetime.fromtimestamp(ts_num, tz=timezone.utc)
            stamp = dt.strftime("%b %d %Y %H: +0")
            price = float(prices[idx])
            if price <= 0:
                continue
            vol = int(volumes[idx]) if idx < len(volumes) and volumes[idx] is not None else 1
            rows.append([stamp, round(price, 4), str(max(1, vol))])
        except (TypeError, ValueError, OSError, OverflowError):
            continue
    return rows


def _pick_float(item: dict, *keys: str) -> float:
    for k in keys:
        v = item.get(k)
        if v is not None and v != "":
            try:
                f = float(v)
                if f > 0:
                    return f
            except (TypeError, ValueError):
                pass
    return 0.0


def _pick_int(item: dict, *keys: str) -> int:
    for k in keys:
        v = item.get(k)
        if v is not None and v != "":
            try:
                i = int(float(v))
                if i >= 0:
                    return i
            except (TypeError, ValueError):
                pass
    return 0


class CsqaqError(RuntimeError):
    def __init__(self, msg: str, status_code: int = 0, code: int = 0):
        super().__init__(msg)
        self.status_code = status_code
        self.code = code


def get_csqaq_rate_status(api_token: str = "") -> dict:
    """Return current CSQAQ rate-limit & IP-whitelist bind state for diagnostics/UI."""
    now = time.monotonic()
    tok = (api_token or "").strip()
    with _rate_lock:
        while _req_window and (now - _req_window[0]) >= 60.0:
            _req_window.popleft()
        used_60s = len(_req_window)
        backoff_rem = max(0.0, _global_backoff_until - now)
    with _bind_lock:
        bound_ip = _bound_ip_by_token.get(tok, "") if tok else ""
        if not bound_ip and _bound_ip_by_token:
            bound_ip = next(reversed(list(_bound_ip_by_token.values())), "")
        last_b = _last_bind_ts.get(tok, 0.0) if tok else 0.0
        bind_cd = max(0.0, BIND_IP_COOLDOWN - (now - last_b)) if last_b > 0 else 0.0
    return {
        "bound_ip": bound_ip,
        "bind_cooldown_seconds": round(bind_cd, 1),
        "requests_last_minute": used_60s,
        "limit_per_second": 1,
        "bind_limit_seconds": 30,
        "backoff_seconds": round(backoff_rem, 1),
        "can_request": backoff_rem <= 0.0 and used_60s < _MAX_REQUESTS_PER_MINUTE,
        "rule": "官方限流 1次/秒（不限总次数）；绑定IP 30秒/次",
    }


def _extract_csqaq_msg(body: dict) -> tuple[str, str]:
    raw_msg = str(body.get("msg") or body.get("message") or "").strip()
    raw_data = body.get("data")
    data_str = raw_data.strip() if isinstance(raw_data, str) else ""
    if data_str and raw_msg.lower() in ("", "success", "ok"):
        real_msg = data_str
    elif raw_msg and data_str and data_str not in raw_msg:
        real_msg = f"{raw_msg}: {data_str}"
    else:
        real_msg = raw_msg or data_str or "unknown"
    return real_msg, data_str


class CsqaqClient:
    """Thread-safe, rate-limited client for CSQAQ Open API."""

    def __init__(
        self,
        api_token: str = "",
        *,
        auto_bind_ip: bool = True,
        timeout: float = 15.0,
        use_proxy: bool = False,
    ) -> None:
        self.api_token = (api_token or "").strip()
        self.auto_bind_ip = bool(auto_bind_ip)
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

    def _throttle(self) -> None:
        global _last_request_ts
        with _rate_lock:
            now = time.monotonic()
            if _global_backoff_until > now:
                rem = _global_backoff_until - now
                raise CsqaqError(
                    f"CSQAQ 限流冷却中，剩余 {rem:.1f}s（官方限流 1次/秒）",
                    status_code=429,
                    code=429,
                )
            while _req_window and (now - _req_window[0]) >= 60.0:
                _req_window.popleft()
            wait = MIN_REQUEST_INTERVAL - (now - _last_request_ts)
            if len(_req_window) >= _MAX_REQUESTS_PER_MINUTE:
                win_wait = 60.05 - (now - _req_window[0])
                if win_wait > wait:
                    wait = win_wait
            if wait > 0:
                time.sleep(wait)
            ts = time.monotonic()
            _last_request_ts = ts
            while _req_window and (ts - _req_window[0]) >= 60.0:
                _req_window.popleft()
            _req_window.append(ts)

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: Optional[dict] = None,
        require_token: bool = True,
        allow_ip_bind_retry: bool = True,
        allow_429_retry: bool = True,
    ) -> dict:
        global _global_backoff_until, _last_request_ts
        if require_token and not self.api_token:
            raise CsqaqError("未配置 CSQAQ ApiToken", status_code=401, code=401)
        if (
            require_token
            and path != "/sys/bind_local_ip"
            and self.auto_bind_ip
            and self.api_token not in _ip_bound_tokens
        ):
            self._try_bind_ip_silent()

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": DEFAULT_UA,
        }
        if self.api_token:
            headers["ApiToken"] = self.api_token

        url = f"{BASE_URL}{path}"
        self._throttle()
        try:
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
                raise CsqaqError(f"CSQAQ 网络请求失败: {type(exc).__name__}: {exc}") from exc
        finally:
            with _rate_lock:
                _last_request_ts = time.monotonic()

        if resp.status_code == 429:
            if allow_429_retry:
                time.sleep(2.0)
                return self._request(
                    method,
                    path,
                    payload=payload,
                    require_token=require_token,
                    allow_ip_bind_retry=allow_ip_bind_retry,
                    allow_429_retry=False,
                )
            with _rate_lock:
                _global_backoff_until = time.monotonic() + _GLOBAL_BACKOFF_SECONDS
            raise CsqaqError("CSQAQ 接口 HTTP 429 限流（请保持单 IP ≤ 1次/秒）", status_code=429, code=429)

        try:
            body = resp.json()
        except ValueError as exc:
            raise CsqaqError(f"CSQAQ 返回非 JSON (HTTP {resp.status_code})", status_code=resp.status_code) from exc

        if not isinstance(body, dict):
            raise CsqaqError("CSQAQ 返回格式异常", status_code=resp.status_code)

        code = int(body.get("code") or resp.status_code or 0)
        real_msg, data_str = _extract_csqaq_msg(body)
        if (
            code in (400, 401, 403)
            and require_token
            and path != "/sys/bind_local_ip"
            and self.auto_bind_ip
            and allow_ip_bind_retry
        ):
            low = f"{real_msg} {data_str}".lower()
            if "ip" in low or "白名单" in real_msg or "whitelist" in low or "绑定" in real_msg:
                with _bind_lock:
                    _ip_bound_tokens.discard(self.api_token)
                bound = self.bind_local_ip(force=True)
                if bound.get("ok"):
                    return self._request(
                        method, path, payload=payload,
                        require_token=require_token, allow_ip_bind_retry=False,
                        allow_429_retry=allow_429_retry,
                    )
        if code == 429:
            if allow_429_retry:
                time.sleep(2.0)
                return self._request(
                    method,
                    path,
                    payload=payload,
                    require_token=require_token,
                    allow_ip_bind_retry=allow_ip_bind_retry,
                    allow_429_retry=False,
                )
            with _rate_lock:
                _global_backoff_until = time.monotonic() + _GLOBAL_BACKOFF_SECONDS
            raise CsqaqError(f"CSQAQ 限流: {real_msg}", status_code=429, code=429)
        if code != 200:
            raise CsqaqError(f"CSQAQ 接口返回错误 ({code}): {real_msg}", status_code=resp.status_code, code=code)
        return body

    def _try_bind_ip_silent(self) -> None:
        if not self.api_token:
            return
        try:
            self.bind_local_ip(force=False)
        except Exception:
            pass

    def bind_local_ip(self, *, force: bool = False) -> dict:
        if not self.api_token:
            return {"ok": False, "error": "缺少 CSQAQ ApiToken", "bound_ip": ""}
        with _bind_lock:
            now = time.monotonic()
            last_ts = _last_bind_ts.get(self.api_token, 0.0)
            cached_ip = _bound_ip_by_token.get(self.api_token, "")
            if not force and last_ts > 0 and (now - last_ts) < BIND_IP_COOLDOWN and self.api_token in _ip_bound_tokens:
                rem = BIND_IP_COOLDOWN - (now - last_ts)
                return {
                    "ok": True,
                    "already_bound": True,
                    "bound_ip": cached_ip,
                    "cooldown_remaining": round(rem, 1),
                    "message": f"IP 白名单已绑定({cached_ip or '已记录'})，30秒内无需重复绑定（剩余 {int(rem)}s）",
                }

        global _last_request_ts
        url = f"{BASE_URL}/sys/bind_local_ip"
        headers = {
            "ApiToken": self.api_token,
            "Accept": "application/json",
            "User-Agent": DEFAULT_UA,
        }
        try:
            self._throttle()
            try:
                resp = requests.post(url, headers=headers, proxies=self._proxies(), timeout=self.timeout)
            finally:
                with _rate_lock:
                    _last_request_ts = time.monotonic()
        except CsqaqError as exc:
            return {"ok": False, "error": str(exc), "bound_ip": _bound_ip_by_token.get(self.api_token, "")}
        except requests.RequestException as exc:
            return {"ok": False, "error": f"绑定 IP 网络请求失败: {type(exc).__name__}: {exc}", "bound_ip": ""}

        if resp.status_code == 429:
            with _bind_lock:
                _last_bind_ts[self.api_token] = time.monotonic()
                cached_ip = _bound_ip_by_token.get(self.api_token, "")
            return {
                "ok": False,
                "code": 429,
                "bound_ip": cached_ip,
                "cooldown_remaining": BIND_IP_COOLDOWN,
                "error": "CSQAQ 绑IP请求过于频繁（官方限制 30秒/次，HTTP 429），请 30 秒后再试",
            }

        try:
            body = resp.json()
        except ValueError:
            return {"ok": False, "error": f"CSQAQ 绑IP返回非 JSON (HTTP {resp.status_code})", "bound_ip": ""}

        if not isinstance(body, dict):
            return {"ok": False, "error": "CSQAQ 绑IP响应格式异常", "bound_ip": ""}

        code = int(body.get("code") or resp.status_code or 0)
        real_msg, data_str = _extract_csqaq_msg(body)
        ip_match = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", f"{data_str} {real_msg}")
        bound_ip = ip_match.group(1) if ip_match else ""

        if code == 200:
            with _bind_lock:
                _ip_bound_tokens.add(self.api_token)
                _last_bind_ts[self.api_token] = time.monotonic()
                if bound_ip:
                    _bound_ip_by_token[self.api_token] = bound_ip
                else:
                    bound_ip = _bound_ip_by_token.get(self.api_token, "")
            return {
                "ok": True,
                "bound_ip": bound_ip,
                "cooldown_remaining": BIND_IP_COOLDOWN,
                "message": real_msg or "绑定IP更新成功",
                "data": body.get("data"),
            }

        if code == 429 or "30s" in real_msg or "频繁" in real_msg:
            with _bind_lock:
                _last_bind_ts[self.api_token] = time.monotonic()
                cached_ip = _bound_ip_by_token.get(self.api_token, "")
            return {
                "ok": False,
                "code": 429,
                "bound_ip": cached_ip,
                "cooldown_remaining": BIND_IP_COOLDOWN,
                "error": f"CSQAQ 绑IP冷却中（官方限制 30秒/次）：{real_msg}",
            }

        return {"ok": False, "code": code, "bound_ip": "", "error": f"绑定 IP 失败 ({code}): {real_msg}"}

    def test_connection(self) -> dict:
        public_ok = False
        token_ok = False
        ip_bound = False
        bound_ip = ""
        cooldown_remaining = 0.0
        msg_parts: List[str] = []
        try:
            pub = self._request("GET", "/current_data", require_token=False, allow_ip_bind_retry=False)
            public_ok = pub.get("code") == 200
            msg_parts.append("公共行情连通正常")
        except Exception as exc:
            msg_parts.append(f"公共接口失败: {exc}")

        if not self.api_token:
            return {
                "ok": public_ok,
                "public_ok": public_ok,
                "token_ok": False,
                "ip_bound": False,
                "bound_ip": "",
                "cooldown_remaining": 0.0,
                "rate_status": get_csqaq_rate_status(""),
                "message": " · ".join(msg_parts) + "（未填写 ApiToken，请前往 csqaq.com 个人中心免费获取）",
            }

        if self.auto_bind_ip:
            b = self.bind_local_ip(force=False)
            ip_bound = bool(b.get("ok"))
            bound_ip = str(b.get("bound_ip") or "")
            cooldown_remaining = float(b.get("cooldown_remaining") or 0.0)
            if ip_bound:
                msg_parts.append(f"IP白名单已绑定({bound_ip})" if bound_ip else str(b.get("message") or "IP白名单绑定成功"))
            else:
                msg_parts.append(f"IP绑定提示: {b.get('error')}")

        try:
            try:
                r = self._request(
                    "POST",
                    "/info/exchange_detail",
                    payload={
                        "page_index": 1,
                        "res": 0,
                        "platforms": "BUFF",
                        "sort_by": 0,
                        "min_price": 1,
                        "max_price": 5000,
                        "turnover": 10,
                    },
                    require_token=True,
                )
            except CsqaqError as inner_exc:
                if inner_exc.code in (401, 403, 429):
                    raise
                r = self._request(
                    "POST",
                    "/info/get_rank_list",
                    payload={"page_index": 1, "page_size": 1, "filter": {"排序": ["挂刀套现_Steam售价挂刀"]}},
                    require_token=True,
                )
            token_ok = r.get("code") == 200
            msg_parts.append("ApiToken 验证通过")
        except Exception as exc:
            msg_parts.append(f"Token 验证失败: {exc}")

        return {
            "ok": public_ok and token_ok,
            "public_ok": public_ok,
            "token_ok": token_ok,
            "ip_bound": ip_bound,
            "bound_ip": bound_ip,
            "cooldown_remaining": cooldown_remaining,
            "rate_status": get_csqaq_rate_status(self.api_token),
            "message": " · ".join(msg_parts),
        }

    def fetch_deal_rows(self, params: Optional[dict] = None, *, buff_link_map: Optional[Dict[str, str]] = None) -> List[SteamDTRow]:
        p = params or {}
        min_price = float(p.get("min_price", 2) or 2)
        max_price = float(p.get("max_price", 5000) or 5000)
        page_index = int(p.get("page_num", 1) or 1)
        page_size = min(100, max(10, int(p.get("page_size", 50) or 50)))
        sort_by = (p.get("sort_by") or "sell").strip()

        def _extract_items(resp_body: dict) -> List[dict]:
            raw_d = resp_body.get("data")
            if isinstance(raw_d, list):
                return raw_d
            if isinstance(raw_d, dict):
                return raw_d.get("data") or raw_d.get("list") or []
            return []

        items: List[dict] = []
        # 1) Try dedicated CSQAQ hanging-knife endpoint (/info/exchange_detail) first
        try:
            ex_body = self._request(
                "POST",
                "/info/exchange_detail",
                payload={
                    "page_index": page_index,
                    "res": 0,
                    "platforms": "BUFF",
                    "sort_by": 0 if sort_by == "sell" else 1,
                    "min_price": min_price,
                    "max_price": max_price,
                    "turnover": int(p.get("min_volume") or 10),
                },
            )
            cand = _extract_items(ex_body)
            if cand and any(isinstance(x, dict) and (x.get("market_hash_name") or x.get("marketHashName")) for x in cand):
                items = cand
        except CsqaqError as exc:
            if exc.code == 429:
                raise
            items = []

        # 2) Fallback to multi-dimensional rank list (/info/get_rank_list)
        if not items:
            rank_sort = (
                "挂刀套现_Steam售价挂刀"
                if sort_by == "sell"
                else "挂刀套现_Steam求购挂刀"
            )
            try:
                body = self._request(
                    "POST",
                    "/info/get_rank_list",
                    payload={
                        "page_index": page_index,
                        "page_size": page_size,
                        "show_recently_price": False,
                        "filter": {
                            "排序": [rank_sort],
                            "价格最低价": min_price,
                            "价格最高价": max_price,
                        },
                    },
                )
                items = _extract_items(body)
            except CsqaqError as exc:
                if exc.code == 429:
                    raise
                items = []

        # 3) Fallback to paginated catalog (/info/get_good_id / /info/get_page_list)
        if not items:
            try:
                body = self._request(
                    "POST",
                    "/info/get_page_list",
                    payload={
                        "page_index": page_index,
                        "page_size": page_size,
                        "filter": {
                            "价格最低价": min_price,
                            "价格最高价": max_price,
                        },
                    },
                )
                items = _extract_items(body)
            except CsqaqError as exc:
                if exc.code == 429:
                    raise
                items = []

        rows: List[SteamDTRow] = []
        id_updates: Dict[str, int] = {}
        now_ts = time.monotonic()
        for idx, item in enumerate(items, 1):
            if not isinstance(item, dict):
                continue
            mhn = str(item.get("market_hash_name") or item.get("marketHashName") or "").strip()
            if not mhn:
                continue
            gid_csqaq = _pick_int(item, "id", "good_id")
            if gid_csqaq > 0:
                id_updates[mhn] = gid_csqaq

            buff_sell = _pick_float(item, "buff_sell_price", "buff_price", "sell_price", "buffPrice")
            if buff_sell <= 0 or buff_sell < min_price or buff_sell > max_price:
                continue
            declared_curr = str(item.get("steam_currency") or item.get("currency") or "").strip()
            raw_steam_sell = _pick_float(item, "steam_sell_price", "steam_price", "steamPrice")
            raw_steam_buy = _pick_float(item, "steam_buy_price", "steamBuyPrice")

            steam_sell, _ = normalize_steam_price_to_cny(
                raw_steam_sell, buff_price_cny=buff_sell, declared_currency=declared_curr
            )
            steam_buy, _ = normalize_steam_price_to_cny(
                raw_steam_buy, buff_price_cny=buff_sell, declared_currency=declared_curr
            )

            # Recompute exact post-tax ratios uniformly in CNY rather than trusting pre-tax discount fields.
            sell_ratio = 0.0
            net_steam_sell = 0.0
            if steam_sell > 0:
                arb = evaluate_arbitrage_suitability(buff_sell, steam_sell)
                if arb.get("nominal_discount"):
                    sell_ratio = float(arb["nominal_discount"])
                    net_steam_sell = float(arb["exact_net_cny"] or 0.0)
                else:
                    sell_ratio = (buff_sell / steam_sell) * STEAM_FEE_FACTOR
                    net_steam_sell = steam_sell / STEAM_FEE_FACTOR

            buy_ratio = 0.0
            if steam_buy > 0:
                arb_buy = evaluate_arbitrage_suitability(buff_sell, steam_buy)
                buy_ratio = float(arb_buy.get("nominal_discount") or ((buff_sell / steam_buy) * STEAM_FEE_FACTOR))

            buff_id = _pick_int(item, "buff_id", "buff_goods_id", "goods_id")
            platform_url = ""
            if buff_id > 0:
                platform_url = f"https://buff.163.com/goods/{buff_id}"
            elif buff_link_map and mhn in buff_link_map:
                platform_url = buff_link_map[mhn]

            vol = _pick_int(item, "steam_turnover_number", "turnover_number", "buff_sell_num", "sell_num")
            if vol <= 0:
                vol = 200

            with _price_cache_lock:
                _price_cache[mhn] = (
                    now_ts,
                    {
                        "buff_sell_price": buff_sell,
                        "steam_sell_price": steam_sell,
                        "steam_buy_price": steam_buy,
                        "sell_num": _pick_int(item, "steam_sell_num", "buff_sell_num") or 1,
                        "good_id": gid_csqaq,
                    },
                )

            row = SteamDTRow(
                index=str(idx),
                name=mhn,
                volume=str(vol),
                min_price=str(round(buff_sell, 4)),
                sell_ratio=str(round(sell_ratio, 4)) if sell_ratio > 0 else "0",
                buy_ratio=str(round(buy_ratio, 4)) if buy_ratio > 0 else "0",
                safe_buy_ratio=str(round(buy_ratio or sell_ratio, 4)),
                recent_ratio=str(round(sell_ratio, 4)),
                platform=platform_url,
                steam_link=f"https://steamcommunity.com/market/listings/730/{quote(mhn, safe='')}",
                update_time=str(item.get("updated_at") or item.get("update_time") or ""),
                name_cn=str(item.get("name") or mhn),
                steam_price=steam_sell,
                profit_amount=round(net_steam_sell - buff_sell, 2) if net_steam_sell > 0 else 0.0,
            )
            setattr(row, "source", "csqaq")
            if gid_csqaq > 0:
                setattr(row, "csqaq_good_id", gid_csqaq)
            rows.append(row)

        _save_good_id_entries(id_updates)
        return rows

    def get_prices_by_hash_names(self, names: List[str], *, force: bool = False) -> Dict[str, dict]:
        clean = [str(n).strip() for n in (names or []) if str(n).strip()]
        if not clean or not self.api_token:
            return {}
        now = time.monotonic()
        out: Dict[str, dict] = {}
        missing: List[str] = []
        if force:
            missing = list(dict.fromkeys(clean))
        else:
            with _price_cache_lock:
                for n in clean:
                    entry = _price_cache.get(n)
                    if entry and (now - entry[0]) < _PRICE_CACHE_TTL:
                        out[n] = entry[1]
                    else:
                        missing.append(n)

        id_updates: Dict[str, int] = {}
        for i in range(0, len(missing), 50):
            batch = missing[i : i + 50]
            try:
                body = self._request(
                    "POST",
                    "/goods/getPriceByMarketHashName",
                    payload={"marketHashNameList": batch},
                )
            except CsqaqError:
                break
            data = body.get("data")
            records: List[dict] = []
            if isinstance(data, dict) and isinstance(data.get("success"), dict):
                for mhn_key, rec in data["success"].items():
                    if isinstance(rec, dict):
                        item_rec = dict(rec)
                        item_rec.setdefault("marketHashName", str(mhn_key))
                        records.append(item_rec)
            elif isinstance(data, list):
                records = data
            elif isinstance(data, dict):
                records = data.get("list") or data.get("data") or []
            for rec in records or []:
                if not isinstance(rec, dict):
                    continue
                mhn = str(rec.get("marketHashName") or rec.get("market_hash_name") or "").strip()
                if not mhn:
                    continue
                gid_c = _pick_int(rec, "goodId", "id", "good_id")
                if gid_c > 0:
                    id_updates[mhn] = gid_c
                buff_sell = _pick_float(rec, "buffSellPrice", "buff_sell_price", "buff_price", "sell_price")
                d_curr = str(rec.get("steamCurrency") or rec.get("steam_currency") or rec.get("currency") or "").strip()
                raw_s_sell = _pick_float(rec, "steamSellPrice", "steam_sell_price", "steam_price", "steamPrice")
                raw_s_buy = _pick_float(rec, "steamBuyPrice", "steam_buy_price")
                s_sell_cny, _ = normalize_steam_price_to_cny(raw_s_sell, buff_price_cny=buff_sell, declared_currency=d_curr)
                s_buy_cny, _ = normalize_steam_price_to_cny(raw_s_buy, buff_price_cny=buff_sell, declared_currency=d_curr)
                snapshot = {
                    "buff_sell_price": buff_sell,
                    "steam_sell_price": s_sell_cny,
                    "steam_buy_price": s_buy_cny,
                    "sell_num": _pick_int(rec, "steamSellNum", "steam_sell_num", "buffSellNum", "buff_sell_num") or 1,
                    "good_id": gid_c,
                }
                out[mhn] = snapshot
                with _price_cache_lock:
                    _price_cache[mhn] = (now, snapshot)
        _save_good_id_entries(id_updates)
        return out

    def resolve_good_id(self, market_hash_name: str) -> Optional[int]:
        target = (market_hash_name or "").strip()
        if not target:
            return None
        _load_good_id_map()
        with _good_id_lock:
            if target in _good_id_map:
                return _good_id_map[target]
        if not self.api_token:
            return None
        body = self._request(
            "POST",
            "/info/get_good_id",
            payload={"page_index": 1, "page_size": 20, "search": target},
        )
        raw_data = body.get("data")
        items = raw_data if isinstance(raw_data, list) else (raw_data.get("data") or raw_data.get("list") or [] if isinstance(raw_data, dict) else [])
        matched_id = None
        fallback_id = None
        for item in items:
            if not isinstance(item, dict):
                continue
            gid = _pick_int(item, "id", "good_id", "goodId")
            if gid <= 0:
                continue
            mhn = str(item.get("market_hash_name") or item.get("marketHashName") or "").strip()
            cn_name = str(item.get("name") or item.get("value") or "").strip()
            if mhn:
                _save_good_id_entries({mhn: gid})
            if mhn == target or cn_name == target:
                matched_id = gid
                break
            if (mhn.casefold() == target.casefold() or cn_name.casefold() == target.casefold()) and fallback_id is None:
                fallback_id = gid
        return matched_id or fallback_id

    def fetch_history_as_steam_format(self, market_hash_name: str, days: int = 30) -> Optional[dict]:
        if not self.api_token:
            return None
        gid = self.resolve_good_id(market_hash_name)
        if not gid:
            return None
        period = str(max(30, min(365, int(days or 30))))
        buff_cny = 0.0
        with _price_cache_lock:
            entry = _price_cache.get((market_hash_name or "").strip())
            if entry:
                buff_cny = float((entry[1] or {}).get("buff_sell_price") or 0.0)
        # platform=3 (Steam) first, fallback to platform=1 (BUFF) if empty
        for plat in (3, 1):
            body = self._request(
                "POST",
                "/info/chart",
                payload={
                    "good_id": str(gid),
                    "key": "sell_price",
                    "platform": plat,
                    "period": period,
                    "style": "all_style",
                },
            )
            history = convert_chart_to_steam_history(body.get("data") or {})
            if len(history) >= 5:
                curr = "CNY"
                if plat == 3 and buff_cny > 0:
                    pts = sorted(float(h[1]) for h in history if len(h) > 1)
                    med = pts[len(pts) // 2] if pts else 0.0
                    if med > 0 and (med / buff_cny) < 0.48:
                        curr = "USD"
                return {"history": history, "currency": curr, "source": "csqaq", "platform": plat, "is_aggregated": True}
        return None
