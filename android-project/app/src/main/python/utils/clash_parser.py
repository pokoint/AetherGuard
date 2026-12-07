# -*- coding: utf-8 -*-
"""
Clash / FlClash (Mihomo) 订阅解析与缓存拉取（纯 Python，不依赖 PyYAML）。
支持：
1. Clash / FlClash YAML（块级 proxies 列表 + 单行/多行 flow map `{name: ..., type: ..., server: ..., port: ...}`）
2. Base64 编码节点列表（ss:// / vmess:// / vless:// / trojan:// / hysteria2:// / hy2:// / http:// / socks5://）
3. 明文多行节点 URI 列表

为防止频繁拉取订阅被上游封禁，默认使用 600 秒本地缓存（存储在 get_config_dir()/clash_subscription_cache.json）。
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

import requests

DEFAULT_USER_AGENT = "ClashMeta/1.18.0 FlClash/0.8.0"
DEFAULT_CACHE_TTL = 600  # 10 分钟内复用缓存，避免频繁拉取节点
MIN_FORCE_INTERVAL = 30  # 即使强制刷新也限制最短 30 秒间隔

DIRECT_SCHEMES = {"http", "https", "socks", "socks5"}
ENCRYPTED_SCHEMES = {"ss", "ssr", "vmess", "vless", "trojan", "hysteria", "hysteria2", "hy2", "tuic", "wireguard", "snell", "anytls"}


def _get_cache_path() -> Path:
    try:
        from app.paths import get_config_dir
        base = Path(get_config_dir())
    except Exception:
        base = Path.home() / ".aether_swap"
    base.mkdir(parents=True, exist_ok=True)
    return base / "clash_subscription_cache.json"


def _strip_yaml_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1]
    return s


def _split_top_level_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx]
    return line


def _split_flow_items(flow_body: str) -> List[str]:
    parts: List[str] = []
    cur: List[str] = []
    depth_brace = 0
    depth_bracket = 0
    in_single = False
    in_double = False
    for ch in flow_body:
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch == "{":
                depth_brace += 1
            elif ch == "}":
                depth_brace = max(0, depth_brace - 1)
            elif ch == "[":
                depth_bracket += 1
            elif ch == "]":
                depth_bracket = max(0, depth_bracket - 1)
            elif ch == "," and depth_brace == 0 and depth_bracket == 0:
                item = "".join(cur).strip()
                if item:
                    parts.append(item)
                cur = []
                continue
        cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_flow_map(text: str) -> Dict[str, Any]:
    inner = text.strip()
    if inner.startswith("{") and inner.endswith("}"):
        inner = inner[1:-1]
    result: Dict[str, Any] = {}
    for item in _split_flow_items(inner):
        if ":" not in item:
            continue
        k, v = item.split(":", 1)
        key = _strip_yaml_quotes(k)
        val_raw = _strip_yaml_quotes(v)
        if key == "port":
            try:
                result[key] = int(val_raw)
            except ValueError:
                result[key] = val_raw
        elif val_raw.lower() in ("true", "false"):
            result[key] = val_raw.lower() == "true"
        else:
            result[key] = val_raw
    return result


def _normalize_clash_node(raw_map: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    server = str(raw_map.get("server") or raw_map.get("host") or "").strip()
    port_val = raw_map.get("port")
    if not server or port_val is None or str(port_val).strip() == "":
        return None
    try:
        port = int(str(port_val).strip())
    except ValueError:
        return None
    if not (1 <= port <= 65535):
        return None

    node_type = str(raw_map.get("type") or "http").strip().lower()
    if node_type == "socks":
        node_type = "socks5"
    name = str(raw_map.get("name") or f"{server}:{port}").strip()
    username = str(raw_map.get("username") or "").strip()
    password = str(raw_map.get("password") or "").strip()

    if node_type in ("http", "https", "socks5"):
        scheme = node_type
        relay_required = False
    else:
        scheme = node_type or "encrypted"
        relay_required = True

    return {
        "name": name,
        "type": node_type,
        "scheme": scheme,
        "host": server,
        "port": port,
        "username": username,
        "password": password,
        "relay_required": relay_required,
    }


def _parse_clash_yaml(text: str) -> Optional[Dict[str, Any]]:
    lines = text.splitlines()
    has_proxies_key = any(re.match(r"^\s*proxies\s*:", _split_top_level_comment(ln)) for ln in lines)
    has_clash_meta = any(
        re.match(r"^\s*(mixed-port|external-controller|proxy-groups|port|socks-port)\s*:", _split_top_level_comment(ln))
        for ln in lines
    )
    if not has_proxies_key and not has_clash_meta:
        return None

    mixed_port: Optional[int] = None
    http_port: Optional[int] = None
    socks_port: Optional[int] = None
    external_controller = ""
    secret = ""
    nodes: List[Dict[str, Any]] = []
    skipped = 0

    in_proxies = False
    proxies_indent = -1
    current_block: Optional[Dict[str, Any]] = None
    block_item_indent = -1

    def _flush_block() -> None:
        nonlocal current_block, skipped
        if current_block is not None:
            norm = _normalize_clash_node(current_block)
            if norm:
                nodes.append(norm)
            else:
                skipped += 1
            current_block = None

    for raw_line in lines:
        cleaned = _split_top_level_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        stripped = cleaned.strip()

        # 顶层元数据提取
        if indent == 0 and ":" in stripped and not stripped.startswith("-"):
            k, v = stripped.split(":", 1)
            key = _strip_yaml_quotes(k)
            val = _strip_yaml_quotes(v)
            if key == "mixed-port" and val.isdigit():
                mixed_port = int(val)
            elif key == "port" and val.isdigit():
                http_port = int(val)
            elif key == "socks-port" and val.isdigit():
                socks_port = int(val)
            elif key == "external-controller":
                external_controller = val
            elif key == "secret":
                secret = val

        if re.match(r"^proxies\s*:", stripped):
            _flush_block()
            in_proxies = True
            proxies_indent = indent
            rest = stripped.split(":", 1)[1].strip()
            if rest.startswith("[") and rest.endswith("]"):
                # inline proxies list
                inner = rest[1:-1].strip()
                if inner:
                    for seg in _split_flow_items(inner):
                        if seg.startswith("{"):
                            norm = _normalize_clash_node(_parse_flow_map(seg))
                            if norm:
                                nodes.append(norm)
                            else:
                                skipped += 1
                in_proxies = False
            continue

        if in_proxies:
            # 离开 proxies 块：遇到同缩进或更小缩进的非列表 key
            if indent <= proxies_indent and not stripped.startswith("-"):
                _flush_block()
                in_proxies = False
                continue

            if stripped.startswith("-"):
                _flush_block()
                after_dash = stripped[1:].strip()
                if after_dash.startswith("{") and after_dash.endswith("}"):
                    norm = _normalize_clash_node(_parse_flow_map(after_dash))
                    if norm:
                        nodes.append(norm)
                    else:
                        skipped += 1
                elif ":" in after_dash:
                    k, v = after_dash.split(":", 1)
                    current_block = {_strip_yaml_quotes(k): _strip_yaml_quotes(v)}
                    block_item_indent = indent
                else:
                    current_block = {}
                    block_item_indent = indent
            elif current_block is not None and indent > block_item_indent and ":" in stripped:
                k, v = stripped.split(":", 1)
                current_block[_strip_yaml_quotes(k)] = _strip_yaml_quotes(v)

    _flush_block()
    return {
        "format": "clash_yaml",
        "mixed_port": mixed_port or http_port or socks_port,
        "external_controller": external_controller,
        "secret": secret,
        "proxies": nodes,
        "skipped": skipped,
    }


def _decode_base64_safe(text: str) -> Optional[str]:
    compact = re.sub(r"\s+", "", text.strip())
    if not compact or not re.fullmatch(r"[A-Za-z0-9+/=_-]+", compact):
        return None
    compact = compact.replace("-", "+").replace("_", "/")
    pad = (-len(compact)) % 4
    if pad:
        compact += "=" * pad
    try:
        raw = base64.b64decode(compact, validate=False)
        decoded = raw.decode("utf-8", errors="strict")
    except Exception:
        return None
    if "://" not in decoded:
        return None
    return decoded


def _parse_uri_line(line: str) -> Optional[Dict[str, Any]]:
    s = line.strip()
    if not s or "://" not in s:
        return None
    scheme = s.split("://", 1)[0].lower().strip()
    if scheme not in DIRECT_SCHEMES and scheme not in ENCRYPTED_SCHEMES:
        return None

    if scheme == "vmess":
        payload = s[len("vmess://"):].strip()
        b64 = _decode_base64_safe(payload.replace("://", ""))
        if not b64:
            # vmess payload is base64 JSON without ://
            try:
                compact = re.sub(r"\s+", "", payload).replace("-", "+").replace("_", "/")
                pad = (-len(compact)) % 4
                if pad:
                    compact += "=" * pad
                obj = json.loads(base64.b64decode(compact).decode("utf-8"))
                host = str(obj.get("add") or "").strip()
                port = int(obj.get("port") or 0)
                if not host or not (1 <= port <= 65535):
                    return None
                return {
                    "name": str(obj.get("ps") or f"{host}:{port}").strip(),
                    "type": "vmess",
                    "scheme": "vmess",
                    "host": host,
                    "port": port,
                    "username": "",
                    "password": "",
                    "relay_required": True,
                }
            except Exception:
                return None

    try:
        parsed = urlparse(s)
    except Exception:
        return None

    host = parsed.hostname or ""
    port = parsed.port
    name = unquote(parsed.fragment or "").strip()

    # ss://base64(method:pass)@host:port#name OR ss://base64(method:pass@host:port)#name
    if scheme == "ss" and (not host or not port):
        body = s[len("ss://"):].split("#", 1)[0]
        try:
            compact = body.replace("-", "+").replace("_", "/")
            pad = (-len(compact)) % 4
            if pad:
                compact += "=" * pad
            decoded = base64.b64decode(compact).decode("utf-8", errors="ignore")
            if "@" in decoded:
                hp = decoded.rsplit("@", 1)[1]
                if ":" in hp:
                    host, p_str = hp.rsplit(":", 1)
                    port = int(p_str)
        except Exception:
            pass

    if not host or not port or not (1 <= int(port) <= 65535):
        return None

    norm_scheme = "socks5" if scheme in ("socks", "socks5") else scheme
    relay_required = norm_scheme not in ("http", "https", "socks5")
    return {
        "name": name or f"{host}:{port}",
        "type": norm_scheme,
        "scheme": norm_scheme,
        "host": host,
        "port": int(port),
        "username": unquote(parsed.username or ""),
        "password": unquote(parsed.password or ""),
        "relay_required": relay_required,
    }


def _parse_uri_list(text: str, fmt: str) -> Dict[str, Any]:
    nodes: List[Dict[str, Any]] = []
    skipped = 0
    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln or ln.startswith("#"):
            continue
        node = _parse_uri_line(ln)
        if node:
            nodes.append(node)
        else:
            skipped += 1
    return {
        "format": fmt,
        "mixed_port": None,
        "external_controller": "",
        "secret": "",
        "proxies": nodes,
        "skipped": skipped,
    }


def parse_subscription_userinfo(header_val: str) -> Dict[str, Any]:
    info: Dict[str, Any] = {}
    if not header_val:
        return info
    for seg in header_val.split(";"):
        seg = seg.strip()
        if "=" not in seg:
            continue
        k, v = seg.split("=", 1)
        key = k.strip().lower()
        val = v.strip()
        try:
            info[key] = int(val)
        except ValueError:
            info[key] = val
    return info


def parse_clash_subscription(raw_text: str) -> Dict[str, Any]:
    text = (raw_text or "").lstrip("\ufeff").strip()
    warnings: List[str] = []
    if not text:
        return {
            "format": "empty",
            "mixed_port": None,
            "external_controller": "",
            "secret": "",
            "proxies": [],
            "direct_count": 0,
            "relay_count": 0,
            "skipped": 0,
            "warnings": ["订阅内容为空"],
        }

    # 防止 HTML 错误页被误解析
    lower_head = text[:256].lower()
    if lower_head.startswith("<!doctype") or lower_head.startswith("<html"):
        return {
            "format": "html_error",
            "mixed_port": None,
            "external_controller": "",
            "secret": "",
            "proxies": [],
            "direct_count": 0,
            "relay_count": 0,
            "skipped": 0,
            "warnings": ["订阅返回的是 HTML 页面（可能 token 无效或被拦截）"],
        }

    parsed = _parse_clash_yaml(text)
    if parsed is None:
        decoded = _decode_base64_safe(text)
        if decoded is not None:
            parsed = _parse_uri_list(decoded, "base64_uris")
        elif "://" in text:
            parsed = _parse_uri_list(text, "uri_list")
        else:
            parsed = {
                "format": "unknown",
                "mixed_port": None,
                "external_controller": "",
                "secret": "",
                "proxies": [],
                "skipped": 0,
            }
            warnings.append("未能识别的订阅格式，请确认返回 Clash YAML 或 Base64/URI 节点列表")

    proxies = parsed.get("proxies", [])
    direct_count = sum(1 for p in proxies if not p.get("relay_required"))
    relay_count = sum(1 for p in proxies if p.get("relay_required"))
    if relay_count > 0:
        warnings.append(
            f"检测到 {relay_count} 个加密协议节点（vmess/vless/trojan/ss/hy2 等），需通过本机 FlClash 混合端口（默认 127.0.0.1:7890）中继，无法由 Python requests 直连。"
        )
    if any(p.get("scheme") == "socks5" for p in proxies):
        warnings.append(
            "包含 socks5 节点：若 Android 未打包 PySocks，建议优先使用 FlClash HTTP 混合端口（127.0.0.1:7890）。"
        )

    parsed["direct_count"] = direct_count
    parsed["relay_count"] = relay_count
    parsed["warnings"] = warnings
    return parsed


def _load_cache() -> Dict[str, Any]:
    p = _get_cache_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cache(data: Dict[str, Any]) -> None:
    p = _get_cache_path()
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def fetch_clash_subscription(
    url: str,
    force: bool = False,
    timeout: int = 15,
    cache_ttl: int = DEFAULT_CACHE_TTL,
) -> Dict[str, Any]:
    clean_url = (url or "").strip()
    if not clean_url.startswith(("http://", "https://")):
        raise ValueError("订阅链接必须以 http:// 或 https:// 开头")

    url_key = hashlib.sha256(clean_url.encode("utf-8")).hexdigest()[:16]
    cache = _load_cache()
    entry = cache.get(url_key) or {}
    now = time.time()
    fetched_at = float(entry.get("fetched_at") or 0.0)
    age = now - fetched_at if fetched_at > 0 else 1e9

    # 缓存命中逻辑：未过期且不强制，或在 MIN_FORCE_INTERVAL 内防止恶意高频请求
    if entry.get("raw_text") and ((not force and age < cache_ttl) or (force and age < MIN_FORCE_INTERVAL)):
        parsed = parse_clash_subscription(entry["raw_text"])
        parsed["from_cache"] = True
        parsed["cache_age_seconds"] = int(max(0, age))
        parsed["userinfo"] = entry.get("userinfo") or {}
        return parsed

    resp = requests.get(
        clean_url,
        headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "*/*"},
        timeout=max(5, int(timeout)),
    )
    if resp.status_code != 200:
        snippet = (resp.text or "").strip()[:160]
        raise RuntimeError(f"订阅拉取失败: HTTP {resp.status_code} ({snippet or 'empty'})")

    raw_text = resp.text
    userinfo = parse_subscription_userinfo(resp.headers.get("Subscription-Userinfo", ""))
    parsed = parse_clash_subscription(raw_text)
    if not parsed.get("proxies") and parsed.get("format") in ("html_error", "empty", "unknown"):
        raise RuntimeError("; ".join(parsed.get("warnings") or ["订阅解析失败"]))

    cache[url_key] = {
        "fetched_at": now,
        "userinfo": userinfo,
        "raw_text": raw_text,
    }
    _save_cache(cache)

    parsed["from_cache"] = False
    parsed["cache_age_seconds"] = 0
    parsed["userinfo"] = userinfo
    return parsed
