from collections import Counter
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from buff import BuffAuthExpired, BuffRequestBlocked
from utils.delay import jittered_sleep
try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass
STEAM_ACCEPT_REFERER = "https://steamcommunity.com/tradeoffer/{trade_offer_id}/"
STEAM_ACCEPT_URL = "https://steamcommunity.com/tradeoffer/{trade_offer_id}/accept"
INVENTORY_SETTLE_ATTEMPTS = 5
INVENTORY_SETTLE_DELAY_SECONDS = 2
def _cookies_str_to_dict(cookie_str: str) -> Dict[str, str]:
    out = {}
    for part in (cookie_str or "").split(";"):
        s = part.strip()
        if "=" in s:
            k, _, v = s.partition("=")
            out[k.strip()] = v.strip()
    return out
def fetch_buff_steam_trade(
    buff_client: Any, *, pipeline_checkpoint: bool = False,
) -> Tuple[bool, List[Dict[str, Any]], str]:
    """Fetch pending BUFF trades through the shared authenticated client.

    BUFF must not use the Steam proxy pool or a second hard-coded browser
    identity.  The supplied client owns the stable Session, UA, account lock,
    request pacing and circuit breaker used by the purchase pipeline.
    Only the pipeline's synchronous retry checkpoint may opt into polling
    while running; background callers remain excluded.
    """

    try:
        if buff_client is None or not callable(getattr(buff_client, "get_steam_trades", None)):
            return False, [], "Buff 统一会话客户端不可用"
        from app.services.buff_auth import get_buff_auth_lock
        from app.services.buff_checkout_guard import (
            buff_activity_guard,
            get_unresolved_checkout,
        )
        from app.pipeline import is_shutdown_pending
        from app.state import get_status

        # Re-check while holding the same activity slot used by pipeline
        # acknowledgement/start.  This closes the old check-then-GET race.
        _checkpoint_steps = {
            "WAITING_RETRY",
            "STEAM_COOLDOWN",
            "TIME_LIMIT_WAIT",
            "SYNCING_RECEIPTS",
            "CHECKOUT_PENDING",
        }
        with get_buff_auth_lock():
            with buff_activity_guard():
                status = get_status() or {}
                if (
                    is_shutdown_pending()
                    or get_unresolved_checkout() is not None
                    or (status.get("status") == "running" and (
                        not pipeline_checkpoint or status.get("step") not in _checkpoint_steps
                    ))
                    or status.get("buff_auth_expired")
                    or status.get("buff_verification_required")
                ):
                    return False, [], "Buff 流水线或对账门禁已启用"
                raw = buff_client.get_steam_trades()
        if raw is None:
            return False, [], "Buff 待收货接口请求失败"
        if not isinstance(raw, list):
            return False, [], "数据格式异常"
        pending = []
        for x in raw:
            if x.get("state") != 1 or not x.get("tradeofferid"):
                continue
            created_at = int(x.get("created_at", 0)) if x.get("created_at") is not None else 0
            goods_list = x.get("items_to_trade") or []
            if not goods_list:
                continue
            items_in_trade = []
            for g in goods_list:
                asset_id = str(g.get("assetid", ""))
                gid = str(g.get("goods_id", ""))
                goods_id_buff = None
                if gid and gid != "0":
                    try:
                        goods_id_buff = int(gid)
                    except (ValueError, TypeError):
                        pass
                info = (x.get("goods_infos") or {}).get(gid) or {}
                if isinstance(info, dict):
                    item_name = info.get("name", "未知物品") or "未知物品"
                    market_hash_name = (info.get("market_hash_name") or "").strip()
                else:
                    item_name = "未知物品"
                    market_hash_name = ""
                items_in_trade.append({
                    "assetid": asset_id,
                    "name": item_name,
                    "market_hash_name": market_hash_name,
                    "goods_id": goods_id_buff,
                })
            pending.append({
                "tradeofferid": x.get("tradeofferid"),
                "created_at": created_at,
                "items": items_in_trade,
            })
        return True, pending, ""
    except (BuffAuthExpired, BuffRequestBlocked):
        raise
    except Exception as e:
        return False, [], str(e)[:120]
def _extract_js_json_object(html_text: str, marker: str) -> Optional[dict]:
    """Extract a balanced JSON object assigned to a JS variable in Steam HTML."""
    import json as _json
    import re as _re

    m = _re.search(rf"{_re.escape(marker)}\s*=\s*\{{", html_text or "")
    if not m:
        return None
    start = m.end() - 1
    depth = 0
    in_str = False
    esc = False
    for idx in range(start, min(len(html_text), start + 250000)):
        ch = html_text[idx]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    obj = _json.loads(html_text[start:idx + 1])
                    return obj if isinstance(obj, dict) else None
                except Exception:
                    return None
    return None


def _extract_jwt_access_token(steam_cookies: Dict[str, str]) -> str:
    """Extract JWT access_token from Steam's steamLoginSecure cookie (`steamid||jwt`)."""
    from urllib.parse import unquote
    sls = str((steam_cookies or {}).get("steamLoginSecure") or "").strip()
    if not sls:
        return ""
    raw = unquote(sls)
    if "||" not in raw:
        return ""
    tok = raw.partition("||")[2].strip()
    if tok and tok.count(".") == 2 and len(tok) > 20:
        return tok
    return ""


def _notify_steam_auth_expired(msg: str) -> None:
    try:
        from app.state import set_steam_auth_expired
        from app.desktop_notify import notify_auth_expired
        set_steam_auth_expired(True, msg)
        notify_auth_expired("steam", msg)
    except Exception:
        pass


def _verify_offer_items_match(
    expected_items: List[dict],
    me_assets: list,
    them_assets: list,
    desc_lookup: Dict[str, dict],
    *,
    via_label: str = "",
) -> Tuple[bool, str]:
    """Enforce fail-closed 0-give + count + assetid + market_hash_name checks."""
    if len(me_assets) > 0:
        return False, f"安全拦截：报价要求我方给出 {len(me_assets)} 件物品，已拒绝接受"
    if len(them_assets) != len(expected_items):
        return False, f"数量不一致：Steam报价={len(them_assets)} 件，BUFF订单={len(expected_items)} 件"

    expected_aids = [str(it.get("assetid") or "").strip() for it in expected_items if str(it.get("assetid") or "").strip()]
    actual_aids = [str(a.get("assetid") or "").strip() for a in them_assets if isinstance(a, dict)]
    if len(expected_aids) == len(expected_items):
        if Counter(expected_aids) != Counter(actual_aids):
            return False, "资产 ID (assetid) 与 BUFF 卖家发货资产不一致"

    if desc_lookup:
        actual_mhns = []
        for a in them_assets:
            if not isinstance(a, dict):
                continue
            key_cands = [
                f"{a.get('appid')}_{a.get('classid')}_{a.get('instanceid')}",
                f"{a.get('classid')}_{a.get('instanceid')}",
            ]
            desc = next((desc_lookup.get(k) for k in key_cands if isinstance(desc_lookup.get(k), dict)), None)
            if desc and desc.get("market_hash_name"):
                actual_mhns.append(str(desc["market_hash_name"]).strip())
        expected_mhns = [
            str(it.get("market_hash_name") or "").strip()
            for it in expected_items
            if str(it.get("market_hash_name") or "").strip()
        ]
        if len(actual_mhns) == len(expected_items) and len(expected_mhns) == len(expected_items):
            if Counter(actual_mhns) != Counter(expected_mhns):
                return False, "Steam 报价物品名称与 BUFF 订单不匹配"

    prefix = f"{via_label} " if via_label else ""
    return True, f"{prefix}核对通过（我方给出0件，对方发来{len(them_assets)}件且与BUFF订单完全一致）"


def _verify_offer_via_webapi(
    trade_offer_id: str,
    expected_items: List[dict],
    access_token: str,
    proxies: Any,
    out_meta: Optional[dict] = None,
) -> Tuple[Optional[bool], str]:
    """Verify trade offer via Steam IEconService/GetTradeOffer/v1 WebAPI."""
    url = "https://api.steampowered.com/IEconService/GetTradeOffer/v1/"
    params = {
        "access_token": access_token,
        "tradeofferid": str(trade_offer_id),
        "get_descriptions": "1",
        "language": "english",
    }
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json",
    }
    try:
        resp = requests.get(
            url,
            params=params,
            headers=headers,
            proxies=proxies,
            verify=False,
            timeout=15,
        )
    except Exception as exc:
        return None, f"WebAPI 请求失败 ({type(exc).__name__})"

    if resp.status_code in (401, 403):
        _notify_steam_auth_expired("核对 Steam 交易报价时检测到登录已过期，请点击「Steam登录」重新授权")
        return False, "Steam 登录已失效，无法核对报价（WebAPI 鉴权失败）"
    if resp.status_code != 200:
        return None, f"WebAPI HTTP {resp.status_code}"

    try:
        body = resp.json()
    except Exception:
        return None, "WebAPI 返回非 JSON"
    response_obj = body.get("response") if isinstance(body, dict) else None
    offer = response_obj.get("offer") if isinstance(response_obj, dict) else None
    if not isinstance(offer, dict):
        return None, "WebAPI 未返回报价详情"

    if out_meta is not None:
        out_meta["via"] = "webapi"
        acct_other = offer.get("accountid_other")
        if acct_other is not None:
            try:
                out_meta["partner"] = str(76561197960265728 + int(acct_other))
            except (TypeError, ValueError):
                pass

    state_val = offer.get("trade_offer_state")
    if state_val is not None:
        try:
            st_int = int(state_val)
            if st_int != 2:
                return False, f"报价当前非待处理状态(state={st_int})，无需接受"
        except (TypeError, ValueError):
            pass

    me_assets = offer.get("items_to_give") if isinstance(offer.get("items_to_give"), list) else []
    them_assets = offer.get("items_to_receive") if isinstance(offer.get("items_to_receive"), list) else []

    desc_lookup: Dict[str, dict] = {}
    descriptions = response_obj.get("descriptions") if isinstance(response_obj, dict) else None
    if isinstance(descriptions, list):
        for d in descriptions:
            if not isinstance(d, dict):
                continue
            cid = str(d.get("classid") or "")
            iid = str(d.get("instanceid") or "0")
            aid = str(d.get("appid") or "")
            if aid and cid:
                desc_lookup[f"{aid}_{cid}_{iid}"] = d
            if cid:
                desc_lookup[f"{cid}_{iid}"] = d

    ok, reason = _verify_offer_items_match(
        expected_items, me_assets, them_assets, desc_lookup, via_label="WebAPI"
    )
    return ok, reason


def verify_steam_trade_offer_matches_buff(
    trade_offer_id: str,
    expected_items: List[dict],
    steam_cookies: Dict[str, str],
    *,
    out_meta: Optional[dict] = None,
) -> Tuple[bool, str]:
    """Verify 0-give + item match via Steam WebAPI first, falling back to HTML page."""
    from utils.proxy_manager import get_proxy_manager

    if not expected_items:
        return False, "待核对的 BUFF 物品清单为空"

    pm = get_proxy_manager()
    proxies = pm.get_proxies_for_request(failed=False)
    access_token = _extract_jwt_access_token(steam_cookies)
    if access_token:
        api_ok, api_reason = _verify_offer_via_webapi(
            str(trade_offer_id), expected_items, access_token, proxies, out_meta=out_meta
        )
        if api_ok is not None:
            return api_ok, api_reason

    url = STEAM_ACCEPT_REFERER.format(trade_offer_id=trade_offer_id)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }
    resp = None
    for attempt in range(2):
        try:
            req_proxies = proxies if attempt == 0 else pm.get_proxies_for_request(failed=True)
            resp = requests.get(
                url,
                headers=headers,
                cookies=steam_cookies,
                proxies=req_proxies,
                verify=False,
                timeout=15,
                allow_redirects=True,
            )
            if resp.status_code == 429 and attempt == 0:
                jittered_sleep(1.5)
                continue
            break
        except Exception as exc:
            if attempt == 0:
                continue
            return False, f"读取 Steam 报价页失败 ({type(exc).__name__})"

    if resp is None:
        return False, "读取 Steam 报价页失败"

    final_url = str(getattr(resp, "url", "") or "").lower()
    html_text = resp.text or ""
    if resp.status_code in (401, 403) or "/login" in final_url or (
        "g_steamID = false" in html_text and "login_btn_signin" in html_text
    ):
        _notify_steam_auth_expired("核对 Steam 交易报价时检测到登录已过期，请点击「Steam登录」重新授权")
        return False, "Steam 登录已失效，无法核对报价"

    if resp.status_code == 429:
        return False, "Steam 报价页返回 HTTP 429（社区限流），请等待冷却或重新获取 Steam 会话刷新 WebAPI 令牌"

    if resp.status_code != 200:
        return False, f"Steam 报价页返回 HTTP {resp.status_code}"

    trade_status = _extract_js_json_object(html_text, "g_rgCurrentTradeStatus")
    if not isinstance(trade_status, dict):
        return False, "未解析到 Steam 报价明细 (g_rgCurrentTradeStatus)"

    me_side = trade_status.get("me") if isinstance(trade_status.get("me"), dict) else {}
    them_side = trade_status.get("them") if isinstance(trade_status.get("them"), dict) else {}
    me_assets = me_side.get("assets") if isinstance(me_side.get("assets"), list) else []
    them_assets = them_side.get("assets") if isinstance(them_side.get("assets"), list) else []

    rg_desc = _extract_js_json_object(html_text, "g_rgDescriptions") or {}
    if not rg_desc:
        app_ctx = _extract_js_json_object(html_text, "g_rgAppContextData") or {}
        if isinstance(app_ctx, dict):
            for _appid_v in app_ctx.values():
                if isinstance(_appid_v, dict) and isinstance(_appid_v.get("rgDescriptions"), dict):
                    rg_desc.update(_appid_v["rgDescriptions"])

    if out_meta is not None:
        out_meta["via"] = "html"

    return _verify_offer_items_match(
        expected_items, me_assets, them_assets, rg_desc if isinstance(rg_desc, dict) else {}
    )


def accept_steam_trade_offer(
    trade_offer_id: str,
    steam_cookies: Dict[str, str],
    partner: str = "",
) -> Optional[bool]:
    """Accept one Steam offer.

    ``None`` means the POST may have reached Steam but no definitive response
    was received.  Callers must reconcile inventory instead of resending the
    non-idempotent POST immediately.
    """
    from utils.proxy_manager import get_proxy_manager
    try:
        pm = get_proxy_manager()
        url = STEAM_ACCEPT_URL.format(trade_offer_id=trade_offer_id)
        referer = STEAM_ACCEPT_REFERER.format(trade_offer_id=trade_offer_id)
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36",
            "Origin": "https://steamcommunity.com",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Referer": referer,
        }
        session_id = steam_cookies.get("sessionid", "").strip()
        data = {
            "sessionid": session_id,
            "serverid": "1",
            "tradeofferid": str(trade_offer_id),
            "partner": str(partner or ""),
            "captcha": "",
        }
        r = None
        for attempt in range(2):
            proxies = pm.get_proxies_for_request(failed=(attempt > 0))
            r = requests.post(
                url,
                headers=headers,
                cookies=steam_cookies,
                proxies=proxies,
                data=data,
                verify=False,
                timeout=15,
            )
            if r.status_code == 429 and attempt == 0:
                jittered_sleep(2.0)
                continue
            break
        if r is None:
            return None
        if r.status_code in (401, 403) or "/login" in str(getattr(r, "url", "") or "").lower():
            try:
                from app.state import set_steam_auth_expired
                set_steam_auth_expired(True, "接受 Steam 交易报价时登录已过期，请重新登录")
            except Exception:
                pass
            return None
        if r.status_code != 200:
            try:
                from app.state import log as _state_log
                _state_log(f"[收货] 接受报价 {trade_offer_id} 返回 HTTP {r.status_code}", "warn", category="receive")
            except Exception:
                pass
            return None
        raw_text = (r.text or "").strip()
        if not raw_text:
            return None
        try:
            body = r.json()
        except Exception:
            return None
        if not isinstance(body, dict):
            return None
        if body.get("tradeid"):
            return True
        if body.get("strError"):
            return False
        if "tradeid" in body or body.get("success") == 1:
            return True
        return None
    except Exception:
        return None
def _match_purchase_for_item(
    item: dict,
    pending_purchases: List[dict],
    assigned_db_ids: set,
) -> Optional[dict]:
    """Return the best matching purchase record dict (containing _db_id), or None.
    Known BUFF bills require an exact bill reference resolved from the offer.
    Goods/name matching is retained only for legacy rows without bill IDs.
    """
    goods_id_buff = item.get("goods_id")
    try:
        normalized_goods_id = (
            int(goods_id_buff) if goods_id_buff is not None else None
        )
    except (ValueError, TypeError):
        normalized_goods_id = None
    name_for_match = (item.get("market_hash_name") or item.get("name") or "").strip()
    bill_id = str(item.get("buff_order_id") or item.get("bill_order_id") or "").strip()
    if bill_id:
        matches = [p for p in pending_purchases
                   if p.get("_db_id") and p["_db_id"] not in assigned_db_ids
                   and not p.get("assetid")
                   and str(p.get("buff_order_id") or p.get("bill_order_id") or "").strip() == bill_id]
        if len(matches) != 1:
            return None
        matched = matches[0]
        if (normalized_goods_id is None or str(matched.get("goods_id")) != str(normalized_goods_id)
                or not name_for_match or (matched.get("name") or "").strip() != name_for_match):
            return None
        return matched
    if any((p.get("buff_order_id") or p.get("bill_order_id"))
           and str(p.get("goods_id")) == str(normalized_goods_id)
           for p in pending_purchases):
        # A known bill for this product must be resolved before considering
        # a generic legacy record as a substitute for it.
        return None
    exact_candidates: List[dict] = []
    name_candidates: List[dict] = []
    for p in pending_purchases:
        db_id = p.get("_db_id")
        if not db_id or db_id in assigned_db_ids:
            continue
        if p.get("assetid"):  
            continue
        if p.get("buff_order_id") or p.get("bill_order_id"):
            # Matching the same product is not proof that this offer belongs
            # to this bill: two purchases may be delivered out of order.
            continue
        try:
            purchase_goods_id = (
                int(p.get("goods_id"))
                if p.get("goods_id") is not None
                else None
            )
        except (ValueError, TypeError):
            purchase_goods_id = None
        if normalized_goods_id is not None and purchase_goods_id is not None:
            if normalized_goods_id == purchase_goods_id:
                exact_candidates.append(p)
            # Two explicit, different goods IDs must never be mixed merely
            # because BUFF returned a similar display name.
            continue
        pname = (p.get("name") or "").strip()
        if pname and name_for_match and pname == name_for_match:
            name_candidates.append(p)
    if exact_candidates:
        exact_candidates.sort(
            key=lambda x: (x.get("at") or 0, x.get("_db_id") or 0)
        )
        return exact_candidates[0]
    if len(name_candidates) != 1:
        return None
    return name_candidates[0]


def _offer_bill_items(orders: list, steam_id: str) -> dict:
    """Index only explicit offer + seller-asset references for our account."""
    index = {}
    for order in orders:
        if (not isinstance(order, dict) or not steam_id
                or str(order.get("buyer_steamid") or "") != str(steam_id)
                or order.get("state") not in {"TO_DELIVER", "DELIVERING"}
                or str(order.get("progress")) in {"104", "105", "106"}):
            continue
        asset = order.get("asset_info") or {}
        if not isinstance(asset, dict):
            continue
        offer = str(order.get("tradeofferid") or "").strip()
        asset_id = str(asset.get("assetid") or "").strip()
        bill = str(order.get("id") or "").strip()
        if offer and asset_id and bill and order.get("goods_id"):
            index.setdefault((offer, asset_id), []).append(order)
    return index
def try_receive_once(
    get_purchases: Callable[[], List[dict]],
    update_purchase: Callable[[int, dict], bool],
    get_buff_client: Callable[[], Any],
    get_steam_credentials: Callable[[], dict],
    scan_inventory: Optional[Callable[[], Tuple[bool, List[dict], str]]] = None,
    update_purchase_by_id: Optional[Callable[[int, dict], bool]] = None,
    *,
    pipeline_checkpoint: bool = False,
    is_stop_requested: Optional[Callable[[], bool]] = None,
) -> int:
    """Accept pending Buff→Steam trade offers and update purchase records.
    Uses ``update_purchase_by_id`` (O(1), keyed on SQLite primary key) when
    available to avoid the race condition where positional indices shift
    between the time they are read and when the update is applied.
    Falls back to positional ``update_purchase`` only if``update_purchase_by_id``
    is not supplied (backward-compatibility).
    Pipeline checkpoints hold the auth/activity locks for this entire call.
    A stop prevents new accept requests; an already sent acceptance still
    finishes inventory reconciliation.
    """
    if is_stop_requested and is_stop_requested():
        return 0
    purchases = get_purchases()
    pending_records: List[dict] = [
        p for p in purchases
        if p.get("pending_receipt") and not p.get("assetid") and p.get("_db_id")
    ]
    if not pending_records:
        return 0
    buff_client = get_buff_client()
    steam_cred = get_steam_credentials()
    steam_cookies_str = steam_cred.get("cookies") or ""
    steam_cookies = _cookies_str_to_dict(steam_cookies_str)
    session_id = (steam_cred.get("session_id") or "").strip()
    if session_id:
        steam_cookies["sessionid"] = session_id
    if not steam_cookies.get("sessionid") or not steam_cookies.get("steamLoginSecure"):
        return 0
    ok, pending_tasks, err = fetch_buff_steam_trade(
        buff_client, pipeline_checkpoint=pipeline_checkpoint,
    )
    if not ok or not pending_tasks:
        return 0
    bill_ids = list(dict.fromkeys(
        str(p.get("buff_order_id") or p.get("bill_order_id"))
        for p in pending_records if p.get("buff_order_id") or p.get("bill_order_id")
    ))
    bill_items = {}
    if bill_ids:
        query_bills = getattr(buff_client, "get_bill_orders", None)
        orders = []
        if callable(query_bills):
            for offset in range(0, len(bill_ids), 50):
                batch = bill_ids[offset:offset + 50]
                result = query_bills(batch)
                if not isinstance(result, list):
                    return 0
                orders.extend(order for order in result if isinstance(order, dict)
                              and str(order.get("id") or "") in batch)
        bill_items = _offer_bill_items(orders, str(steam_cred.get("steam_id") or ""))
    pending_tasks = sorted(pending_tasks, key=lambda t: (t.get("created_at") or 0, t.get("tradeofferid") or ""))
    received = 0
    received_names: List[str] = []
    def _do_update(db_id: int, positional_idx: int, data: dict) -> bool:
        """Update a purchase record, preferring _db_id-based O(1) update."""
        if update_purchase_by_id and db_id:
            return update_purchase_by_id(db_id, data)
        return update_purchase(positional_idx, data)
    for task in pending_tasks:
        if is_stop_requested and is_stop_requested():
            break
        offer_id = task.get("tradeofferid")
        if not offer_id:
            continue

        # Validate the complete local mapping before accepting an irreversible
        # Steam trade offer.  A mixed or incomplete offer must stay pending
        # instead of disappearing before we know which rows it belongs to.
        purchases = get_purchases()
        pending_records = [
            p for p in purchases
            if p.get("pending_receipt") and not p.get("assetid") and p.get("_db_id")
        ]
        assigned_db_ids: set = set()
        pairs: List[Tuple[dict, dict]] = []
        task_items = task.get("items") or []
        for original_item in task_items:
            it = dict(original_item)
            orders_for_item = bill_items.get((str(offer_id), str(it.get("assetid") or "")), [])
            if len(orders_for_item) == 1:
                order = orders_for_item[0]
                if str(it.get("goods_id")) != str(order.get("goods_id")):
                    continue
                it["buff_order_id"] = str(order["id"])
                asset = order.get("asset_info") or {}
                it["paintwear"] = asset.get("paintwear")
                it["classid"] = asset.get("classid")
            elif orders_for_item:
                # Duplicate or conflicting bill references cannot authorize
                # acceptance even if an unrelated legacy row has this name.
                continue
            matched = _match_purchase_for_item(
                it,
                pending_records,
                assigned_db_ids,
            )
            if matched is not None:
                assigned_db_ids.add(matched["_db_id"])
                pairs.append((matched, it))
        if not task_items or len(pairs) != len(task_items):
            continue
        pairs.sort(
            key=lambda x: (x[0].get("at") or 0, x[0].get("_db_id") or 0)
        )

        # A seller-side asset ID is not proof of the asset ID that Steam will
        # assign in our inventory.  Take a successful pre-accept snapshot so
        # only genuinely new recipient-side assets can complete local rows.
        if not scan_inventory:
            continue
        ok_before, before_items, _ = scan_inventory()
        if not ok_before:
            # Keep the offer pending and retry on the next worker pass.  Once
            # accepted, we cannot safely reconstruct this baseline.
            continue
        baseline_asset_ids = {
            str(inv_item.get("assetid") or "")
            for inv_item in before_items
            if inv_item.get("assetid")
        }

        if is_stop_requested and is_stop_requested():
            break
        try:
            from app.state import log as _state_log
        except Exception:
            _state_log = None
        offer_meta: Dict[str, Any] = {}
        verified, verify_reason = verify_steam_trade_offer_matches_buff(
            str(offer_id), [it for _, it in pairs], steam_cookies, out_meta=offer_meta
        )
        if not verified:
            if _state_log:
                _state_log(f"[收货] 报价 {offer_id} 核对未通过（{verify_reason}），已跳过", "warn", category="receive")
            continue
        if _state_log:
            _state_log(f"[收货] 报价 {offer_id} {verify_reason}，正在自动接受…", "info", category="receive")
        accept_result = accept_steam_trade_offer(
            str(offer_id), steam_cookies, partner=str(offer_meta.get("partner") or "")
        )
        if accept_result is False:
            if _state_log:
                _state_log(f"[收货] 报价 {offer_id} 接受失败（Steam 拒绝或报价已失效）", "warn", category="receive")
            continue
        if accept_result is None and _state_log:
            _state_log(f"[收货] 报价 {offer_id} 接受响应不明确，将核对库存确认是否已入库", "warn", category="receive")
        already_used = {str(p.get("assetid")) for p in get_purchases() if p.get("assetid")}
        inv_by_name: Dict[str, List[dict]] = {}
        required_by_name = Counter(
            (it.get("market_hash_name") or "").strip()
            for _, it in pairs
            if (it.get("market_hash_name") or "").strip()
        )
        discovered_by_asset_id: Dict[str, dict] = {}

        # Steam inventory propagation is eventually consistent.  Poll for the
        # whole accepted offer instead of treating a single partial snapshot as
        # complete.  Keep any still-missing row pending for manual/retry repair.
        for _attempt in range(INVENTORY_SETTLE_ATTEMPTS):
            jittered_sleep(INVENTORY_SETTLE_DELAY_SECONDS)
            ok_inv, inv_list, _ = scan_inventory()
            if ok_inv:
                for inv_item in inv_list or []:
                    aid = str(inv_item.get("assetid") or "")
                    if (
                        not aid
                        or aid in baseline_asset_ids
                        or aid in already_used
                    ):
                        continue
                    mhn = (inv_item.get("market_hash_name") or "").strip()
                    if mhn:
                        discovered_by_asset_id[aid] = inv_item

                inv_by_name = {}
                for aid, inv_item in discovered_by_asset_id.items():
                    mhn = (inv_item.get("market_hash_name") or "").strip()
                    inv_by_name.setdefault(mhn, []).append(inv_item)
                for mhn in inv_by_name:
                    inv_by_name[mhn].sort(
                        key=lambda x: str(x.get("assetid") or "")
                    )

                if required_by_name and all(
                    len(inv_by_name.get(mhn, [])) >= required
                    for mhn, required in required_by_name.items()
                ):
                    break

        for purchase_rec, it in pairs:
            mhn = (it.get("market_hash_name") or "").strip()
            our_assetid = None
            if mhn and inv_by_name.get(mhn):
                from app.receipt_sync import _wear_identity

                identity = _wear_identity(mhn, it)
                available = [inv for inv in inv_by_name[mhn]
                             if str(inv.get("assetid") or "") not in already_used]
                if it.get("buff_order_id"):
                    # Within a received offer, identical names also cannot be
                    # assigned to bills arbitrarily. Keep ambiguity pending.
                    same_identity = sum(
                        _wear_identity((item.get("market_hash_name") or "").strip(), item) == identity
                        for _, item in pairs
                    )
                    available = [inv for inv in available if
                                 str(inv.get("assetid")) == str(it.get("assetid"))
                                 or (identity is not None and same_identity == 1
                                     and _wear_identity(mhn, inv) == identity)]
                    if len(available) != 1:
                        available = []
                for inv_item in available:
                    aid = str(inv_item.get("assetid") or "")
                    if aid in already_used:
                        continue
                    our_assetid = aid
                    already_used.add(aid)
                    inv_by_name[mhn].remove(inv_item)
                    break
            if our_assetid:
                db_id = purchase_rec.get("_db_id") or 0
                pos_idx = next(
                    (i for i, p in enumerate(purchases) if p.get("_db_id") == db_id),
                    -1,
                )
                updated = _do_update(
                    db_id,
                    pos_idx,
                    {"assetid": our_assetid, "pending_receipt": False},
                )
                if updated:
                    received += 1
                    item_label = (purchase_rec.get("name") or mhn or "").strip()
                    if item_label:
                        received_names.append(item_label)
                already_used.add(our_assetid)
        jittered_sleep(1)
    if received > 0:
        from app.desktop_notify import notify_trade_received
        notify_trade_received(received, received_names, source="auto")
    return received
