"""Reconcile receipt state after the user accepts an offer outside this app."""
from collections import Counter
import math
import struct
import time
from typing import Callable, Optional

from app.services.buff_auth import get_buff_auth_lock
from app.services.buff_checkout_guard import buff_activity_guard, get_unresolved_checkout


def _order_id(row: dict) -> str:
    return str(row.get("buff_order_id") or row.get("bill_order_id") or "").strip()


def needs_receipt_sync(row: dict) -> bool:
    return bool(row.get("_db_id") and _order_id(row)
                and row.get("sale_price") is None and not row.get("listing")
                and (row.get("pending_receipt") or
                     (row.get("pending_receipt") is False and not row.get("assetid"))))


def _wear_identity(name: str, item: dict) -> Optional[tuple]:
    """Compare the full CS2 float32 wear value, never display rounding."""
    try:
        wear = float(item["paintwear"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not name or not item.get("classid") or not math.isfinite(wear) or not 0 <= wear <= 1:
        return None
    return name.strip(), str(item["classid"]), struct.pack("!f", wear)


def sync_received_purchases(
    buff_client,
    get_purchases: Callable[[], list],
    update_purchase_by_id: Callable[[int, dict], bool],
    steam_id: str,
    *,
    game: str = "csgo",
    scan_inventory: Optional[Callable] = None,
    log_fn: Optional[Callable] = None,
    pipeline_checkpoint: bool = False,
) -> int:
    """Confirm exact completed bills for the current Steam account.

    The pipeline may call this synchronously between checkouts and while
    waiting. Background callers retain the existing exclusion of a running
    pipeline. No Steam offer is accepted and no BUFF write is sent here.
    """
    from app.pipeline import is_shutdown_pending
    from app.state import get_status

    if not steam_id or not callable(getattr(buff_client, "get_bill_orders", None)):
        return 0
    with get_buff_auth_lock():
        with buff_activity_guard():
            status = get_status() or {}
            if (is_shutdown_pending() or get_unresolved_checkout() is not None
                    or status.get("buff_auth_expired") or status.get("buff_verification_required")
                    or status.get("step") == "CHECKOUT_PENDING"
                    or (status.get("status") == "running" and
                        (not pipeline_checkpoint or status.get("step") != "SYNCING_RECEIPTS"))):
                return 0
            purchases = get_purchases()
            candidates = [row for row in purchases if needs_receipt_sync(row)]
            if not candidates:
                return 0
            # Duplicate local bill references cannot be reconciled safely.
            counts = Counter(_order_id(row) for row in purchases if _order_id(row))
            candidates = [row for row in candidates if counts[_order_id(row)] == 1]
            completed = {}
            # Query in batches; do not starve newer orders behind old bills
            # that never reach SUCCESS.
            candidates.sort(key=lambda row: (not bool(row.get("pending_receipt")), row.get("at") or 0))
            for offset in range(0, len(candidates), 50):
                batch = candidates[offset:offset + 50]
                expected = {_order_id(row): row for row in batch}
                orders = buff_client.get_bill_orders(list(expected), game)
                if orders is None:
                    if log_fn:
                        log_fn("[收货同步] BUFF 订单查询失败，保留本地状态", "warn")
                    return 0
                if not isinstance(orders, list):
                    return 0
                duplicates = Counter(str(order.get("id") or "") for order in orders if isinstance(order, dict))
                for order in orders:
                    if not isinstance(order, dict):
                        continue
                    bill = str(order.get("id") or "")
                    row = expected.get(bill)
                    if (row is None or duplicates[bill] != 1 or order.get("state") != "SUCCESS"
                            or str(order.get("progress")) in {"104", "105", "106"}
                            or str(order.get("buyer_steamid") or "") != str(steam_id)
                            or not row.get("goods_id")
                            or str(order.get("goods_id") or "") != str(row.get("goods_id") or "")):
                        continue
                    completed[bill] = order
            if not completed:
                return 0
            # BUFF usually retains the seller's asset ID after delivery. Only
            # attach it if that exact ID and name exist in our own inventory.
            inventory = {}
            if scan_inventory and any(not row.get("assetid") for row in candidates
                                      if _order_id(row) in completed):
                try:
                    ok, items, _error = scan_inventory()
                    if ok:
                        inventory = {str(item.get("assetid")): item for item in items
                                     if item.get("assetid")}
                except Exception:
                    # Receipt is established by the exact completed bill;
                    # Steam inventory visibility is only optional enrichment.
                    pass
            updated = linked = 0
            synced_names: list[str] = []
            # Received assets get new Steam IDs. An immutable full wear value
            # plus name/class can recover the relationship only when both
            # sides are unique. Identical copies must remain unresolved.
            order_identities = {}
            for row in candidates:
                order = completed.get(_order_id(row)) or {}
                asset = order.get("asset_info") or {}
                if isinstance(asset, dict):
                    identity = _wear_identity(row.get("name") or "", asset)
                    if identity:
                        order_identities[_order_id(row)] = identity
            identity_counts = Counter(order_identities.values())
            inventory_identities = {}
            for asset_id, item in inventory.items():
                identity = _wear_identity(item.get("market_hash_name") or "", item)
                if identity:
                    inventory_identities.setdefault(identity, []).append(asset_id)
            for candidate in candidates:
                bill = _order_id(candidate)
                order = completed.get(bill)
                if order is None:
                    continue
                # Re-read stable primary keys so deletes/edits cannot make a
                # positional index update a different purchase.
                current_rows = get_purchases()
                current = next((row for row in current_rows
                                if row.get("_db_id") == candidate["_db_id"]), None)
                if (current is None or not needs_receipt_sync(current) or _order_id(current) != bill
                        or str(current.get("goods_id")) != str(candidate.get("goods_id"))):
                    continue
                patch = {"pending_receipt": False} if current.get("pending_receipt") else {}
                asset = order.get("asset_info") or {}
                asset_id = str(asset.get("assetid") or "") if isinstance(asset, dict) else ""
                inv = inventory.get(asset_id)
                used = {str(row.get("assetid")) for row in current_rows if row.get("assetid")}
                if not inv and not current.get("assetid"):
                    identity = order_identities.get(bill)
                    matches = inventory_identities.get(identity, [])
                    if identity_counts.get(identity) == 1 and len(matches) == 1:
                        asset_id = matches[0]
                        inv = inventory[asset_id]
                # 无磨损属性商品/单件同名唯一物品回退精确 1 对 1 匹配
                if not inv and not current.get("assetid") and order_identities.get(bill) is None and inventory:
                    cand_name = (current.get("name") or "").strip()
                    same_name_orders = [
                        r for r in candidates
                        if _order_id(r) in completed and (r.get("name") or "").strip() == cand_name
                        and not r.get("assetid")
                    ]
                    unused_inv_same_name = [
                        (aid, it) for aid, it in inventory.items()
                        if aid not in used and (it.get("market_hash_name") or it.get("name") or "").strip() == cand_name
                    ]
                    if len(same_name_orders) == 1 and len(unused_inv_same_name) == 1:
                        asset_id, inv = unused_inv_same_name[0]
                if (not current.get("assetid") and inv and asset_id not in used
                        and (inv.get("market_hash_name") or inv.get("name") or "").strip() == current.get("name")):
                    patch["assetid"] = asset_id
                if inv:
                    inv_tp = bool(inv.get("trade_protected")) or str(inv.get("contextid") or "") == "16"
                    inv_pu = inv.get("protection_until") or inv.get("cooldown_at")
                    if current.get("trade_protected") != inv_tp:
                        patch["trade_protected"] = inv_tp
                    if inv_pu is not None and current.get("protection_until") != inv_pu:
                        patch["protection_until"] = float(inv_pu)
                if patch and update_purchase_by_id(current["_db_id"], patch):
                    updated += 1
                    linked += int("assetid" in patch)
                    if current.get("pending_receipt") or ("assetid" in patch):
                        synced_names.append(str(current.get("name") or current.get("assetid") or "饰品"))
            if updated and log_fn:
                log_fn(f"[收货同步] 已核对并更新 {updated} 条记录，精确匹配库存 ID {linked} 条；未匹配的库存 ID 保留为空", "info")
            if synced_names:
                from app.desktop_notify import notify_trade_received
                notify_trade_received(len(synced_names), synced_names, source="sync")
            return updated


def sync_trade_protection_and_reversals(
    get_purchases: Callable[[], list],
    update_purchase_by_id: Callable[[int, dict], bool],
    inv_items: list,
    *,
    buff_client=None,
    active_listing_ids: Optional[set] = None,
    game: str = "csgo",
    log_fn: Optional[Callable] = None,
) -> dict:
    """根据最新 CS2 库存与 BUFF 订单状态，同步 7 天交易保护与交易撤回标记。"""
    if inv_items is None:
        return {"protection_updated": 0, "reversed_count": 0}

    inv_by_asset = {
        str(it.get("assetid")): it
        for it in inv_items
        if isinstance(it, dict) and it.get("assetid")
    }
    listed_ids = {str(x) for x in (active_listing_ids or set()) if x}
    now = time.time()
    purchases = get_purchases() or []

    # 查找尚未售出、未撤回、已绑定 assetid 的记录
    missing_rows = []
    protection_updated = 0
    unlocked_items: list[tuple] = []
    for row in purchases:
        db_id = row.get("_db_id")
        if not db_id or row.get("reversed"):
            continue
        if row.get("sale_price") is not None and float(row.get("sale_price") or 0) > 0:
            continue
        aid = str(row.get("assetid") or "").strip()
        if not aid:
            continue
        inv_it = inv_by_asset.get(aid)
        if aid in listed_ids:
            patch = {}
            if not row.get("listing"):
                patch["listing"] = True
            if row.get("listing_status"):
                patch["listing_status"] = None
            if row.get("trade_protected"):
                patch["trade_protected"] = False
            if row.get("pending_receipt"):
                patch["pending_receipt"] = False
            if patch and update_purchase_by_id(db_id, patch):
                if row.get("trade_protected"):
                    protection_updated += 1
            continue
        if row.get("listing") and inv_it is None:
            if row.get("trade_protected") and update_purchase_by_id(db_id, {"trade_protected": False}):
                protection_updated += 1
            continue
        if inv_it is not None:
            inv_tp = bool(inv_it.get("trade_protected")) or str(inv_it.get("contextid") or "") == "16"
            if row.get("listing") and inv_tp and str(inv_it.get("contextid") or "") != "16":
                inv_tp = False
            inv_pu = inv_it.get("protection_until") or inv_it.get("cooldown_at")
            was_tp = bool(row.get("trade_protected"))
            patch = {}
            if was_tp != inv_tp:
                patch["trade_protected"] = inv_tp
            if inv_pu is not None and row.get("protection_until") != float(inv_pu):
                patch["protection_until"] = float(inv_pu)
            if patch and update_purchase_by_id(db_id, patch):
                protection_updated += 1
                if was_tp and not inv_tp:
                    unlocked_items.append((db_id, str(row.get("name") or aid)))
        else:
            missing_rows.append(row)

    if unlocked_items:
        from app.desktop_notify import notify_protection_ended
        dkey = f"prot_sync:{','.join(str(x[0]) for x in unlocked_items[:6])}"
        notify_protection_ended([x[1] for x in unlocked_items], dedupe_key=dkey)

    reversed_count = 0
    if missing_rows:
        bill_states = {}
        order_ids = [_order_id(r) for r in missing_rows if _order_id(r)]
        if order_ids and buff_client and callable(getattr(buff_client, "get_bill_orders", None)):
            try:
                for offset in range(0, len(order_ids), 50):
                    orders = buff_client.get_bill_orders(order_ids[offset:offset + 50], game) or []
                    for o in orders:
                        if isinstance(o, dict) and o.get("id"):
                            bill_states[str(o["id"])] = o
            except Exception:
                pass

        for row in missing_rows:
            db_id = row.get("_db_id")
            oid = _order_id(row)
            order = bill_states.get(oid) if oid else None
            state = str((order or {}).get("state") or "").upper()
            prog = str((order or {}).get("progress") or "")
            # 确认是否触发撤回：BUFF 账单取消/退款/撤回，或处于7天交易保护窗口内物品突然从库存与在售列表消失
            is_buff_cancelled = state in {"CANCELLED", "FAIL", "REFUND", "REVERSED"} or prog in {"104", "105", "106"}
            within_protection_window = bool(
                row.get("trade_protected")
                or (row.get("protection_until") and float(row["protection_until"]) > now - 3600)
                or (row.get("at") and (now - float(row["at"])) <= 8 * 86400)
            )
            if is_buff_cancelled or within_protection_window:
                patch = {
                    "reversed": True,
                    "reversed_at": now,
                    "listing": False,
                    "listing_status": "reversed",
                    "trade_protected": False,
                }
                if update_purchase_by_id(db_id, patch):
                    reversed_count += 1
                    reason = f"BUFF订单={state or prog}" if is_buff_cancelled else "7天保护期内库存消失"
                    if log_fn:
                        log_fn(
                            f"[交易保护] 检测到疑似交易撤回: {row.get('name')} assetid={row.get('assetid')} ({reason})",
                            "warn",
                        )
                    from app.desktop_notify import notify_trade_reversed
                    notify_trade_reversed(
                        str(row.get("name") or row.get("assetid") or "未知饰品"),
                        reason,
                        dedupe_key=f"rev:{db_id}",
                    )

    return {"protection_updated": protection_updated, "reversed_count": reversed_count}


def sync_manual_buff_orders(
    buff_client,
    get_purchases: Callable[[], list],
    append_purchase: Callable[[dict], None],
    update_purchase_by_id: Callable[[int, dict], bool],
    steam_id: str = "",
    *,
    game: str = "csgo",
    page_num: int = 1,
    log_fn: Optional[Callable] = None,
) -> int:
    """从 BUFF 购买记录页补录用户在 BUFF 手动下单/手动确认报价的订单，避免遗漏统计。"""
    if not buff_client or not callable(getattr(buff_client, "get_purchase_history_page", None)):
        return 0
    try:
        items, _total = buff_client.get_purchase_history_page(game=game, page_num=page_num)
    except Exception:
        return 0
    if not items:
        return 0

    existing = get_purchases() or []
    by_order_id = {_order_id(r): r for r in existing if _order_id(r)}
    added_or_updated = 0
    now = time.time()

    for order in items:
        if not isinstance(order, dict):
            continue
        oid = str(order.get("id") or "").strip()
        if not oid:
            continue
        buyer_sid = str(order.get("buyer_steamid") or "").strip()
        if steam_id and buyer_sid and buyer_sid != str(steam_id):
            continue
        state = str(order.get("state") or "").upper()
        prog = str(order.get("progress") or "")
        # 跳过已取消或尚未支付成功的废单
        if state in {"CANCELLED", "FAIL", "INIT", "WAIT_PAY"} or prog in {"104", "105", "106"}:
            continue
        is_success = state == "SUCCESS"
        is_delivering = state in {"DELIVERING", "PAID", "WAIT_DELIVER", "SENDING", "ACCEPTING"}
        if not (is_success or is_delivering):
            continue

        row_existing = by_order_id.get(oid)
        asset_info = order.get("asset_info") or {}
        asset_id = str(asset_info.get("assetid") or "") if isinstance(asset_info, dict) else ""
        if row_existing is not None:
            patch = {}
            if is_success and row_existing.get("pending_receipt"):
                patch["pending_receipt"] = False
            if asset_id and not row_existing.get("assetid"):
                patch["assetid"] = asset_id
            if patch and row_existing.get("_db_id") and update_purchase_by_id(row_existing["_db_id"], patch):
                added_or_updated += 1
            continue

        goods_id = int(order.get("goods_id") or 0)
        goods_info = order.get("goods_info") or {}
        name = str(
            (goods_info.get("market_hash_name") if isinstance(goods_info, dict) else "")
            or order.get("goods_name")
            or order.get("name")
            or ""
        ).strip()
        try:
            price = float(order.get("price") or 0)
        except (TypeError, ValueError):
            price = 0.0
        created_at = float(order.get("created_at") or now)
        if not name or price <= 0:
            continue

        new_row = {
            "name": name,
            "goods_id": goods_id,
            "price": price,
            "at": created_at,
            "pending_receipt": not is_success,
            "assetid": asset_id or None,
            "buff_order_id": oid,
            "bill_order_id": oid,
            "buy_price_cny": price,
        }
        append_purchase(new_row)
        by_order_id[oid] = new_row
        added_or_updated += 1

    if added_or_updated and log_fn:
        log_fn(f"[订单同步] 已同步/补录 BUFF 手动订单 {added_or_updated} 条", "info")
    return added_or_updated
