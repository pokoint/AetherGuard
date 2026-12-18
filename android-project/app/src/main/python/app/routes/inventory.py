"""Inventory routes."""
from fastapi import APIRouter
from pydantic import BaseModel, Field
from typing import Optional
from app.state import get_inventory, is_steam_background_allowed, log, set_inventory
from app.inventory_cs2 import scan_cs2_inventory
from app.pipeline import run_sell_phase_on_inventory_update
from app.config_loader import get_steam_credentials, load_app_config_validated
from app.shared_market import get_steam_smart_price_cny, batch_fetch_prices
router = APIRouter()


class InventoryPurchasePreview(BaseModel):
    assetids: list[str] = Field(default_factory=list, max_items=500)
    sync_buff: bool = True


class InventoryPurchaseItem(BaseModel):
    assetid: str
    price: Optional[float] = None
    market_price: Optional[float] = Field(default=None, ge=0.01, allow_inf_nan=False)
    purchased_at: Optional[float] = Field(default=None, ge=946684800, allow_inf_nan=False)


class InventoryPurchaseImport(BaseModel):
    items: list[InventoryPurchaseItem] = Field(default_factory=list, max_items=500)


def _selected_inventory(assetids):
    inventory = {str(item.get("assetid") or ""): item for item in get_inventory()}
    ids = list(dict.fromkeys(str(value).strip() for value in assetids))
    if not ids or any(not value or value not in inventory for value in ids):
        raise ValueError("所选物品已不在库存中，请刷新库存后重试")
    return [inventory[value] for value in ids]


@router.post("/api/inventory/holdings/preview")
def api_inventory_holdings_preview(body: InventoryPurchasePreview):
    from app.state import get_purchases
    from app.inventory_holdings import match_buff_purchases, positive_price, buff_commodity_prices, buff_purchase_reference
    from buff import BuffAuthExpired, BuffRateLimited, BuffVerificationRequired, BuffRequestBlocked
    from buff.buyer import BuffPurchaseHistoryError
    from requests.exceptions import RequestException
    try:
        items = _selected_inventory(body.assetids)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    existing = {str(p.get("assetid") or "").strip() for p in get_purchases()}
    pending = [item for item in items if str(item["assetid"]) not in existing]
    matches, commodity_prices, warning = {}, {}, ""
    if body.sync_buff and pending:
        from app.config_loader import get_buff_credentials
        from app.services.buff_client import create_buff_client_from_config
        credentials = get_buff_credentials()
        if not credentials.get("cookies"):
            warning = "未配置 BUFF 登录，请手动填写购入价或登录后同步"
        else:
            client = None
            try:
                client = create_buff_client_from_config(credentials, load_app_config_validated())
                orders = []
                for page in range(1, 11):
                    data = client.get_purchase_history_page(page)
                    rows = data["items"]
                    orders.extend(rows)
                    total_pages = int(data.get("total_page") or 0)
                    if not rows or (total_pages > 0 and page >= total_pages) or (not total_pages and len(rows) < 50):
                        break
                else:
                    warning = f"已查询最近 {len(orders)} 条 BUFF 购入记录，较早的物品请手动填价"
                matches = match_buff_purchases(pending, orders, str(get_steam_credentials().get("steam_id") or ""), get_inventory())
                commodity_prices = buff_commodity_prices(
                    [item for item in pending if str(item["assetid"]) not in matches],
                    orders, str(get_steam_credentials().get("steam_id") or ""),
                )
            except BuffAuthExpired:
                warning = "BUFF 登录已过期，请重新登录后同步；也可直接手动填价"
            except BuffRateLimited as exc:
                warning = f"BUFF 请求频率受限，请约 {max(1, int(exc.retry_after))} 秒后重试；也可直接手动填价"
            except BuffVerificationRequired:
                warning = "BUFF 要求安全验证，请在 BUFF 页面完成验证后重试；也可直接手动填价"
            except BuffRequestBlocked:
                warning = "BUFF 请求暂被保护策略阻止，请稍后重试；也可直接手动填价"
            except BuffPurchaseHistoryError as exc:
                warning = f"{exc}；也可直接手动填价"
            except RequestException:
                warning = "BUFF 购入记录查询遇到网络错误，请稍后重试；也可直接手动填价"
            except Exception as exc:
                log(f"BUFF 购入记录处理失败（{type(exc).__name__}）", "warn", category="buff")
                warning = "BUFF 购入记录处理失败，请查看调试日志；也可直接手动填价"
            finally:
                if client is not None:
                    client.close()
    preview = []
    for item in items:
        assetid = str(item["assetid"])
        cost = {"price": None, "source": "manual", "price_candidates": [],
                "purchase_candidates": [], "purchased_at": None, "market_price": None}
        if assetid in matches:
            cost.update(price=positive_price(matches[assetid].get("price")), source="buff")
            cost.update(buff_purchase_reference(matches[assetid]))
        elif assetid in commodity_prices:
            cost.update(commodity_prices[assetid])
        preview.append({"assetid": assetid, "name": item.get("name") or item.get("market_hash_name"),
                        "exists": assetid in existing, **cost})
    from app.purchase_market import enrich_purchase_market_prices
    market_warning = enrich_purchase_market_prices(preview, {
        str(item["assetid"]): item.get("market_hash_name") or item.get("name") for item in items
    })
    return {"ok": True, "warning": "；".join(filter(None, [warning, market_warning])), "items": preview}


@router.post("/api/inventory/holdings")
def api_inventory_add_holdings(body: InventoryPurchaseImport):
    import time
    from app.database import db_import_inventory_purchases
    from app.state import get_purchases
    from app.inventory_holdings import positive_price
    try:
        items = _selected_inventory([row.assetid for row in body.items])
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    existing = {str(p.get("assetid") or "").strip() for p in get_purchases()}
    submitted = {row.assetid.strip(): row for row in body.items}
    prices = {assetid: positive_price(row.price) for assetid, row in submitted.items()}
    records = []
    for item in items:
        assetid = str(item["assetid"])
        if not prices[assetid] and assetid not in existing:
            return {"ok": False, "error": f"请为 assetid {assetid} 填写大于 0 的有效购入价"}
        name = item.get("market_hash_name") or item.get("name")
        if not name:
            return {"ok": False, "error": "库存物品缺少名称，请刷新库存"}
        details = submitted[assetid]
        if details.purchased_at and details.purchased_at > time.time() + 60:
            return {"ok": False, "error": "购买时间不能晚于当前时间"}
        records.append({"assetid": assetid, "name": name, "price": prices[assetid] or 0,
                        "at": details.purchased_at or time.time(), "pending_receipt": False,
                        "market_price": positive_price(details.market_price)})
    try:
        result = db_import_inventory_purchases(records)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, **result}
def _get_steam_smart_price_cny(session, market_hash_name: str, app_id: int = 730):
    return get_steam_smart_price_cny(session, market_hash_name, app_id=app_id)
def _enrich_inventory_with_steam_prices(items: list, old_items: list, *, force_refresh: bool = False) -> None:
    """Fill lowest_price on inventory items using shared batch_fetch_prices."""
    old_price_by_name: dict = {}
    if not force_refresh:
        for it in (old_items or []):
            name = (it.get("market_hash_name") or it.get("name") or "").strip()
            p = it.get("lowest_price")
            if name and p is not None and float(p) > 0:
                if name not in old_price_by_name:
                    old_price_by_name[name] = float(p)
    for it in items:
        name = (it.get("market_hash_name") or it.get("name") or "").strip()
        it["lowest_price"] = old_price_by_name.get(name, 0)
    names = set()
    for it in items:
        if it.get("marketable") is not None and int(it.get("marketable") or 0) == 0:
            continue
        name = (it.get("market_hash_name") or it.get("name") or "").strip()
        if name:
            names.add(name)
    if not names:
        return
    prices = batch_fetch_prices(names, force_refresh=force_refresh)
    for it in items:
        name = (it.get("market_hash_name") or it.get("name") or "").strip()
        if name in prices:
            it["lowest_price"] = prices[name]
def _try_steam_auto_relogin():
    from app.services.steam_auth import try_steam_auto_relogin
    return try_steam_auto_relogin()
def _attach_inventory_links(items: list) -> str:
    """为库存每条饰品补充可跳转链接（同时同步本地在售标记），并返回当前 steam_id。"""
    from urllib.parse import quote
    try:
        from app.config_loader import get_steam_credentials
        steam_id = str((get_steam_credentials() or {}).get("steam_id") or "").strip()
    except Exception:
        steam_id = ""
    local_listing_aids: set = set()
    try:
        from app.state import get_purchases
        for p in (get_purchases() or []):
            if not isinstance(p, dict) or p.get("reversed"):
                continue
            sp = p.get("sale_price")
            if sp is not None and float(sp or 0) > 0:
                continue
            aid_p = str(p.get("assetid") or "").strip()
            if aid_p and p.get("listing"):
                local_listing_aids.add(aid_p)
    except Exception:
        local_listing_aids = set()
    for it in items or []:
        if not isinstance(it, dict):
            continue
        mhn = (it.get("market_hash_name") or it.get("name") or "").strip()
        aid = str(it.get("assetid") or "").strip()
        if (aid and aid in local_listing_aids) or it.get("is_listing"):
            it["is_listing"] = True
            it["trade_protected"] = False
            it["can_sell"] = False
        ctx_id = str(it.get("contextid") or ("16" if it.get("trade_protected") else "2")).strip() or "2"
        if mhn:
            mhn_q = quote(mhn, safe="")
            it["steam_market_url"] = f"https://steamcommunity.com/market/listings/730/{mhn_q}"
            it["buff_search_url"] = f"https://buff.163.com/market/csgo?tab=selling&search={mhn_q}"
        if steam_id and aid:
            it["steam_inventory_url"] = f"https://steamcommunity.com/profiles/{steam_id}/inventory/#730_{ctx_id}_{aid}"
        elif steam_id:
            it["steam_inventory_url"] = f"https://steamcommunity.com/profiles/{steam_id}/inventory/#730"
    return steam_id


def _sync_inventory_protection(items: list) -> set:
    """刷新 CS2 库存后同步本地购买记录的 7 天交易保护与撤回状态，并标记活跃在售物品。"""
    active_ids: set = set()
    try:
        from app.receipt_sync import sync_trade_protection_and_reversals
        from app.state import get_purchases, update_purchase_by_id, log as app_log
        from app.config_loader import get_steam_credentials
        from app.steam_listings import fetch_my_listings
        cred = get_steam_credentials()
        ok_l = False
        if cred.get("cookies"):
            ok_l, ids, _err_l, _ = fetch_my_listings(cred.get("cookies"))
            if ok_l and ids:
                active_ids = {str(x).strip() for x in ids if str(x or "").strip()}
        sync_trade_protection_and_reversals(
            get_purchases,
            update_purchase_by_id,
            items,
            active_listing_ids=active_ids if ok_l else None,
            log_fn=lambda msg, lvl="info": app_log(msg, lvl, category="steam"),
        )
    except Exception:
        pass
    if active_ids and items:
        for it in items:
            if not isinstance(it, dict):
                continue
            aid = str(it.get("assetid") or "").strip()
            if aid and aid in active_ids:
                it["is_listing"] = True
                it["trade_protected"] = False
                it["can_sell"] = False
    return active_ids


@router.get("/api/inventory")
def api_inventory(refresh: bool = False, force_price: bool = False):
    if refresh or not get_inventory():
        if not is_steam_background_allowed():
            cached = get_inventory()
            sid = _attach_inventory_links(cached)
            return {"items": cached, "steam_id": sid, "source": "cache"}
        ok, items, err = scan_cs2_inventory()
        if not ok and err and "登录已过期" in err:
            success, status, msg = _try_steam_auto_relogin()
            if status in ("busy", "auth_pending", "network_error", "account_changed"):
                cached = get_inventory()
                sid = _attach_inventory_links(cached)
                return {"items": cached, "steam_id": sid, "source": "cache", "auth_status": status, "error": msg}
            if success:
                import time as _time
                if status == "session_valid":
                    pass
                elif status == "refresh_token_ok":
                    log("auto_relogin: 已通过长期令牌自动续期，正在重试拉取库存…", "info", category="steam")
                    _time.sleep(1.0)
                else:
                    log("auto_relogin: 登录成功，等待 Steam 服务端会话生效 (8s)…", "info", category="steam")
                    _time.sleep(8)
                ok, items, err = scan_cs2_inventory()
                if ok:
                    old = get_inventory()
                    _enrich_inventory_with_steam_prices(items, old, force_refresh=force_price)
                    _sync_inventory_protection(items)
                    sid = _attach_inventory_links(items)
                    set_inventory(items)
                    run_sell_phase_on_inventory_update(items, force_fresh_prices=True)
                    return {"items": get_inventory(), "steam_id": sid, "source": "live"}
                if err and "登录已过期" in err:
                    log("auto_relogin: 首次重试仍过期，再等 7 秒…", "info", category="steam")
                    _time.sleep(7)
                    ok, items, err = scan_cs2_inventory()
                    if ok:
                        old = get_inventory()
                        _enrich_inventory_with_steam_prices(items, old, force_refresh=force_price)
                        _sync_inventory_protection(items)
                        sid = _attach_inventory_links(items)
                        set_inventory(items)
                        run_sell_phase_on_inventory_update(items, force_fresh_prices=True)
                        return {"items": get_inventory(), "steam_id": sid, "source": "live"}
                log(f"auto_relogin: 登录成功但库存获取仍失败: {err}，返回缓存", "warn", category="steam")
                cached = get_inventory()
                sid = _attach_inventory_links(cached)
                return {"items": cached, "steam_id": sid, "source": "cache", "error": err}
            cached = get_inventory()
            sid = _attach_inventory_links(cached)
            out = {"items": cached, "steam_id": sid, "source": "cache", "error": msg or err,
                   "auth_expired": True, "auth_status": status}
            if status == "need_2fa":
                out["auth_expired_reason"] = "need_2fa"
                out["error"] = "需要二次验证（验证码），请到库存页手动重新登录 Steam"
            elif status == "no_creds":
                out["auth_expired_reason"] = "no_creds"
            return out
        if not ok:
            cached = get_inventory()
            sid = _attach_inventory_links(cached)
            out = {"items": cached, "steam_id": sid, "source": "cache", "error": err}
            if err and ("登录已过期" in err or "未配置" in err):
                out["auth_expired"] = True
            return out
        old = get_inventory()
        _enrich_inventory_with_steam_prices(items, old, force_refresh=force_price)
        _sync_inventory_protection(items)
        sid = _attach_inventory_links(items)
        set_inventory(items)
        run_sell_phase_on_inventory_update(items, force_fresh_prices=True)
        return {"items": get_inventory(), "steam_id": sid, "source": "live"}
    cached = get_inventory()
    sid = _attach_inventory_links(cached)
    return {"items": cached, "steam_id": sid, "source": "cache"}


@router.get("/api/market-prices")
def api_market_prices(force: bool = False):
    """统一批量市场价查询接口（支持 force=1 清空缓存强制拉取最新价）."""
    import time as _time
    allow_now = force or is_steam_background_allowed()
    if not allow_now:
        try:
            from app.config_loader import load_app_config_validated
            from app.services.market_router import get_market_router
            cfg = load_app_config_validated() or {}
            allow_now = get_market_router().prefer_api_over_steam(cfg)
        except Exception:
            allow_now = False
    if not allow_now:
        return {"prices": {}, "error": "Steam 后台请求不可用"}
    from app.state import get_purchases
    inv_items = get_inventory() or []
    inv_names = {
        (it.get("market_hash_name") or it.get("name") or "").strip()
        for it in inv_items
        if not (it.get("marketable") is not None and int(it.get("marketable") or 0) == 0)
    }
    purchases = get_purchases() or []
    holdings_names = {
        (p.get("name") or "").strip()
        for p in purchases
        if not (p.get("sale_price") is not None and float(p.get("sale_price") or 0) > 0)
    }
    all_names = {n for n in (inv_names | holdings_names) if n}
    if not all_names:
        return {"prices": {}, "count": 0, "updated_at": _time.time(), "forced": force}
    prices = batch_fetch_prices(all_names, force_refresh=force)
    if prices and inv_items:
        for it in inv_items:
            n = (it.get("market_hash_name") or it.get("name") or "").strip()
            if n in prices:
                it["lowest_price"] = prices[n]
        set_inventory(inv_items)
    return {"prices": prices, "count": len(prices), "updated_at": _time.time(), "forced": force}


class OneClickPreviewBody(BaseModel):
    assetids: list[str] = Field(default_factory=list, max_items=500)
    include_non_purchased: bool = False
    force_refresh: bool = True


class OneClickListItem(BaseModel):
    assetid: str
    display_price: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    price_cny: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)


class OneClickExecuteBody(BaseModel):
    items: list[OneClickListItem] = Field(default_factory=list, max_items=200)
    auto_confirm: bool = True


@router.post("/api/sell/preview")
def api_sell_preview(body: OneClickPreviewBody):
    from app.sell_pipeline import preview_oneclick_listings
    return preview_oneclick_listings(
        assetids=body.assetids or None,
        include_non_purchased=bool(body.include_non_purchased),
        force_refresh=bool(body.force_refresh),
    )


@router.post("/api/sell/list_now")
def api_sell_list_now(body: OneClickExecuteBody):
    from app.sell_pipeline import execute_oneclick_listings
    raw_items = [row.dict() for row in body.items]
    return execute_oneclick_listings(raw_items, auto_confirm=bool(body.auto_confirm))


@router.post("/api/refresh_all")
def api_refresh_all():
    """Clear caches, refresh live inventory, sync active/sold history & update fresh Steam prices."""
    import time as _time
    from app.shared_market import clear_all_market_price_caches
    from app.state import get_purchases, reload_transactions
    from app.sync_sold import run_sync_sold_from_history

    clear_all_market_price_caches()
    sync_info = {}
    sync_err = ""
    try:
        ok_s, res_s = run_sync_sold_from_history(
            log_fn=lambda msg, lvl="info": log(msg, lvl, category="sync_sold"),
            manual=True,
        )
        if ok_s:
            sync_info = res_s or {}
            reload_transactions()
        else:
            sync_err = str((res_s or {}).get("error") or "")
    except Exception as exc:
        sync_err = f"{type(exc).__name__}: {exc}"

    inv_items = get_inventory() or []
    inv_source = "cache"
    if not inv_items and is_steam_background_allowed():
        ok_i, scanned, _ = scan_cs2_inventory()
        if ok_i and scanned is not None:
            inv_items = scanned
            inv_source = "live"
    elif inv_items:
        inv_source = "live"

    all_names = {
        (it.get("market_hash_name") or it.get("name") or "").strip()
        for it in inv_items
        if not (it.get("marketable") is not None and int(it.get("marketable") or 0) == 0)
    } | {
        (p.get("name") or "").strip()
        for p in (get_purchases() or [])
        if not (p.get("sale_price") is not None and float(p.get("sale_price") or 0) > 0)
    }
    all_names = {n for n in all_names if n}
    prices = batch_fetch_prices(all_names, force_refresh=True) if all_names else {}
    if inv_items:
        for it in inv_items:
            n = (it.get("market_hash_name") or it.get("name") or "").strip()
            if n in prices:
                it["lowest_price"] = prices[n]
        _attach_inventory_links(inv_items)
        set_inventory(inv_items)

    return {
        "ok": True,
        "inventory_count": len(inv_items),
        "inventory_source": inv_source,
        "prices_updated": len(prices),
        "prices": prices,
        "sold_updated": sync_info.get("updated", 0),
        "filled": sync_info.get("filled", 0),
        "listing_synced": sync_info.get("listing_synced", 0),
        "sold_count": sync_info.get("sold_count", 0),
        "active_listings_count": sync_info.get("active_listings_count", 0),
        "protection_updated": sync_info.get("protection_updated", 0),
        "reversed_count": sync_info.get("reversed_count", 0),
        "sync_warning": sync_err,
        "updated_at": _time.time(),
    }
