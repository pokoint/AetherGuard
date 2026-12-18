import time
from typing import Any, Dict, List, Tuple
def _fill_assetid_from_inventory(purchases: List[dict], inv_items: List[dict]) -> int:
    used_assetids = {str(p.get("assetid")) for p in purchases if p.get("assetid")}
    filled = 0
    for p in purchases:
        if p.get("assetid"):
            continue
        pname = (p.get("name") or "").strip()
        if not pname:
            continue
        for it in inv_items:
            aid = str(it.get("assetid") or "")
            if not aid or aid in used_assetids:
                continue
            mhn = (it.get("market_hash_name") or "").strip()
            iname = (it.get("name") or "").strip()
            if mhn == pname or iname == pname:
                p["assetid"] = aid
                p["listing"] = False
                p["listing_status"] = None
                p["pending_receipt"] = False
                used_assetids.add(aid)
                filled += 1
                break
    return filled
def run_sync_sold_from_history(log_fn=None, *, manual: bool = False) -> Tuple[bool, Dict[str, Any]]:
    from app.config_loader import get_steam_credentials
    from app.state import get_state, update_purchase_by_id
    cred = get_steam_credentials()
    cookies = cred.get("cookies") or ""
    if not cookies:
        return False, {"error": "未配置 Steam Cookie"}
    _state = get_state()
    purchases = _state.get_purchases()
    sales = _state.get_sales()
    filled = 0
    inv_items: List[dict] = []
    ok_inv = False
    try:
        from app.inventory_cs2 import scan_cs2_inventory
        if log_fn:
            log_fn("正在拉取 CS2 库存…", "info")
        ok_inv, inv_items, err = scan_cs2_inventory()
        if ok_inv and inv_items is not None:
            _state.set_inventory(inv_items)
            filled = _fill_assetid_from_inventory(purchases, inv_items)
            if log_fn and filled:
                log_fn(f"库存匹配填充 assetid {filled} 条", "info")
        elif not ok_inv and log_fn:
            log_fn(f"拉取库存失败: {err}", "warn")
    except Exception as e:
        if log_fn:
            log_fn(f"拉取/匹配库存异常: {e}", "warn")

    inv_assetids = {str(it.get("assetid") or "").strip() for it in (inv_items or []) if it.get("assetid")}
    from app.steam_listings import fetch_my_listings, fetch_my_history_sold_detailed
    c = cookies if isinstance(cookies, dict) else {}
    if not isinstance(cookies, dict):
        for part in (cookies or "").split(";"):
            s = part.strip()
            if "=" in s:
                k, _, v = s.partition("=")
                c[k.strip()] = v.strip()
    if not c.get("steamLoginSecure"):
        if filled:
            _state.replace_transactions(purchases, sales)
        return False, {"error": "Cookie 中无 steamLoginSecure，请重新登录 Steam"}

    active_ids = set()
    ok_listings = False
    try:
        ok_listings, active_ids, err_l, _name_map = fetch_my_listings(
            c, debug_fn=None, bypass_cooldown=manual
        )
        if not ok_listings and log_fn:
            log_fn(f"拉取当前在售列表失败: {err_l}", "warn")
    except Exception as e:
        if log_fn:
            log_fn(f"拉取当前在售列表异常: {e}", "warn")

    listing_synced_early = 0
    if ok_listings:
        for i, p in enumerate(purchases):
            if p.get("reversed"):
                continue
            if p.get("sale_price") is not None and float(p.get("sale_price") or 0) > 0:
                continue
            aid = str(p.get("assetid") or "").strip()
            if aid and aid in active_ids:
                if not p.get("listing") or p.get("listing_status") or p.get("trade_protected") or p.get("pending_receipt"):
                    purchases[i] = {
                        **p,
                        "listing": True,
                        "listing_status": None,
                        "trade_protected": False,
                        "pending_receipt": False,
                    }
                    listing_synced_early += 1
            elif ok_inv and p.get("listing") and aid and aid in inv_assetids:
                purchases[i] = {**p, "listing": False, "listing_status": None}
                listing_synced_early += 1

    # 即使市场历史请求限流/失败，也要先落盘库存匹配的 assetid 与活跃在售状态，并更新保护期/撤回状态
    if filled or listing_synced_early:
        _state.replace_transactions(purchases, sales)

    protection_sync_early = {"protection_updated": 0, "reversed_count": 0}
    if ok_inv and inv_items is not None:
        try:
            from app.receipt_sync import sync_trade_protection_and_reversals
            protection_sync_early = sync_trade_protection_and_reversals(
                _state.get_purchases,
                update_purchase_by_id,
                inv_items,
                active_listing_ids=active_ids if ok_listings else None,
                log_fn=log_fn,
            )
        except Exception:
            pass

    if log_fn:
        log_fn("正在拉取 Steam 市场历史 Sold 记录…", "info")
    ok, sold_map, sold_events, err_msg = fetch_my_history_sold_detailed(
        c, debug_fn=None, bypass_cooldown=manual
    )
    if not ok:
        if log_fn:
            log_fn(f"拉取 Steam 市场历史 Sold 记录失败: {err_msg or '未知错误'}", "warn")
        return False, {
            "error": err_msg or "拉取市场历史失败",
            "filled": filled,
            "listing_synced": listing_synced_early,
            "protection_updated": protection_sync_early.get("protection_updated", 0),
            "reversed_count": protection_sync_early.get("reversed_count", 0),
        }
    if log_fn:
        log_fn(f"解析到已售事件 {len(sold_events)} 条（唯一 assetid {len(sold_map)} 条），活跃在售 {len(active_ids)} 条", "info")

    now = time.time()
    purchases = _state.get_purchases()
    updated = 0
    listing_synced = listing_synced_early
    sold_names: List[str] = []
    matched_event_indices = set()
    event_by_aid: Dict[str, Tuple[int, dict]] = {}
    for e_idx, ev in enumerate(sold_events or []):
        aid_k = str(ev.get("assetid") or "").strip()
        baid_k = str(ev.get("buyer_assetid") or "").strip()
        if aid_k and aid_k not in event_by_aid:
            event_by_aid[aid_k] = (e_idx, ev)
        if baid_k and baid_k not in event_by_aid:
            event_by_aid[baid_k] = (e_idx, ev)

    changed = False
    # 1) 精确匹配 assetid 标记已出售
    for i, p in enumerate(purchases):
        if p.get("reversed"):
            continue
        aid = str(p.get("assetid") or "").strip()
        already_sold = p.get("sale_price") is not None and float(p.get("sale_price") or 0) > 0
        if already_sold:
            continue
        if aid and aid in sold_map:
            ev_pair = event_by_aid.get(aid)
            ev = ev_pair[1] if ev_pair else {}
            if ev_pair:
                matched_event_indices.add(ev_pair[0])
            sale_price = round(float(sold_map[aid]), 2)
            sale_local = ev.get("sale_price_local")
            sold_at_val = float(ev.get("sold_at") or 0) or now
            patch = {
                "sale_price": sale_price,
                "sale_price_cny": sale_price,
                "sale_price_local": round(float(sale_local), 2) if sale_local is not None else None,
                "sold_at": sold_at_val,
                "listing": False,
                "listing_status": None,
                "pending_receipt": False,
                "trade_protected": False,
            }
            if ev.get("currency_code"):
                patch["account_currency"] = str(ev["currency_code"]).upper()
            purchases[i] = {**p, **patch}
            updated += 1
            changed = True
            if p.get("name"):
                sold_names.append(str(p.get("name")))

    # 2) 安全兜底：手动下架再重上导致 assetid 变化时，按同名称+时间顺序匹配未售且不在库存/在售中的记录
    if ok_inv or ok_listings:
        for e_idx, ev in enumerate(sold_events or []):
            if e_idx in matched_event_indices:
                continue
            mhn = (ev.get("market_hash_name") or "").strip()
            sold_ts = float(ev.get("sold_at") or 0)
            if not mhn:
                continue
            cand_indices = []
            for i, p in enumerate(purchases):
                if p.get("reversed"):
                    continue
                if p.get("sale_price") is not None and float(p.get("sale_price") or 0) > 0:
                    continue
                if (p.get("name") or "").strip() != mhn:
                    continue
                p_aid = str(p.get("assetid") or "").strip()
                if p_aid and ((ok_inv and p_aid in inv_assetids) or (ok_listings and p_aid in active_ids)):
                    continue
                if sold_ts > 0 and p.get("at") and float(p["at"]) > sold_ts + 300:
                    continue
                cand_indices.append(i)
            if not cand_indices:
                continue
            cand_indices.sort(key=lambda idx: float(purchases[idx].get("at") or 0))
            target_idx = cand_indices[0]
            p = purchases[target_idx]
            sale_price = round(float(ev["sale_price"]), 2)
            sale_local = ev.get("sale_price_local")
            patch = {
                "sale_price": sale_price,
                "sale_price_cny": sale_price,
                "sale_price_local": round(float(sale_local), 2) if sale_local is not None else None,
                "sold_at": sold_ts or now,
                "listing": False,
                "listing_status": None,
                "pending_receipt": False,
                "trade_protected": False,
            }
            if ev.get("currency_code"):
                patch["account_currency"] = str(ev["currency_code"]).upper()
            purchases[target_idx] = {**p, **patch}
            matched_event_indices.add(e_idx)
            updated += 1
            changed = True
            if p.get("name"):
                sold_names.append(str(p.get("name")))

    if changed:
        _state.replace_transactions(purchases, sales)

    protection_sync = protection_sync_early
    if updated > 0:
        try:
            from app.desktop_notify import notify_item_sold
            notify_item_sold(updated, sold_names)
        except Exception:
            pass

    return True, {
        "updated": updated,
        "filled": filled,
        "listing_synced": listing_synced,
        "sold_count": len(sold_map),
        "active_listings_count": len(active_ids) if ok_listings else 0,
        "protection_updated": protection_sync.get("protection_updated", 0),
        "reversed_count": protection_sync.get("reversed_count", 0),
    }
