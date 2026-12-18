"""共享 Steam 市场价查询工具.
统一的批量价格查询逻辑，优先使用已配置的 CSQAQ / SteamDT 官方批量 API 防止触发 Steam 429，
并在需要或缺失时安全、低并发回退 Steam 实时盘口。
"""
import time
from typing import Any, Dict, Optional, Set, Tuple
from app.config_loader import load_app_config_validated
from app.services.steam_auth import get_steam_market_credentials
from steam.request_policy import SteamMarketCooldownActive, steam_market_cooldown


def clear_all_market_price_caches(names: Optional[Set[str]] = None) -> None:
    """Clear all in-memory market price & history caches across Steam, router, CSQAQ, and SteamDT."""
    try:
        from steam.market_orders import clear_caches
        clear_caches()
    except Exception:
        pass
    try:
        from app.services.market_router import get_market_router
        get_market_router().clear_price_caches(names)
    except Exception:
        pass
    try:
        from app.services.steam_client import clear_history_cache
        clear_history_cache()
    except Exception:
        pass
    try:
        from csqaq.client import clear_price_cache as clear_csqaq_cache
        clear_csqaq_cache(names)
    except Exception:
        pass
    try:
        from steamdt.open_api import clear_price_cache as clear_steamdt_cache
        clear_steamdt_cache(names)
    except Exception:
        pass


def batch_fetch_official_api_quotes(
    names: Set[str],
    cfg: Optional[dict] = None,
    *,
    force_refresh: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """Batch-fetch Steam Sell-1 / Buy-1 quotes via CSQAQ & SteamDT official APIs (zero Steam requests)."""
    from app.services.market_router import get_market_router

    clean = sorted({str(n).strip() for n in (names or set()) if str(n or "").strip()})
    if not clean:
        return {}
    full_cfg = cfg if cfg is not None else (load_app_config_validated() or {})
    router = get_market_router()
    quotes: Dict[str, Dict[str, Any]] = {}

    if force_refresh:
        try:
            from csqaq.client import clear_price_cache as clear_csqaq_cache
            from steamdt.open_api import clear_price_cache as clear_steamdt_cache
            clear_csqaq_cache(set(clean))
            clear_steamdt_cache(set(clean))
        except Exception:
            pass

    csqaq_cli = router._csqaq_client(full_cfg) if router._csqaq_available(full_cfg) else None
    dt_cli = router._steamdt_open_client(full_cfg) if router._steamdt_open_available(full_cfg) else None

    if csqaq_cli is not None:
        try:
            raw_map = csqaq_cli.get_prices_by_hash_names(clean, force=force_refresh)
            for name in clean:
                info = (raw_map or {}).get(name) or {}
                sp = float(info.get("steam_sell_price") or 0)
                bp = float(info.get("steam_buy_price") or 0)
                if sp > 0:
                    quotes[name] = {
                        "sell_price": round(sp, 2),
                        "buy_price": round(bp, 2) if bp > 0 else None,
                        "sell_num": int(info.get("sell_num") or 1),
                        "source": "csqaq_official",
                    }
        except Exception as exc:
            try:
                from app.state import log
                log(f"[行情更新] CSQAQ 批量查价失败 ({type(exc).__name__}): {exc}", "warn", category="steam")
            except Exception:
                pass

    missing = [n for n in clean if n not in quotes]
    if missing and dt_cli is not None:
        batch_ok = False
        try:
            dt_map = dt_cli.get_batch_prices(missing, force=force_refresh)
            batch_ok = True
            for name in list(missing):
                info = (dt_map or {}).get(name) or {}
                sp = float(info.get("steam_sell_price") or 0)
                bp = float(info.get("steam_buy_price") or 0)
                if sp > 0:
                    quotes[name] = {
                        "sell_price": round(sp, 2),
                        "buy_price": round(bp, 2) if bp > 0 else None,
                        "sell_num": int(info.get("steam_sell_count") or 1),
                        "source": "steamdt_official",
                    }
        except Exception:
            batch_ok = False
        still_missing = [n for n in missing if n not in quotes]
        # Avoid redundant 1.1s/item single queries after get_batch_prices already succeeded;
        # only query up to 3 items singly when the batch endpoint itself raised an error.
        if (not batch_ok) and still_missing and len(still_missing) <= 3:
            for name in still_missing:
                if not router._steamdt_open_available(full_cfg):
                    break
                try:
                    info = dt_cli.get_single_price(name, force=force_refresh) or {}
                    sp = float(info.get("steam_sell_price") or 0)
                    bp = float(info.get("steam_buy_price") or 0)
                    if sp > 0:
                        quotes[name] = {
                            "sell_price": round(sp, 2),
                            "buy_price": round(bp, 2) if bp > 0 else None,
                            "sell_num": int(info.get("steam_sell_count") or 1),
                            "source": "steamdt_official",
                        }
                except Exception:
                    break

    return quotes


def batch_fetch_official_api_prices(
    names: Set[str],
    cfg: Optional[dict] = None,
    *,
    force_refresh: bool = False,
) -> Tuple[Dict[str, float], Dict[str, str]]:
    """Batch-fetch CNY Steam reference prices via CSQAQ & SteamDT official APIs (zero Steam requests)."""
    quotes = batch_fetch_official_api_quotes(names, cfg=cfg, force_refresh=force_refresh)
    prices = {k: float(v["sell_price"]) for k, v in quotes.items() if float(v.get("sell_price") or 0) > 0}
    sources = {k: str(v.get("source") or "official_api") for k, v in quotes.items() if k in prices}
    return prices, sources


def fetch_latest_sell_quote(
    session,
    market_hash_name: str,
    cfg: Optional[dict] = None,
    app_id: int = 730,
    *,
    force_refresh: bool = False,
    allow_fallback: bool = True,
    request_delay: float = 0.6,
) -> Dict[str, Any]:
    """Fetch fresh Steam sell order depth and compute smart list price with official API fallback."""
    from steam.market_orders import get_sell_orders_cny, compute_smart_list_price, clear_caches
    from app.services.market_router import get_market_router

    name = (market_hash_name or "").strip()
    if not name:
        return {"ok": False, "list_price": None, "lowest_price": None, "reason": "物品名称为空", "source": "", "sell_orders": [], "error": "物品名称为空"}

    full_cfg = cfg if cfg is not None else (load_app_config_validated() or {})
    pipe_cfg = full_cfg.get("pipeline") or {}
    ds_cfg = full_cfg.get("data_source") or {}
    wall_volume = int(pipe_cfg.get("sell_price_wall_volume", 20))
    max_ignore = int(pipe_cfg.get("sell_price_max_ignore_volume", 4))
    sell_offset = float(pipe_cfg.get("sell_price_offset", 0))
    allow_fb_cfg = bool(ds_cfg.get("allow_fallback_on_429", True))
    router = get_market_router()

    if force_refresh:
        try:
            clear_caches()
            router.clear_price_caches({name})
            from csqaq.client import clear_price_cache as clear_csqaq_cache
            from steamdt.open_api import clear_price_cache as clear_steamdt_cache
            clear_csqaq_cache({name})
            clear_steamdt_cache({name})
        except Exception:
            pass

    orders_data = None
    orders_err = None
    source_tag = "steam"

    # Steam 处于 429 冷却中或未提供 session 时，直接走官方 API 而不空打 Steam
    steam_blocked = (session is None) or (steam_market_cooldown.remaining() > 0)
    if steam_blocked and allow_fallback and (allow_fb_cfg or router.prefer_api_over_steam(full_cfg)):
        try:
            fb = router.fetch_sell_data_fallback(name, full_cfg)
            if fb and fb.get("sell_orders"):
                orders_data = fb
                source_tag = str(fb.get("source") or "official_api")
        except Exception:
            pass

    if orders_data is None:
        if session is not None and steam_market_cooldown.remaining() <= 0:
            try:
                res = get_sell_orders_cny(
                    session,
                    name,
                    app_id=app_id,
                    request_delay=request_delay,
                    use_cache=not force_refresh,
                    return_error=True,
                )
                if isinstance(res, tuple) and len(res) == 2:
                    orders_data, orders_err = res
                else:
                    orders_data, orders_err = res, None
            except Exception as exc:
                orders_data, orders_err = None, f"{type(exc).__name__}: {exc}"
        elif steam_market_cooldown.remaining() > 0:
            orders_err = f"Steam 市场 HTTP 429 冷却中（剩余约 {steam_market_cooldown.remaining():.0f}s）"
        else:
            orders_err = "Steam 会话未就绪"

        if (not orders_data or not orders_data.get("sell_orders")) and allow_fallback and allow_fb_cfg:
            try:
                fb = router.fetch_sell_data_fallback(name, full_cfg)
                if fb and fb.get("sell_orders"):
                    orders_data = fb
                    source_tag = str(fb.get("source") or "official_api")
                    orders_err = None
            except Exception:
                pass

    if not orders_data or not orders_data.get("sell_orders"):
        return {
            "ok": False,
            "list_price": None,
            "lowest_price": None,
            "sell1_price": None,
            "buy1_price": None,
            "reason": "",
            "source": "",
            "sell_orders": [],
            "buy_orders": [],
            "error": str(orders_err or "无法获取 Steam 卖单数据"),
        }

    price, reason = compute_smart_list_price(
        orders_data["sell_orders"],
        wall_volume_threshold=wall_volume,
        max_ignore_volume=max_ignore,
        min_step=0.01,
        offset=sell_offset,
    )
    lowest_raw = orders_data.get("lowest_price")
    if lowest_raw is None and orders_data.get("sell_orders"):
        lowest_raw = min(p for p, _v in orders_data["sell_orders"] if p > 0)
    highest_buy_raw = orders_data.get("highest_buy_price")
    if highest_buy_raw is None and orders_data.get("buy_orders"):
        pos_buys = [p for p, _v in orders_data["buy_orders"] if p > 0]
        if pos_buys:
            highest_buy_raw = max(pos_buys)
    sell1_val = round(float(lowest_raw), 2) if (lowest_raw is not None and lowest_raw > 0) else None
    buy1_val = round(float(highest_buy_raw), 2) if (highest_buy_raw is not None and highest_buy_raw > 0) else None
    return {
        "ok": price is not None and price > 0,
        "list_price": round(float(price), 2) if (price is not None and price > 0) else None,
        "lowest_price": sell1_val,
        "sell1_price": sell1_val,
        "buy1_price": buy1_val,
        "reason": str(reason or ""),
        "source": source_tag,
        "sell_orders": list(orders_data.get("sell_orders") or []),
        "buy_orders": list(orders_data.get("buy_orders") or []),
        "error": "" if (price is not None and price > 0) else str(reason or "无法计算定价"),
    }


def get_steam_smart_price_cny(
    session,
    market_hash_name: str,
    app_id: int = 730,
    *,
    force_refresh: bool = False,
    allow_fallback: bool = True,
) -> Optional[float]:
    """获取单个物品的 Steam 市场智能报价（CNY）."""
    quote = fetch_latest_sell_quote(
        session,
        market_hash_name,
        app_id=app_id,
        force_refresh=force_refresh,
        allow_fallback=allow_fallback,
        request_delay=0.6 if force_refresh else 1.0,
    )
    return quote.get("list_price")


def batch_fetch_prices(
    names: Set[str],
    app_id: int = 730,
    *,
    force_refresh: bool = False,
    allow_fallback: bool = True,
) -> Dict[str, float]:
    """批量查询最新市场价（优先批量走 CSQAQ / SteamDT 官方 API，避免并发轰炸 Steam 触发 429）."""
    from steam.session import create_market_session, steam_login_cookie_expired
    from app.config_loader import get_steam_credentials
    from app.services.market_router import get_market_router

    valid_names = sorted({str(n).strip() for n in (names or set()) if str(n or "").strip()})
    if not valid_names:
        return {}
    if force_refresh:
        clear_all_market_price_caches(set(valid_names))

    cfg = load_app_config_validated() or {}
    router = get_market_router()
    prefer_api = router.prefer_api_over_steam(cfg)
    prices: Dict[str, float] = {}
    tried_batch_official = False

    # 1) 优先用 CSQAQ / SteamDT 官方批量 API 一次性查询，零 Steam 429 风险
    if prefer_api or steam_market_cooldown.remaining() > 0:
        tried_batch_official = True
        off_prices, _srcs = batch_fetch_official_api_prices(
            set(valid_names), cfg, force_refresh=force_refresh
        )
        prices.update(off_prices)

    remaining_names = [n for n in valid_names if n not in prices]
    if not remaining_names:
        return prices

    # 2) 官方批量 API 已查到大部分价格时，若 Steam 登录态已过期则直接返回，避免阻塞 auto_relogin
    cookies = ""
    steam_id = ""
    if steam_market_cooldown.remaining() <= 0:
        skip_steam_due_to_expired = False
        if prefer_api and prices:
            try:
                raw_cred = get_steam_credentials() or {}
                raw_ck = str(raw_cred.get("cookies") or "").strip()
                if not raw_ck or steam_login_cookie_expired(raw_ck):
                    skip_steam_due_to_expired = True
            except Exception:
                pass
        if not skip_steam_due_to_expired:
            try:
                cred = get_steam_market_credentials()
                cookies = cred.get("cookies", "")
                steam_id = cred.get("steam_id", "")
            except (RuntimeError, SteamMarketCooldownActive) as exc:
                try:
                    from app.state import log
                    log(str(exc), "warn", category="steam")
                except Exception:
                    pass
                if not allow_fallback or prices:
                    return prices

    if cookies and steam_id and steam_market_cooldown.remaining() <= 0:
        session = create_market_session(cookies, steam_id)
        steam_targets = remaining_names[:6] if prefer_api else remaining_names
        consec_fails = 0
        for name in steam_targets:
            try:
                quote = fetch_latest_sell_quote(
                    session if steam_market_cooldown.remaining() <= 0 else None,
                    name,
                    cfg=cfg,
                    app_id=app_id,
                    force_refresh=force_refresh,
                    allow_fallback=allow_fallback,
                    request_delay=0.25 if prefer_api else 0.45,
                )
                price = quote.get("list_price") if isinstance(quote, dict) else None
                if price is not None and price > 0:
                    prices[name] = round(float(price), 2)
                    consec_fails = 0
                else:
                    consec_fails += 1
            except Exception:
                consec_fails += 1
            if prefer_api and consec_fails >= 2:
                break
    elif allow_fallback:
        if not tried_batch_official:
            off_prices, _srcs = batch_fetch_official_api_prices(
                set(remaining_names), cfg, force_refresh=force_refresh
            )
            prices.update(off_prices)
            remaining_names = [n for n in valid_names if n not in prices]
        if remaining_names and (router.can_bypass_steam_cooldown(cfg) or prefer_api):
            for name in remaining_names:
                try:
                    price = get_steam_smart_price_cny(
                        None,
                        name,
                        app_id=app_id,
                        force_refresh=force_refresh,
                        allow_fallback=True,
                    )
                    if price is not None and price > 0:
                        prices[name] = round(float(price), 2)
                except Exception:
                    continue

    return prices
