"""In-process bridge between Android Java/Chaquopy and the embedded AetherSwap engine."""
from __future__ import annotations

import asyncio
import copy
import json
import os
import socket
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Optional

_SERVER_LOCK = threading.RLock()
_DIAG_LOCK = threading.Lock()
_SERVER = None
_SERVER_THREAD: Optional[threading.Thread] = None
_SERVER_PORT = 28472
_START_ERROR = ""
_START_TRACEBACK = ""
_DIAG_LOGS: list[str] = []
_MAX_DIAG_LOGS = 80
_COOKIE_SYNC_CB = None


def register_cookie_sync_callback(java_callback: Any) -> None:
    """Register a Java callback invoked when AetherSwap refreshes Steam/BUFF cookies."""
    global _COOKIE_SYNC_CB
    _COOKIE_SYNC_CB = java_callback


def notify_android_cookie_sync() -> None:
    """Notify Android host that active Steam/BUFF cookies were updated inside AetherSwap."""
    cb = _COOKIE_SYNC_CB
    if cb is None:
        return
    try:
        cb.onCookiesUpdated()
    except Exception:
        pass


def export_active_cookies(data_dir: str = "", static_dir: str = "") -> str:
    """Export current account's Steam & BUFF cookies for syncing back to SteamToken."""
    if data_dir or static_dir:
        _configure_env(data_dir, static_dir)
    try:
        from app.accounts import get_current_account
        from app.config_loader import get_buff_credentials, get_steam_credentials

        def _ck_val(cookie_str: str, key: str) -> str:
            target = key.lower()
            for part in (cookie_str or "").split(";"):
                s = part.strip()
                if "=" in s:
                    k, _, v = s.partition("=")
                    if k.strip().lower() == target:
                        return v.strip()
            return ""

        cur = get_current_account() or {}
        steam_cred = get_steam_credentials() or {}
        buff_cred = get_buff_credentials() or {}
        s_ck = str(steam_cred.get("cookies") or "")
        st_ck = str(steam_cred.get("store_cookies") or "")
        sid = str(steam_cred.get("session_id") or "").strip() or _ck_val(s_ck, "sessionid")
        sls = _ck_val(s_ck, "steamLoginSecure")
        sc_val = _ck_val(s_ck, "steamCountry") or _ck_val(st_ck, "steamCountry")
        st_sls = _ck_val(st_ck, "steamLoginSecure")
        steam_id = str(steam_cred.get("steam_id") or cur.get("steam_id") or "").strip()
        if not steam_id and sls:
            if "%7C%7C" in sls:
                steam_id = sls.split("%7C%7C", 1)[0].strip()
            elif "||" in sls:
                steam_id = sls.split("||", 1)[0].strip()
        return _dumps({
            "ok": True,
            "account_id": str(cur.get("id") or ""),
            "steam_id": steam_id,
            "session_id": sid,
            "steam_login_secure": sls,
            "steam_country": sc_val,
            "store_steam_login_secure": st_sls,
            "steam_refresh_token": str(steam_cred.get("refresh_token") or ""),
            "buff_cookies": str(buff_cred.get("cookies") or ""),
            "buff_ua": str(buff_cred.get("user_agent") or ""),
        })
    except BaseException as exc:
        err = f"{type(exc).__name__}: {exc}"
        _log_diag(f"export_active_cookies error: {err}")
        return _fail_payload(err)


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _log_diag(msg: str) -> None:
    ts = time.strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    with _DIAG_LOCK:
        _DIAG_LOGS.append(line)
        if len(_DIAG_LOGS) > _MAX_DIAG_LOGS:
            del _DIAG_LOGS[:-_MAX_DIAG_LOGS]


def get_diagnostics() -> str:
    """Return captured bridge diagnostics and latest startup error/traceback."""
    with _DIAG_LOCK:
        lines = list(_DIAG_LOGS)
    if _START_ERROR:
        lines.append(f"LAST_START_ERROR: {_START_ERROR}")
    if _START_TRACEBACK:
        lines.append(f"LAST_START_TRACEBACK:\n{_START_TRACEBACK[-1500:]}")
    return "\n".join(lines) if lines else "(暂无 Python 引擎诊断日志)"


def _configure_env(data_dir: str, static_dir: str) -> None:
    if data_dir:
        os.environ["AETHERSWAP_DATA_DIR"] = data_dir
    if static_dir:
        os.environ["AETHERSWAP_STATIC_DIR"] = static_dir
    os.environ["AETHERSWAP_AGREE_DISCLAIMER"] = "1"
    os.environ["AETHERSWAP_RUNTIME_PROFILE"] = "server"
    os.environ["AETHERSWAP_ANDROID"] = "1"
    os.environ["AETHERSWAP_HOST"] = "127.0.0.1"


def configure_env(data_dir: str, static_dir: str) -> None:
    """Public entrypoint called by Android before registering notifier/importing app modules."""
    _configure_env(data_dir, static_dir)


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.35):
            return True
    except OSError:
        return False


def register_android_notifier(java_callback: Any) -> None:
    """Forward AetherSwap payment/purchase alerts into Android notifications."""
    try:
        from app.desktop_notify import set_android_notifier
        if java_callback is None:
            set_android_notifier(None)
            return

        def _notify(title: str, body: str, url: str = "") -> None:
            try:
                java_callback.onNotify(str(title or ""), str(body or ""), str(url or ""))
            except Exception:
                pass

        set_android_notifier(_notify)
    except Exception as exc:
        _log_diag(f"register_android_notifier failed: {type(exc).__name__}: {exc}")


def _fail_payload(error: str, tb: str = "") -> str:
    payload: dict[str, Any] = {"ok": False, "error": error}
    if tb:
        payload["traceback"] = tb[-1200:]
    return _dumps(payload)


def start_server(data_dir: str, static_dir: str, port: int = 28472) -> str:
    global _SERVER, _SERVER_THREAD, _SERVER_PORT, _START_ERROR, _START_TRACEBACK
    t: Optional[threading.Thread] = None
    with _SERVER_LOCK:
        _configure_env(data_dir, static_dir)
        _SERVER_PORT = int(port or 28472)
        if _SERVER is not None and _SERVER_THREAD is not None and _SERVER_THREAD.is_alive():
            if _port_open(_SERVER_PORT):
                return _dumps({"ok": True, "port": _SERVER_PORT, "alreadyRunning": True})
            t = _SERVER_THREAD
            _log_diag("start_server joined in-flight startup thread")
        else:
            _START_ERROR = ""
            _START_TRACEBACK = ""
            _log_diag(f"start_server starting uvicorn on 127.0.0.1:{_SERVER_PORT}")
            try:
                import uvicorn
                import app.api as api

                cfg = uvicorn.Config(
                    api.app,
                    host="127.0.0.1",
                    port=_SERVER_PORT,
                    log_level="warning",
                    access_log=False,
                    log_config=None,
                )
                srv = uvicorn.Server(cfg)
                srv.install_signal_handlers = lambda: None
                _SERVER = srv

                def _runner() -> None:
                    global _START_ERROR, _START_TRACEBACK
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    try:
                        srv.run()
                    except BaseException as exc:
                        tb = traceback.format_exc()
                        _START_TRACEBACK = tb
                        _START_ERROR = f"{type(exc).__name__}: {exc}"
                        _log_diag(f"uvicorn runner exception: {_START_ERROR}\n{tb}")
                    finally:
                        try:
                            loop.close()
                        except Exception:
                            pass

                t = threading.Thread(target=_runner, name="AetherUvicorn", daemon=True)
                _SERVER_THREAD = t
                t.start()
            except BaseException as exc:
                tb = traceback.format_exc()
                _START_TRACEBACK = tb
                _START_ERROR = f"{type(exc).__name__}: {exc}"
                _log_diag(f"start_server init exception: {_START_ERROR}\n{tb}")
                return _fail_payload(_START_ERROR, tb)

    deadline = time.monotonic() + 35.0
    while time.monotonic() < deadline:
        if _port_open(_SERVER_PORT):
            _log_diag(f"start_server ready on 127.0.0.1:{_SERVER_PORT}")
            return _dumps({"ok": True, "port": _SERVER_PORT})
        if _START_ERROR:
            return _fail_payload(_START_ERROR, _START_TRACEBACK)
        if t is not None and not t.is_alive():
            if _port_open(_SERVER_PORT):
                return _dumps({"ok": True, "port": _SERVER_PORT})
            err = _START_ERROR or "服务线程意外退出，请查看诊断日志"
            _log_diag(f"start_server thread exited before port ready: {err}")
            return _fail_payload(err, _START_TRACEBACK)
        time.sleep(0.15)
    err = _START_ERROR or "服务启动超时(35s)，请重试或查看诊断日志"
    _log_diag(f"start_server timeout: {err}")
    return _fail_payload(err, _START_TRACEBACK)


def stop_server() -> str:
    global _SERVER, _SERVER_THREAD
    try:
        from app.state import request_stop
        request_stop()
    except Exception:
        pass
    with _SERVER_LOCK:
        srv = _SERVER
        t = _SERVER_THREAD
        if srv is not None:
            try:
                srv.should_exit = True
            except Exception:
                pass
        _SERVER = None
        _SERVER_THREAD = None
    if t is not None and t.is_alive():
        t.join(timeout=3.0)
    _log_diag("stop_server completed")
    return _dumps({"ok": True})


def is_running() -> bool:
    with _SERVER_LOCK:
        alive = _SERVER_THREAD is not None and _SERVER_THREAD.is_alive()
    return bool(alive and _port_open(_SERVER_PORT))


def _strip_steam_prefix(name: str) -> str:
    n = (name or "").strip()
    if n.lower().startswith("steam:"):
        return n[6:].strip()
    return n


def sync_from_steamtoken(
    data_dir: str,
    static_dir: str,
    acct_json: str,
    steam_sid: str = "",
    steam_sls: str = "",
    buff_cookies: str = "",
    buff_ua: str = "",
    steam_country: str = "",
    steam_store_sls: str = "",
    steam_refresh_sls: str = "",
) -> str:
    """In-process bidirectional sync: switch/upsert target account FIRST, then save per-account secrets & cookies."""
    _configure_env(data_dir, static_dir)
    try:
        from app.database import init_db
        from app.config_loader import (
            get_steam_credentials,
            load_app_config_validated,
            save_app_config_validated,
            update_buff_creds,
            update_steam_creds,
        )
        from steam.session import steam_cookie_jwt_exp, steam_login_cookie_expired
        from app.accounts import (
            add_account,
            get_current_account,
            list_accounts,
            set_current,
            update_account,
        )

        init_db()
        acc = json.loads(acct_json) if acct_json else {}
        acct_name = str(acc.get("name") or "").strip()
        username = _strip_steam_prefix(acct_name)
        steam_id = str(acc.get("steamid") or "").strip()
        shared_secret = str(acc.get("secret") or "").strip()
        identity_secret = str(acc.get("identity_secret") or "").strip()
        device_id = str(acc.get("device_id") or "").strip()

        # 1) Upsert & switch AetherSwap account FIRST so all subsequent writes bind to this account's isolated scope
        if username or steam_id:
            accs = list_accounts()
            matched_id = None
            for item in accs:
                if steam_id and str(item.get("steam_id") or "") == steam_id:
                    matched_id = item.get("id")
                    break
                if username and str(item.get("username") or "").lower() == username.lower():
                    matched_id = item.get("id")
                    break
            if matched_id:
                update_account(
                    matched_id,
                    username=username or None,
                    steam_id=steam_id or None,
                    display_name=acct_name or None,
                )
                set_current(matched_id)
            else:
                created = add_account(
                    username=username or steam_id,
                    steam_id=steam_id,
                    display_name=acct_name or username or steam_id,
                )
                if created and created.get("id"):
                    set_current(created["id"])

        # 2) Save account-scoped steam_guard & steam_confirm without clobbering shared config or other accounts
        cfg = copy.deepcopy(load_app_config_validated() or {})
        sg = dict(cfg.get("steam_guard") or {})
        sg["shared_secret"] = shared_secret
        cfg["steam_guard"] = sg

        sc = dict(cfg.get("steam_confirm") or {})
        sc["identity_secret"] = identity_secret
        sc["device_id"] = device_id
        sc["enabled"] = bool(identity_secret and device_id)
        cfg["steam_confirm"] = sc
        save_app_config_validated(cfg)

        # 3) Sync account-scoped Steam session cookies (community + optional store SSO & refresh token)
        sid = (steam_sid or "").strip()
        sls = (steam_sls or "").strip()
        sc_val = (steam_country or "").strip()
        st_sls = (steam_store_sls or "").strip()
        rt_val = (steam_refresh_sls or "").strip()
        kept_newer_python_cookie = False
        if sid and sls:
            parts = [f"sessionid={sid}"]
            if sc_val:
                parts.append(f"steamCountry={sc_val}")
            parts.append(f"steamLoginSecure={sls}")
            cookie_str = "; ".join(parts)
            store_cookie_str = None
            if st_sls:
                s_parts = [f"sessionid={sid}"]
                if sc_val:
                    s_parts.append(f"steamCountry={sc_val}")
                s_parts.append(f"steamLoginSecure={st_sls}")
                store_cookie_str = "; ".join(s_parts)

            existing_cred = get_steam_credentials() or {}
            existing_cookies = str(existing_cred.get("cookies") or "")
            existing_sid_val = str(existing_cred.get("session_id") or "").strip()
            existing_steam_id = str(existing_cred.get("steam_id") or "").strip()
            if (
                existing_cookies
                and existing_sid_val
                and (not steam_id or not existing_steam_id or existing_steam_id == steam_id)
                and not steam_login_cookie_expired(existing_cookies)
                and steam_cookie_jwt_exp(existing_cookies) > steam_cookie_jwt_exp(cookie_str)
            ):
                cookie_str = existing_cookies
                sid = existing_sid_val
                kept_newer_python_cookie = True

            update_steam_creds(
                cookie_str,
                sid,
                steam_id or None,
                store_cookies=store_cookie_str,
                refresh_token=rt_val or None,
            )
            if not steam_login_cookie_expired(cookie_str):
                try:
                    from app.state import set_steam_auth_expired
                    set_steam_auth_expired(False)
                except Exception:
                    pass
            if kept_newer_python_cookie:
                notify_android_cookie_sync()
        elif rt_val:
            existing_cred = get_steam_credentials() or {}
            existing_cookies = str(existing_cred.get("cookies") or "")
            existing_sid_val = str(existing_cred.get("session_id") or "").strip()
            if existing_cookies:
                update_steam_creds(
                    existing_cookies,
                    existing_sid_val,
                    steam_id or existing_cred.get("steam_id") or None,
                    refresh_token=rt_val,
                )

        # 4) Sync BUFF session cookies if provided
        b_ck = (buff_cookies or "").strip()
        b_ua = (buff_ua or "").strip()
        if b_ck and ("session=" in b_ck):
            update_buff_creds(b_ck, user_agent=b_ua or None, source="android_webview")
            try:
                from app.state import set_buff_auth_expired, set_buff_verification_required
                set_buff_auth_expired(False)
                set_buff_verification_required(False)
            except Exception:
                pass

        cur = get_current_account()
        _log_diag(f"sync_from_steamtoken ok: acct={acct_name or steam_id}, id={(cur or {}).get('id')}, steam={bool(sid and sls)}, buff={bool(b_ck)}")
        return _dumps(
            {
                "ok": True,
                "currentAccount": cur,
                "steamLinked": bool(sid and sls),
                "buffLinked": bool(b_ck),
                "confirmEnabled": bool(sc.get("enabled")),
            }
        )
    except BaseException as exc:
        tb = traceback.format_exc()
        err = f"{type(exc).__name__}: {exc}"
        _log_diag(f"sync_from_steamtoken error: {err}\n{tb}")
        return _fail_payload(err, tb)


def save_buff_cookies(data_dir: str, static_dir: str, cookies: str, user_agent: str = "") -> str:
    """Save BUFF cookies captured by BuffLoginActivity and clear stale policy."""
    _configure_env(data_dir, static_dir)
    ck = (cookies or "").strip()
    if not ck or "session=" not in ck:
        return _dumps({"ok": False, "error": "未检测到 BUFF session Cookie"})
    try:
        from app.config_loader import update_buff_creds
        from app.services.buff_auth import clear_buff_request_policy_after_verification

        ua = (user_agent or "").strip() or None
        update_buff_creds(ck, user_agent=ua, source="android_webview")
        try:
            clear_buff_request_policy_after_verification("default")
        except Exception:
            pass
        _log_diag(f"save_buff_cookies ok: hasCsrf={'csrf_token=' in ck}")
        return _dumps({"ok": True, "hasCsrf": ("csrf_token=" in ck)})
    except BaseException as exc:
        tb = traceback.format_exc()
        err = f"{type(exc).__name__}: {exc}"
        _log_diag(f"save_buff_cookies error: {err}\n{tb}")
        return _fail_payload(err, tb)


def clear_buff_cookies(data_dir: str, static_dir: str) -> str:
    _configure_env(data_dir, static_dir)
    try:
        from config import get_all_credentials, save_credentials

        creds = get_all_credentials() or {}
        creds["buff"] = {}
        save_credentials(creds)
        _log_diag("clear_buff_cookies ok")
        return _dumps({"ok": True})
    except BaseException as exc:
        tb = traceback.format_exc()
        err = f"{type(exc).__name__}: {exc}"
        _log_diag(f"clear_buff_cookies error: {err}\n{tb}")
        return _fail_payload(err, tb)


def get_shared_overview(data_dir: str, static_dir: str) -> str:
    """Return engine status, linked Steam/BUFF auth flags, and SQLite inventory stats."""
    _configure_env(data_dir, static_dir)
    try:
        from app.database import init_db, db_get_purchases, db_get_sales
        from app.config_loader import (
            get_buff_credentials,
            get_steam_credentials,
            load_app_config_validated,
        )
        from app.accounts import get_current_account
        from csqaq.client import get_csqaq_rate_status
        from steamdt.open_api import get_steamdt_rate_status

        init_db()
        cfg = load_app_config_validated() or {}
        steam_cred = get_steam_credentials() or {}
        buff_cred = get_buff_credentials() or {}
        cur = get_current_account()

        purchases = db_get_purchases() or []
        sales = db_get_sales() or []
        unsold = [p for p in purchases if p.get("sale_price") is None and not p.get("sold_at")]
        sold_cost = sum(float(p.get("price") or 0) for p in purchases if p.get("sale_price") is not None)
        sold_gross = sum(float(p.get("sale_price") or 0) for p in purchases if p.get("sale_price") is not None)
        sold_net = sum(float(s.get("proceeds") or 0) for s in sales)
        net_profit = sold_net - sold_cost if sales else 0.0
        discount_rate = round((sold_cost / (sold_net * 1.15) * 100.0), 2) if sold_net > 0 else 0.0

        steam_ck = str(steam_cred.get("cookies") or "")
        buff_ck = str(buff_cred.get("cookies") or "")
        sg = cfg.get("steam_guard") or {}
        sc = cfg.get("steam_confirm") or {}
        ds = cfg.get("data_source") or {}
        qa = cfg.get("csqaq") or {}
        s_open = cfg.get("steamdt_open") or {}
        dt_key = str(s_open.get("api_key") or "").strip()
        qa_tok = str(qa.get("api_token") or "").strip()
        qa_rate = get_csqaq_rate_status(qa_tok)
        dt_rate = get_steamdt_rate_status()

        def _mask(v: str) -> str:
            if not v:
                return ""
            return (v[:4] + "****" + v[-4:]) if len(v) > 10 else ("*" * len(v))

        return _dumps(
            {
                "ok": True,
                "running": is_running(),
                "port": _SERVER_PORT,
                "currentAccount": cur,
                "hasSharedSecret": bool(str(sg.get("shared_secret") or "").strip()),
                "hasConfirmConfig": bool(str(sc.get("identity_secret") or "").strip() and str(sc.get("device_id") or "").strip()),
                "steamSessionReady": ("steamLoginSecure=" in steam_ck and "sessionid=" in steam_ck),
                "buffSessionReady": ("session=" in buff_ck),
                "buffHasCsrf": ("csrf_token=" in buff_ck),
                "steamdtApiReady": bool(dt_key),
                "csqaqApiReady": bool(qa_tok),
                "steamdtKeyPreview": _mask(dt_key),
                "csqaqTokenPreview": _mask(qa_tok),
                "csqaqBoundIp": qa_rate.get("bound_ip", ""),
                "rateLimits": {
                    "csqaq": qa_rate,
                    "steamdt": dt_rate,
                },
                "dataSourceMode": str(ds.get("mode") or "load_balance"),
                "stats": {
                    "holdingCount": len(unsold),
                    "holdingCost": round(sum(float(p.get("price") or 0) for p in unsold), 2),
                    "soldCount": len(sales),
                    "soldCost": round(sold_cost, 2),
                    "soldNet": round(sold_net, 2),
                    "soldGross": round(sold_gross, 2),
                    "netProfit": round(net_profit, 2),
                    "discountRate": discount_rate,
                },
            }
        )
    except BaseException as exc:
        tb = traceback.format_exc()
        err = f"{type(exc).__name__}: {exc}"
        _log_diag(f"get_shared_overview error: {err}\n{tb}")
        return _dumps(
            {
                "ok": False,
                "running": is_running(),
                "port": _SERVER_PORT,
                "error": err,
                "traceback": tb[-1200:],
            }
        )


def save_official_api_keys(
    data_dir: str,
    static_dir: str,
    steamdt_key: str = "",
    csqaq_token: str = "",
    mode: str = "load_balance",
) -> str:
    """Save official SteamDT Open API key & CSQAQ ApiToken into AetherSwap config and bind CSQAQ IP."""
    _configure_env(data_dir, static_dir)
    try:
        from app.database import init_db
        from app.config_loader import load_app_config_validated, save_app_config_validated
        from csqaq.client import CsqaqClient

        init_db()
        cfg = copy.deepcopy(load_app_config_validated() or {})
        dt_k = (steamdt_key or "").strip()
        qa_t = (csqaq_token or "").strip()
        m = (mode or "load_balance").strip().lower()
        if m not in ("load_balance", "merge", "steamdt", "csqaq"):
            m = "load_balance"

        s_open = dict(cfg.get("steamdt_open") or {})
        if dt_k:
            s_open["api_key"] = dt_k
            s_open["enabled"] = True
        cfg["steamdt_open"] = s_open

        qa = dict(cfg.get("csqaq") or {})
        if qa_t:
            qa["api_token"] = qa_t
            qa["enabled"] = True
            qa["auto_bind_ip"] = True
        cfg["csqaq"] = qa

        ds = dict(cfg.get("data_source") or {})
        ds["mode"] = m
        ds["balance_steam_queries"] = True
        ds["allow_fallback_on_429"] = True
        cfg["data_source"] = ds

        save_app_config_validated(cfg)

        ip_bound = False
        bound_ip = ""
        ip_msg = ""
        use_qa_proxy = bool(qa.get("use_proxy", False))
        if qa_t:
            b = CsqaqClient(api_token=qa_t, auto_bind_ip=True, use_proxy=use_qa_proxy).bind_local_ip(force=True)
            ip_bound = bool(b.get("ok"))
            bound_ip = str(b.get("bound_ip") or "")
            ip_msg = str(b.get("message") or b.get("error") or "")

        eff_dt = bool(str(s_open.get("api_key") or "").strip())
        eff_qa = bool(str(qa.get("api_token") or "").strip())
        parts = ["已保存官方 API 配置"]
        if eff_dt:
            parts.append("SteamDT 官方 API 已启用")
        if eff_qa:
            if ip_bound:
                parts.append(f"CSQAQ 已启用（IP白名单 {bound_ip} 绑定成功）" if bound_ip else "CSQAQ 已启用（IP白名单绑定成功）")
            else:
                parts.append("CSQAQ 已启用" + (f"（IP绑定提示: {ip_msg}）" if ip_msg else ""))
        _log_diag(f"save_official_api_keys ok: dt={eff_dt}, csqaq={eff_qa}, ip={bound_ip}, mode={m}")
        return _dumps({
            "ok": True,
            "steamdtReady": eff_dt,
            "csqaqReady": eff_qa,
            "csqaqIpBound": ip_bound,
            "csqaqBoundIp": bound_ip,
            "message": " · ".join(parts),
        })
    except BaseException as exc:
        tb = traceback.format_exc()
        err = f"{type(exc).__name__}: {exc}"
        _log_diag(f"save_official_api_keys error: {err}\n{tb}")
        return _fail_payload(err, tb)


def bind_csqaq_ip(data_dir: str, static_dir: str, csqaq_token: str = "") -> str:
    """Manually bind local egress IP to CSQAQ ApiToken whitelist (uses saved token if blank)."""
    _configure_env(data_dir, static_dir)
    try:
        from app.config_loader import load_app_config_validated
        from csqaq.client import CsqaqClient

        cfg = load_app_config_validated() or {}
        qa = cfg.get("csqaq") or {}
        tok = (csqaq_token or "").strip() or str(qa.get("api_token") or "").strip()
        use_proxy = bool(qa.get("use_proxy", False))
        res = CsqaqClient(api_token=tok, auto_bind_ip=True, use_proxy=use_proxy).bind_local_ip(force=True)
        return _dumps(res)
    except BaseException as exc:
        tb = traceback.format_exc()
        err = f"{type(exc).__name__}: {exc}"
        _log_diag(f"bind_csqaq_ip error: {err}\n{tb}")
        return _fail_payload(err, tb)


def test_official_api_key(data_dir: str, static_dir: str, provider: str, api_key: str = "") -> str:
    """Validate SteamDT or CSQAQ official API key."""
    _configure_env(data_dir, static_dir)
    try:
        from app.config_loader import load_app_config_validated
        cfg = load_app_config_validated() or {}
        prov = (provider or "").strip().lower()
        key = (api_key or "").strip()
        if prov == "steamdt":
            s_open = cfg.get("steamdt_open") or {}
            if not key:
                key = str(s_open.get("api_key") or "").strip()
            from steamdt.open_api import SteamDTOpenClient
            return _dumps(SteamDTOpenClient(api_key=key, use_proxy=bool(s_open.get("use_proxy", False))).test_connection())
        if prov == "csqaq":
            qa = cfg.get("csqaq") or {}
            if not key:
                key = str(qa.get("api_token") or "").strip()
            from csqaq.client import CsqaqClient
            return _dumps(CsqaqClient(api_token=key, auto_bind_ip=True, use_proxy=bool(qa.get("use_proxy", False))).test_connection())
        return _dumps({"ok": False, "message": f"未知数据源: {prov}"})
    except BaseException as exc:
        tb = traceback.format_exc()
        err = f"{type(exc).__name__}: {exc}"
        _log_diag(f"test_official_api_key error: {err}\n{tb}")
        return _fail_payload(err, tb)


def export_aether_snapshot(data_dir: str, static_dir: str, include_sessions: bool = True) -> str:
    """Export full AetherSwap config, accounts, SQLite purchases/sales, and optionally sessions."""
    _configure_env(data_dir, static_dir)
    try:
        from app.database import init_db, db_get_purchases, db_get_sales
        from app.config_loader import load_app_config_validated
        from app.accounts import get_current_id, list_accounts
        from config import get_all_credentials

        init_db()
        snap: dict[str, Any] = {
            "version": 1,
            "app_config": load_app_config_validated() or {},
            "accounts": {"accounts": list_accounts(), "current_id": get_current_id()},
            "transactions": {
                "purchases": db_get_purchases("*") or [],
                "sales": db_get_sales("*") or [],
            },
        }
        if include_sessions:
            snap["credentials"] = get_all_credentials() or {}
        return _dumps(snap)
    except BaseException as exc:
        tb = traceback.format_exc()
        err = f"{type(exc).__name__}: {exc}"
        _log_diag(f"export_aether_snapshot error: {err}\n{tb}")
        return _dumps({"error": err, "traceback": tb[-1200:]})


def import_aether_snapshot(data_dir: str, static_dir: str, snapshot_json: str) -> str:
    """Restore AetherSwap config, accounts, transactions, and optional credentials from backup."""
    _configure_env(data_dir, static_dir)
    try:
        snap = json.loads(snapshot_json)
        if not isinstance(snap, dict):
            return _dumps({"ok": False, "error": "无效的快照格式"})

        from app.database import init_db, db_replace_transactions
        from app.config_loader import save_app_config
        from app.accounts import replace_all
        from config import save_credentials

        init_db()
        if isinstance(snap.get("app_config"), dict):
            save_app_config(snap["app_config"])
        if isinstance(snap.get("accounts"), dict):
            replace_all(snap["accounts"])
        if isinstance(snap.get("credentials"), dict):
            save_credentials(snap["credentials"])

        tx = snap.get("transactions")
        if isinstance(tx, dict):
            purchases = [p for p in (tx.get("purchases") or []) if isinstance(p, dict)]
            sales = [s for s in (tx.get("sales") or []) if isinstance(s, dict)]
            has_multi = any(p.get("account_id") for p in purchases) or any(s.get("account_id") for s in sales)
            db_replace_transactions(purchases, sales, account_id="*" if has_multi else None)

        return _dumps({"ok": True})
    except BaseException as exc:
        tb = traceback.format_exc()
        err = f"{type(exc).__name__}: {exc}"
        _log_diag(f"import_aether_snapshot error: {err}\n{tb}")
        return _fail_payload(err, tb)
