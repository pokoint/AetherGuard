import json
import re
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import unquote
import requests
from bs4 import BeautifulSoup
STEAM_REQUEST_TIMEOUT = 25
STEAM_REQUEST_RETRIES = 2
STEAM_REQUEST_RETRY_DELAY = 3
from utils.proxy_manager import get_proxy_manager
from steam.request_policy import MarketCooldown, SteamMarketCooldownActive
try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass
MYLISTINGS_URL = "https://steamcommunity.com/market/mylistings/"
MYLISTINGS_HTML_URL = "https://steamcommunity.com/market/mylistings/"
MYHISTORY_RENDER_URL = "https://steamcommunity.com/market/myhistory/render/"
RETRY_STATUS_CODES = (502, 503, 504)

# Dedicated short cooldown for authenticated personal endpoints (/mylistings, /myhistory)
# so public market-depth 429s never block personal active-listing / sold-history sync.
_personal_market_cooldown = MarketCooldown()


def _get_with_retry(
    url: str,
    params: dict,
    headers: dict,
    cookies: dict,
    debug_fn: Optional[Callable[[str], None]],
    *,
    bypass_cooldown: bool = False,
) -> requests.Response:
    last_err = None
    pm = get_proxy_manager()
    for attempt in range(STEAM_REQUEST_RETRIES + 1):
        if not bypass_cooldown:
            rem = _personal_market_cooldown.remaining()
            if rem > 0:
                raise SteamMarketCooldownActive(rem)
        try:
            proxies = pm.get_proxies_for_request(failed=(attempt > 0))
            if proxies:
                _debug(debug_fn, f"[Steam 请求] 正在使用代理池 {proxies.get('http')} 访问: {url}")
            r = requests.get(url, params=params, headers=headers, cookies=cookies, proxies=proxies, verify=False, timeout=STEAM_REQUEST_TIMEOUT)
            if r.status_code == 429:
                ra = r.headers.get("Retry-After")
                wait_s = _personal_market_cooldown.defer(ra or "20")
                _debug(debug_fn, f"[Steam 个人接口] HTTP 429，个人接口冷却 {wait_s:.0f}s")
                return r
            if r.status_code == 200:
                _personal_market_cooldown.record_success()
            if r.status_code in RETRY_STATUS_CODES and attempt < STEAM_REQUEST_RETRIES:
                _debug(debug_fn, f"[Steam 请求] HTTP {r.status_code}，{STEAM_REQUEST_RETRY_DELAY}s 后重试 ({attempt + 1}/{STEAM_REQUEST_RETRIES})")
                time.sleep(STEAM_REQUEST_RETRY_DELAY)
                continue
            return r
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError, requests.exceptions.ProxyError) as e:
            last_err = e
            if attempt < STEAM_REQUEST_RETRIES:
                _debug(debug_fn, f"[Steam 请求] {type(e).__name__}，{STEAM_REQUEST_RETRY_DELAY}s 后重试 ({attempt + 1}/{STEAM_REQUEST_RETRIES})")
                time.sleep(STEAM_REQUEST_RETRY_DELAY)
            else:
                raise
    if last_err:
        raise last_err
    return None
def _cookies_to_dict(cookies) -> dict:
    if isinstance(cookies, dict):
        return dict(cookies)
    out = {}
    for part in (cookies or "").split(";"):
        s = part.strip()
        if "=" in s:
            k, _, v = s.partition("=")
            out[k.strip()] = v.strip()
    return out
def _extract_js_var(html: str, var_name: str) -> str:
    prefix = f"var {var_name} = "
    i = html.find(prefix)
    if i < 0:
        return ""
    i += len(prefix)
    while i < len(html) and html[i].isspace():
        i += 1
    if i >= len(html) or html[i] not in ("{", "["):
        return ""
    open_ch = html[i]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    start = i
    j = i
    while j < len(html):
        ch = html[j]
        if ch == open_ch:
            depth += 1
            j += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return html[start : j + 1]
            j += 1
        elif ch in ('"', "'"):
            q = ch
            k = j + 1
            while k < len(html):
                if html[k] == "\\":
                    k += 2
                    continue
                if html[k] == q:
                    k += 1
                    break
                k += 1
            j = k
        else:
            j += 1
    return ""
def _debug(debug_fn: Optional[Callable[[str], None]], msg: str) -> None:
    if debug_fn:
        debug_fn(msg)
def _parse_assets_730_2(market_data: dict, debug_fn: Optional[Callable[[str], None]] = None) -> Dict[str, dict]:
    assets_dict = (market_data.get("assets") or {}).get("730", {}).get("2", {})
    if not isinstance(assets_dict, dict):
        return {}
    out = {}
    for aid, info in assets_dict.items():
        if not isinstance(info, dict):
            continue
        canonical_id = str((info.get("id") or aid)).strip()
        if canonical_id:
            out[canonical_id] = info
    return out
def _parse_sell_listings_from_html(html: str, debug_fn: Optional[Callable[[str], None]] = None) -> Tuple[Set[str], Dict[str, str]]:
    assetids: Set[str] = set()
    name_by_assetid: Dict[str, str] = {}
    listing_js = _extract_js_var(html, "g_rgListingInfo")
    inventory_js = _extract_js_var(html, "g_rgInventory")
    if not listing_js or not inventory_js:
        return assetids, name_by_assetid
    try:
        listings = json.loads(listing_js)
    except (json.JSONDecodeError, TypeError):
        return assetids, name_by_assetid
    try:
        inventory = json.loads(inventory_js)
    except (json.JSONDecodeError, TypeError):
        inventory = {}
    item_db: Dict[str, dict] = {}
    for appid, ctx_dict in (inventory if isinstance(inventory, dict) else {}).items():
        if not isinstance(ctx_dict, dict):
            continue
        for ctx, asset_dict in ctx_dict.items():
            if not isinstance(asset_dict, dict):
                continue
            for aid, details in asset_dict.items():
                if isinstance(details, dict):
                    item_db[str(aid)] = details
    for list_id, info in (listings if isinstance(listings, dict) else {}).items():
        if not isinstance(info, dict):
            continue
        asset = info.get("asset")
        if not isinstance(asset, dict):
            continue
        aid = str(asset.get("id", "")).strip()
        if not aid:
            continue
        assetids.add(aid)
        details = item_db.get(aid, {})
        h = (details.get("market_hash_name") or "").strip()
        if h:
            name_by_assetid[aid] = h
    return assetids, name_by_assetid
def _extract_assets_any_ctx(market_data: dict) -> Dict[str, dict]:
    """Collect asset metadata dicts across all appid 730 contexts (supports dict or list shapes)."""
    out: Dict[str, dict] = {}
    app_730 = (market_data.get("assets") or {}).get("730") or {}
    if not isinstance(app_730, dict):
        return out
    for _ctx, asset_dict in app_730.items():
        if not isinstance(asset_dict, dict):
            continue
        for aid, info in asset_dict.items():
            if not isinstance(info, dict):
                continue
            canonical_id = str(info.get("id") or aid).strip()
            if canonical_id:
                out[canonical_id] = info
    return out


def _collect_mylistings_json(data: dict, assetids: Set[str], name_by_assetid: Dict[str, str], debug_fn=None) -> None:
    parsed = _extract_assets_any_ctx(data)
    def _extract_list(container):
        if isinstance(container, dict):
            return list(container.values())
        if isinstance(container, list):
            return container
        return []
    all_entries = _extract_list(data.get("listings")) + _extract_list(data.get("listings_to_confirm"))
    for entry in all_entries:
        if not isinstance(entry, dict):
            continue
        asset = entry.get("asset") or {}
        if not isinstance(asset, dict):
            continue
        aid = str(asset.get("id") or asset.get("assetid") or "").strip()
        if not aid:
            continue
        assetids.add(aid)
        meta = parsed.get(aid) or {}
        mhn = (
            asset.get("market_hash_name")
            or asset.get("name")
            or meta.get("market_hash_name")
            or meta.get("market_name")
            or meta.get("name")
            or ""
        ).strip()
        if mhn:
            name_by_assetid[aid] = mhn
    for aid, p in parsed.items():
        if aid not in assetids:
            assetids.add(aid)
        if aid not in name_by_assetid:
            mhn = (p.get("market_hash_name") or p.get("market_name") or p.get("name") or "").strip()
            if mhn:
                name_by_assetid[aid] = mhn


def fetch_my_listings(
    cookies,
    debug_fn: Optional[Callable[[str], None]] = None,
    *,
    bypass_cooldown: bool = False,
) -> Tuple[bool, Set[str], str, Dict[str, str]]:
    try:
        c = _cookies_to_dict(cookies)
        if not c.get("steamLoginSecure"):
            _debug(debug_fn, "[mylistings] 无 steamLoginSecure，未登录")
            return False, set(), "未登录 Steam", {}

        # 1) 优先调用结构化 norender=1 JSON 接口（准确支持 0 个在售及分页）
        json_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36",
            "Accept": "application/json,text/plain,*/*",
            "X-Requested-With": "XMLHttpRequest",
        }
        assetids: Set[str] = set()
        name_by_assetid: Dict[str, str] = {}
        start = 0
        count = 100
        json_ok = False
        for _page in range(5):
            r2 = _get_with_retry(
                MYLISTINGS_URL,
                {"norender": "1", "start": str(start), "count": str(count)},
                json_headers,
                c,
                debug_fn,
                bypass_cooldown=bypass_cooldown,
            )
            if r2 is None or r2.status_code != 200:
                break
            try:
                data = r2.json() if r2.text else {}
            except (ValueError, TypeError):
                break
            if not isinstance(data, dict) or not data.get("success"):
                break
            json_ok = True
            _collect_mylistings_json(data, assetids, name_by_assetid, debug_fn)
            total_cnt = int(data.get("total_count") or 0)
            num_returned = int(data.get("num_active_listings") or total_cnt or 0)
            if len(data.get("listings") or []) < count and (start + count >= max(total_cnt, num_returned)):
                break
            if start + count >= total_cnt:
                break
            start += count
        if json_ok:
            _debug(debug_fn, f"[mylistings] JSON 在售 {len(assetids)} 个, 有名称 {len(name_by_assetid)} 个")
            return True, assetids, "", name_by_assetid

        # 2) 回退 HTML 页面解析（包括 0 条在售 []/{} 的情况）
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        r = _get_with_retry(MYLISTINGS_HTML_URL, {"tab": "sell"}, headers, c, debug_fn, bypass_cooldown=bypass_cooldown)
        if r.status_code != 200:
            return False, set(), f"HTTP {r.status_code}", {}
        html = r.text or ""
        if "login" in (getattr(r, "url", "") or "").lower() and "g_rgListingInfo" not in html:
            return False, set(), "Steam 登录已失效", {}
        assetids, name_by_assetid = _parse_sell_listings_from_html(html, debug_fn)
        if "g_rgListingInfo" in html:
            _debug(debug_fn, f"[mylistings] HTML 在售 {len(assetids)} 个, 有名称 {len(name_by_assetid)} 个")
            return True, assetids, "", name_by_assetid
        return False, set(), "未解析到在售列表", {}
    except Exception as e:
        _debug(debug_fn, f"[mylistings] 异常: {type(e).__name__}: {e}")
        return False, set(), str(e)[:120], {}
_HOVER_PATTERN = re.compile(
    r"CreateItemHoverFromContainer\s*\(\s*g_rgAssets\s*,\s*'(history_row_\d+_\d+)_name'\s*,\s*(\d+)\s*,\s*'(\d+)'\s*,\s*'(\d+)'"
)


def _history_account_currency(cookies: dict) -> Optional[str]:
    from app.accounts import get_current_account

    account = get_current_account() or {}
    cookie_steam_id = unquote(str(cookies.get("steamLoginSecure") or "")).partition("||")[0]
    if not cookie_steam_id.isdigit() or cookie_steam_id != str(account.get("steam_id") or ""):
        return None
    return str(account.get("currency_code") or "").strip().upper() or None


def _currency_code_from_price_text(text: str, account_currency: Optional[str] = None) -> Optional[str]:
    s = (text or "").strip()
    if "¥" in s or "￥" in s or "CNY" in s or "RMB" in s:
        return "CNY"
    if "₴" in s or "грн" in s or "UAH" in s:
        return "UAH"
    if "HK" in s and "$" in s:
        return "HKD"
    if "NT" in s and "$" in s:
        return "TWD"
    if "R$" in s or "BRL" in s:
        return "BRL"
    if "S$" in s and "US$" not in s:
        return "SGD"
    if "CDN$" in s or "CA$" in s or "CAD" in s:
        return "CAD"
    if "A$" in s or "AU$" in s or "AUD" in s:
        return "AUD"
    if "NZ$" in s or "NZD" in s:
        return "NZD"
    if "£" in s or "GBP" in s:
        return "GBP"
    if "₺" in s or "TRY" in s:
        return "TRY"
    if "₩" in s or "KRW" in s:
        return "KRW"
    if "₸" in s or "KZT" in s:
        return "KZT"
    if "zł" in s or "PLN" in s:
        return "PLN"
    if "₱" in s or "PHP" in s:
        return "PHP"
    if "฿" in s or "THB" in s:
        return "THB"
    if "₫" in s or "VND" in s:
        return "VND"
    if "Rp" in s or "IDR" in s:
        return "IDR"
    if "RM" in s or "MYR" in s:
        return "MYR"
    if "CHF" in s:
        return "CHF"
    if "₹" in s or "INR" in s:
        return "INR"
    if "₽" in s or "pуб" in s or "руб" in s or "RUB" in s:
        return "RUB"
    if "€" in s or "EUR" in s:
        return "EUR"
    if "USD" in s or "US$" in s or "$" in s:
        return "USD"
    if account_currency and re.search(r"\d", s):
        return account_currency
    return None


def _parse_localized_price_number(raw_text: str) -> Optional[float]:
    s = re.sub(r"[^\d.,]", "", (raw_text or "").replace("\xa0", "").replace(" ", ""))
    if not s:
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) <= 2:
            s = parts[0] + "." + parts[1]
        else:
            s = s.replace(",", "")
    try:
        v = float(s)
        return v if v > 0 else None
    except (ValueError, TypeError):
        return None


def _steam_currency_id_to_code(raw_cid: Any, fallback: Optional[str] = None) -> Optional[str]:
    try:
        from steam.market_orders import _STEAM_CURRENCY_CODES
        cid = int(raw_cid or 0)
        if cid >= 2000:
            cid -= 2000
        code = _STEAM_CURRENCY_CODES.get(cid)
        if code:
            return code
    except (TypeError, ValueError):
        pass
    return fallback


def _parse_history_events_json(
    data: dict,
    account_currency: Optional[str],
    rate_map: Dict[str, float],
    debug_fn=None,
) -> Tuple[Dict[str, float], List[dict]]:
    sold: Dict[str, float] = {}
    events_out: List[dict] = []
    events = data.get("events")
    if not isinstance(events, list):
        return sold, events_out
    listings = data.get("listings") if isinstance(data.get("listings"), dict) else {}
    purchases = data.get("purchases") if isinstance(data.get("purchases"), dict) else {}
    assets_map = _extract_assets_any_ctx(data)

    for ev in events:
        if not isinstance(ev, dict):
            continue
        try:
            ev_type = int(ev.get("event_type") or 0)
        except (TypeError, ValueError):
            continue
        if ev_type != 3:
            continue
        listing_id = str(ev.get("listingid") or "").strip()
        purchase_id = str(ev.get("purchaseid") or "").strip()
        if not listing_id:
            continue
        listing = listings.get(listing_id) if isinstance(listings.get(listing_id), dict) else {}
        purchase = purchases.get(f"{listing_id}_{purchase_id}") if purchase_id else None
        if not isinstance(purchase, dict) and purchase_id:
            for pval in purchases.values():
                if isinstance(pval, dict) and str(pval.get("purchaseid") or "") == purchase_id and str(pval.get("listingid") or "") == listing_id:
                    purchase = pval
                    break
        purchase = purchase if isinstance(purchase, dict) else {}

        asset = (listing.get("asset") if isinstance(listing.get("asset"), dict) else None) or (purchase.get("asset") if isinstance(purchase.get("asset"), dict) else None) or {}
        appid_val = asset.get("appid")
        if appid_val is not None and str(appid_val) != "730":
            continue
        asset_id = str(asset.get("id") or asset.get("assetid") or "").strip()
        buyer_asset_id = str(asset.get("new_id") or "").strip()
        if not asset_id:
            continue
        asset_meta = assets_map.get(asset_id) or (assets_map.get(buyer_asset_id) if buyer_asset_id else None) or {}
        mhn = (
            asset_meta.get("market_hash_name")
            or asset_meta.get("market_name")
            or asset_meta.get("name")
            or asset.get("market_hash_name")
            or asset.get("name")
            or ""
        ).strip()

        buyer_paid_cny = None
        buyer_paid_local = None
        cur_code = None

        rec_amt = purchase.get("received_amount")
        rec_cid = purchase.get("received_currencyid") or purchase.get("currencyid") or listing.get("currencyid")
        if rec_amt is not None:
            try:
                net_local = float(rec_amt) / 100.0
                if net_local > 0:
                    cur_code = _steam_currency_id_to_code(rec_cid, account_currency)
                    if cur_code == "CNY":
                        buyer_paid_cny = round(net_local * 1.15, 2)
                        buyer_paid_local = buyer_paid_cny
                    elif cur_code and rate_map.get(cur_code):
                        net_cny = net_local * float(rate_map[cur_code])
                        buyer_paid_cny = round(net_cny * 1.15, 2)
                        buyer_paid_local = round(net_local * 1.15, 2)
            except (TypeError, ValueError):
                pass

        if buyer_paid_cny is None:
            paid_amt = purchase.get("paid_amount")
            paid_fee = purchase.get("paid_fee") or 0
            if paid_amt is None:
                paid_amt = listing.get("price")
                paid_fee = listing.get("fee") or 0
            paid_cid = purchase.get("currencyid") or listing.get("currencyid") or rec_cid
            if paid_amt is not None:
                try:
                    gross_local = (float(paid_amt) + float(paid_fee or 0)) / 100.0
                    if gross_local > 0:
                        cur_code = _steam_currency_id_to_code(paid_cid, account_currency)
                        if cur_code == "CNY":
                            buyer_paid_cny = round(gross_local, 2)
                            buyer_paid_local = buyer_paid_cny
                        elif cur_code and rate_map.get(cur_code):
                            buyer_paid_cny = round(gross_local * float(rate_map[cur_code]), 2)
                            buyer_paid_local = round(gross_local, 2)
                except (TypeError, ValueError):
                    pass

        if buyer_paid_cny is None or buyer_paid_cny <= 0:
            continue

        try:
            sold_ts = float(purchase.get("time_sold") or ev.get("time_event") or 0)
        except (TypeError, ValueError):
            sold_ts = 0.0

        sold[asset_id] = buyer_paid_cny
        if buyer_asset_id and buyer_asset_id not in sold:
            sold[buyer_asset_id] = buyer_paid_cny
        events_out.append({
            "listing_id": listing_id,
            "purchase_id": purchase_id,
            "assetid": asset_id,
            "buyer_assetid": buyer_asset_id,
            "market_hash_name": mhn,
            "sale_price": buyer_paid_cny,
            "sale_price_local": buyer_paid_local,
            "currency_code": cur_code or "CNY",
            "sold_at": sold_ts,
        })
    _debug(debug_fn, f"[myhistory] JSON event_type=3 售出 {len(events_out)} 条, sold_map={len(sold)}")
    return sold, events_out


def _parse_history_html_fallback(
    html: str,
    hovers: str,
    account_currency: Optional[str],
    rate_map: Dict[str, float],
    debug_fn=None,
) -> Tuple[Dict[str, float], List[dict]]:
    row_to_assetid = {}
    for m in _HOVER_PATTERN.finditer(hovers or ""):
        row_to_assetid[m.group(1)] = str(m.group(4))
    sold: Dict[str, float] = {}
    events_out: List[dict] = []
    if not html:
        return sold, events_out
    soup = BeautifulSoup(html, "html.parser")
    rows = [div for div in soup.find_all("div", class_="market_listing_row") if (div.get("id") or "").startswith("history_row_")]
    for row in rows:
        row_id = row.get("id") or ""
        assetid = row_to_assetid.get(row_id)
        if not assetid:
            row_str = str(row)
            fallback = re.search(r"assetid[\"']?\s*[:=]\s*[\"']?(\d+)[\"']?", row_str, re.I)
            if fallback:
                assetid = str(fallback.group(1))
            else:
                link = row.find("a", href=re.compile(r"assetid=\d+"))
                if link and link.get("href"):
                    ma = re.search(r"assetid=(\d+)", link["href"])
                    if ma:
                        assetid = str(ma.group(1))
        if not assetid:
            continue
        assetid = str(assetid)
        status_div = row.find("div", class_="market_listing_listed_date_combined")
        status_text = (status_div.get_text(" ", strip=True) or "") if status_div else ""
        gain_div = row.find("div", class_="market_listing_gainorloss")
        gain_text = (gain_div.get_text(strip=True) or "") if gain_div else ""
        who_div = row.find("div", class_="market_listing_whoactedwith")
        who_text = (who_div.get_text(" ", strip=True) or "") if who_div else ""
        is_sold_row = (
            any(s in status_text for s in ("Sold", "已售出", "出售"))
            or (gain_text == "-" and bool(who_text))
        )
        if not is_sold_row:
            continue
        price_el = row.find("span", class_="market_listing_price")
        if not price_el:
            continue
        raw_text = price_el.get_text() or ""
        cur_code = _currency_code_from_price_text(raw_text, account_currency)
        if not cur_code:
            continue
        raw = _parse_localized_price_number(raw_text)
        if not raw or raw <= 0:
            continue
        try:
            cny_raw = raw
            if cur_code != "CNY":
                rate = rate_map.get(cur_code)
                if not rate or rate <= 0:
                    continue
                cny_raw = raw * rate
            buyer_cny = round(cny_raw * 1.15, 2)
            name_el = row.find("span", class_="market_listing_item_name")
            item_name = (name_el.get_text(" ", strip=True) or "").strip() if name_el else ""
            sold[assetid] = buyer_cny
            events_out.append({
                "assetid": assetid,
                "market_hash_name": item_name,
                "sale_price": buyer_cny,
                "sale_price_local": round(raw * 1.15, 2) if cur_code != "CNY" else buyer_cny,
                "currency_code": cur_code,
                "sold_at": 0.0,
            })
        except (ValueError, TypeError):
            pass
    _debug(debug_fn, f"[myhistory] HTML 回退解析售出 {len(events_out)} 条")
    return sold, events_out


def fetch_my_history_sold_detailed(
    cookies,
    debug_fn: Optional[Callable[[str], None]] = None,
    *,
    bypass_cooldown: bool = False,
) -> Tuple[bool, Dict[str, float], List[dict], str]:
    try:
        c = _cookies_to_dict(cookies)
        if not c.get("steamLoginSecure"):
            _debug(debug_fn, "[myhistory] 无 steamLoginSecure，未登录")
            return False, {}, [], "未登录 Steam"
        account_currency = _history_account_currency(c)
        from utils.money import get_live_exchange_rates
        rate_map: Dict[str, float] = get_live_exchange_rates()

        # 1) 优先使用 norender=1 结构化 JSON（避免 Steam 改版 HTML 文案/正则漏单）
        json_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36",
            "Accept": "application/json,text/plain,*/*",
            "X-Requested-With": "XMLHttpRequest",
        }
        sold_total: Dict[str, float] = {}
        events_total: List[dict] = []
        json_ok = False
        start = 0
        count = 100
        for _page in range(3):
            r = _get_with_retry(
                MYHISTORY_RENDER_URL,
                {"query": "", "start": start, "count": count, "norender": 1},
                json_headers,
                c,
                debug_fn,
                bypass_cooldown=bypass_cooldown,
            )
            if r is None or r.status_code != 200:
                break
            try:
                data = r.json() if r.text else {}
            except (ValueError, TypeError):
                break
            if not isinstance(data, dict) or not data.get("success") or not isinstance(data.get("events"), list):
                break
            json_ok = True
            s_page, ev_page = _parse_history_events_json(data, account_currency, rate_map, debug_fn)
            sold_total.update(s_page)
            events_total.extend(ev_page)
            total_cnt = int(data.get("total_count") or 0)
            if len(data.get("events") or []) == 0 or start + count >= total_cnt:
                break
            start += count
        if json_ok:
            return True, sold_total, events_total, ""

        # 2) 回退旧版 render HTML 解析
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "X-Requested-With": "XMLHttpRequest",
        }
        params = {"query": "", "start": 0, "count": 100, "contextid": 2, "appid": 730}
        r = _get_with_retry(MYHISTORY_RENDER_URL, params, headers, c, debug_fn, bypass_cooldown=bypass_cooldown)
        _debug(debug_fn, f"[myhistory] HTML fallback status={r.status_code}")
        if r.status_code != 200:
            return False, {}, [], f"HTTP {r.status_code}"
        data = r.json() if r.text else {}
        if not data.get("success"):
            _debug(debug_fn, f"[myhistory] success=false, message={data.get('message', '')}")
            return False, {}, [], data.get("message", "请求失败")
        sold_fb, ev_fb = _parse_history_html_fallback(
            data.get("results_html") or "",
            data.get("hovers") or "",
            account_currency,
            rate_map,
            debug_fn,
        )
        return True, sold_fb, ev_fb, ""
    except Exception as e:
        _debug(debug_fn, f"[myhistory] 异常: {type(e).__name__}: {e}")
        return False, {}, [], str(e)[:120]


def fetch_my_history_sold(cookies, debug_fn: Optional[Callable[[str], None]] = None) -> Tuple[bool, Dict[str, float], str]:
    ok, sold_map, _events, err = fetch_my_history_sold_detailed(cookies, debug_fn=debug_fn)
    return ok, sold_map, err
