"""代理池配置与测试路由."""
import time
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Optional
from fastapi import APIRouter
from pydantic import BaseModel
from app.config_loader import load_app_config_validated, save_app_config_validated
router = APIRouter()
class ProxyEntry(BaseModel):
    host: str
    port: int
    username: str = ""
    password: str = ""
    scheme: str = "http"
    name: str = ""
    relay_required: bool = False


class ProxyPoolConfig(BaseModel):
    enabled: bool = False
    strategy: int = 1
    test_url: str = "https://ipv4.webshare.io/"
    timeout_seconds: int = 10
    webshare_api_key: str = ""
    clash_subscription_url: str = ""
    clash_auto_update_hours: int = 0
    flclash_controller_url: str = "http://127.0.0.1:9090"
    flclash_controller_secret: str = ""
    flclash_mixed_port: int = 7890
    flclash_group: str = "GLOBAL"
    proxies: List[ProxyEntry] = []


class ClashImportRequest(BaseModel):
    url: str = ""
    raw_yaml: str = ""
    force: bool = False
    replace: bool = True
    auto_add_flclash_local: bool = True


class FlClashProbeRequest(BaseModel):
    controller_url: str = ""
    secret: str = ""
    mixed_port: int = 0


class FlClashSwitchRequest(BaseModel):
    group: str
    node: str
    controller_url: str = ""
    secret: str = ""
class ProxyPoolBody(BaseModel):
    proxy_pool: ProxyPoolConfig
@router.get("/api/proxy/config")
def api_get_proxy_config():
    cfg = load_app_config_validated()
    return {"proxy_pool": cfg.get("proxy_pool", {})}
@router.post("/api/proxy/config")
def api_save_proxy_config(body: ProxyPoolBody):
    cfg = load_app_config_validated()
    new_pool = body.proxy_pool.dict()
    cfg["proxy_pool"] = new_pool
    save_app_config_validated(cfg)
    try:
        from utils.proxy_manager import get_proxy_manager
        pm = get_proxy_manager()
        pm.reload()
        from app.state import log
        log(
            f"[proxy] 配置已保存并重载: enabled={new_pool.get('enabled')} "
            f"strategy={new_pool.get('strategy')} "
            f"代理数={len([p for p in new_pool.get('proxies', []) if p.get('host')])}",
            "info",
            category="proxy",
        )
    except Exception as e:
        pass  
    return {"ok": True}
@router.post("/api/proxy/test")
def api_test_proxies():
    cfg = load_app_config_validated()
    pool_cfg = cfg.get("proxy_pool", {})
    proxies_list = pool_cfg.get("proxies", [])
    test_url = pool_cfg.get("test_url", "https://ipv4.webshare.io/")
    timeout = int(pool_cfg.get("timeout_seconds", 10))
    from utils.proxy_manager import test_one_proxy
    if not proxies_list:
        return {"results": []}
    results = []
    max_workers = min(len(proxies_list), 20)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(test_one_proxy, p, test_url, timeout): p
            for p in proxies_list
        }
        for future in as_completed(future_map):
            try:
                results.append(future.result())
            except Exception as e:
                p = future_map[future]
                results.append({
                    "host": p.get("host", ""),
                    "port": p.get("port", 0),
                    "status": "failed",
                    "ip_detected": None,
                    "latency_ms": 0,
                    "error": str(e),
                })
    return {"results": results}
@router.post("/api/proxy/clear")
def api_clear_proxies():
    """清空代理池列表并保存."""
    cfg = load_app_config_validated()
    pool = cfg.get("proxy_pool", {})
    pool["proxies"] = []
    cfg["proxy_pool"] = pool
    save_app_config_validated(cfg)
    try:
        from utils.proxy_manager import get_proxy_manager
        get_proxy_manager().reload()
    except Exception:
        pass
    return {"ok": True, "message": "代理列表已清空"}
@router.post("/api/proxy/webshare")
def api_fetch_webshare():
    """从 Webshare API 拉取代理列表并追加／覆盖到代理池."""
    cfg = load_app_config_validated()
    pool_cfg = cfg.get("proxy_pool", {})
    api_key = pool_cfg.get("webshare_api_key", "").strip()
    if not api_key:
        return {"ok": False, "message": "未配置 Webshare API Key，请先在代理池设置中填写"}
    fetched = []
    for mode in ("direct", "backbone"):
        page = 1
        while True:
            url = f"https://proxy.webshare.io/api/v2/proxy/list/?mode={mode}&page={page}&page_size=100"
            headers = {"Authorization": f"Token {api_key}"}
            try:
                resp = requests.get(url, headers=headers, timeout=15)
                if resp.status_code == 401:
                    return {"ok": False, "message": "API Key 无效或已过期（401 Unauthorized）"}
                if resp.status_code != 200:
                    break  
                data = resp.json()
                results = data.get("results", [])
                if not results:
                    break
                for p in results:
                    fetched.append({
                        "host": p.get("proxy_address", ""),
                        "port": int(p.get("port", 0)),
                        "username": p.get("username", ""),
                        "password": p.get("password", ""),
                    })
                if data.get("next"):
                    page += 1
                else:
                    break
            except Exception as e:
                return {"ok": False, "message": f"请求 Webshare 失败: {str(e)}"}
        if fetched:
            break  
    if not fetched:
        return {"ok": False, "message": "未获取到任何代理，请检查账户或套餐状态"}
    pool_cfg["proxies"] = [p for p in fetched if p["host"]]
    cfg["proxy_pool"] = pool_cfg
    save_app_config_validated(cfg)
    try:
        from utils.proxy_manager import get_proxy_manager
        get_proxy_manager().reload()
    except Exception:
        pass
    return {"ok": True, "count": len(fetched), "message": f"已成功获取并配置 {len(fetched)} 个代理"}


@router.post("/api/proxy/clash/import")
def api_import_clash_subscription(req: ClashImportRequest):
    """解析或拉取 Clash / FlClash 订阅（含 10 分钟缓存防频繁拉取），导入代理节点并可自动绑定 FlClash 本机混合端口。"""
    from utils.clash_parser import fetch_clash_subscription, parse_clash_subscription
    from utils.proxy_manager import get_proxy_manager

    url = (req.url or "").strip()
    raw_yaml = (req.raw_yaml or "").strip()
    if not url and not raw_yaml:
        return {"ok": False, "message": "请提供 Clash 订阅链接或粘贴订阅 YAML/节点内容"}

    try:
        if raw_yaml:
            parsed = parse_clash_subscription(raw_yaml)
            parsed["from_cache"] = False
            parsed["cache_age_seconds"] = 0
            parsed["userinfo"] = {}
        else:
            parsed = fetch_clash_subscription(url, force=bool(req.force))
    except Exception as e:
        return {"ok": False, "message": str(e)}

    nodes = parsed.get("proxies") or []
    if not nodes:
        warn_msg = "; ".join(parsed.get("warnings") or ["未解析出有效节点"])
        return {"ok": False, "message": warn_msg, "warnings": parsed.get("warnings", [])}

    cfg = load_app_config_validated()
    pool_cfg = cfg.get("proxy_pool", {})
    if url:
        pool_cfg["clash_subscription_url"] = url
    if parsed.get("mixed_port"):
        pool_cfg["flclash_mixed_port"] = int(parsed["mixed_port"])
    if parsed.get("external_controller"):
        ctrl = str(parsed["external_controller"]).strip()
        if not ctrl.startswith(("http://", "https://")):
            ctrl = f"http://{ctrl}"
        pool_cfg["flclash_controller_url"] = ctrl
    if parsed.get("secret"):
        pool_cfg["flclash_controller_secret"] = str(parsed["secret"])

    existing = [] if req.replace else list(pool_cfg.get("proxies") or [])
    new_entries = []
    # 如果包含加密节点且开启自动添加 FlClash 本机混合端口，则把 127.0.0.1:<mixed_port> 放在首位
    mixed_port = int(pool_cfg.get("flclash_mixed_port") or 7890)
    if req.auto_add_flclash_local and (parsed.get("relay_count", 0) > 0 or parsed.get("direct_count", 0) == 0):
        has_local = any(
            str(p.get("host")) in ("127.0.0.1", "localhost") and int(p.get("port") or 0) == mixed_port
            for p in existing
        )
        if not has_local:
            new_entries.append({
                "name": f"FlClash 本机混合端口 ({mixed_port})",
                "host": "127.0.0.1",
                "port": mixed_port,
                "username": "",
                "password": "",
                "scheme": "http",
                "relay_required": False,
            })

    for n in nodes:
        new_entries.append({
            "name": str(n.get("name") or ""),
            "host": str(n.get("host") or ""),
            "port": int(n.get("port") or 0),
            "username": str(n.get("username") or ""),
            "password": str(n.get("password") or ""),
            "scheme": str(n.get("scheme") or "http"),
            "relay_required": bool(n.get("relay_required", False)),
        })

    pool_cfg["proxies"] = existing + new_entries
    cfg["proxy_pool"] = pool_cfg
    save_app_config_validated(cfg)
    try:
        get_proxy_manager().reload()
    except Exception:
        pass

    cache_tip = "（命中本地 10 分钟缓存，未重复请求远程订阅）" if parsed.get("from_cache") else ""
    return {
        "ok": True,
        "format": parsed.get("format"),
        "count": len(nodes),
        "direct_count": parsed.get("direct_count", 0),
        "relay_count": parsed.get("relay_count", 0),
        "from_cache": bool(parsed.get("from_cache")),
        "cache_age_seconds": int(parsed.get("cache_age_seconds") or 0),
        "mixed_port": mixed_port,
        "external_controller": pool_cfg.get("flclash_controller_url", ""),
        "warnings": parsed.get("warnings", []),
        "userinfo": parsed.get("userinfo", {}),
        "proxy_pool": pool_cfg,
        "message": (
            f"已解析 {len(nodes)} 个节点"
            f"（直连 {parsed.get('direct_count', 0)} / 需中继 {parsed.get('relay_count', 0)}）"
            f"{cache_tip}"
        ),
    }


@router.post("/api/proxy/flclash/probe")
def api_probe_flclash(req: Optional[FlClashProbeRequest] = None):
    """探测本机 FlClash 混合端口与 Mihomo External Controller 状态。"""
    from utils.proxy_manager import probe_flclash

    cfg = load_app_config_validated()
    pool_cfg = cfg.get("proxy_pool", {})
    ctrl_url = (req.controller_url if req and req.controller_url else pool_cfg.get("flclash_controller_url")) or "http://127.0.0.1:9090"
    secret = req.secret if req and req.secret else pool_cfg.get("flclash_controller_secret", "")
    mixed_port = int(req.mixed_port if req and req.mixed_port > 0 else (pool_cfg.get("flclash_mixed_port") or 7890))
    test_url = pool_cfg.get("test_url", "https://ipv4.webshare.io/")
    timeout = min(8, max(2, int(pool_cfg.get("timeout_seconds", 5))))
    return probe_flclash(controller_url=ctrl_url, secret=secret, mixed_port=mixed_port, test_url=test_url, timeout=timeout)


@router.post("/api/proxy/flclash/switch")
def api_switch_flclash(req: FlClashSwitchRequest):
    """通过 Mihomo External Controller 切换当前节点。"""
    from utils.proxy_manager import switch_flclash_node

    cfg = load_app_config_validated()
    pool_cfg = cfg.get("proxy_pool", {})
    ctrl_url = req.controller_url or pool_cfg.get("flclash_controller_url") or "http://127.0.0.1:9090"
    secret = req.secret if req.secret else pool_cfg.get("flclash_controller_secret", "")
    res = switch_flclash_node(ctrl_url, secret, req.group, req.node)
    if res.get("ok"):
        pool_cfg["flclash_group"] = req.group
        cfg["proxy_pool"] = pool_cfg
        save_app_config_validated(cfg)
    return res
