# -*- coding: utf-8 -*-
"""
BUFF 未决结账自动对账服务（重启恢复 & 启动前自动消解）。
当上次购买在锁单/支付阶段中断导致 buff_checkout_guard 残留未决意图时，
自动向 BUFF 账单与购买历史接口核实真实订单状态并完成入账或清理，
避免长期误锁 `BUFF_RECONCILIATION_REQUIRED`。
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional


def _record_paid_order_if_missing(order: dict, fallback_guard: dict) -> bool:
    """将已支付的 BUFF 订单补录进本地 Purchase 表（按 buff_order_id 去重）。"""
    from app.state import get_purchases, append_purchase

    oid = str(order.get("id") or fallback_guard.get("order_id") or "").strip()
    if not oid:
        return False
    purchases = get_purchases() or []
    for row in purchases:
        existing_oid = str(row.get("buff_order_id") or row.get("bill_order_id") or "").strip()
        if existing_oid == oid:
            return False

    goods_info = order.get("goods_info") if isinstance(order.get("goods_info"), dict) else {}
    asset_info = order.get("asset_info") if isinstance(order.get("asset_info"), dict) else {}
    name = str(
        goods_info.get("market_hash_name")
        or order.get("goods_name")
        or order.get("name")
        or f"BUFF商品 #{order.get('goods_id') or fallback_guard.get('goods_id') or 0}"
    ).strip()
    try:
        price = float(order.get("price") or fallback_guard.get("price") or 0.0)
    except (TypeError, ValueError):
        price = 0.0
    state = str(order.get("state") or "").upper()
    asset_id = str(asset_info.get("assetid") or "").strip() or None
    new_row = {
        "name": name,
        "goods_id": int(order.get("goods_id") or fallback_guard.get("goods_id") or 0),
        "price": price,
        "at": float(order.get("created_at") or fallback_guard.get("created_at") or time.time()),
        "pending_receipt": state != "SUCCESS",
        "assetid": asset_id,
        "buff_order_id": oid,
        "bill_order_id": oid,
        "buff_sell_order_id": str(fallback_guard.get("sell_order_id") or "") or None,
        "buy_price_cny": price if price > 0 else None,
    }
    append_purchase(new_row)
    return True


def _clear_reconciliation_error_status() -> None:
    try:
        from app.state import get_status, set_status

        st = get_status() or {}
        if st.get("status") == "error" and st.get("step") in {
            "BUFF_WRITE_RESULT_UNKNOWN",
            "BUFF_ORDER_CREATED_PENDING",
            "BUFF_COOLING_DOWN",
            "PIPELINE_UNEXPECTED_ERROR",
        }:
            set_status("idle", "")
    except Exception:
        pass


def auto_reconcile_unresolved_checkout(
    buff_client: Any = None,
    *,
    config: Optional[dict] = None,
    force_discard: bool = False,
) -> Dict[str, Any]:
    """核对当前是否存在未决 BUFF 结账记录，并尽可能自动完成对账。

    返回值::
        {
            "ok": bool,
            "resolved": bool,
            "action": str,   # none | recorded_paid | cancelled | absent | discarded | unpaid_pending | error
            "order_id": str,
            "message": str,
        }
    """
    from app.services.buff_checkout_guard import (
        get_unresolved_checkout,
        resolve_checkout,
    )
    from app.services.buff_auth import get_buff_auth_lock
    from app.config_loader import get_buff_credentials, load_app_config_validated
    from app.services.buff_client import create_buff_client_from_config
    from app.state import log

    guard = get_unresolved_checkout()
    if guard is None:
        _clear_reconciliation_error_status()
        return {"ok": True, "resolved": True, "action": "none", "order_id": "", "message": "无待对账结账记录"}

    intent_id = str(guard.get("intent_id") or "")
    if force_discard:
        resolve_checkout("manual_discarded", expected_intent_id=intent_id)
        _clear_reconciliation_error_status()
        log(f"[对账] 已人工确认并忽略未决结账 intent={intent_id}", "warn", category="buff")
        return {
            "ok": True,
            "resolved": True,
            "action": "discarded",
            "order_id": str(guard.get("order_id") or ""),
            "message": "已手动忽略该未决结账记录",
        }

    cfg = config or load_app_config_validated()
    game = str((cfg.get("buff") or {}).get("game") or "csgo")
    if buff_client is None:
        creds = get_buff_credentials() or {}
        if not creds.get("cookies"):
            return {
                "ok": False,
                "resolved": False,
                "action": "error",
                "order_id": str(guard.get("order_id") or ""),
                "message": "尚未配置 BUFF Cookie，无法自动向 BUFF 对账",
            }
        buff_client = create_buff_client_from_config(creds, cfg)

    order_id = str(guard.get("order_id") or "").strip()
    stage = str(guard.get("stage") or "").strip().lower()
    created_at = float(guard.get("created_at") or guard.get("updated_at") or 0.0)
    age = max(0.0, time.time() - created_at) if created_at > 0 else 0.0
    goods_id = int(guard.get("goods_id") or 0)
    sell_order_id = str(guard.get("sell_order_id") or "").strip()

    with get_buff_auth_lock():
        # 双重检查是否已由其他路径解决
        current_guard = get_unresolved_checkout()
        if current_guard is None:
            _clear_reconciliation_error_status()
            return {"ok": True, "resolved": True, "action": "none", "order_id": "", "message": "已完成对账"}

        matched_order = None
        queried_history_ok = False
        try:
            if order_id and callable(getattr(buff_client, "get_bill_orders", None)):
                bills = buff_client.get_bill_orders([order_id], game)
                if isinstance(bills, list):
                    queried_history_ok = True
                    for b in bills:
                        if isinstance(b, dict) and str(b.get("id") or "") == order_id:
                            matched_order = b
                            break
            if matched_order is None and callable(getattr(buff_client, "get_purchase_history_page", None)):
                hist_items, _total = buff_client.get_purchase_history_page(game=game, page_num=1)
                if isinstance(hist_items, list):
                    queried_history_ok = True
                    for item in hist_items:
                        if not isinstance(item, dict):
                            continue
                        iid = str(item.get("id") or "").strip()
                        if order_id and iid == order_id:
                            matched_order = item
                            break
                        if not order_id:
                            item_gid = int(item.get("goods_id") or 0)
                            item_sell = str(item.get("sell_order_id") or "").strip()
                            item_ts = float(item.get("created_at") or 0.0)
                            if sell_order_id and item_sell and item_sell == sell_order_id:
                                matched_order = item
                                break
                            if goods_id and item_gid == goods_id and item_ts >= (created_at - 120):
                                matched_order = item
                                break
        except Exception as exc:
            return {
                "ok": False,
                "resolved": False,
                "action": "error",
                "order_id": order_id,
                "message": f"向 BUFF 查询对账失败: {type(exc).__name__} - {exc}",
            }

        if matched_order is not None:
            matched_oid = str(matched_order.get("id") or order_id)
            state = str(matched_order.get("state") or "").strip().upper()
            prog = str(matched_order.get("progress") or "").strip()

            if state in {"FAIL", "CANCELLED"} or prog in {"104", "105", "106"}:
                resolve_checkout("reconciled_cancelled", expected_intent_id=intent_id)
                _clear_reconciliation_error_status()
                log(f"[对账] BUFF 订单 {matched_oid} 已取消/失效(state={state})，已自动解除门禁", "info", category="buff")
                return {
                    "ok": True,
                    "resolved": True,
                    "action": "cancelled",
                    "order_id": matched_oid,
                    "message": f"订单 {matched_oid} 已取消，未扣款，已自动解除拦截",
                }

            if state in {"SUCCESS", "TO_DELIVER", "DELIVERING", "PAID", "WAIT_DELIVER", "SENDING", "ACCEPTING"}:
                recorded = _record_paid_order_if_missing(matched_order, current_guard)
                resolve_checkout("reconciled_paid", expected_intent_id=intent_id)
                _clear_reconciliation_error_status()
                log(
                    f"[对账] BUFF 订单 {matched_oid} 已确认支付(state={state})，"
                    f"{'已补录购买记录' if recorded else '本地已存在'}，已自动解除门禁",
                    "info",
                    category="buff",
                )
                return {
                    "ok": True,
                    "resolved": True,
                    "action": "recorded_paid",
                    "order_id": matched_oid,
                    "message": f"订单 {matched_oid} 已支付并完成入账",
                }

            # 仍处于 WAIT_PAY / INIT / PAYING：若已超时超过 35 分钟通常已超时关闭，否则保留人工提示
            if age >= 2100:
                resolve_checkout("reconciled_expired_unpaid", expected_intent_id=intent_id)
                _clear_reconciliation_error_status()
                return {
                    "ok": True,
                    "resolved": True,
                    "action": "cancelled",
                    "order_id": matched_oid,
                    "message": f"未支付订单 {matched_oid} 已超时过期，已自动清理门禁",
                }
            return {
                "ok": False,
                "resolved": False,
                "action": "unpaid_pending",
                "order_id": matched_oid,
                "message": f"订单 {matched_oid} 在 BUFF 仍处于待支付状态 ({state or 'WAIT_PAY'})，请先前往 BUFF 取消或完成支付",
            }

        # 未在 BUFF 账单与购买历史中查到此单
        if queried_history_ok and (stage == "write_intent" or age >= 120 or not order_id):
            resolve_checkout("reconciled_absent", expected_intent_id=intent_id)
            _clear_reconciliation_error_status()
            log(f"[对账] BUFF 历史中未查到对应订单 (intent={intent_id})，判定锁单未生效，已自动解除门禁", "info", category="buff")
            return {
                "ok": True,
                "resolved": True,
                "action": "absent",
                "order_id": order_id,
                "message": "BUFF 未产生有效订单，已自动解除拦截",
            }

        return {
            "ok": False,
            "resolved": False,
            "action": "unpaid_pending",
            "order_id": order_id,
            "message": "暂无法确认未决订单结果，请稍后再试或点击强制忽略",
        }


def startup_buff_reconcile_once() -> None:
    """应用启动后后台执行一次非阻塞 BUFF 结账对账。"""
    try:
        time.sleep(2.5)
        auto_reconcile_unresolved_checkout()
    except Exception:
        pass
