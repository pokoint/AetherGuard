"""
Background worker threads – extracted from api.py.
Contains holdings report, receive, listing check, exchange rate,
and account region sync workers.
"""
import json
import time
from pathlib import Path
from typing import Optional
from app.state import (
    get_status,
    get_purchases,
    get_sales,
    is_steam_background_allowed,
    log,
    set_buff_auth_expired,
    set_buff_verification_required,
    set_inventory,
    update_purchase,
    update_purchase_by_id,
)
from app.config_loader import (
    get_buff_credentials,
    get_steam_credentials,
    load_app_config_validated,
)
from app.notify import send_pushplus, build_holdings_report_content, compute_holdings_stats
from app.inventory_cs2 import scan_cs2_inventory
from app.accounts import get_current_account, update_account
from app.paths import get_config_dir
_HOLDINGS_REPORT_LAST_FILE = get_config_dir() / "holdings_report_last.json"
_HOLDINGS_REPORT_WAIT_INTERVAL = 60
_HOLDINGS_REPORT_WAIT_MAX = 30 * 60
_worker_alert_last: dict = {}  
_WORKER_ALERT_COOLDOWN = 3600  
def _worker_alert(worker_name: str, error: Exception) -> None:
    """发送 PushPlus 告警，每个 worker 每小时至多发一次。"""
    now = time.time()
    last = _worker_alert_last.get(worker_name, 0.0)
    if now - last < _WORKER_ALERT_COOLDOWN:
        return
    try:
        cfg = load_app_config_validated()
        token = (cfg.get("notify") or {}).get("pushplus_token", "") or ""
        if not token:
            return
        msg = str(error)[:200] if error else "未知异常"
        send_pushplus(token, f"[Worker异常] {worker_name}", f"后台任务 <b>{worker_name}</b> 发生异常，已自动重试。<br>错误信息：{msg}")
        _worker_alert_last[worker_name] = now
        log(f"[{worker_name}] 异常告警已发送", "info", category="alert")
    except Exception:
        pass
def _load_last_pl_pct() -> Optional[float]:
    try:
        if _HOLDINGS_REPORT_LAST_FILE.exists():
            with open(_HOLDINGS_REPORT_LAST_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                v = data.get("pl_pct")
                return float(v) if v is not None else None
    except Exception:
        pass
    return None
def _save_last_pl_pct(pl_pct: float) -> None:
    try:
        _HOLDINGS_REPORT_LAST_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(_HOLDINGS_REPORT_LAST_FILE, "w", encoding="utf-8") as f:
            json.dump({"pl_pct": pl_pct}, f)
    except Exception:
        pass
def _enrich_purchases_with_current_prices(transactions: list) -> None:
    from app.shared_market import batch_fetch_prices
    purchases = [t for t in transactions if t.get("type") == "purchase"]
    if not purchases:
        return
    names: set = set()
    for t in purchases:
        if t.get("sale_price") is not None:
            continue
        name = (t.get("name") or "").strip()
        if name:
            names.add(name)
    if not names:
        return
    prices = batch_fetch_prices(names)
    for t in purchases:
        name = (t.get("name") or "").strip()
        if name in prices and t.get("sale_price") is None:
            t["current_market_price"] = prices[name]
def run_holdings_report_once(force: bool = False) -> bool:
    if not force and not is_steam_background_allowed():
        return False
    cfg = load_app_config_validated()
    notify_cfg = cfg.get("notify") or {}
    token = (notify_cfg.get("pushplus_token") or "").strip()
    if not token:
        return False
    resell_ratio = float(cfg.get("pipeline", {}).get("resell_ratio", 0.85))
    if resell_ratio <= 0:
        resell_ratio = 0.85
    def _build_out():
        purchases = get_purchases()
        out = []
        for i, p in enumerate(purchases):
            row = {"type": "purchase", "idx": i, "name": p.get("name", ""), "price": float(p.get("price", 0)), "market_price": p.get("market_price"), "sale_price": p.get("sale_price")}
            if row["market_price"] is not None:
                row["market_price"] = round(float(row["market_price"]), 2)
            out.append(row)
        return out, purchases
    def _enriched_holdings(out):
        _enrich_purchases_with_current_prices(out)
        return [t for t in out if t.get("type") == "purchase" and (t.get("sale_price") is None or float(t.get("sale_price", 0) or 0) <= 0)]
    out, purchases = _build_out()
    holdings = [p for p in purchases if not (p.get("sale_price") is not None and float(p.get("sale_price", 0) or 0) > 0)]
    if not holdings:
        return False
    holdings_enriched = _enriched_holdings(out)
    if not holdings_enriched:
        return False
    all_have_price = all(t.get("current_market_price") is not None for t in holdings_enriched)
    if not all_have_price:
        return False
    _, total_mp, _, _, pl_pct, _ = compute_holdings_stats(holdings_enriched, resell_ratio)
    if not force:
        drop_threshold_pct = float(notify_cfg.get("holdings_report_change_threshold_pct", 20) or 20)
        last_pl_pct = _load_last_pl_pct()
        if last_pl_pct is None:
            if pl_pct is not None:
                _save_last_pl_pct(pl_pct)
            return False
        if pl_pct is None:
            return False
        drop = last_pl_pct - pl_pct  
        if drop < drop_threshold_pct:
            return False
    content = build_holdings_report_content(holdings_enriched, resell_ratio)
    ok = send_pushplus(token, "持有饰品紧急回报" if not force else "持有饰品定时回报", content)
    if ok and pl_pct is not None:
        _save_last_pl_pct(pl_pct)
    return ok
def holdings_report_worker() -> None:
    """定时回报 worker（holdings_report_interval_hours > 0 才运行）.
    定时回报不受跌幅限制，每隔设定小时强制推送一次。
    紧急回报另由 run_holdings_report_once(force=False) 负责（在有新市场价时自动触发）。
    """
    first_run = True
    while True:
        try:
            cfg = load_app_config_validated()
            n = cfg.get("notify") or {}
            interval_h = int(n.get("holdings_report_interval_hours", 0) or 0)
            if interval_h <= 0:
                first_run = True
                time.sleep(3600)
                continue
            if first_run:
                first_run = False
                time.sleep(60)
            else:
                time.sleep(interval_h * 3600)
            while not is_steam_background_allowed():
                time.sleep(60)
            run_holdings_report_once(force=True)
        except Exception:
            time.sleep(60)
_EXCHANGE_RATE_FILE = get_config_dir() / "exchange_rate.json"
def _fetch_exchange_rates(base: str = "CNY", targets: Optional[list] = None) -> Optional[dict]:
    try:
        import requests
        from utils.proxy_manager import get_proxy_manager
        pm = get_proxy_manager()
        proxies = pm.get_proxies_for_request()  
        url = f"https://open.er-api.com/v6/latest/{base}"
        from app.state import log
        if proxies:
            log(f"exchange_rate: 正在使用代理 {proxies.get('http')} 访问: {url}", "debug", category="exchange_rate")
        r = requests.get(url, timeout=10, proxies=proxies)
        data = r.json()
        if data.get("result") != "success":
            return None
        all_rates = data.get("rates") or {}
        if not targets:
            return {}  
        out = {}
        for code in targets:
            if code not in all_rates:
                continue
            rate_val = all_rates[code]
            if not rate_val:
                continue
            out[code] = 1.0 / float(rate_val)
        return out or None
    except Exception:
        return None
def _save_exchange_rates(rates: dict, base: str = "CNY") -> None:
    try:
        from datetime import datetime, timezone
        _EXCHANGE_RATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "base": base,
            "rates": rates,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        with open(_EXCHANGE_RATE_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception:
        return
def exchange_rate_worker() -> None:
    while True:
        try:
            cfg = load_app_config_validated()
            sys_cfg = cfg.get("system") or {}
            interval_h = float(sys_cfg.get("exchange_rate_refresh_hours") or 0)
            if interval_h <= 0:
                log("exchange_rate: 已关闭, system.exchange_rate_refresh_hours<=0", "debug", category="exchange_rate")
                time.sleep(3600)
                continue
            targets = [
                "USD", "GBP", "EUR", "CHF", "RUB", "PLN", "BRL", "JPY", "NOK", "IDR",
                "MYR", "PHP", "SGD", "THB", "VND", "KRW", "TRY", "UAH", "MXN", "CAD",
                "AUD", "NZD", "INR", "CLP", "PEN", "COP", "ZAR", "HKD", "TWD", "SAR",
                "AED", "SEK", "ARS", "ILS", "BYN", "KZT", "KWD", "QAR", "CRC", "UYU",
                "BGN", "HRK", "CZK", "DKK", "HUF", "RON", "PKR", "AZN",
            ]
            log(f"exchange_rate: 开始获取, 间隔={interval_h} 小时, 目标={','.join(targets)}", "debug", category="exchange_rate")
            rates = _fetch_exchange_rates("CNY", targets)
            if rates is not None:
                _save_exchange_rates(rates, "CNY")
                preview = ", ".join(f"{k}={v:.4f}" for k, v in rates.items())
                log(f"exchange_rate: 已更新 {len(rates)} 个币种: {preview}", "debug", category="exchange_rate")
            else:
                log("exchange_rate: 获取失败或无有效结果", "error", category="exchange_rate")
            time.sleep(max(1, int(interval_h * 3600)))
        except Exception as e:
            log(f"exchange_rate: worker 异常 {type(e).__name__}: {e}, 5 分钟后重试", "error", category="exchange_rate")
            time.sleep(300)
_BUFF_RECONCILIATION_REQUIRED_STEPS = frozenset(
    {
        "BUFF_WRITE_RESULT_UNKNOWN",
        "BUFF_ORDER_CREATED_PENDING",
        "BUFF_COOLING_DOWN",
        "PIPELINE_UNEXPECTED_ERROR",
    }
)


def _buff_background_request_is_safe() -> bool:
    """BUFF background reads must never overlap a buy pipeline or checkout."""

    from app.pipeline import is_shutdown_pending
    from app.services.buff_checkout_guard import get_unresolved_checkout

    if is_shutdown_pending() or get_unresolved_checkout() is not None:
        return False
    status = get_status() or {}
    return (
        status.get("status") != "running"
        and status.get("step") != "CHECKOUT_PENDING"
        and status.get("step") not in _BUFF_RECONCILIATION_REQUIRED_STEPS
        and not status.get("buff_auth_expired")
        and not status.get("buff_verification_required")
    )


def receive_worker() -> None:
    from app.receive_flow import try_receive_once
    from app.receipt_sync import (
        needs_receipt_sync,
        sync_manual_buff_orders,
        sync_received_purchases,
    )
    from app.services.buff_auth import get_buff_auth_lock
    from app.services.buff_client import create_buff_client_from_config
    from app.services.buff_checkout_guard import buff_activity_guard
    from app.state import append_purchase
    from buff import (
        BuffAuthExpired,
        BuffRateLimited,
        BuffRequestBlocked,
        BuffVerificationRequired,
    )

    buff_client = None
    last_manual_sync_at = 0.0
    while True:
        try:
            cfg = load_app_config_validated()
            interval = max(10, int(cfg.get("pipeline", {}).get("receive_poll_interval_seconds", 30) or 30))
            time.sleep(interval)
            if not is_steam_background_allowed() or not _buff_background_request_is_safe():
                continue
            now_mono = time.time()
            due_manual_sync = (now_mono - last_manual_sync_at) >= 120
            # Hold the complete receive transaction (BUFF task lookup, Steam
            # offer acceptance and DB update) outside pipeline start/import/
            # data reset.  The inner BuffClient calls are re-entrant.
            n = 0
            with get_buff_auth_lock():
                with buff_activity_guard():
                    if (
                        not is_steam_background_allowed()
                        or not _buff_background_request_is_safe()
                    ):
                        continue
                    purchases = get_purchases()
                    has_pending = any(
                        (p.get("pending_receipt") and not p.get("assetid"))
                        or needs_receipt_sync(p)
                        for p in purchases
                    )
                    if not has_pending and not due_manual_sync:
                        continue
                    credentials = get_buff_credentials() or {}
                    if not credentials.get("cookies"):
                        continue
                    if buff_client is None:
                        buff_client = create_buff_client_from_config(
                            credentials,
                            cfg,
                        )
                    steam_id = str((get_steam_credentials() or {}).get("steam_id") or "")
                    game = (cfg.get("buff") or {}).get("game", "csgo")
                    if due_manual_sync:
                        last_manual_sync_at = now_mono
                        sync_manual_buff_orders(
                            buff_client,
                            get_purchases,
                            append_purchase,
                            update_purchase_by_id,
                            steam_id,
                            game=game,
                            log_fn=lambda message, level: log(message, level, category="receive"),
                        )
                    sync_received_purchases(
                        buff_client, get_purchases, update_purchase_by_id,
                        steam_id,
                        game=game,
                        scan_inventory=scan_cs2_inventory,
                        log_fn=lambda message, level: log(message, level, category="receive"),
                    )
                    n = try_receive_once(
                        get_purchases,
                        update_purchase,
                        lambda: buff_client,
                        get_steam_credentials,
                        scan_inventory=scan_cs2_inventory,
                        update_purchase_by_id=update_purchase_by_id,
                    )
            if n > 0:
                log(f"receive_worker: 本轮收取到 {n} 件物品", "info", category="receive")
        except BuffRateLimited as e:
            log(f"receive_worker: Buff 请求处于限流冷却: {e}", "warn", category="receive")
            time.sleep(min(60, max(1, int(e.retry_after))))
        except BuffVerificationRequired as e:
            set_buff_verification_required(True, str(e))
            log(f"receive_worker: Buff 需要安全验证: {e}", "warn", category="receive")
            time.sleep(60)
        except BuffAuthExpired:
            set_buff_auth_expired(True)
            log("receive_worker: Buff 登录已失效，暂停待收货查询", "warn", category="receive")
            time.sleep(60)
        except BuffRequestBlocked as e:
            log(f"receive_worker: Buff 请求策略已阻止后台查询: {e}", "warn", category="receive")
            time.sleep(60)
        except Exception as e:
            log(f"receive_worker 异常 {type(e).__name__}: {e}", "error", category="receive")
            _worker_alert("receive_worker", e)
            time.sleep(60)
def listing_check_worker() -> None:
    from app.steam_listings import fetch_my_listings, fetch_my_history_sold_detailed
    while True:
        try:
            cfg = load_app_config_validated()
            interval = max(60, int(cfg.get("pipeline", {}).get("listing_check_interval_seconds", 300) or 300))
            time.sleep(interval)
            if not is_steam_background_allowed():
                continue
            purchases = get_purchases()
            unsold_with_aid = [
                (i, p) for i, p in enumerate(purchases)
                if not p.get("reversed")
                and not (p.get("sale_price") is not None and float(p.get("sale_price") or 0) > 0)
                and str(p.get("assetid") or "").strip()
            ]
            if not unsold_with_aid:
                continue
            cred = get_steam_credentials()
            cookies = cred.get("cookies") or ""
            if not cookies:
                continue
            pipeline_cfg = cfg.get("pipeline") or {}
            steam_debug = bool(pipeline_cfg.get("steam_listings_debug") or pipeline_cfg.get("verbose_debug"))
            debug_fn = (lambda m: log(m, "debug", category="steam")) if steam_debug else None
            ok, active_ids, err, _ = fetch_my_listings(cookies, debug_fn=debug_fn)
            if not ok:
                continue

            # 同步手动/一键上架但尚未标为 listing=True 的记录
            for i, p in unsold_with_aid:
                aid = str(p.get("assetid") or "").strip()
                if aid in active_ids and (
                    not p.get("listing")
                    or p.get("listing_status")
                    or p.get("trade_protected")
                    or p.get("pending_receipt")
                ):
                    db_id = p.get("_db_id")
                    patch = {"listing": True, "listing_status": None, "trade_protected": False, "pending_receipt": False}
                    if db_id:
                        update_purchase_by_id(db_id, patch)
                    else:
                        update_purchase(i, patch)

            purchases = get_purchases()
            listing_idx = [(i, p) for i, p in enumerate(purchases) if p.get("listing") and p.get("assetid")]
            not_in_active = [(i, p) for i, p in listing_idx if str(p.get("assetid") or "") not in active_ids]
            # 对未标记在售但有 assetid 的非保护持仓，也一并抽检历史成交
            extra_cands = [
                (i, p) for i, p in enumerate(purchases)
                if not p.get("listing") and not p.get("reversed") and not p.get("trade_protected")
                and not (p.get("sale_price") is not None and float(p.get("sale_price") or 0) > 0)
                and str(p.get("assetid") or "").strip()
                and str(p.get("assetid") or "").strip() not in active_ids
            ]
            check_cands = not_in_active + extra_cands
            if not check_cands:
                continue
            ok2, sold_map, sold_events, _ = fetch_my_history_sold_detailed(cookies, debug_fn=debug_fn)
            if not ok2:
                continue
            event_by_aid = {
                str(ev.get("assetid") or ""): ev
                for ev in (sold_events or [])
                if isinstance(ev, dict) and ev.get("assetid")
            }
            seen_aids = set()
            sold_updates = 0
            sold_names: list = []
            not_in_active_aids = {str(p.get("assetid") or "") for _i, p in not_in_active}
            for _i, p in check_cands:
                aid = str(p.get("assetid") or "")
                if not aid or aid in seen_aids:
                    continue
                seen_aids.add(aid)
                db_id = p.get("_db_id")
                ev = event_by_aid.get(aid) or {}
                sale_price_rounded = round(sold_map[aid], 2) if aid in sold_map else None
                if sale_price_rounded is not None:
                    sold_at = float(ev.get("sold_at") or 0) or time.time()
                    sale_local = ev.get("sale_price_local")
                    patch = {
                        "sale_price": sale_price_rounded,
                        "sale_price_cny": sale_price_rounded,
                        "sale_price_local": round(float(sale_local), 2) if sale_local is not None else None,
                        "sold_at": sold_at,
                        "listing": False,
                        "listing_status": None,
                        "trade_protected": False,
                    }
                    if ev.get("currency_code"):
                        patch["account_currency"] = str(ev["currency_code"]).upper()
                    if db_id:
                        update_purchase_by_id(db_id, patch)
                        sold_updates += 1
                        sold_names.append(str(p.get("name") or aid))
                    else:
                        current = get_purchases()
                        matched = [j for j, q in enumerate(current) if str(q.get("assetid") or "") == aid]
                        for idx in matched:
                            update_purchase(idx, patch)
                        if matched:
                            sold_updates += 1
                            sold_names.append(str(p.get("name") or aid))
                elif aid in not_in_active_aids:
                    if db_id:
                        update_purchase_by_id(db_id, {"listing": False, "listing_status": "error"})
                    else:
                        current = get_purchases()
                        for idx in [j for j, q in enumerate(current) if str(q.get("assetid") or "") == aid]:
                            update_purchase(idx, {"listing": False, "listing_status": "error"})
            if sold_updates > 0:
                log(f"[listing_check] 确认售出 {sold_updates} 件，刷新库存并触发最新价格复核与补挂", "info", category="steam")
                from app.desktop_notify import notify_item_sold
                notify_item_sold(sold_updates, sold_names)
                ok_inv, inv_items, inv_err = scan_cs2_inventory()
                if ok_inv:
                    set_inventory(inv_items)
                    from app.sell_pipeline import run_sell_phase_on_inventory_update
                    run_sell_phase_on_inventory_update(inv_items, force_fresh_prices=True)
                else:
                    log(f"[listing_check] 售出后刷新库存失败，暂不补挂: {inv_err}", "warn", category="steam")
        except Exception as e:
            log(f"listing_check_worker 异常 {type(e).__name__}: {e}", "error", category="steam")
            _worker_alert("listing_check_worker", e)
            time.sleep(60)
def _currency_code_from_price_text(text: str) -> str:
    s = text or ""
    if "¥" in s or "￥" in s or "CNY" in s or "RMB" in s:
        return "CNY"
    if "HK" in s and "$" in s:
        return "HKD"
    if "₹" in s:
        return "INR"
    if "₽" in s:
        return "RUB"
    if "€" in s:
        return "EUR"
    if "USD" in s or "US$" in s:
        return "USD"
    if "$" in s:
        return "USD"
    return "CNY"
def _detect_account_currency_from_history() -> Optional[str]:
    try:
        import requests
        from bs4 import BeautifulSoup
        cred = get_steam_credentials()
        cookies_str = cred.get("cookies") or ""
        if not cookies_str:
            return None
        cookies_dict = {}
        for part in cookies_str.split(";"):
            s = part.strip()
            if "=" in s:
                k, _, v = s.partition("=")
                cookies_dict[k.strip()] = v.strip()
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36",
            "Accept": "application/json,text/plain,*/*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "X-Requested-With": "XMLHttpRequest",
        }
        params = {"query": "", "start": 0, "count": 50, "contextid": 2, "appid": 730}
        from app.steam_listings import MYHISTORY_RENDER_URL
        from utils.proxy_manager import get_proxy_manager
        pm = get_proxy_manager()
        proxies = pm.get_proxies_for_request()
        if proxies:
            log(f"[account_sync] _detect_account_currency: 使用代理 {proxies.get('http')}", "debug", category="proxy")
        r = requests.get(MYHISTORY_RENDER_URL, params=params, headers=headers, cookies=cookies_dict, proxies=proxies, timeout=25)
        if r.status_code != 200:
            return None
        data = r.json() if r.text else {}
        if not data.get("success"):
            return None
        html = data.get("results_html") or ""
        if not html:
            return None
        soup = BeautifulSoup(html, "html.parser")
        price_el = soup.find("span", class_="market_listing_price")
        if not price_el:
            return None
        price_text = (price_el.get_text(" ", strip=True) or "").strip()
        if not price_text:
            return None
        return _currency_code_from_price_text(price_text)
    except Exception:
        return None
def _sync_account_profile_and_region(acc: dict) -> None:
    from app.services.steam_auth import fetch_steam_profile_via_api
    account_id = acc.get("id")
    cred = get_steam_credentials()
    cred_steam_id = (cred.get("steam_id") or "").strip()
    acc_steam_id = (acc.get("steam_id") or "").strip()
    cookies_str = cred.get("cookies") or ""
    if cred_steam_id and not acc_steam_id:
        update_account(account_id, steam_id=cred_steam_id)
        acc_steam_id = cred_steam_id
        log(f"account_sync: 从 credentials 同步 steam_id={cred_steam_id}", "info", category="account")
    steam_id = acc_steam_id or cred_steam_id
    if steam_id and cookies_str and (not acc.get("display_name") or not acc.get("avatar_url")):
        display_name, avatar_url = fetch_steam_profile_via_api(steam_id, cookies_str)
        if display_name or avatar_url:
            updates = {}
            if display_name and not acc.get("display_name"):
                updates["display_name"] = display_name
            if avatar_url and not acc.get("avatar_url"):
                updates["avatar_url"] = avatar_url
            if updates:
                update_account(account_id, **updates)
                log(f"account_sync: 已获取 Steam 资料 name={display_name or '(无)'} avatar={'(有)' if avatar_url else '(无)'}", "info", category="account")
        else:
            log("account_sync: 未能获取 Steam 资料（网络异常或 Cookie 失效）", "debug", category="account")

def sync_account_region_worker() -> None:
    try:
        acc = get_current_account()
        if not acc:
            log("account_region: 无当前账号，跳过同步", "debug", category="account")
            return
        log(
            f"account_region: 开始同步 account_id={acc.get('id')} username={acc.get('username') or ''} steam_id={acc.get('steam_id') or ''}",
            "debug",
            category="account",
        )
        _sync_account_profile_and_region(acc)
        
        from app.services.account_region import refresh_account_region_currency
        result = refresh_account_region_currency(acc.get("id"), skip_unconfigured=True)
        if not result.get("ok"):
            if result.get("skipped"):
                log(
                    f"account_region: {result.get('error') or '尚未完成 Steam 登录配置'}",
                    "debug",
                    category="account",
                )
                return
            log(
                f"account_region: 同步失败，已暂停自动出售安全许可: {result.get('error') or '未知原因'}",
                "error",
                category="account",
            )
            return
        log(
            f"account_region: 同步完成 account_id={acc.get('id')} "
            f"币种={result.get('currency_code')} 派生地区={result.get('region_code')}",
            "debug",
            category="account",
        )
    except Exception as e:
        log(f"account_region: 同步异常 {str(e)[:120]}", "error", category="account")
        return
def _session_keepalive_enabled(cfg: dict) -> bool:
    return bool((cfg.get("system") or {}).get("buff_session_keepalive_enabled", False))


def _session_keepalive_is_safe() -> bool:
    """Never open an auth browser while a pipeline or checkout is active."""

    from app.pipeline import is_shutdown_pending
    from app.services.buff_checkout_guard import get_unresolved_checkout

    if is_shutdown_pending() or get_unresolved_checkout() is not None:
        return False
    status = get_status() or {}
    return (
        status.get("status") != "running"
        and status.get("step") != "CHECKOUT_PENDING"
        and status.get("step") not in _BUFF_RECONCILIATION_REQUIRED_STEPS
    )


def session_keepalive_worker() -> None:
    from app.services.buff_auth import try_buff_auto_relogin

    while True:
        try:
            cfg = load_app_config_validated()
            if not _session_keepalive_enabled(cfg):
                # Poll the opt-in switch without touching either remote service.
                time.sleep(60)
                continue

            sys_cfg = cfg.get("system") or {}
            interval_h = float(sys_cfg.get("session_keepalive_hours", 4.0))
            if interval_h <= 0:
                log(
                    "keepalive: 已开启但 system.session_keepalive_hours<=0，等待配置修正",
                    "debug",
                    category="keepalive",
                )
                time.sleep(60)
                continue

            # The first request waits the complete configured interval; startup
            # no longer forces a browser visit after five minutes.
            time.sleep(interval_h * 3600)

            cfg = load_app_config_validated()
            if not _session_keepalive_enabled(cfg):
                continue
            while not _session_keepalive_is_safe():
                log("keepalive: 流水线或结账正在进行，延后会话保活", "debug", category="keepalive")
                time.sleep(60)
                cfg = load_app_config_validated()
                if not _session_keepalive_enabled(cfg):
                    break
            if not _session_keepalive_enabled(cfg):
                continue

            # Re-check immediately before launching the browser to close the
            # race between the wait loop and a newly started pipeline.
            if not _session_keepalive_is_safe():
                continue
            log("keepalive: 开始本轮 Buff 后台会话保活...", "info", category="keepalive")
            buff_ok, _buff_status, buff_msg = try_buff_auto_relogin()
            if not buff_ok:
                log(f"keepalive: Buff 保活未完成: {buff_msg}", "warn", category="keepalive")
            else:
                log(f"keepalive: Buff 保活成功: {buff_msg}", "info", category="keepalive")
            log("keepalive: 本轮 Buff 后台会话保活已完成", "info", category="keepalive")
        except Exception as e:
            log(f"keepalive: worker 异常 {e}, 15 分钟后重试", "error", category="keepalive")
            time.sleep(900)


def _check_steam_confirmations_once(seen_ids: set) -> int:
    """Poll Steam Guard confirmations and notify on newly arrived items."""
    from app.steam_confirm import SteamConfirmer
    from app.desktop_notify import notify_steam_confirmations

    cfg = load_app_config_validated() or {}
    sc_cfg = cfg.get("steam_confirm") or {}
    identity_secret = str(sc_cfg.get("identity_secret") or "").strip()
    device_id = str(sc_cfg.get("device_id") or "").strip()
    cred = get_steam_credentials() or {}
    steam_id = str(cred.get("steam_id") or "").strip()
    cookies = str(cred.get("cookies") or "").strip()
    if not (identity_secret and device_id and steam_id and "steamLoginSecure=" in cookies):
        return 0

    ok, confs, _err = SteamConfirmer(identity_secret, device_id, steam_id, cookies).get_confirmations()
    if not ok:
        return 0
    current_ids = set()
    new_confs = []
    for c in confs or []:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "").strip()
        if not cid:
            continue
        current_ids.add(cid)
        if cid not in seen_ids:
            new_confs.append(c)

    seen_ids.intersection_update(current_ids)
    for c in new_confs:
        cid = str(c.get("id") or "").strip()
        if cid:
            seen_ids.add(cid)

    if new_confs:
        log(f"[令牌监控] 检测到 {len(new_confs)} 条新的 Steam 令牌待确认", "info", category="steam")
        notify_steam_confirmations(new_confs)
    return len(new_confs)


def _trigger_cooldown_end_auto_list(unlocked_names: list) -> None:
    """Refresh live CS2 inventory with fresh Steam prices and trigger auto-listing when cooldown expires."""
    try:
        if not is_steam_background_allowed():
            return
        cfg = load_app_config_validated() or {}
        if int((cfg.get("pipeline") or {}).get("sell_strategy", 1) or 1) == 4:
            log("[交易保护] 保护期已结束（当前为策略4 暂停自动出售，请使用「一键上架」手动核价上架）", "info", category="steam")
            return
        ok_inv, inv_items, inv_err = scan_cs2_inventory()
        if not ok_inv or inv_items is None:
            log(f"[交易保护] 保护期结束，但刷新最新库存失败: {inv_err}", "warn", category="steam")
            return
        set_inventory(inv_items)
        from app.sell_pipeline import run_sell_phase_on_inventory_update
        log(f"[交易保护] 已为您自动刷新实时库存并触发最新 Steam 价格复核与上架：{', '.join(unlocked_names[:3])}", "info", category="steam")
        run_sell_phase_on_inventory_update(inv_items, force_fresh_prices=True)
    except Exception as exc:
        log(f"[交易保护] 到期自动复核上架异常: {type(exc).__name__}: {exc}", "warn", category="steam")


def _check_protection_expiry_once(
    notified_keys: set,
    now: Optional[float] = None,
    *,
    trigger_auto_sell: bool = True,
) -> int:
    """Detect purchases whose 7-day trade protection countdown just finished."""
    from app.desktop_notify import notify_protection_ended

    cur_now = float(now if now is not None else time.time())
    purchases = get_purchases() or []
    unlocked_names = []
    unlocked_keys = []
    for row in purchases:
        if not isinstance(row, dict) or row.get("reversed"):
            continue
        if row.get("sale_price") is not None and float(row.get("sale_price") or 0) > 0:
            continue
        if not row.get("trade_protected"):
            continue
        if row.get("listing"):
            db_id_listed = row.get("_db_id")
            if db_id_listed:
                update_purchase_by_id(db_id_listed, {"trade_protected": False})
            continue
        pu = row.get("protection_until")
        if pu is None:
            continue
        try:
            pu_ts = float(pu)
        except (TypeError, ValueError):
            continue
        if pu_ts <= 0 or pu_ts > cur_now:
            continue
        db_id = row.get("_db_id")
        key = str(db_id or row.get("assetid") or "")
        if not key or key in notified_keys:
            continue
        notified_keys.add(key)
        unlocked_keys.append(key)
        unlocked_names.append(str(row.get("name") or row.get("assetid") or "饰品"))
        if db_id and cur_now >= pu_ts + 60.0:
            update_purchase_by_id(db_id, {"trade_protected": False})

    if unlocked_names:
        log(
            f"[交易保护] {len(unlocked_names)} 件饰品 7 天交易保护倒计时已结束，现可交易/出售",
            "info",
            category="steam",
        )
        notify_protection_ended(
            unlocked_names,
            dedupe_key=f"prot_exp:{','.join(unlocked_keys[:6])}",
        )
        if trigger_auto_sell:
            _trigger_cooldown_end_auto_list(unlocked_names)
    return len(unlocked_names)


def alert_watch_worker() -> None:
    """Background monitor for Steam Guard confirmations, protection expiry, and reversals."""
    from app.receipt_sync import sync_trade_protection_and_reversals
    from app.steam_listings import fetch_my_listings

    seen_conf_ids: set = set()
    notified_prot_keys: set = set()
    last_inv_sync_at = 0.0
    time.sleep(15)
    while True:
        try:
            _check_protection_expiry_once(notified_prot_keys, trigger_auto_sell=True)
            if is_steam_background_allowed():
                _check_steam_confirmations_once(seen_conf_ids)

                now = time.time()
                if (now - last_inv_sync_at) >= 900.0:
                    last_inv_sync_at = now
                    purchases = get_purchases() or []
                    needs_watch = any(
                        isinstance(p, dict)
                        and not p.get("reversed")
                        and not (p.get("sale_price") is not None and float(p.get("sale_price") or 0) > 0)
                        and p.get("assetid")
                        and (
                            p.get("trade_protected")
                            or (p.get("at") and (now - float(p["at"])) <= 8 * 86400)
                        )
                        for p in purchases
                    )
                    if needs_watch:
                        ok_inv, inv_items, _inv_err = scan_cs2_inventory()
                        if ok_inv:
                            set_inventory(inv_items)
                            cookies = str((get_steam_credentials() or {}).get("cookies") or "")
                            active_ids = set()
                            ok_l = False
                            if cookies:
                                ok_l, a_ids, _e_l, _m_l = fetch_my_listings(cookies)
                                if ok_l:
                                    active_ids = a_ids or set()
                            cfg = load_app_config_validated() or {}
                            game = (cfg.get("buff") or {}).get("game", "csgo")
                            sync_res = sync_trade_protection_and_reversals(
                                get_purchases,
                                update_purchase_by_id,
                                inv_items,
                                active_listing_ids=active_ids if ok_l else None,
                                game=game,
                                log_fn=lambda msg, lvl: log(msg, lvl, category="steam"),
                            )
                            if (sync_res or {}).get("protection_updated", 0) > 0:
                                has_newly_unlocked = any(
                                    isinstance(it, dict)
                                    and it.get("can_sell")
                                    and not it.get("trade_protected")
                                    and str(it.get("contextid") or "") != "16"
                                    for it in (inv_items or [])
                                )
                                if has_newly_unlocked and int((cfg.get("pipeline") or {}).get("sell_strategy", 1) or 1) != 4:
                                    from app.sell_pipeline import run_sell_phase_on_inventory_update
                                    log("[交易保护] 后台巡检发现冷却已解除且可售，自动按最新价复核上架", "info", category="steam")
                                    run_sell_phase_on_inventory_update(inv_items, force_fresh_prices=True)
        except Exception as e:
            log(f"alert_watch_worker 异常 {type(e).__name__}: {e}", "debug", category="steam")
        time.sleep(60)
