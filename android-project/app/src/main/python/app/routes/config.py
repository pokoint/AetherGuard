"""Config, data init, export/import, holdings report routes."""
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel
from app.state import (
    clear_transactions,
    get_log,
    get_purchases,
    get_sales,
    replace_log,
    replace_transactions,
)
from app.config_loader import (
    load_app_config_validated,
    save_app_config_validated,
    update_app_config_validated,
)
from config import load_app_config, save_credentials, get_all_credentials
from app.accounts import list_accounts, replace_all as accounts_replace_all
router = APIRouter()
def _save_credentials_with_auth_lock(data: dict) -> None:
    """Serialize bulk credential replacement with active BUFF operations."""
    from app.services.buff_auth import (
        buff_credential_replacement_block_reason,
        get_buff_auth_lock,
    )

    with get_buff_auth_lock():
        block_reason = buff_credential_replacement_block_reason()
        if block_reason:
            raise RuntimeError(block_reason)
        save_credentials(data)
class ConfigBody(BaseModel):
    config: dict
class ImportFullBody(BaseModel):
    app_config: Optional[dict] = None
    credentials: Optional[dict] = None
    transactions: Optional[dict] = None
    accounts: Optional[dict] = None
    log: Optional[list] = None
@router.get("/api/config")
def api_get_config(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"config": load_app_config_validated()}
@router.post("/api/config")
def api_save_config(body: ConfigBody):
    buff = body.config.get("buff")
    if isinstance(buff, dict) and "pay_methods" in buff:
        methods = buff["pay_methods"]
        allowed_methods = ("alipay", "wechat", "buff_alipay", "buff_epay")
        if (not isinstance(methods, list) or not methods
                or any(not isinstance(method, str) or method not in allowed_methods for method in methods)
                or len(set(methods)) != len(methods)):
            raise HTTPException(status_code=400, detail="请至少选择一种支付方式，仅支持支付宝、微信、BUFF余额(支付宝/网易支付)")
    saved = update_app_config_validated(body.config)
    return {"ok": True, "config": saved}


@router.get("/api/buff/payment_status")
def api_buff_payment_status():
    """Return configured BUFF payment preferences and live session/balance status."""
    from app.config_loader import get_buff_credentials
    from app.services.buff_client import create_buff_client_from_config

    cfg = load_app_config_validated()
    buff_cfg = cfg.get("buff") or {}
    cred = get_buff_credentials() or {}
    cookies = str(cred.get("cookies") or "").strip()
    if not cookies or "session=" not in cookies:
        return {
            "ok": False,
            "logged_in": False,
            "pay_methods": buff_cfg.get("pay_methods") or [buff_cfg.get("pay_method") or "alipay"],
            "error": "尚未登录 BUFF（缺少 session Cookie）",
        }
    try:
        client = create_buff_client_from_config(cred, cfg)
        overview = client.get_payment_overview(str(buff_cfg.get("game") or "csgo"))
        return {
            "ok": bool(overview.get("ok")),
            "logged_in": bool(overview.get("ok")),
            "nickname": overview.get("nickname", ""),
            "steam_id": overview.get("steam_id", ""),
            "balance": overview.get("balance"),
            "pay_methods": buff_cfg.get("pay_methods") or [buff_cfg.get("pay_method") or "alipay"],
            "free_password_ready": any(
                m in ("buff_alipay", "buff_epay")
                for m in (buff_cfg.get("pay_methods") or [])
            ),
        }
    except Exception as exc:
        return {
            "ok": False,
            "logged_in": False,
            "pay_methods": buff_cfg.get("pay_methods") or [buff_cfg.get("pay_method") or "alipay"],
            "error": f"{type(exc).__name__}: {exc}",
        }
def _api_data_init_unlocked():
    from app.state import clear_log
    from pathlib import Path

    # 清理内存状态
    clear_transactions()
    clear_log()
    # 先使账号内存缓存失效，防止旧账号（含非人民币币种）残留在内存中
    import app.accounts as _accounts_mod
    _accounts_mod._cache = None
    accounts_replace_all({"accounts": [], "current_id": None})
    # The route-level maintenance coordinator already owns the BUFF auth lock.
    save_credentials({})

    # 构建一份干净的默认配置（保留功能性默认值，清除所有个人凭据）
    clean_config = {
        "buff": {
            "pay_method": "wechat",
            "game": "csgo",
        },
        "pipeline": {
            "max_discount": 0.8,
            "exclude_keywords": ["印花"],
            "verbose_debug": False,
            "steam_listings_debug": False,
        },
        "proxy_pool": {
            "enabled": False,
            "strategy": 1,
            "proxies": [],
            "webshare_api_key": "",
        },
        # 以下敏感字段重置为空
        "steam_guard": {
            "shared_secret": "",
        },
        "steam_confirm": {
            "enabled": False,
            "identity_secret": "",
            "device_id": "",
        },
        "notify": {
            "pushplus_token": "",
            "email_user": "",
            "email_pass": "",
            "imap_server": "",
            "target_sender": "",
            "allowed_sender": "",
            "subject_success": "",
            "subject_fail": "",
        },
    }
    save_app_config_validated(clean_config)

    # 删除历史文件及缓存
    config_dir = Path("config")
    files_to_remove = [
        "exchange_rate.json",
        "holdings_report_last.json",
        "steam_userdata.json",
        "transactions.json.bak",
        "buff_request_policy.json",
        "buff_request_policy.json.tmp",
        "buff_checkout_guard.json",
    ]
    for file_name in files_to_remove:
        file_path = config_dir / file_name
        if file_path.exists():
            try:
                file_path.unlink()
            except Exception:
                pass
    for pattern in (
        ".buff_request_policy.json.*.tmp",
        ".buff_checkout_guard.json.*.tmp",
    ):
        for temp_file in config_dir.glob(pattern):
            try:
                temp_file.unlink()
            except Exception:
                pass
                
    # 删除 Playwright 浏览器用户数据目录（包含 Cookie 等敏感信息）
    import shutil
    for dir_name in ["playwright_steam", "playwright_buff"]:
        dir_path = config_dir / dir_name
        if dir_path.exists() and dir_path.is_dir():
            try:
                shutil.rmtree(dir_path)
            except Exception:
                pass

    # 删除磁盘日志文件
    log_dir = Path("log")
    if log_dir.exists():
        for log_file in log_dir.glob("*.log"):
            try:
                log_file.unlink()
            except Exception:
                pass

    # 清空数据库 (丢弃所有表并重建)
    try:
        from app.database import get_engine, init_db
        from sqlmodel import SQLModel
        engine = get_engine()
        SQLModel.metadata.drop_all(engine)
        init_db()
    except Exception:
        pass

    disclaimer_file = Path(".agreed_disclaimer")
    if disclaimer_file.exists():
        try:
            disclaimer_file.unlink()
        except Exception:
            pass

    import os
    import threading
    def _shutdown():
        import time
        time.sleep(1.5)
        os._exit(0)
    threading.Thread(target=_shutdown, daemon=True).start()

    return {"ok": True}


@router.post("/api/data/init")
def api_data_init():
    from app.pipeline import (
        PipelineMaintenanceBlocked,
        exclusive_pipeline_maintenance,
        mark_shutdown_pending,
    )

    try:
        with exclusive_pipeline_maintenance("data_init"):
            mark_shutdown_pending()
            result = _api_data_init_unlocked()
            return result
    except PipelineMaintenanceBlocked as exc:
        return {
            "ok": False,
            "reconciliation_required": True,
            "error": str(exc),
        }

@router.get("/api/export_full")
def api_export_full():
    from datetime import datetime, timezone
    from app.accounts import get_current_id
    data = {
        "version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "app_config": load_app_config(),
        "credentials": get_all_credentials(),
        "transactions": {"purchases": get_purchases(), "sales": get_sales()},
        "accounts": {"accounts": list_accounts(), "current_id": get_current_id()},
        "log": get_log(0),
    }
    return data

@router.get("/api/export_full/download")
def api_export_full_download():
    import json
    from datetime import datetime, timezone
    from fastapi.responses import Response
    from app.accounts import get_current_id
    from utils.time import (
        now_in_configured_timezone,
        resolve_configured_timezone,
    )
    app_config = load_app_config_validated()
    data = {
        "version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "app_config": load_app_config(),
        "credentials": get_all_credentials(),
        "transactions": {"purchases": get_purchases(), "sales": get_sales()},
        "accounts": {"accounts": list_accounts(), "current_id": get_current_id()},
        "log": get_log(0),
    }
    configured_timezone, _timezone_label = resolve_configured_timezone(
        app_config.get("system") or {}
    )
    ts = now_in_configured_timezone(configured_timezone).strftime(
        "%Y-%m-%dT%H-%M-%S"
    )
    filename = f"full_backup_{ts}.json"
    return Response(
        content=json.dumps(data, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
@router.post("/api/import_full")
def api_import_full(body: ImportFullBody):
    from app.accounts import get_current_id
    from app.pipeline import (
        PipelineMaintenanceBlocked,
        exclusive_pipeline_maintenance,
    )

    try:
        with exclusive_pipeline_maintenance("full_import"):
            snapshot = {
                "app_config": load_app_config(),
                "credentials": get_all_credentials(),
                "transactions": {
                    "purchases": get_purchases(),
                    "sales": get_sales(),
                },
                "accounts": {
                    "accounts": list_accounts(),
                    "current_id": get_current_id(),
                },
                "log": get_log(0),
            }
            try:
                if body.app_config is not None:
                    save_app_config_validated(body.app_config)
                if body.credentials is not None:
                    save_credentials(body.credentials)
                if body.transactions is not None:
                    tx = body.transactions
                    replace_transactions(
                        tx.get("purchases", []),
                        tx.get("sales", []),
                    )
                if body.accounts is not None:
                    accounts_replace_all(body.accounts)
                if body.log is not None:
                    replace_log(body.log)
            except Exception as import_exc:
                # The stores are heterogeneous (JSON + SQLite + memory), so a
                # best-effort rollback is required while all exclusion locks
                # are still held.
                restorations = [
                    (
                        "app_config",
                        lambda: save_app_config_validated(
                            snapshot["app_config"]
                        ),
                    ),
                    (
                        "credentials",
                        lambda: save_credentials(snapshot["credentials"]),
                    ),
                    (
                        "transactions",
                        lambda: replace_transactions(
                        snapshot["transactions"]["purchases"],
                        snapshot["transactions"]["sales"],
                        ),
                    ),
                    (
                        "accounts",
                        lambda: accounts_replace_all(snapshot["accounts"]),
                    ),
                    ("log", lambda: replace_log(snapshot["log"])),
                ]
                rollback_errors = []
                for label, restore in restorations:
                    try:
                        restore()
                    except Exception as rollback_exc:
                        rollback_errors.append(
                            f"{label}: {type(rollback_exc).__name__}: "
                            f"{rollback_exc}"
                        )
                if rollback_errors:
                    raise RuntimeError(
                        f"完整导入失败 ({type(import_exc).__name__}: "
                        f"{import_exc})；部分回滚失败: "
                        + "; ".join(rollback_errors)
                    ) from import_exc
                raise
            return {"ok": True}
    except PipelineMaintenanceBlocked as exc:
        return {
            "ok": False,
            "reconciliation_required": True,
            "error": str(exc),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}
@router.post("/api/holdings_report/send")
def api_holdings_report_send(force: bool = Query(False)):
    from app.services.workers import run_holdings_report_once
    ok = run_holdings_report_once(force=force)
    return {"ok": ok, "message": "已发送" if ok else "未发送(无持有/无Token/无Steam凭证)"}


class CsqaqTestBody(BaseModel):
    api_token: Optional[str] = None
    auto_bind_ip: Optional[bool] = None
    use_proxy: Optional[bool] = None


@router.get("/api/data_sources/status")
def api_data_sources_status():
    from app.services.market_router import get_market_router
    return get_market_router().get_router_status(load_app_config_validated())


@router.post("/api/data_sources/csqaq/test")
def api_csqaq_test(body: Optional[CsqaqTestBody] = None):
    from csqaq.client import CsqaqClient
    cfg = load_app_config_validated()
    c_cfg = cfg.get("csqaq") or {}
    token = (body.api_token if body and body.api_token is not None else c_cfg.get("api_token")) or ""
    auto_bind = (
        body.auto_bind_ip
        if body and body.auto_bind_ip is not None
        else bool(c_cfg.get("auto_bind_ip", True))
    )
    use_proxy = (
        body.use_proxy
        if body and body.use_proxy is not None
        else bool(c_cfg.get("use_proxy", False))
    )
    return CsqaqClient(api_token=token, auto_bind_ip=auto_bind, use_proxy=use_proxy).test_connection()


@router.post("/api/data_sources/csqaq/bind_ip")
def api_csqaq_bind_ip(body: Optional[CsqaqTestBody] = None):
    from csqaq.client import CsqaqClient
    cfg = load_app_config_validated()
    c_cfg = cfg.get("csqaq") or {}
    token = (body.api_token if body and body.api_token is not None else c_cfg.get("api_token")) or ""
    use_proxy = (
        body.use_proxy
        if body and body.use_proxy is not None
        else bool(c_cfg.get("use_proxy", False))
    )
    return CsqaqClient(api_token=token, auto_bind_ip=True, use_proxy=use_proxy).bind_local_ip(force=True)


class SteamDTOpenTestBody(BaseModel):
    api_key: Optional[str] = None
    use_proxy: Optional[bool] = None


@router.post("/api/data_sources/steamdt/test")
def api_steamdt_open_test(body: Optional[SteamDTOpenTestBody] = None):
    from steamdt.open_api import SteamDTOpenClient
    cfg = load_app_config_validated()
    s_cfg = cfg.get("steamdt_open") or {}
    key = (body.api_key if body and body.api_key is not None else s_cfg.get("api_key")) or ""
    use_proxy = (
        body.use_proxy
        if body and body.use_proxy is not None
        else bool(s_cfg.get("use_proxy", False))
    )
    return SteamDTOpenClient(api_key=key, use_proxy=use_proxy).test_connection()
