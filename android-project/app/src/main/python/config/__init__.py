import copy
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional
from app.paths import get_config_dir
_CONFIG_DIR = get_config_dir()
_CREDENTIALS_FILE = _CONFIG_DIR / "credentials.json"
_cache: dict = {}
_credentials_lock = threading.RLock()
def _atomic_write_json(path: Path, data: dict) -> None:
    """Write JSON durably without exposing readers to a truncated file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, path)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except Exception:
            pass
def _load() -> dict:
    global _cache
    with _credentials_lock:
        if _cache:
            return _cache
        if _CREDENTIALS_FILE.exists():
            try:
                with open(_CREDENTIALS_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                _cache = loaded if isinstance(loaded, dict) else {}
            except Exception:
                _cache = {}
        else:
            _cache = {}
        return _cache
def _active_account_id() -> str:
    try:
        from app.accounts import get_active_account_id
        return get_active_account_id()
    except Exception:
        return ""


def _active_account_steam_id() -> str:
    try:
        from app.accounts import get_current_account
        cur = get_current_account()
        return str((cur or {}).get("steam_id") or "").strip()
    except Exception:
        return ""


def invalidate_cache() -> None:
    global _cache
    with _credentials_lock:
        _cache = {}


def _ensure_switch_listener() -> None:
    try:
        from app.accounts import register_switch_listener
        register_switch_listener(lambda _o, _n: invalidate_cache())
    except Exception:
        pass


def get(section: str, key: str = None, default: Any = None) -> Any:
    if section == "steam":
        val = get_steam()
        if key is not None:
            return copy.deepcopy(val.get(key, default))
        return val
    if section == "buff":
        val = get_buff()
        if key is not None:
            return copy.deepcopy(val.get(key, default))
        return val
    with _credentials_lock:
        data = _load()
        val = data.get(section, default if key is None else {})
        if key is not None:
            val = val.get(key, default) if isinstance(val, dict) else default
        return copy.deepcopy(val)


def get_steam() -> dict:
    with _credentials_lock:
        data = _load()
        aid = _active_account_id()
        acct_map = data.get("account_steam")
        if aid and isinstance(acct_map, dict) and aid in acct_map:
            return copy.deepcopy(acct_map.get(aid) or {})
        legacy = data.get("steam") or {}
        if not aid:
            return copy.deepcopy(legacy)
        # If multiple accounts already exist in account_steam, never leak another account's legacy cookie.
        expected_sid = _active_account_steam_id()
        legacy_sid = str(legacy.get("steam_id") or _steam_id_from_cookies(legacy.get("cookies") or "") or "").strip()
        if isinstance(acct_map, dict) and acct_map:
            if expected_sid and legacy_sid and expected_sid == legacy_sid:
                return copy.deepcopy(legacy)
            return {}
        if expected_sid and legacy_sid and expected_sid != legacy_sid:
            return {}
        return copy.deepcopy(legacy)


def get_buff() -> dict:
    with _credentials_lock:
        data = _load()
        aid = _active_account_id()
        acct_buff = data.get("account_buff")
        if aid and isinstance(acct_buff, dict) and aid in acct_buff and acct_buff[aid]:
            return copy.deepcopy(acct_buff[aid])
        return copy.deepcopy(data.get("buff", {}))


def get_all_credentials() -> dict:
    with _credentials_lock:
        return copy.deepcopy(_load())


def save_credentials(data: dict) -> None:
    """Replace credentials while assigning imported BUFF data a local revision."""
    global _cache
    _ensure_switch_listener()
    with _credentials_lock:
        current = _load()
        saved = copy.deepcopy(data if isinstance(data, dict) else {})
        incoming_buff = saved.get("buff")
        if isinstance(incoming_buff, dict):
            try:
                current_generation = int((current.get("buff") or {}).get("generation", 0))
            except (TypeError, ValueError):
                current_generation = 0
            incoming_buff["generation"] = current_generation + 1
        _atomic_write_json(_CREDENTIALS_FILE, saved)
        _cache = {}
_STEAM_COOKIE_NAMES = ("sessionid", "steamCountry", "steamLoginSecure")
def _filter_steam_cookies(cookie_str: str) -> str:
    seen = {}
    for part in cookie_str.split(";"):
        part = part.strip()
        if "=" in part:
            name, _, val = part.partition("=")
            n = name.strip()
            if n in _STEAM_COOKIE_NAMES:
                seen[n] = val.strip()
    return "; ".join(f"{k}={seen[k]}" for k in _STEAM_COOKIE_NAMES if k in seen)
def _steam_id_from_cookies(cookies: str) -> Optional[str]:
    import base64 as _b64
    import urllib.parse as _up
    for part in (cookies or "").split(";"):
        part = part.strip()
        if part.lower().startswith("steamloginsecure="):
            val = _up.unquote(part.split("=", 1)[1].strip())
            if "||" in val:
                prefix, jwt_part = val.split("||", 1)
                if prefix.strip().isdigit():
                    return prefix.strip()
                val = jwt_part.strip()
            if val.isdigit():
                return val
            segs = val.split(".")
            if len(segs) >= 2:
                try:
                    pad = segs[1].replace("-", "+").replace("_", "/")
                    pad += "=" * ((4 - len(pad) % 4) % 4)
                    sub = str(json.loads(_b64.b64decode(pad).decode("utf-8")).get("sub") or "").strip()
                    if sub:
                        return sub
                except Exception:
                    pass
    return None
def update_steam_credentials(
    cookies: str,
    session_id: str,
    steam_id: str = None,
    store_cookies: Optional[str] = None,
    refresh_token: Optional[str] = None,
) -> None:
    global _cache
    _ensure_switch_listener()
    with _credentials_lock:
        data = _load().copy()
        aid = _active_account_id()
        acct_map = dict(data.get("account_steam") or {})
        prev_steam = copy.deepcopy(acct_map.get(aid) or data.get("steam") or {}) if aid else copy.deepcopy(data.get("steam") or {})
        steam: dict = {}
        steam["cookies"] = _filter_steam_cookies(cookies)
        steam["session_id"] = session_id
        sid = steam_id or _steam_id_from_cookies(cookies)
        if sid:
            steam["steam_id"] = sid
        if store_cookies is not None:
            filtered_store = _filter_steam_cookies(store_cookies)
            if filtered_store:
                steam["store_cookies"] = filtered_store
        elif prev_steam.get("store_cookies") and (not sid or prev_steam.get("steam_id") in (None, "", sid)):
            steam["store_cookies"] = prev_steam["store_cookies"]
        if refresh_token is not None and str(refresh_token).strip():
            steam["refresh_token"] = str(refresh_token).strip()
        elif prev_steam.get("refresh_token") and (not sid or prev_steam.get("steam_id") in (None, "", sid)):
            steam["refresh_token"] = prev_steam["refresh_token"]
        if aid:
            acct_map[aid] = copy.deepcopy(steam)
            data["account_steam"] = acct_map
        data["steam"] = steam
        _atomic_write_json(_CREDENTIALS_FILE, data)
        _cache = {}
def update_buff_credentials(
    cookies: str,
    user_agent: Optional[str] = None,
    source: Optional[str] = None,
) -> None:
    """Persist BUFF credentials and advance their observable generation.

    ``user_agent`` and ``source`` are optional so older callers that only pass a
    cookie string remain compatible.  Omitting either field preserves the last
    known value instead of silently changing the browser identity.
    """
    global _cache
    with _credentials_lock:
        data = _load().copy()
        buff = dict(data.get("buff", {}))
        buff["cookies"] = cookies
        if user_agent is not None and user_agent.strip():
            buff["user_agent"] = user_agent.strip()
        if source is not None and source.strip():
            buff["source"] = source.strip().lower()
        try:
            generation = int(buff.get("generation", 0)) + 1
        except (TypeError, ValueError):
            generation = 1
        buff["generation"] = generation
        data["buff"] = buff
        _atomic_write_json(_CREDENTIALS_FILE, data)
        _cache = {}
_APP_CONFIG_FILE = _CONFIG_DIR / "app_config.json"
_app_config_lock = threading.RLock()
def get_app_config_path() -> Path:
    return _APP_CONFIG_FILE


def _read_raw_app_config() -> dict:
    if _APP_CONFIG_FILE.exists():
        try:
            with open(_APP_CONFIG_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            return loaded if isinstance(loaded, dict) else {}
        except Exception:
            pass
    return {}


def load_app_config() -> dict:
    _ensure_switch_listener()
    with _app_config_lock:
        raw = _read_raw_app_config()
        aid = _active_account_id()
        if not aid or not raw:
            return raw
        overrides = raw.get("account_overrides")
        if isinstance(overrides, dict):
            if aid in overrides and isinstance(overrides[aid], dict):
                ov = overrides[aid]
                if isinstance(ov.get("steam_guard"), dict):
                    raw["steam_guard"] = copy.deepcopy(ov["steam_guard"])
                if isinstance(ov.get("steam_confirm"), dict):
                    raw["steam_confirm"] = copy.deepcopy(ov["steam_confirm"])
            elif len(overrides) > 0:
                # A newly created / switched account without overrides must not inherit another account's 2FA secrets.
                raw["steam_guard"] = {"shared_secret": ""}
                raw["steam_confirm"] = {"enabled": False, "identity_secret": "", "device_id": ""}
        return raw


def save_app_config(data: dict) -> None:
    _ensure_switch_listener()
    with _app_config_lock:
        out = copy.deepcopy(data if isinstance(data, dict) else {})
        existing = _read_raw_app_config()
        overrides = dict(existing.get("account_overrides") or {})
        incoming_ov = out.get("account_overrides")
        if isinstance(incoming_ov, dict):
            overrides.update(copy.deepcopy(incoming_ov))
        aid = _active_account_id()
        if aid:
            sg = copy.deepcopy(out.get("steam_guard") or {"shared_secret": ""})
            sc = copy.deepcopy(out.get("steam_confirm") or {"enabled": False, "identity_secret": "", "device_id": ""})
            # Preserve pre-existing legacy account override if another account existed first before any override map was saved
            if not overrides:
                try:
                    from app.accounts import list_accounts
                    accs = list_accounts()
                    if len(accs) > 1 and (existing.get("steam_guard") or existing.get("steam_confirm")):
                        for a in accs:
                            other_id = str(a.get("id") or "")
                            if other_id and other_id != aid:
                                overrides.setdefault(other_id, {
                                    "steam_guard": copy.deepcopy(existing.get("steam_guard") or {"shared_secret": ""}),
                                    "steam_confirm": copy.deepcopy(existing.get("steam_confirm") or {"enabled": False, "identity_secret": "", "device_id": ""}),
                                })
                                break
                except Exception:
                    pass
            overrides[aid] = {"steam_guard": sg, "steam_confirm": sc}
        if overrides:
            out["account_overrides"] = overrides
        _atomic_write_json(_APP_CONFIG_FILE, out)
