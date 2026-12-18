"""Unified multi-source market data router and load balancer (SteamDT + CSQAQ + Steam)."""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from csqaq.client import CsqaqClient, CsqaqError, get_csqaq_rate_status
from steam.request_policy import steam_market_cooldown
from steamdt.open_api import SteamDTOpenClient, SteamDTOpenError, get_steamdt_rate_status
from utils.money import get_usd_to_cny, normalize_steam_price_to_cny

STEAM_FEE_FACTOR = 1.15
_HISTORY_CACHE_TTL = 600.0
_FEED_SNAPSHOT_TTL = 300.0
_CSQAQ_COOLDOWN_SECONDS = 15.0
_STEAMDT_OPEN_COOLDOWN_SECONDS = 20.0


class MarketDataRouter:
    """Balances feed & history queries across SteamDT, CSQAQ, and Steam with automatic 429 failover."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._feed_rr = 0
        self._history_rr = 0
        self._sell_fb_rr = 0
        self._csqaq_cooldown_until = 0.0
        self._steamdt_cooldown_until = 0.0
        self._steamdt_open_cooldown_until = 0.0
        self._buff_link_map: Dict[str, str] = {}
        self._feed_price_map: Dict[str, tuple[float, float]] = {}
        self._buff_price_map: Dict[str, tuple[float, float]] = {}
        self._source_quotes: Dict[str, Dict[str, tuple[float, float]]] = {}
        self._divergent_items: Dict[str, float] = {}
        self._history_cache: Dict[tuple, tuple[float, dict]] = {}
        self._metrics: Dict[str, Dict[str, int]] = {
            "steamdt": {"requests": 0, "success": 0, "errors": 0, "rate_limits": 0},
            "steamdt_open": {"requests": 0, "success": 0, "errors": 0, "rate_limits": 0},
            "csqaq": {"requests": 0, "success": 0, "errors": 0, "rate_limits": 0},
            "steam": {"requests": 0, "success": 0, "errors": 0, "rate_limits": 0},
        }

    def clear_price_caches(self, names: Optional[set] = None) -> None:
        """Clear cached quote and history snapshots so manual or cooldown refreshes read live data."""
        with self._lock:
            if not names:
                self._feed_price_map.clear()
                self._buff_price_map.clear()
                self._source_quotes.clear()
                self._divergent_items.clear()
                self._history_cache.clear()
                return
            clean = {str(n).strip() for n in names if str(n or "").strip()}
            for n in clean:
                self._feed_price_map.pop(n, None)
                self._buff_price_map.pop(n, None)
                self._source_quotes.pop(n, None)
                self._divergent_items.pop(n, None)
            for k in list(self._history_cache.keys()):
                if len(k) > 1 and str(k[1]).strip() in clean:
                    self._history_cache.pop(k, None)

    def _inc(self, source: str, key: str) -> None:
        with self._lock:
            bucket = self._metrics.setdefault(source, {"requests": 0, "success": 0, "errors": 0, "rate_limits": 0})
            bucket[key] = bucket.get(key, 0) + 1

    def _csqaq_client(self, config: dict) -> Optional[CsqaqClient]:
        c_cfg = (config or {}).get("csqaq") or {}
        if not bool(c_cfg.get("enabled")):
            return None
        token = str(c_cfg.get("api_token") or "").strip()
        if not token:
            return None
        return CsqaqClient(
            api_token=token,
            auto_bind_ip=bool(c_cfg.get("auto_bind_ip", True)),
            timeout=float(c_cfg.get("timeout", 15) or 15),
            use_proxy=bool(c_cfg.get("use_proxy", False)),
        )

    def _csqaq_available(self, config: dict) -> bool:
        client = self._csqaq_client(config)
        if client is None:
            return False
        rate = get_csqaq_rate_status(client.api_token)
        if not rate.get("can_request", True):
            return False
        with self._lock:
            return time.monotonic() >= self._csqaq_cooldown_until

    def _steamdt_open_client(self, config: dict) -> Optional[SteamDTOpenClient]:
        s_cfg = (config or {}).get("steamdt_open") or {}
        if not bool(s_cfg.get("enabled")):
            return None
        key = str(s_cfg.get("api_key") or "").strip()
        if not key:
            return None
        return SteamDTOpenClient(
            api_key=key,
            timeout=float(s_cfg.get("timeout", 15) or 15),
            use_proxy=bool(s_cfg.get("use_proxy", False)),
        )

    def _steamdt_open_available(self, config: dict) -> bool:
        if self._steamdt_open_client(config) is None:
            return False
        rate = get_steamdt_rate_status()
        if not rate.get("can_call_single", True):
            return False
        with self._lock:
            return time.monotonic() >= self._steamdt_open_cooldown_until

    def can_bypass_steam_cooldown(self, config: dict) -> bool:
        ds = (config or {}).get("data_source") or {}
        if not bool(ds.get("allow_fallback_on_429", True)):
            return False
        return self._csqaq_available(config) or self._steamdt_open_available(config)

    def prefer_api_over_steam(self, config: dict) -> bool:
        """True when official APIs should handle candidate pricing & history to preserve Steam quota."""
        ds = (config or {}).get("data_source") or {}
        if not bool(ds.get("balance_steam_queries", True)):
            return False
        return (self._csqaq_client(config) is not None) or (self._steamdt_open_client(config) is not None)

    def _record_source_quote(self, name: str, source: str, steam_price: float) -> None:
        if not name or steam_price <= 0:
            return
        with self._lock:
            bucket = self._source_quotes.setdefault(name, {})
            bucket[source] = (time.monotonic(), float(steam_price))

    def _record_rows_metadata(self, rows: List[Any], source_tag: str = "") -> None:
        now = time.monotonic()
        with self._lock:
            for r in rows:
                name = str(getattr(r, "name", "") or "").strip()
                if not name:
                    continue
                plat = str(getattr(r, "platform", "") or "").strip()
                if "buff.163.com/goods/" in plat:
                    self._buff_link_map[name] = plat
                sp = float(getattr(r, "steam_price", 0) or 0)
                if sp > 0:
                    self._feed_price_map[name] = (now, sp)
                    src = str(getattr(r, "source", "") or source_tag or "").strip()
                    if src:
                        self._source_quotes.setdefault(name, {})[src] = (now, sp)
                bp = float(getattr(r, "min_price", 0) or 0)
                if bp > 0:
                    self._buff_price_map[name] = (now, bp)

    def _enrich_buff_links(self, rows: List[Any]) -> None:
        with self._lock:
            link_map = dict(self._buff_link_map)
        for r in rows:
            if not getattr(r, "platform", ""):
                name = str(getattr(r, "name", "") or "").strip()
                if name in link_map:
                    r.platform = link_map[name]

    def _fetch_steamdt_only(self, config: dict) -> List[Any]:
        from app.services.iflow_client import fetch_steamdt_rows_direct

        self._inc("steamdt", "requests")
        try:
            rows = fetch_steamdt_rows_direct(config)
            if rows:
                self._inc("steamdt", "success")
                self._record_rows_metadata(rows, "steamdt")
            else:
                self._inc("steamdt", "errors")
            return rows
        except Exception:
            self._inc("steamdt", "errors")
            with self._lock:
                self._steamdt_cooldown_until = time.monotonic() + 15.0
            return []

    def _fetch_csqaq_only(self, client: CsqaqClient, config: dict) -> List[Any]:
        iflow_cfg = (config or {}).get("steamdt") or (config or {}).get("iflow") or {}
        pipeline_cfg = (config or {}).get("pipeline") or {}
        params = {
            "page_num": iflow_cfg.get("page_num", 1),
            "page_size": int(iflow_cfg.get("page_size", 100) or 100),
            "sort_by": iflow_cfg.get("sort_by", "sell"),
            "min_price": iflow_cfg.get("min_price", 2),
            "max_price": iflow_cfg.get("max_price", 5000),
            "top_n": int(pipeline_cfg.get("iflow_top_n", 50) or 50),
        }
        self._inc("csqaq", "requests")
        with self._lock:
            link_map = dict(self._buff_link_map)
        try:
            rows = client.fetch_deal_rows(params, buff_link_map=link_map)
            if rows:
                self._inc("csqaq", "success")
                self._record_rows_metadata(rows, "csqaq")
            else:
                self._inc("csqaq", "errors")
            return rows
        except CsqaqError as exc:
            self._inc("csqaq", "errors")
            if exc.status_code == 429 or exc.code == 429:
                self._inc("csqaq", "rate_limits")
                with self._lock:
                    self._csqaq_cooldown_until = time.monotonic() + _CSQAQ_COOLDOWN_SECONDS
            return []
        except Exception:
            self._inc("csqaq", "errors")
            return []

    def _merge_rows(self, primary: List[Any], secondary: List[Any], sort_by: str, max_diff_pct: float = 0.15) -> List[Any]:
        by_name: Dict[str, Any] = {}
        for src in (primary, secondary):
            for r in src:
                name = str(getattr(r, "name", "") or "").strip()
                if not name:
                    continue
                cur = by_name.get(name)
                if cur is None:
                    by_name[name] = r
                else:
                    p1 = float(getattr(cur, "steam_price", 0) or 0)
                    p2 = float(getattr(r, "steam_price", 0) or 0)
                    if p1 > 0 and p2 > 0:
                        diff_pct = abs(p1 - p2) / min(p1, p2)
                        cons_p = min(p1, p2)
                        setattr(cur, "price_divergence_pct", round(diff_pct, 4))
                        setattr(cur, "steam_price_csqaq", p2 if getattr(r, "source", "") == "csqaq" else p1)
                        setattr(cur, "steam_price_steamdt", p1 if getattr(r, "source", "") == "csqaq" else p2)
                        if diff_pct <= 0.35:
                            # Use conservative lower Steam quote instead of deadlocking moderate 15%-35% spreads
                            cur.steam_price = cons_p
                        else:
                            setattr(cur, "requires_live_steam_verify", True)
                            with self._lock:
                                self._divergent_items[name] = round(diff_pct, 4)
                    if not getattr(cur, "platform", "") and getattr(r, "platform", ""):
                        cur.platform = r.platform
                    if p1 <= 0 and p2 > 0:
                        cur.steam_price = p2
                    if hasattr(r, "csqaq_good_id") and not hasattr(cur, "csqaq_good_id"):
                        setattr(cur, "csqaq_good_id", getattr(r, "csqaq_good_id"))
        merged = list(by_name.values())
        ratio_attr = "buy_ratio" if sort_by == "buy" else "sell_ratio"
        def _ratio_key(row: Any) -> float:
            try:
                v = float(getattr(row, ratio_attr, 0) or 0)
                return v if v > 0 else 999.0
            except (TypeError, ValueError):
                return 999.0
        merged.sort(key=_ratio_key)
        return merged

    def fetch_candidate_rows(self, config: dict) -> List[Any]:
        ds = (config or {}).get("data_source") or {}
        mode = str(ds.get("mode") or "load_balance").strip().lower()
        iflow_cfg = (config or {}).get("steamdt") or (config or {}).get("iflow") or {}
        sort_by = str(iflow_cfg.get("sort_by") or "sell")
        ratio_attr = "buy_ratio" if sort_by == "buy" else "sell_ratio"
        try:
            max_discount = float(((config or {}).get("pipeline") or {}).get("max_discount") or 0)
        except (TypeError, ValueError):
            max_discount = 0.0
        csqaq_client = self._csqaq_client(config)

        def _count_promising(rows: List[Any]) -> int:
            if max_discount <= 0:
                return len(rows)
            cnt = 0
            for r in rows:
                try:
                    rv = float(getattr(r, ratio_attr, 0) or 0)
                except (TypeError, ValueError):
                    rv = 0.0
                if 0 < rv <= max_discount + 0.04:
                    cnt += 1
            return cnt

        def _finalize(rows: List[Any]) -> List[Any]:
            self._prewarm_steamdt_open(rows, config)
            self._prewarm_csqaq_batch(rows, config)
            def _rkey(r: Any) -> float:
                try:
                    v = float(getattr(r, ratio_attr, 0) or 0)
                    return v if v > 0 else 999.0
                except (TypeError, ValueError):
                    return 999.0
            rows.sort(key=_rkey)
            return rows

        if not csqaq_client or mode == "steamdt":
            return _finalize(self._fetch_steamdt_only(config))

        if mode == "csqaq":
            with self._lock:
                has_links = len(self._buff_link_map) > 0
            if not has_links:
                dt_rows = self._fetch_steamdt_only(config)
            else:
                dt_rows = []
            qaq_rows = self._fetch_csqaq_only(csqaq_client, config) if self._csqaq_available(config) else []
            self._enrich_buff_links(qaq_rows)
            rows = [r for r in qaq_rows if "buff.163.com/goods/" in str(getattr(r, "platform", ""))]
            return _finalize(rows or dt_rows)

        if mode == "merge":
            dt_rows = self._fetch_steamdt_only(config)
            qaq_rows = self._fetch_csqaq_only(csqaq_client, config) if self._csqaq_available(config) else []
            max_diff = float(((config or {}).get("pipeline") or {}).get("max_source_price_diff_pct", 0.15) or 0.15)
            merged = self._merge_rows(dt_rows, qaq_rows, sort_by, max_diff_pct=max_diff)
            self._enrich_buff_links(merged)
            return _finalize(merged)

        # load_balance mode: alternate SteamDT and CSQAQ, enriching BUFF links & failing over cleanly
        with self._lock:
            turn = self._feed_rr
            self._feed_rr += 1
            now = time.monotonic()
            qaq_ready = now >= self._csqaq_cooldown_until
            dt_ready = now >= self._steamdt_cooldown_until
            has_links = len(self._buff_link_map) > 0

        prefer_csqaq = (turn % 2 == 1) and qaq_ready and has_links
        if not dt_ready and qaq_ready:
            prefer_csqaq = True

        max_diff = float(((config or {}).get("pipeline") or {}).get("max_source_price_diff_pct", 0.15) or 0.15)
        if prefer_csqaq:
            rows = self._fetch_csqaq_only(csqaq_client, config)
            self._enrich_buff_links(rows)
            usable = [r for r in rows if "buff.163.com/goods/" in str(getattr(r, "platform", ""))]
            if usable:
                # 低折扣下若主源达标候选稀缺，自动补充 SteamDT 合并加速找货
                if max_discount > 0 and _count_promising(usable) < 8 and dt_ready:
                    dt_rows = self._fetch_steamdt_only(config)
                    if dt_rows:
                        usable = self._merge_rows(usable, dt_rows, sort_by, max_diff_pct=max_diff)
                        self._enrich_buff_links(usable)
                return _finalize(usable)
            if dt_ready:
                return _finalize(self._fetch_steamdt_only(config))
            return []

        dt_rows = self._fetch_steamdt_only(config)
        if dt_rows:
            if max_discount > 0 and _count_promising(dt_rows) < 8 and qaq_ready:
                qaq_rows = self._fetch_csqaq_only(csqaq_client, config)
                self._enrich_buff_links(qaq_rows)
                usable_q = [r for r in qaq_rows if "buff.163.com/goods/" in str(getattr(r, "platform", ""))]
                if usable_q:
                    dt_rows = self._merge_rows(dt_rows, usable_q, sort_by, max_diff_pct=max_diff)
                    self._enrich_buff_links(dt_rows)
            return _finalize(dt_rows)
        if qaq_ready:
            qaq_rows = self._fetch_csqaq_only(csqaq_client, config)
            self._enrich_buff_links(qaq_rows)
            usable = [r for r in qaq_rows if "buff.163.com/goods/" in str(getattr(r, "platform", ""))]
            return _finalize(usable)
        return []

    def _prewarm_steamdt_open(self, rows: List[Any], config: dict) -> None:
        client = self._steamdt_open_client(config) if self._steamdt_open_available(config) else None
        if not client or not rows:
            return
        if not get_steamdt_rate_status().get("can_call_batch", True):
            return
        names = [str(getattr(r, "name", "") or "").strip() for r in rows[:50] if getattr(r, "name", None)]
        if not names:
            return
        max_diff = float(((config or {}).get("pipeline") or {}).get("max_source_price_diff_pct", 0.15) or 0.15)
        self._inc("steamdt_open", "requests")
        try:
            prices = client.get_batch_prices(names)
            if prices:
                self._inc("steamdt_open", "success")
                now = time.monotonic()
                with self._lock:
                    for r in rows:
                        n = str(getattr(r, "name", "") or "").strip()
                        info = prices.get(n)
                        if not info:
                            continue
                        if not getattr(r, "platform", "") and info.get("buff_item_id"):
                            r.platform = f"https://buff.163.com/goods/{info['buff_item_id']}"
                            self._buff_link_map[n] = r.platform
                        sp = float(info.get("steam_sell_price") or 0)
                        if sp > 0:
                            self._source_quotes.setdefault(n, {})["steamdt_open"] = (now, sp)
                            existing_sp = float(getattr(r, "steam_price", 0) or 0)
                            if existing_sp > 0:
                                diff_pct = abs(sp - existing_sp) / min(sp, existing_sp)
                                prev_div = float(getattr(r, "price_divergence_pct", 0) or 0)
                                setattr(r, "price_divergence_pct", round(max(diff_pct, prev_div), 4))
                                cons_p = min(sp, existing_sp)
                                if diff_pct <= 0.35:
                                    r.steam_price = cons_p
                                else:
                                    setattr(r, "requires_live_steam_verify", True)
                                    self._divergent_items[n] = round(diff_pct, 4)
                                    r.steam_price = cons_p
                            else:
                                r.steam_price = sp
                            self._feed_price_map[n] = (now, float(r.steam_price))
                        bp = float(info.get("buff_sell_price") or 0)
                        if bp > 0:
                            self._buff_price_map[n] = (now, bp)
                        eff_sp = float(getattr(r, "steam_price", 0) or 0)
                        eff_bp = bp if bp > 0 else float(getattr(r, "min_price", 0) or 0)
                        if eff_sp > 0 and eff_bp > 0:
                            new_ratio = round((eff_bp / (eff_sp / STEAM_FEE_FACTOR)), 4)
                            r.sell_ratio = str(new_ratio)
        except SteamDTOpenError as exc:
            self._inc("steamdt_open", "errors")
            if exc.status_code == 429 or exc.error_code == 429:
                self._inc("steamdt_open", "rate_limits")
                with self._lock:
                    self._steamdt_open_cooldown_until = time.monotonic() + _STEAMDT_OPEN_COOLDOWN_SECONDS
        except Exception:
            self._inc("steamdt_open", "errors")

    def _prewarm_csqaq_batch(self, rows: List[Any], config: dict) -> None:
        client = self._csqaq_client(config) if self._csqaq_available(config) else None
        if not client or not rows:
            return
        names = [str(getattr(r, "name", "") or "").strip() for r in rows[:50] if getattr(r, "name", None)]
        if not names:
            return
        self._inc("csqaq", "requests")
        try:
            prices = client.get_prices_by_hash_names(names)
            if not prices:
                return
            self._inc("csqaq", "success")
            now = time.monotonic()
            with self._lock:
                for r in rows:
                    n = str(getattr(r, "name", "") or "").strip()
                    info = prices.get(n)
                    if not info:
                        continue
                    sp = float(info.get("steam_sell_price") or 0)
                    bp = float(info.get("buff_sell_price") or 0)
                    if sp > 0:
                        self._source_quotes.setdefault(n, {})["csqaq"] = (now, sp)
                        existing_sp = float(getattr(r, "steam_price", 0) or 0)
                        if existing_sp > 0:
                            diff_pct = abs(sp - existing_sp) / min(sp, existing_sp)
                            prev_div = float(getattr(r, "price_divergence_pct", 0) or 0)
                            setattr(r, "price_divergence_pct", round(max(diff_pct, prev_div), 4))
                            cons_p = min(sp, existing_sp)
                            if diff_pct > 0.35:
                                setattr(r, "requires_live_steam_verify", True)
                                self._divergent_items[n] = round(diff_pct, 4)
                            r.steam_price = cons_p
                        else:
                            r.steam_price = sp
                        self._feed_price_map[n] = (now, float(r.steam_price))
                    if bp > 0:
                        self._buff_price_map[n] = (now, bp)
                    eff_sp = float(getattr(r, "steam_price", 0) or 0)
                    eff_bp = bp if bp > 0 else float(getattr(r, "min_price", 0) or 0)
                    if eff_sp > 0 and eff_bp > 0:
                        r.sell_ratio = str(round((eff_bp / (eff_sp / STEAM_FEE_FACTOR)), 4))
        except CsqaqError as exc:
            self._inc("csqaq", "errors")
            if exc.status_code == 429 or exc.code == 429:
                self._inc("csqaq", "rate_limits")
                with self._lock:
                    self._csqaq_cooldown_until = time.monotonic() + _CSQAQ_COOLDOWN_SECONDS
        except Exception:
            self._inc("csqaq", "errors")

    def fetch_history_balanced(
        self,
        market_hash_name: str,
        steam_fetch_fn,
        config: dict,
        *,
        app_id: int = 730,
        days: int = 30,
    ) -> Optional[dict]:
        key = (str(market_hash_name or "").strip(), int(app_id), int(days))
        now = time.monotonic()
        with self._lock:
            cached = self._history_cache.get(key)
            if cached and (now - cached[0]) < _HISTORY_CACHE_TTL:
                return cached[1]

        ds = (config or {}).get("data_source") or {}
        balance_steam = bool(ds.get("balance_steam_queries", True))
        allow_429_fb = bool(ds.get("allow_fallback_on_429", True))
        steam_cooling = steam_market_cooldown.remaining() > 0
        csqaq_client = self._csqaq_client(config) if self._csqaq_available(config) else None
        dt_open_client = self._steamdt_open_client(config)
        dt_kline_ok = dt_open_client is not None and get_steamdt_rate_status().get("can_call_kline", True)

        # Zero-Waste Steam Quota Funnel: when official APIs are configured, balance CSQAQ chart <-> SteamDT kline first!
        order: List[str] = []
        if (csqaq_client or dt_kline_ok) and (balance_steam or (steam_cooling and allow_429_fb)):
            api_pair: List[str] = []
            if csqaq_client and dt_kline_ok:
                with self._lock:
                    turn = self._history_rr
                    self._history_rr += 1
                api_pair = ["steamdt_kline", "csqaq"] if (turn % 2 == 1) else ["csqaq", "steamdt_kline"]
            elif dt_kline_ok:
                api_pair = ["steamdt_kline"]
            elif csqaq_client:
                api_pair = ["csqaq"]
            order = list(api_pair)
            if not steam_cooling and steam_fetch_fn is not None:
                order.append("steam")
        elif steam_cooling:
            order = ["steam"]
        else:
            order = ["steam"]

        for provider in order:
            if provider == "steamdt_kline" and dt_open_client is not None:
                self._inc("steamdt_open", "requests")
                try:
                    res = dt_open_client.get_kline_as_steam_format(market_hash_name, days=days)
                    if res and res.get("history"):
                        self._inc("steamdt_open", "success")
                        with self._lock:
                            self._history_cache[key] = (time.monotonic(), res)
                        return res
                    self._inc("steamdt_open", "errors")
                except SteamDTOpenError as exc:
                    self._inc("steamdt_open", "errors")
                    if exc.status_code == 429 or exc.error_code == 429:
                        self._inc("steamdt_open", "rate_limits")
                        with self._lock:
                            self._steamdt_open_cooldown_until = time.monotonic() + _STEAMDT_OPEN_COOLDOWN_SECONDS
                except Exception:
                    self._inc("steamdt_open", "errors")
            elif provider == "csqaq" and csqaq_client is not None:
                self._inc("csqaq", "requests")
                try:
                    res = csqaq_client.fetch_history_as_steam_format(market_hash_name, days=days)
                    if res and res.get("history"):
                        self._inc("csqaq", "success")
                        with self._lock:
                            self._history_cache[key] = (time.monotonic(), res)
                        return res
                    self._inc("csqaq", "errors")
                except CsqaqError as exc:
                    self._inc("csqaq", "errors")
                    if exc.status_code == 429 or exc.code == 429:
                        self._inc("csqaq", "rate_limits")
                        with self._lock:
                            self._csqaq_cooldown_until = time.monotonic() + _CSQAQ_COOLDOWN_SECONDS
                except Exception:
                    self._inc("csqaq", "errors")
            elif provider == "steam":
                self._inc("steam", "requests")
                res = steam_fetch_fn()
                if res is not None:
                    self._inc("steam", "success")
                    if isinstance(res, dict) and res.get("history"):
                        with self._lock:
                            self._history_cache[key] = (time.monotonic(), res)
                    return res
                if steam_market_cooldown.remaining() > 0:
                    self._inc("steam", "rate_limits")
                else:
                    self._inc("steam", "errors")
        return None

    def fetch_sell_data_fallback(self, market_hash_name: str, config: dict) -> Optional[dict]:
        """Load-balanced fallback smart_price across CSQAQ Official & SteamDT Official during Steam HTTP 429."""
        name = str(market_hash_name or "").strip()
        if not name:
            return None
        ds = (config or {}).get("data_source") or {}
        if not bool(ds.get("allow_fallback_on_429", True)):
            return None
        with self._lock:
            if name in self._divergent_items:
                return None
            buff_snap = self._buff_price_map.get(name)
            buff_cny = float(buff_snap[1]) if (buff_snap and (time.monotonic() - buff_snap[0]) < _FEED_SNAPSHOT_TTL) else 0.0

        def _quote_is_plausible(steam_cny: float, ref_buff_cny: float) -> bool:
            if steam_cny <= 0:
                return False
            if ref_buff_cny > 0 and (steam_cny <= ref_buff_cny * 0.6 or steam_cny > ref_buff_cny * 4.0):
                return False
            return True

        ref_price = 0.0
        buy_price = 0.0
        sell_num = 1
        source_tag = "feed_cache"

        csqaq_client = self._csqaq_client(config) if self._csqaq_available(config) else None
        dt_open_client = self._steamdt_open_client(config) if self._steamdt_open_available(config) else None

        providers: List[str] = []
        if csqaq_client and dt_open_client:
            with self._lock:
                turn = self._sell_fb_rr
                self._sell_fb_rr += 1
            providers = ["steamdt_open", "csqaq"] if (turn % 2 == 1) else ["csqaq", "steamdt_open"]
        elif csqaq_client:
            providers = ["csqaq"]
        elif dt_open_client:
            providers = ["steamdt_open"]

        for prov in providers:
            if prov == "csqaq" and csqaq_client is not None:
                self._inc("csqaq", "requests")
                try:
                    prices = csqaq_client.get_prices_by_hash_names([name])
                    info = prices.get(name) or {}
                    local_buff = float(info.get("buff_sell_price") or 0) or buff_cny
                    p, _ = normalize_steam_price_to_cny(float(info.get("steam_sell_price") or 0), buff_price_cny=local_buff)
                    if _quote_is_plausible(p, local_buff):
                        ref_price = p
                        bp_raw, _ = normalize_steam_price_to_cny(float(info.get("steam_buy_price") or 0), buff_price_cny=local_buff)
                        if bp_raw > 0:
                            buy_price = float(bp_raw)
                        sell_num = int(info.get("sell_num") or 1)
                        source_tag = "csqaq_official"
                        self._record_source_quote(name, "csqaq", p)
                        self._inc("csqaq", "success")
                        break
                except CsqaqError as exc:
                    self._inc("csqaq", "errors")
                    if exc.status_code == 429 or exc.code == 429:
                        self._inc("csqaq", "rate_limits")
                        with self._lock:
                            self._csqaq_cooldown_until = time.monotonic() + _CSQAQ_COOLDOWN_SECONDS
                except Exception:
                    self._inc("csqaq", "errors")
            elif prov == "steamdt_open" and dt_open_client is not None:
                self._inc("steamdt_open", "requests")
                try:
                    info = dt_open_client.get_single_price(name) or {}
                    local_buff = float(info.get("buff_sell_price") or 0) or buff_cny
                    p = float(info.get("steam_sell_price") or 0)
                    if _quote_is_plausible(p, local_buff):
                        ref_price = p
                        bp_raw = float(info.get("steam_buy_price") or 0)
                        if bp_raw > 0:
                            buy_price = bp_raw
                        sell_num = int(info.get("steam_sell_count") or 1)
                        source_tag = "steamdt_official"
                        self._record_source_quote(name, "steamdt_open", p)
                        self._inc("steamdt_open", "success")
                        break
                except SteamDTOpenError as exc:
                    self._inc("steamdt_open", "errors")
                    if exc.status_code == 429 or exc.error_code == 429:
                        self._inc("steamdt_open", "rate_limits")
                        with self._lock:
                            self._steamdt_open_cooldown_until = time.monotonic() + _STEAMDT_OPEN_COOLDOWN_SECONDS
                except Exception:
                    self._inc("steamdt_open", "errors")

        if ref_price <= 0:
            now = time.monotonic()
            with self._lock:
                snap = self._feed_price_map.get(name)
                if snap and (now - snap[0]) < _FEED_SNAPSHOT_TTL:
                    cand = float(snap[1] or 0)
                    if _quote_is_plausible(cand, buff_cny):
                        ref_price = cand
                        source_tag = "feed_cache"

        if ref_price <= 0:
            return None

        dual_consensus = False
        consensus_diff_pct = None
        with self._lock:
            sq = self._source_quotes.get(name) or {}
            now_c = time.monotonic()
            qa_q = sq.get("csqaq")
            dt_q = sq.get("steamdt_open") or sq.get("steamdt")
            if qa_q and dt_q and (now_c - qa_q[0]) < _FEED_SNAPSHOT_TTL and (now_c - dt_q[0]) < _FEED_SNAPSHOT_TTL:
                p_qa, p_dt = float(qa_q[1]), float(dt_q[1])
                if p_qa > 0 and p_dt > 0:
                    c_diff = abs(p_qa - p_dt) / min(p_qa, p_dt)
                    consensus_diff_pct = round(c_diff, 4)
                    if c_diff <= 0.05:
                        dual_consensus = True
                        ref_price = min(p_qa, p_dt)
                    elif c_diff <= 0.35:
                        ref_price = min(ref_price, min(p_qa, p_dt))

        smart = round(ref_price * 0.99, 2)
        return {
            "lowest_price": round(ref_price, 2),
            "highest_buy_price": round(buy_price, 2) if buy_price > 0 else None,
            "sell_orders": [(ref_price, max(1, sell_num))],
            "buy_orders": [(round(buy_price, 2), 1)] if buy_price > 0 else [],
            "smart_price": smart,
            "source": source_tag,
            "is_synthetic_depth": True,
            "dual_consensus": dual_consensus,
            "consensus_diff_pct": consensus_diff_pct,
        }

    def get_router_status(self, config: dict) -> dict:
        ds = (config or {}).get("data_source") or {}
        c_cfg = (config or {}).get("csqaq") or {}
        s_cfg = (config or {}).get("steamdt_open") or {}
        now = time.monotonic()
        try:
            from app.accounts import get_current_account
            acct_curr = str((get_current_account() or {}).get("currency_code") or "CNY").upper()
        except Exception:
            acct_curr = "CNY"
        with self._lock:
            metrics = {k: dict(v) for k, v in self._metrics.items()}
            csqaq_cd = max(0.0, self._csqaq_cooldown_until - now)
            dt_cd = max(0.0, self._steamdt_cooldown_until - now)
            dt_open_cd = max(0.0, self._steamdt_open_cooldown_until - now)
            cached_links = len(self._buff_link_map)
        csqaq_rate = get_csqaq_rate_status(str(c_cfg.get("api_token") or ""))
        steamdt_rate = get_steamdt_rate_status()
        return {
            "ok": True,
            "mode": str(ds.get("mode") or "load_balance"),
            "balance_steam_queries": bool(ds.get("balance_steam_queries", True)),
            "allow_fallback_on_429": bool(ds.get("allow_fallback_on_429", True)),
            "csqaq_enabled": bool(c_cfg.get("enabled")),
            "csqaq_token_set": bool(str(c_cfg.get("api_token") or "").strip()),
            "csqaq_bound_ip": csqaq_rate.get("bound_ip", ""),
            "csqaq_use_proxy": bool(c_cfg.get("use_proxy", False)),
            "steamdt_open_enabled": bool(s_cfg.get("enabled")),
            "steamdt_open_key_set": bool(str(s_cfg.get("api_key") or "").strip()),
            "usd_to_cny": round(get_usd_to_cny(), 4),
            "account_currency": acct_curr,
            "cached_buff_links": cached_links,
            "rate_limits": {
                "csqaq": csqaq_rate,
                "steamdt_open": steamdt_rate,
            },
            "cooldowns": {
                "steam_seconds": round(steam_market_cooldown.remaining(), 1),
                "csqaq_seconds": round(csqaq_cd, 1),
                "steamdt_seconds": round(dt_cd, 1),
                "steamdt_open_seconds": round(dt_open_cd, 1),
            },
            "metrics": metrics,
        }


_router: Optional[MarketDataRouter] = None
_router_lock = threading.Lock()


def get_market_router() -> MarketDataRouter:
    global _router
    with _router_lock:
        if _router is None:
            _router = MarketDataRouter()
        return _router
