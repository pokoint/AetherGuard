import json
import re
import threading
import time
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from typing import Optional

from app.accounts import get_current_account
from app.config_loader import get_steam_credentials, load_app_config_validated
from app.config_schema import DEFAULTS, merge
from app.inventory_cs2 import scan_cs2_inventory
from app.pipeline_context import PipelineContext
from app.services.account_region import refresh_account_region_currency
from app.strategy_engine import apply_strategy_to_config, evaluate_strategy_runtime_modules
from app.state import get_state, append_sale
from app.steam_confirm import auto_confirm_once
from app.steam_listings import fetch_my_listings
from steam.market import list_item, parse_sell_response
from steam.market_orders import compute_smart_list_price, get_sell_orders_cny
from steam.request_policy import MarketCooldown
from steam.session import create_market_session
from utils.delay import jittered_sleep
from utils.money import (
    USD_TO_CNY_DEFAULT,
    cents_to_yuan,
    get_live_exchange_rates,
    get_usd_to_cny,
    list_price_display_to_cents,
    steam_net_proceeds_cny,
)
from utils.time import parse_steam_history_date
from utils.trend import calculate_trend_robust

_sell_phase_lock = threading.Lock()
_listing_cooldown = MarketCooldown()

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _steam_latest_price_and_trend(market_hash_name: str, trend_days: int = 7):
    from app.services.steam_client import SteamClient
    from utils.money import apply_currency
    client = SteamClient()
    raw = client.fetch_history(market_hash_name, app_id=730, return_currency=True)
    if not raw or not isinstance(raw, dict):
        return None, None, None
    history = raw.get("history")
    currency = raw.get("currency")
    if not history:
        return None, None, None
    parsed = []
    for entry in history:
        if len(entry) < 2:
            continue
        dt = parse_steam_history_date(str(entry[0]))
        if dt is None:
            continue
        try:
            p = float(entry[1])
        except (ValueError, TypeError):
            continue
        parsed.append((dt, p))
    if not parsed:
        return None, None, None
    prices = [p for (_, p) in parsed]
    prices_cny, _ = apply_currency(prices, currency, get_usd_to_cny())
    if not prices_cny:
        return None, None, None
    parsed_cny = list(zip([x[0] for x in parsed], prices_cny))
    parsed_cny.sort(key=lambda x: x[0])
    latest_price = parsed_cny[-1][1]
    newest_dt = parsed_cny[-1][0]
    cutoff = newest_dt - timedelta(days=trend_days)
    in_range = [(dt, p) for dt, p in parsed_cny if dt >= cutoff]
    prices_in_range = [p for (_, p) in in_range]
    trend = calculate_trend_robust(prices_in_range, use_dynamic_sensitivity=True) if len(prices_in_range) >= 3 else 0
    return latest_price, trend, prices_in_range


def _load_rate_map() -> dict:
    """Load live exchange rates from writable config dir."""
    return get_live_exchange_rates()


def _record_listing_success(
    ctx,
    aid: str,
    name: str,
    list_price: float,
    listing_delay: float,
    *,
    display_price: Optional[float] = None,
    account_currency: str = "CNY",
    fx_rate: Optional[float] = None,
) -> None:
    """Append sale record with FX snapshot, mark purchase as listed, and sleep."""
    sale_rec = {
        "name": name,
        "goods_id": 0,
        "price": list_price,
        "at": time.time(),
        "assetid": aid or "",
        "account_currency": (account_currency or "CNY").upper(),
        "price_cny": round(float(list_price), 2),
    }
    if fx_rate and fx_rate > 0:
        sale_rec["fx_rate"] = round(float(fx_rate), 6)
    if display_price is not None and display_price > 0:
        sale_rec["price_local"] = round(float(display_price), 2)
    append_sale(sale_rec)
    if aid:
        purchases = ctx.state.get_purchases()
        for i, p in enumerate(purchases):
            if str(p.get("assetid") or "") == aid:
                patch = {
                    "listing": True,
                    "listing_status": None,
                    "trade_protected": False,
                    "pending_receipt": False,
                }
                if display_price is not None and display_price > 0:
                    patch["sale_price_local"] = round(float(display_price), 2)
                if list_price > 0:
                    patch["sale_price_cny"] = round(float(list_price), 2)
                if account_currency:
                    patch["account_currency"] = account_currency.upper()
                if fx_rate and fx_rate > 0:
                    patch["fx_rate"] = round(float(fx_rate), 6)
                db_id = p.get("_db_id")
                if db_id:
                    ctx.state.update_purchase_by_id(db_id, patch)
                else:
                    ctx.state.update_purchase(i, patch)
                break
        inv = ctx.state.get_inventory() or []
        inv_changed = False
        for it in inv:
            if isinstance(it, dict) and str(it.get("assetid") or "").strip() == aid:
                it["is_listing"] = True
                it["trade_protected"] = False
                it["can_sell"] = False
                inv_changed = True
        if inv_changed:
            ctx.state.set_inventory(inv)
    jittered_sleep(listing_delay)


# ---------------------------------------------------------------------------
# Phase sub-functions
# ---------------------------------------------------------------------------

def _resolve_steam_session(ctx: PipelineContext, cred_steam: dict):
    """Validate credentials and create a Steam market session.

    Returns ``(session, session_id_effective)`` or ``None`` if setup fails.
    """
    steam_id = cred_steam.get("steam_id")
    session_id = cred_steam.get("session_id")
    cookies = cred_steam.get("cookies")
    if not steam_id or not session_id or not cookies:
        ctx.log("未配置 Steam steam_id / session_id / cookies，跳过出售阶段", "warn", category="steam")
        return None
    session = create_market_session(cookies, steam_id)
    session_id_effective = session.cookies.get("sessionid") or session_id
    if not session_id_effective:
        ctx.log("Cookie 中无 sessionid，无法上架", "warn", category="steam")
        return None
    return session, session_id_effective


def _get_inventory(ctx: PipelineContext, items: Optional[list]) -> Optional[list]:
    """Return the inventory item list, scanning from Steam if *items* is ``None``.

    Attempts auto-relogin once on auth expiry.  Returns ``None`` when the
    inventory cannot be obtained and the sell phase should abort.
    """
    if items is not None:
        return items
    ok, items, err = scan_cs2_inventory()
    if not ok and err and ("登录已过期" in err or "重新登录" in err):
        ctx.log("Steam 登录已过期，尝试自动重新登录…", "warn", category="steam")
        try:
            from app.services.steam_auth import try_steam_auto_relogin
            relogin_ok, _, relogin_msg = try_steam_auto_relogin()
            if relogin_ok:
                ctx.log(f"自动重新登录成功: {relogin_msg}，重新获取库存", "info", category="steam")
                jittered_sleep(2, jitter_ratio=0.2)
                ok, items, err = scan_cs2_inventory()
            else:
                ctx.log(f"自动重新登录失败: {relogin_msg}", "warn", category="steam")
        except Exception as e:
            ctx.log(f"自动重新登录异常: {type(e).__name__} - {e}", "error", category="steam")
    if not ok:
        ctx.log(f"获取库存失败: {err}，跳过", "warn", category="steam")
        return None
    return items


def _build_listing_plan(
    ctx: PipelineContext,
    cfg: dict,
    session,
    sellable: list,
    sell_strategy: int,
    pipeline_cfg: dict,
    purchases_snapshot: list,
    ok_listings: bool,
    active_listing_ids: set,
    listing_assetid_to_name: dict,
    assetid_to_name_map: dict,
    account_currency: str,
    rate_map: dict,
    *,
    force_fresh_prices: bool = True,
) -> list:
    """Decide which sellable items to actually list and at what price.

    Returns a list of dicts ready for ``_submit_listings``.
    """
    wall_volume = int(pipeline_cfg.get("sell_price_wall_volume", 20))
    max_ignore = int(pipeline_cfg.get("sell_price_max_ignore_volume", 4))
    max_per_item = max(1, int(pipeline_cfg.get("max_listings_per_item", 5) or 5))
    sell_offset = float(pipeline_cfg.get("sell_price_offset", 0))
    trend_days = int(pipeline_cfg.get("sell_trend_days", 7))

    to_list_by_name: dict = defaultdict(int)
    skip_same_name_cap: dict = defaultdict(int)
    to_list = []
    seen_assetids: set = set()

    for it in sellable:
        if ctx.is_stop_requested():
            ctx.set_status("stopped", "已停止")
            return to_list

        name = it.get("name") or ""
        market_hash_name = (it.get("market_hash_name") or name).strip()
        aid = str(it.get("assetid", "")).strip()

        if aid in seen_assetids:
            continue
        seen_assetids.add(aid)
        if it.get("trade_protected") or str(it.get("contextid", "")) == "16" or not it.get("can_sell", True):
            ctx.log(f"[出售] {name} assetid={aid} 处于交易保护/不可出售状态，禁止上架", "info", category="steam")
            continue
        if not market_hash_name:
            ctx.log(f"[出售] 跳过无名物品 assetid={aid}", "info", category="steam")
            continue
        
        buy_record = _find_buy_record(purchases_snapshot, aid, market_hash_name)
        if not buy_record:
            ctx.log(f"[出售] {name} assetid={aid} 不在本地购买记录中（非倒余额库>存），为保护个人物品跳过出售", "info", category="steam")
            continue

        # Same-name in-steam cap check
        if ok_listings and listing_assetid_to_name:
            steam_same_name = sum(
                1 for lid in active_listing_ids
                if (listing_assetid_to_name.get(lid) or "").strip() == market_hash_name
            )
        elif ok_listings:
            steam_same_name = sum(
                1 for lid in active_listing_ids
                if (assetid_to_name_map.get(lid) or "").strip() == market_hash_name
            )
        else:
            steam_same_name = sum(
                1 for p in purchases_snapshot
                if p.get("listing") and ((p.get("market_hash_name") or p.get("name") or "").strip() == market_hash_name)
            )

        already_in_this_round = to_list_by_name.get(market_hash_name, 0)
        if steam_same_name + already_in_this_round >= max_per_item:
            skip_same_name_cap[market_hash_name] += 1
            continue

        quote_err = None
        quote_src = "steam"
        if force_fresh_prices:
            try:
                from app.shared_market import clear_all_market_price_caches
                clear_all_market_price_caches({market_hash_name})
            except Exception:
                pass
        try:
            orders_result = get_sell_orders_cny(
                session,
                market_hash_name,
                app_id=int(it.get("appid", 730)),
                use_cache=not force_fresh_prices,
                return_error=True,
            )
            if isinstance(orders_result, tuple) and len(orders_result) == 2:
                orders_data, orders_error = orders_result
            else:
                orders_data, orders_error = orders_result, None
        except Exception as e:
            orders_data, orders_error = None, f"{type(e).__name__} - {e}"
            ctx.log(f"[出售] {name} assetid={aid} 拉取卖单异常: {orders_error}", "error", category="steam")
        if not orders_data or not orders_data.get("sell_orders"):
            err_txt = str(orders_error or "")
            allow_fb_429 = bool(((cfg.get("data_source") or {}).get("allow_fallback_on_429", True)))
            if allow_fb_429:
                from app.services.market_router import get_market_router
                fb_orders = get_market_router().fetch_sell_data_fallback(market_hash_name, cfg)
                if fb_orders and fb_orders.get("sell_orders"):
                    orders_data = fb_orders
                    quote_src = str(fb_orders.get("source") or "official_api")
                    ctx.log(
                        f"[出售] {name} Steam 盘口未返回({err_txt or '异常'})，已切换官方 API 最新参考价 ¥{fb_orders['smart_price']:.2f}",
                        "info",
                        category="steam",
                    )
            if not orders_data or not orders_data.get("sell_orders"):
                ctx.log(f"[出售] {name} assetid={aid} 无法获取 Steam 卖单：{orders_error or '未知原因'}，跳过", "warn", category="steam")
                continue

        list_price, reason = compute_smart_list_price(
            orders_data["sell_orders"],
            wall_volume_threshold=wall_volume,
            max_ignore_volume=max_ignore,
            offset=sell_offset,
        )
        if list_price is None or list_price <= 0:
            ctx.log(f"[出售] {name} assetid={aid} 无法计算定价({reason})，跳过", "warn", category="steam")
            continue
        list_price = round(float(list_price), 2)

        # 价格变动复核日志（购入参考价 vs 最新实时 Steam 价 & 预估盈亏）
        try:
            buy_p = float((buy_record or {}).get("price") or 0)
            orig_mp = float((buy_record or {}).get("market_price") or 0)
            net_chk, _ = steam_net_proceeds_cny(list_price, account_currency=account_currency, rate_map=rate_map)
            net_val = float(net_chk or (list_price / 1.15))
            diff_txt = ""
            if orig_mp > 0:
                pct = ((list_price - orig_mp) / orig_mp) * 100.0
                diff_txt = f"购入参考 ¥{orig_mp:.2f} → 最新 ¥{list_price:.2f} ({pct:+.1f}%)"
            else:
                diff_txt = f"最新 Steam ¥{list_price:.2f}"
            if buy_p > 0 and net_val > 0:
                eff_disc = buy_p / net_val
                est_pl = net_val - buy_p
                ctx.log(
                    f"[出售复核] {name} | {diff_txt} | 税后净得 ¥{net_val:.2f} · 实际折率 {eff_disc:.4f} · 预估盈亏 {est_pl:+.2f} [{quote_src}]",
                    "warn" if est_pl < 0 else "info",
                    category="steam",
                )
        except Exception:
            pass
        trend = None
        profit_output = {}

        # Currency conversion for display
        display_price = list_price
        if account_currency != "CNY":
            rate = rate_map.get(account_currency)
            if not rate:
                # 汇率缺失时直接终止整批上架，避免以CNY数值直接提交非人民币账号造成大额亏损
                ctx.log(
                    f"[出售] 账号币种={account_currency}，但汇率文件缺少该币种数据，"
                    "无法安全定价，终止本次出售以防价格错误（可等汇率更新后重试）",
                    "error", category="steam",
                )
                return []
            display_price = round(list_price / rate, 2)
            ctx.debug(
                f"[出售] 账号币种={account_currency}, CNY={list_price:.2f} -> {account_currency}={display_price:.2f}",
                category="steam",
            )

        # Sell strategy 2/3: skip if rising trend
        if sell_strategy in (2, 3):
            _, trend, _ = _steam_latest_price_and_trend(market_hash_name, trend_days=trend_days)
            if trend is not None and trend > 0:
                ctx.log(f"[出售] {name} assetid={aid} 近{trend_days}天上升趋势，等待", "info", category="steam")
                continue

        # Sell strategy 3: exact post-tax ratio guard
        if sell_strategy == 3:
            buy_record = _find_buy_record(purchases_snapshot, aid, market_hash_name)
            if buy_record:
                buy_price = float(buy_record.get("price") or 0)
                market_price_at_buy = float(buy_record.get("market_price") or 0)
                if buy_price > 0 and market_price_at_buy > 0 and list_price > 0:
                    cur_net, _ = steam_net_proceeds_cny(list_price, account_currency=account_currency, rate_map=rate_map)
                    orig_net, _ = steam_net_proceeds_cny(market_price_at_buy, account_currency=account_currency, rate_map=rate_map)
                    current_ratio = buy_price / (cur_net if (cur_net and cur_net > 0) else (list_price / 1.15))
                    original_ratio = buy_price / (orig_net if (orig_net and orig_net > 0) else (market_price_at_buy / 1.15))
                    ratio_multiplier = float(pipeline_cfg.get("profit_ratio_multiplier", 1.05) or 1.05)
                    ratio_limit = original_ratio * ratio_multiplier
                    profit_output = {
                        "current_ratio": current_ratio,
                        "original_ratio": original_ratio,
                        "ratio_limit": ratio_limit,
                    }
                    if current_ratio > ratio_limit:
                        ctx.log(
                            f"[出售] 策略3不满足: {name} 当前买入/挂刀价比例({current_ratio:.4f}) "
                            f"高于 购入时买入/市场底价比例的{ratio_multiplier:.2f}倍({ratio_limit:.4f})，避免过低价格售出，跳过",
                            "info", category="steam",
                        )
                        continue
                    ctx.log(
                        f"[出售] 策略3满足: {name} 当前买入/挂刀价比例({current_ratio:.4f}) <= {ratio_limit:.4f}，允许出售",
                        "info", category="steam",
                    )

        custom_outputs = {
            "guard.max_listings_per_item": {
                "steam_same_name": steam_same_name,
                "round_same_name": already_in_this_round,
                "max_per_item": max_per_item,
            },
            "pricing.steam_wall_price": {
                "list_price": list_price,
                "reason": reason,
                "order_count": len(orders_data.get("sell_orders") or []),
            },
            "pricing.steam_wall_gap": {
                "list_price": list_price,
                "reason": reason,
                "order_count": len(orders_data.get("sell_orders") or []),
            },
            "pricing.price_offset": {"sell_price_offset": sell_offset},
            "guard.rising_trend_wait": {"trend": trend, "trend_days": trend_days},
            "guard.profit_ratio": profit_output,
        }
        custom_context = {
            "item": it,
            "buy_record": buy_record or {},
            "listing": {"list_price": list_price, "display_price": display_price},
            "config": cfg,
        }
        custom_results, blocking = evaluate_strategy_runtime_modules(
            cfg,
            "sell",
            "sell.listing_guard",
            context=custom_context,
            outputs=custom_outputs,
        )
        for result in custom_results:
            level = "warn" if result.get("status") in {"reject", "error"} else "info"
            ctx.log(
                f"[策略模块] {name} assetid={aid} {result.get('module_name')}: "
                f"{result.get('reason')} ({result.get('status')})",
                level,
                category="steam",
            )
        if blocking:
            continue

        price_cents = list_price_display_to_cents(display_price, account_currency)
        fx_rate_val = 1.0 if account_currency == "CNY" else float(rate_map.get(account_currency) or 0.0)
        to_list_by_name[market_hash_name] += 1
        n_this_name = to_list_by_name[market_hash_name]
        ctx.log(
            f"[出售] 列入待上架 assetid={aid} {name} 价格={list_price:.2f}"
            f"（该同名 Steam 在售 {steam_same_name}，本轮回第 {n_this_name} 件，上限 {max_per_item}）",
            "info", category="steam",
        )
        to_list.append({
            "it": it, "list_price": list_price, "reason": reason,
            "price_cents": price_cents, "market_hash_name": market_hash_name,
            "name": name, "aid": aid,
            "display_price": display_price,
            "account_currency": account_currency,
            "fx_rate": fx_rate_val if fx_rate_val > 0 else None,
        })

    if skip_same_name_cap:
        total_skip = sum(skip_same_name_cap.values())
        parts = [f"{n} x{c}" for n, c in sorted(skip_same_name_cap.items(), key=lambda x: -x[1])[:5]]
        if len(skip_same_name_cap) > 5:
            parts.append(f"等共 {len(skip_same_name_cap)} 种")
        ctx.log(f"[出售] 同名在售已达上限跳过 共 {total_skip} 件（{', '.join(parts)}）", "info", category="steam")

    return to_list


def _find_buy_record(purchases_snapshot: list, aid: str, market_hash_name: str) -> Optional[dict]:
    """Return the current purchase record that owns *aid*.

    A market name is not an ownership identifier: the inventory may contain a
    personal drop or a later acquisition with the same name as an old purchase.
    Automatic listing therefore fails closed unless a current, exact asset-id
    record exists.
    """
    aid = str(aid or "").strip()
    if not aid:
        return None

    for p in purchases_snapshot:
        if str(p.get("assetid") or "").strip() != aid:
            continue

        # Do not let stale/finished records authorize another listing.  These
        # checks also protect against a stale inventory snapshot immediately
        # after a listing or sale.
        sale_price = p.get("sale_price")
        if sale_price is not None:
            try:
                if float(sale_price) > 0:
                    continue
            except (TypeError, ValueError):
                continue
        if p.get("sold_at") not in (None, "", 0, 0.0):
            continue
        if p.get("pending_receipt") or p.get("listing"):
            continue
        return p
    return None


def _listing_response_body_preview(value: object, limit: int = 160) -> str:
    """Return a compact, bounded response excerpt suitable for logs."""
    if value is None:
        return "<empty>"
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    else:
        text = str(value)
    source_was_truncated = len(text) > max(limit * 4, 640)
    if source_was_truncated:
        text = text[: max(limit * 4, 640)]
    text = " ".join(text.split())
    if not text:
        return "<empty>"
    text = re.sub(
        r"(?i)\b(bearer)\s+[a-z0-9._~+/=-]+",
        r"\1 ***",
        text,
    )
    text = re.sub(
        (
            r"(?i)\b("
            r"steamloginsecure|sessionid|access[_-]?token|"
            r"refresh[_-]?token|token|cookie"
            r")(\s*[\"']?\s*[:=]\s*[\"']?)([^\"'\s,;&}<]+)"
        ),
        r"\1\2***",
        text,
    )
    if source_was_truncated or len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _parse_listing_response(out: object) -> tuple[Optional[dict], str]:
    """Validate a low-level listing response and return diagnostics on failure."""
    if out is None:
        return None, "无响应"
    if not isinstance(out, dict):
        return None, f"返回类型异常: {type(out).__name__}"

    status_code = out.get("status_code")
    status_label = str(status_code) if status_code is not None else "unknown"
    raw_text = out.get("text")
    _, data = parse_sell_response(raw_text)
    if data is None:
        return (
            None,
            f"HTTP {status_label}; body={_listing_response_body_preview(raw_text)}",
        )
    return data, ""


def _listing_response_message(data: dict, limit: int = 80) -> str:
    value = data.get("message")
    if value in (None, ""):
        return ""
    return _listing_response_body_preview(value, limit=limit)


def _listing_response_is_success(out: object, data: dict, message: str) -> bool:
    """Accept success only from the expected Steam HTTP response contract."""
    if not isinstance(out, dict) or out.get("status_code") != 200:
        return False
    message_lower = message.lower()
    return (
        data.get("success") is True
        or "pending confirmation" in message_lower
        or "already have a listing" in message_lower
    )


def _listing_rate_limited(ctx: PipelineContext, out: object) -> bool:
    if not isinstance(out, dict) or out.get("status_code") != 429:
        return False
    remaining = _listing_cooldown.defer(out.get("retry_after"))
    preview = _listing_response_body_preview(out.get("text"))
    ctx.log(
        f"[出售] 上架接口 HTTP 429; body={preview}，冷却约 {remaining:.0f}s，"
        "停止本批次，剩余物品未提交，不自动重试上架",
        "warn", category="steam",
    )
    return True


def _submit_listings(
    ctx: PipelineContext,
    to_list: list,
    session,
    session_id_effective: str,
    listing_delay: float,
) -> int:
    """POST listing requests to Steam and handle retries.

    Returns the count of successfully submitted listings.
    """
    remaining = _listing_cooldown.remaining()
    if remaining > 0:
        ctx.log(f"[出售] 上架接口冷却中，约 {remaining:.0f}s 后可重试，本批次未提交", "warn", category="steam")
        return 0
    listed = 0
    for entry in to_list:
        if ctx.is_stop_requested():
            ctx.set_status("stopped", "已停止")
            return listed

        it = entry["it"]
        list_price = entry["list_price"]
        reason = entry["reason"]
        price_cents = entry["price_cents"]
        name = entry["name"]
        aid = entry["aid"]

        ctx.log(f"[出售] 上架请求 {name} assetid={aid} 价格={list_price:.2f} ({reason})", "info", category="steam")

        def _do_list():
            return list_item(
                session, session_id_effective,
                int(it.get("appid", 730)),
                str(it.get("contextid") or "2"),
                str(it.get("assetid", "")),
                price_cents,
            )

        try:
            out = _do_list()
            if _listing_rate_limited(ctx, out):
                break
            data, response_error = _parse_listing_response(out)
            if data is None:
                ctx.log(
                    f"[出售] {name} assetid={aid} 上架响应异常: {response_error}",
                    "warn",
                    category="steam",
                )
                jittered_sleep(listing_delay)
                continue

            msg = _listing_response_message(data)
            msg_lower = msg.lower()

            if _listing_response_is_success(out, data, msg):
                listed += 1
                ctx.log(f"[出售] 已上架 assetid={aid} {name} 价格={list_price:.2f} ({reason})", "info", category="steam")
                _record_listing_success(
                    ctx, aid, name, list_price, listing_delay,
                    display_price=entry.get("display_price"),
                    account_currency=entry.get("account_currency") or "CNY",
                    fx_rate=entry.get("fx_rate"),
                )
                continue

            if "previous action completes" in msg_lower or "until your previous" in msg_lower:
                ctx.log(f"[出售] {name} assetid={aid} 前一操作未完成，等待 5s 后重试", "info", category="steam")
                jittered_sleep(5)
                out2 = _do_list()
                if _listing_rate_limited(ctx, out2):
                    break
                data2, retry_error = _parse_listing_response(out2)
                if data2 is None:
                    ctx.log(
                        f"[出售] {name} assetid={aid} 上架重试响应异常: {retry_error}",
                        "warn",
                        category="steam",
                    )
                else:
                    msg2 = _listing_response_message(data2).lower()
                    if _listing_response_is_success(out2, data2, msg2):
                        listed += 1
                        ctx.log(f"[出售] 已上架 assetid={aid} {name} 价格={list_price:.2f} ({reason}) [重试成功]", "info", category="steam")
                        _record_listing_success(
                            ctx, aid, name, list_price, listing_delay,
                            display_price=entry.get("display_price"),
                            account_currency=entry.get("account_currency") or "CNY",
                            fx_rate=entry.get("fx_rate"),
                        )
                        continue

            response_preview = (
                _listing_response_body_preview(out.get("text"))
                if isinstance(out, dict)
                else type(out).__name__
            )
            ctx.log(f"[出售] 上架失败 assetid={aid} {name}: {msg or response_preview}", "warn", category="steam")
        except Exception as ex:
            error_detail = _listing_response_body_preview(ex)
            ctx.log(f"[出售] 上架时发生未捕获异常 assetid={aid} {name}: {type(ex).__name__} - {error_detail}", "error", category="steam")

        jittered_sleep(listing_delay)

    return listed


def _auto_confirm_listings(ctx: PipelineContext, cfg: dict, steam_id: str, cookies: str) -> None:
    """Confirm pending Steam Guard confirmations after listing, if configured."""
    steam_confirm_cfg = cfg.get("steam_confirm") or {}
    if not bool(steam_confirm_cfg.get("enabled")):
        return
    identity_secret = (steam_confirm_cfg.get("identity_secret") or "").strip()
    device_id = (steam_confirm_cfg.get("device_id") or "").strip()
    if not identity_secret or not device_id:
        ctx.log("[确认] 已开启自动确认，但 identity_secret/device_id 未配置，跳过", "warn", category="steam")
        return
    jittered_sleep(2)
    ctx.log("[确认] 正在检查待确认列表…", "info", category="steam")
    okc, n, errc = auto_confirm_once(
        identity_secret=identity_secret,
        device_id=device_id,
        steam_id=str(steam_id),
        cookies=str(cookies),
    )
    from app.desktop_notify import notify_steam_confirmations
    if okc:
        ctx.log(f"[确认] 已自动确认 {n} 项", "info", category="steam")
        if n > 0:
            notify_steam_confirmations([], auto_confirmed=n)
    else:
        ctx.log(f"[确认] 自动确认失败: {errc}", "warn", category="steam")
        notify_steam_confirmations([], error=str(errc or "自动确认失败"))


# ---------------------------------------------------------------------------
# Sell phase orchestrator
# ---------------------------------------------------------------------------

def _run_sell_phase_impl(
    cfg: dict,
    state,
    flow_id: str,
    items: Optional[list] = None,
    *,
    force_fresh_prices: bool = True,
) -> None:
    cfg = apply_strategy_to_config(cfg, "sell")
    pipeline_cfg = cfg.get("pipeline", {})
    verbose = bool(pipeline_cfg.get("verbose_debug", False))
    ctx = PipelineContext(state, flow_id, verbose=verbose)
    sell_strategy = int(pipeline_cfg.get("sell_strategy", 1))

    if sell_strategy == 4:
        ctx.log("策略4 暂停自动出售，跳过", "info")
        return

    cred_steam = get_steam_credentials()
    session_result = _resolve_steam_session(ctx, cred_steam)
    if session_result is None:
        return
    session, session_id_effective = session_result

    items = _get_inventory(ctx, items)
    if items is None:
        return

    protected_items = [
        it for it in items
        if it.get("trade_protected") or str(it.get("contextid", "")) == "16"
    ]
    if protected_items:
        ctx.log(
            f"[出售] 检测到 {len(protected_items)} 件物品处于 Steam 7天交易保护期（含 contextid=16），已禁止出售",
            "info",
            category="steam",
        )
    sellable = [
        it for it in items
        if it.get("can_sell") and not it.get("trade_protected") and str(it.get("contextid", "")) != "16"
    ]
    if not sellable:
        ctx.log("当前无可出售物品", "info", category="steam")
        return

    listing_delay = max(1, int(pipeline_cfg.get("listing_delay_seconds", 3) or 3))
    steam_debug = bool(pipeline_cfg.get("verbose_debug") or pipeline_cfg.get("steam_listings_debug"))
    debug_fn = (lambda m: ctx.log(m, "debug", category="steam")) if steam_debug else None

    ok_listings, active_listing_ids, err_listings, listing_assetid_to_name = fetch_my_listings(
        cred_steam.get("cookies"), debug_fn=debug_fn
    )
    if ok_listings:
        ctx.log(f"[出售] Steam 在售列表拉取成功，共 {len(active_listing_ids)} 个在售", "info", category="steam")
    else:
        ctx.log(f"[出售] Steam 在售列表拉取失败: {err_listings or '未知'}，同名在售校验将按本地购买记录", "warn", category="steam")

    purchases_snapshot = ctx.state.get_purchases()
    account = get_current_account()
    if account is None:
        # 工厂重置后账号列表为空，直接跳过出售避免以错误币种上架
        ctx.log("[出售] 无有效账号（可能刚执行了出厂重置），跳过本次出售", "warn", category="steam")
        return
    account_currency_cached = (account.get("currency_code") or "").strip().upper()
    region_check = refresh_account_region_currency(
        account.get("id"),
        cookies_raw=cred_steam.get("cookies", ""),
    )
    if not region_check.get("ok"):
        ctx.log(
            "[出售] 无法实时确认 Steam 账号结算币种，已拒绝上架，"
            f"防止跨区价格误卖。原因: {region_check.get('error') or '未知原因'}",
            "error",
            category="steam",
        )
        return
    account_currency = (region_check.get("currency_code") or "").strip().upper()
    account_region = (region_check.get("region_code") or "").strip().upper()
    if not account_currency:
        ctx.log(
            "[出售] Steam 未返回结算币种，已拒绝上架，防止跨区价格误卖。",
            "error",
            category="steam",
        )
        return
    if account_currency_cached and account_currency_cached != account_currency:
        ctx.log(
            f"[出售] 检测到账号币种变化: 缓存={account_currency_cached} 实时={account_currency}，"
            "已更新并使用实时币种定价。",
            "warn",
            category="steam",
        )
    if account_region:
        ctx.debug(
            f"[出售] 账号地区按结算币种派生: 币种={account_currency} 地区={account_region}",
            category="steam",
        )
    rate_map = _load_rate_map()

    assetid_to_name_map = {
        str(p.get("assetid") or "").strip(): (p.get("market_hash_name") or p.get("name") or "").strip()
        for p in purchases_snapshot if str(p.get("assetid") or "").strip()
    }

    ctx.log(
        f"策略{sell_strategy}，可出售 {len(sellable)} 件"
        f"（智能定价：墙+断层；上架间隔={listing_delay}s）",
        "info", category="steam",
    )

    to_list = _build_listing_plan(
        ctx, cfg, session, sellable, sell_strategy, pipeline_cfg,
        purchases_snapshot, ok_listings, active_listing_ids,
        listing_assetid_to_name, assetid_to_name_map, account_currency, rate_map,
        force_fresh_prices=force_fresh_prices,
    )

    if not to_list:
        ctx.debug("[出售] 本轮回无需上架", category="steam")
        return

    ctx.log(f"[出售] 开始上架 {len(to_list)} 件", "info", category="steam")
    listed = _submit_listings(ctx, to_list, session, session_id_effective, listing_delay)

    if listed:
        ctx.log(f"[出售] 本轮回共上架 {listed} 件，等待下一轮", "info", category="steam")
        from app.desktop_notify import notify_task_finished
        notify_task_finished(f"自动上架完成，本轮已提交上架 {listed} 件饰品至 Steam 市场")
        _auto_confirm_listings(ctx, cfg, cred_steam.get("steam_id", ""), cred_steam.get("cookies", ""))


def _run_sell_phase(
    cfg: dict,
    state,
    flow_id: str,
    items: Optional[list] = None,
    *,
    force_fresh_prices: bool = True,
) -> None:
    if not _sell_phase_lock.acquire(blocking=False):
        state.log("[出售] 已有出售任务在执行，本次跳过", "info", category="steam", flow_id=flow_id)
        return
    try:
        _run_sell_phase_impl(cfg, state, flow_id, items, force_fresh_prices=force_fresh_prices)
    finally:
        _sell_phase_lock.release()


def _resolve_currency_and_fx(
    cookies_raw: str,
    *,
    prefer_cached: bool = False,
) -> tuple[bool, str, float, str, str]:
    """Return (ok, account_currency, fx_rate, currency_symbol, error)."""
    from app.gift_engine import _CODE_TO_CURRENCY_ID, _CURRENCY_MAP
    account = get_current_account()
    if account is None:
        return False, "CNY", 1.0, "¥", "无有效账号，请先选择或同步 Steam 账号"
    region_check = refresh_account_region_currency(
        account.get("id"),
        cookies_raw=cookies_raw,
        prefer_cached=prefer_cached,
    )
    if not region_check.get("ok"):
        return False, "CNY", 1.0, "¥", str(region_check.get("error") or "无法确认 Steam 账号币种")
    cur = str(region_check.get("currency_code") or "").strip().upper()
    if not cur:
        return False, "CNY", 1.0, "¥", "Steam 未返回账号结算币种"
    rate_map = _load_rate_map()
    if cur == "CNY":
        fx = 1.0
    else:
        fx = float(rate_map.get(cur) or 0.0)
        if fx <= 0:
            return False, cur, 0.0, cur, f"缺少 {cur} 实时汇率，暂不能安全换算价格，请先等待汇率同步"
    cid = _CODE_TO_CURRENCY_ID.get(cur, 23)
    sym = _CURRENCY_MAP.get(cid, (cur, "¥"))[1]
    return True, cur, fx, sym, ""


def preview_oneclick_listings(
    assetids: Optional[list] = None,
    *,
    include_non_purchased: bool = False,
    force_refresh: bool = True,
) -> dict:
    """Scan live inventory & fresh Steam prices to build a price-recheck preview for One-Click Listing."""
    from app.shared_market import (
        batch_fetch_official_api_quotes,
        clear_all_market_price_caches,
        fetch_latest_sell_quote,
    )
    from app.services.market_router import get_market_router
    from steam.market_orders import compute_smart_list_price
    from app.state import set_inventory, log as state_log

    cfg = merge(DEFAULTS, load_app_config_validated())
    cred_steam = get_steam_credentials()
    cookies = cred_steam.get("cookies") or ""
    steam_id = str(cred_steam.get("steam_id") or "").strip()
    session_id = str(cred_steam.get("session_id") or "").strip()
    if not steam_id or not cookies:
        return {"ok": False, "auth_expired": True, "error": "Steam 会话未配置或已退出，请先登录 Steam"}

    inv_warning = ""
    ok_inv, items, err_inv = scan_cs2_inventory()
    if (not ok_inv or items is None) and err_inv and ("登录已过期" in err_inv or "重新登录" in err_inv):
        try:
            from app.services.steam_auth import try_steam_auto_relogin
            relogin_ok, _st_code, _relogin_msg = try_steam_auto_relogin()
            if relogin_ok:
                cred_steam = get_steam_credentials()
                cookies = cred_steam.get("cookies") or cookies
                steam_id = str(cred_steam.get("steam_id") or steam_id).strip()
                session_id = str(cred_steam.get("session_id") or session_id).strip()
                ok_inv, items, err_inv = scan_cs2_inventory()
        except Exception:
            pass
    is_auth_err = bool(err_inv and ("登录已过期" in err_inv or "未配置" in err_inv or "重新登录" in err_inv))
    if not ok_inv or items is None:
        cached_inv = get_state().get_inventory() or []
        if cached_inv and not is_auth_err:
            items = list(cached_inv)
            inv_warning = f"实时库存拉取受限（{err_inv}），已使用最近缓存库存"
        else:
            out_err = {"ok": False, "error": err_inv or "拉取实时 CS2 库存失败"}
            if is_auth_err:
                out_err["auth_expired"] = True
            return out_err
    else:
        set_inventory(items)

    cur_ok, acc_cur, fx_rate, sym, cur_err = _resolve_currency_and_fx(cookies, prefer_cached=True)
    if not cur_ok:
        return {"ok": False, "error": cur_err}
    rate_map = _load_rate_map()

    active_ids = set()
    ok_l = False
    try:
        ok_l, a_ids, _err_l, _ = fetch_my_listings(cookies, bypass_cooldown=True)
        if ok_l and a_ids:
            active_ids = set(a_ids)
    except Exception:
        pass

    try:
        from app.receipt_sync import sync_trade_protection_and_reversals
        from app.state import get_purchases as _gp, update_purchase_by_id as _up
        sync_trade_protection_and_reversals(
            _gp, _up, items, active_listing_ids=active_ids if ok_l else None
        )
    except Exception:
        pass

    purchases_snapshot = get_state().get_purchases() or []
    try:
        from app.sync_sold import _fill_assetid_from_inventory
        filled_aids = _fill_assetid_from_inventory(purchases_snapshot, items)
        if filled_aids > 0:
            get_state().replace_transactions(purchases_snapshot, get_state().get_sales() or [])
            purchases_snapshot = get_state().get_purchases() or []
    except Exception:
        pass

    purchase_by_aid = {}
    for p in purchases_snapshot:
        aid_p = str(p.get("assetid") or "").strip()
        if not aid_p or p.get("reversed"):
            continue
        if p.get("sale_price") is not None and float(p.get("sale_price") or 0) > 0:
            continue
        purchase_by_aid[aid_p] = p

    selected_set = {str(x).strip() for x in (assetids or []) if str(x or "").strip()}
    use_selected = len(selected_set) > 0
    if use_selected:
        include_non_purchased = True

    session = create_market_session(cookies, steam_id)
    if session_id and not session.cookies.get("sessionid"):
        session.cookies.set("sessionid", session_id)

    candidates = []
    skipped = []
    all_sellable_count = 0
    for it in items:
        aid = str(it.get("assetid") or "").strip()
        if not aid:
            continue
        mhn = (it.get("market_hash_name") or it.get("name") or "").strip()
        if not mhn:
            continue
        is_sel = (not use_selected) or (aid in selected_set)
        if it.get("trade_protected") or str(it.get("contextid") or "") == "16":
            if is_sel and use_selected:
                skipped.append({"assetid": aid, "name": mhn, "reason": "处于 Steam 7 天交易保护期"})
            continue
        if not it.get("can_sell"):
            if is_sel and (use_selected or aid in purchase_by_aid):
                skipped.append({"assetid": aid, "name": mhn, "reason": "当前不可在 Steam 市场上出售"})
            continue
        if aid in active_ids or (aid in purchase_by_aid and purchase_by_aid[aid].get("listing")):
            if is_sel and (use_selected or aid in purchase_by_aid):
                skipped.append({"assetid": aid, "name": mhn, "reason": "已在 Steam 市场寄售中"})
            continue
        all_sellable_count += 1
        if use_selected and aid not in selected_set:
            continue
        buy_rec = purchase_by_aid.get(aid)
        if not buy_rec and not include_non_purchased:
            continue
        candidates.append((it, mhn, buy_rec))

    unique_names = {mhn for _, mhn, _ in candidates}
    if force_refresh and unique_names:
        clear_all_market_price_caches(unique_names)

    quotes_by_name = {}
    router = get_market_router()
    if unique_names and router.prefer_api_over_steam(cfg or {}):
        pipe_cfg = (cfg or {}).get("pipeline") or {}
        wall_volume = int(pipe_cfg.get("sell_price_wall_volume", 20))
        max_ignore = int(pipe_cfg.get("sell_price_max_ignore_volume", 4))
        sell_offset = float(pipe_cfg.get("sell_price_offset", 0))
        off_quotes = batch_fetch_official_api_quotes(
            unique_names,
            cfg=cfg,
            force_refresh=force_refresh,
        )
        for mhn, q_info in (off_quotes or {}).items():
            off_p = float((q_info or {}).get("sell_price") or 0)
            off_buy = (q_info or {}).get("buy_price")
            sell_num = max(10, int((q_info or {}).get("sell_num") or 10))
            if off_p <= 0:
                continue
            lp, reason = compute_smart_list_price(
                [(off_p, sell_num)],
                wall_volume_threshold=wall_volume,
                max_ignore_volume=max_ignore,
                min_step=0.01,
                offset=sell_offset,
            )
            if lp is not None and lp > 0:
                buy1_cny = round(float(off_buy), 2) if (off_buy is not None and float(off_buy) > 0) else None
                quotes_by_name[mhn] = {
                    "ok": True,
                    "list_price": round(float(lp), 2),
                    "lowest_price": round(float(off_p), 2),
                    "sell1_price": round(float(off_p), 2),
                    "buy1_price": buy1_cny,
                    "reason": str(reason or ""),
                    "source": str((q_info or {}).get("source") or "official_api"),
                    "sell_orders": [(round(float(off_p), 2), sell_num)],
                    "buy_orders": [(buy1_cny, 1)] if buy1_cny else [],
                    "error": "",
                }

    for mhn in sorted(unique_names):
        if mhn in quotes_by_name:
            continue
        quotes_by_name[mhn] = fetch_latest_sell_quote(
            session,
            mhn,
            cfg=cfg,
            app_id=730,
            force_refresh=force_refresh,
            allow_fallback=True,
            request_delay=0.25,
        )

    preview_items = []
    for it, mhn, buy_rec in candidates:
        aid = str(it.get("assetid") or "").strip()
        q = quotes_by_name.get(mhn) or {}
        list_price_cny = q.get("list_price")
        sell1_cny = q.get("sell1_price") or q.get("lowest_price")
        buy1_cny = q.get("buy1_price")

        def _to_local(cny_val):
            if cny_val is None or float(cny_val) <= 0:
                return None
            return round(float(cny_val) if acc_cur == "CNY" else (float(cny_val) / fx_rate), 2)

        display_price = _to_local(list_price_cny)
        sell1_local = _to_local(sell1_cny)
        buy1_local = _to_local(buy1_cny)

        buy_price = float(buy_rec.get("price") or 0) if buy_rec else None
        orig_mp = float(buy_rec.get("market_price") or 0) if (buy_rec and buy_rec.get("market_price") is not None) else None
        price_change_pct = None
        if orig_mp and orig_mp > 0 and list_price_cny and list_price_cny > 0:
            price_change_pct = round(((list_price_cny - orig_mp) / orig_mp) * 100.0, 2)

        net_local = None
        net_cny = None
        fee_local = None
        fee_cny = None
        eff_fee_pct = None
        est_profit = None
        eff_disc = None
        if display_price and display_price > 0:
            net_local_raw = cents_to_yuan(list_price_display_to_cents(display_price, acc_cur))
            if net_local_raw > 0:
                net_local = round(float(net_local_raw), 2)
                net_cny_raw = net_local_raw if acc_cur == "CNY" else (net_local_raw * fx_rate)
                net_cny = round(float(net_cny_raw), 2)
                fee_local = round(max(0.0, display_price - net_local), 2)
                fee_cny = round(max(0.0, (list_price_cny or display_price) - net_cny), 2)
                eff_fee_pct = round((1.0 - (net_local_raw / display_price)) * 100.0, 2)
                if buy_price and buy_price > 0 and net_cny_raw > 0:
                    est_profit = round(net_cny_raw - buy_price, 2)
                    eff_disc = round(buy_price / net_cny_raw, 4)

        warnings = []
        if not q.get("ok"):
            warnings.append(q.get("error") or "未取到最新市场价（可手动填写标价）")
        if price_change_pct is not None and abs(price_change_pct) >= 5.0:
            direction = "上涨" if price_change_pct > 0 else "下跌"
            warnings.append(f"较买入参考价{direction} {abs(price_change_pct):.1f}%")
        if est_profit is not None and est_profit < 0:
            warnings.append(f"按最新价售出预估亏损 ¥{abs(est_profit):.2f}")

        preview_items.append({
            "assetid": aid,
            "name": mhn,
            "appid": int(it.get("appid", 730)),
            "contextid": str(it.get("contextid") or "2"),
            "in_purchases": buy_rec is not None,
            "buy_price": round(buy_price, 2) if buy_price else None,
            "orig_market_price": round(orig_mp, 2) if orig_mp else None,
            "sell1_price_cny": round(float(sell1_cny), 2) if (sell1_cny and float(sell1_cny) > 0) else None,
            "sell1_price_local": sell1_local,
            "buy1_price_cny": round(float(buy1_cny), 2) if (buy1_cny and float(buy1_cny) > 0) else None,
            "buy1_price_local": buy1_local,
            "latest_price_cny": list_price_cny,
            "display_price": display_price,
            "account_currency": acc_cur,
            "currency_symbol": sym,
            "fx_rate": round(fx_rate, 6),
            "price_change_pct": price_change_pct,
            "net_proceeds_local": net_local,
            "net_proceeds_cny": net_cny,
            "fee_local": fee_local,
            "fee_cny": fee_cny,
            "effective_fee_pct": eff_fee_pct,
            "effective_discount": eff_disc,
            "est_profit_cny": est_profit,
            "price_source": q.get("source") or "",
            "price_reason": q.get("reason") or "",
            "price_warning": "；".join(warnings),
        })

    state_log(
        f"[一键上架预览] 扫描可售 {len(preview_items)} 件（全库存可售 {all_sellable_count} 件，跳过 {len(skipped)} 件），已完成最新 Steam 价格复核",
        "info",
        category="steam",
    )
    return {
        "ok": True,
        "account_currency": acc_cur,
        "currency_symbol": sym,
        "fx_rate": round(fx_rate, 6),
        "sell_strategy": int(((cfg or {}).get("pipeline") or {}).get("sell_strategy", 1)),
        "include_non_purchased": bool(include_non_purchased),
        "all_sellable_count": all_sellable_count,
        "inventory_warning": inv_warning,
        "items": preview_items,
        "skipped": skipped,
        "fetched_at": time.time(),
    }


def execute_oneclick_listings(
    items_req: list,
    *,
    auto_confirm: bool = True,
) -> dict:
    """Validate live sellability & submit one-click Steam Market listings with optional auto-confirm."""
    if not items_req:
        return {"ok": False, "error": "请先选择至少一件要上架的饰品"}
    if not _sell_phase_lock.acquire(blocking=False):
        return {"ok": False, "error": "当前已有自动出售或上架任务正在运行，请稍候再试"}

    try:
        from app.shared_market import fetch_latest_sell_quote
        from app.desktop_notify import notify_task_finished, notify_steam_confirmations

        cfg = merge(DEFAULTS, load_app_config_validated())
        pipe_cfg = cfg.get("pipeline", {})
        listing_delay = max(1, int(pipe_cfg.get("listing_delay_seconds", 2) or 2))
        ctx = PipelineContext(get_state(), "oneclick_sell", verbose=bool(pipe_cfg.get("verbose_debug", False)))

        cred_steam = get_steam_credentials()
        session_result = _resolve_steam_session(ctx, cred_steam)
        if session_result is None:
            return {"ok": False, "error": "Steam 会话无效或缺少 sessionid，请重新登录 Steam"}
        session, session_id_effective = session_result

        ok_inv, inv_items, err_inv = scan_cs2_inventory()
        if not ok_inv or inv_items is None:
            return {"ok": False, "error": err_inv or "拉取实时 CS2 库存失败"}
        ctx.state.set_inventory(inv_items)
        inv_by_aid = {str(it.get("assetid") or "").strip(): it for it in inv_items if it.get("assetid")}

        cur_ok, acc_cur, fx_rate, _sym, cur_err = _resolve_currency_and_fx(cred_steam.get("cookies", ""))
        if not cur_ok:
            return {"ok": False, "error": cur_err}

        to_list = []
        failed_results = []
        seen_aids = set()
        for raw in items_req:
            if not isinstance(raw, dict):
                continue
            aid = str(raw.get("assetid") or "").strip()
            if not aid or aid in seen_aids:
                continue
            seen_aids.add(aid)
            it = inv_by_aid.get(aid)
            if not it:
                failed_results.append({"assetid": aid, "ok": False, "error": "物品已不在当前库存中"})
                continue
            mhn = (it.get("market_hash_name") or it.get("name") or "").strip()
            if it.get("trade_protected") or str(it.get("contextid") or "") == "16":
                failed_results.append({"assetid": aid, "name": mhn, "ok": False, "error": "处于 Steam 7 天交易保护期，禁止上架"})
                continue
            if not it.get("can_sell"):
                failed_results.append({"assetid": aid, "name": mhn, "ok": False, "error": "当前不可出售"})
                continue

            display_price = None
            list_price_cny = None
            reason = "确认复核价格"
            req_disp = raw.get("display_price")
            req_cny = raw.get("price_cny")
            try:
                if req_disp is not None and float(req_disp) > 0:
                    display_price = round(float(req_disp), 2)
                    list_price_cny = round(display_price if acc_cur == "CNY" else display_price * fx_rate, 2)
                elif req_cny is not None and float(req_cny) > 0:
                    list_price_cny = round(float(req_cny), 2)
                    display_price = round(list_price_cny if acc_cur == "CNY" else list_price_cny / fx_rate, 2)
            except (TypeError, ValueError):
                display_price = None

            if not display_price or display_price <= 0:
                q = fetch_latest_sell_quote(session, mhn, cfg=cfg, force_refresh=True, allow_fallback=True, request_delay=0.45)
                if not q.get("ok") or not q.get("list_price"):
                    failed_results.append({"assetid": aid, "name": mhn, "ok": False, "error": q.get("error") or "无法获取最新价格"})
                    continue
                list_price_cny = float(q["list_price"])
                display_price = round(list_price_cny if acc_cur == "CNY" else list_price_cny / fx_rate, 2)
                reason = q.get("reason") or "最新实时定价"

            price_cents = list_price_display_to_cents(display_price, acc_cur)
            to_list.append({
                "it": it,
                "list_price": round(float(list_price_cny), 2),
                "reason": reason,
                "price_cents": price_cents,
                "market_hash_name": mhn,
                "name": mhn,
                "aid": aid,
                "display_price": display_price,
                "account_currency": acc_cur,
                "fx_rate": fx_rate if fx_rate > 0 else None,
            })

        if not to_list:
            return {
                "ok": False,
                "listed": 0,
                "failed": len(failed_results),
                "results": failed_results,
                "error": failed_results[0]["error"] if failed_results else "没有可提交上架的物品",
            }

        ctx.log(f"[一键上架] 开始提交上架 {len(to_list)} 件饰品", "info", category="steam")
        listed = _submit_listings(ctx, to_list, session, session_id_effective, listing_delay)
        confirm_msg = ""
        if listed > 0:
            notify_task_finished(f"一键上架已提交 {listed}/{len(to_list)} 件饰品至 Steam 市场")
            if auto_confirm:
                sc_cfg = cfg.get("steam_confirm") or {}
                id_sec = (sc_cfg.get("identity_secret") or "").strip()
                dev_id = (sc_cfg.get("device_id") or "").strip()
                if id_sec and dev_id:
                    jittered_sleep(1.5)
                    okc, nc, errc = auto_confirm_once(
                        identity_secret=id_sec,
                        device_id=dev_id,
                        steam_id=str(cred_steam.get("steam_id") or ""),
                        cookies=str(cred_steam.get("cookies") or ""),
                    )
                    if okc:
                        confirm_msg = f"已自动确认 {nc} 项" if nc else "无新增待确认项"
                        if nc > 0:
                            notify_steam_confirmations([], auto_confirmed=nc)
                    else:
                        confirm_msg = f"自动确认失败: {errc}"
                        notify_steam_confirmations([], error=str(errc or "自动确认失败"))
                else:
                    confirm_msg = "未同步令牌确认密钥，请前往「确认」页手动确认挂单"

        return {
            "ok": listed > 0 or len(failed_results) == 0,
            "listed": listed,
            "requested": len(items_req),
            "failed": len(to_list) - listed + len(failed_results),
            "confirm_message": confirm_msg,
            "results": failed_results,
        }
    finally:
        _sell_phase_lock.release()


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def run_sell_phase_on_inventory_update(items: list, *, force_fresh_prices: bool = True) -> None:
    cfg = merge(DEFAULTS, load_app_config_validated())
    state = get_state()
    t = threading.Thread(
        target=_run_sell_phase,
        args=(cfg, state, "inventory"),
        kwargs={"items": items, "force_fresh_prices": force_fresh_prices},
        daemon=True,
    )
    t.start()
