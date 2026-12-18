import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from config import get_steam
from steam.inventory import CS2_APP_ID, CS2_CONTEXT_SECONDARY, fetch_cs2_inventory
from steam.session import create_market_session
def _safe_iso(ts: float) -> Optional[str]:
    if not ts:
        return None
    try:
        return datetime.utcfromtimestamp(ts).isoformat() + "Z"
    except (OSError, OverflowError, ValueError):
        return None
_STRICT_PROTECTION_PHRASES = (
    "trade-protected",
    "trade protected",
    "交易保护",
    "reversible",
    "可撤回",
)
_COOLDOWN_PHRASES = (
    "tradable/marketable after",
    "tradable after",
    "marketable after",
)


def _has_protection_phrase(val: str) -> bool:
    low = (val or "").lower()
    return any(p in low for p in _STRICT_PROTECTION_PHRASES)


def _extract_cooldown_ts(val: str) -> float:
    date_match = re.search(r"\[date\](\d+)\[/date\]", val)
    if date_match:
        return float(date_match.group(1))
    m = re.search(r"until (.+?) GMT", val)
    if not m:
        return 0.0
    raw = m.group(1).replace(" (", " ").replace(")", "")
    try:
        dt = datetime.strptime(raw, "%b %d, %Y %H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def _parse_cooldown_info(owner_descriptions: List[dict]) -> Tuple[str, float, bool]:
    prot_text = ""
    prot_ts = 0.0
    cd_text = ""
    cd_ts = 0.0
    found_prot = False
    for d in owner_descriptions or []:
        if not isinstance(d, dict):
            continue
        val = d.get("value") or ""
        low = val.lower()
        is_prot = any(p in low for p in _STRICT_PROTECTION_PHRASES)
        is_cd = any(p in low for p in _COOLDOWN_PHRASES)
        if not is_prot and not is_cd:
            continue
        ts = _extract_cooldown_ts(val)
        if is_prot:
            if not found_prot:
                prot_text = val
                prot_ts = ts
                found_prot = True
            elif not prot_ts and ts:
                prot_ts = ts
        elif not cd_text:
            cd_text = val
            cd_ts = ts
    if found_prot:
        return prot_text, prot_ts, True
    if cd_text:
        return cd_text, cd_ts, False
    return "", 0.0, False


def _parse_cooldown(owner_descriptions: List[dict]) -> Tuple[str, float]:
    text, ts, _is_prot = _parse_cooldown_info(owner_descriptions)
    return text, ts
def scan_cs2_inventory() -> Tuple[bool, List[Dict[str, Any]], str]:
    cred = get_steam()
    steam_id = cred.get("steam_id")
    cookies = cred.get("cookies")
    if not steam_id or not cookies:
        return False, [], "未配置 Steam steam_id 或 cookies"
    session = create_market_session(cookies, steam_id)
    data = fetch_cs2_inventory(session, steam_id)
    if not data:
        return False, [], "获取 CS2 库存失败"
    if isinstance(data, dict) and data.get("auth_expired"):
        try:
            from app.state import set_steam_auth_expired
            from app.desktop_notify import notify_auth_expired
            msg = "Steam 登录已过期，无法读取库存，请点击「Steam登录」重新授权"
            set_steam_auth_expired(True, msg)
            notify_auth_expired("steam", msg)
        except Exception:
            pass
        return False, [], "登录已过期，请重新登录"
    items: List[Dict[str, Any]] = []
    now = time.time()
    desc_map: Dict[tuple, Dict[str, Any]] = {}
    for d in data.get("descriptions") or []:
        cid = d.get("classid")
        if cid:
            iid = d.get("instanceid") or "0"
            desc_map[(str(cid), str(iid))] = d
    for asset in data.get("assets") or []:
        cid = str(asset.get("classid", ""))
        iid = str(asset.get("instanceid") or "0")
        desc = desc_map.get((cid, iid)) or desc_map.get((cid, "0"))
        if not desc:
            continue
        name = desc.get("name") or ""
        market_hash_name = desc.get("market_hash_name") or desc.get("market_name") or name
        marketable = int(desc.get("marketable", 0))
        tradable = int(desc.get("tradable", 0))
        owner_desc = (desc.get("owner_descriptions") or []) + (desc.get("descriptions") or [])
        cd_text, cd_ts, is_prot_phrase = _parse_cooldown_info(owner_desc)
        contextid_str = str(asset.get("contextid", ""))
        is_ctx16 = contextid_str == str(CS2_CONTEXT_SECONDARY)
        has_active_protection = bool(is_prot_phrase and (not cd_ts or now < cd_ts))
        trade_protected = is_ctx16 or has_active_protection
        if trade_protected and not cd_text:
            cd_text = "Steam 7天交易保护中 (contextid=16)"
        has_active_cd = bool(cd_ts and now < cd_ts)
        can_trade = (tradable == 1) and (not trade_protected) and (not has_active_cd)
        can_sell = (marketable == 1) and (not trade_protected)
        properties = {
            str(prop.get("propertyid")): prop
            for prop in (asset.get("asset_properties") or []) if isinstance(prop, dict)
        }
        items.append(
            {
                "name": name,
                "market_hash_name": market_hash_name,
                "assetid": str(asset.get("assetid", "")),
                "classid": cid,
                "instanceid": iid,
                "paintwear": (properties.get("2") or {}).get("float_value"),
                "paintseed": (properties.get("1") or {}).get("int_value"),
                "appid": int(asset.get("appid", CS2_APP_ID)),
                "contextid": contextid_str,
                "marketable": marketable,
                "commodity": int(desc.get("commodity") or 0) == 1,
                "tradable": tradable,
                "trade_protected": trade_protected,
                "protection_until": cd_ts or None,
                "protection_until_iso": _safe_iso(cd_ts),
                "cooldown_text": cd_text,
                "cooldown_at": cd_ts or None,
                "cooldown_at_iso": _safe_iso(cd_ts),
                "can_sell": can_sell,
                "can_trade": can_trade,
            }
        )
    items.sort(key=lambda x: (not x["can_sell"], not x["can_trade"], x["name"]))
    return True, items, ""
