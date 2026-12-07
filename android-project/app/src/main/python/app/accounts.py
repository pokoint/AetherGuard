import json
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, List, Optional
from app.paths import get_config_dir

_ACCOUNTS_FILE = get_config_dir() / "accounts.json"
_cache: Optional[dict] = None
_switch_lock = threading.Lock()
_switch_listeners: List[Callable[[str, str], None]] = []


def register_switch_listener(fn: Callable[[str, str], None]) -> None:
    """Register a callback invoked as fn(old_account_id, new_account_id) on account switch."""
    with _switch_lock:
        if fn not in _switch_listeners:
            _switch_listeners.append(fn)


def notify_account_switched(old_id: Optional[str], new_id: Optional[str]) -> None:
    with _switch_lock:
        listeners = list(_switch_listeners)
    o = str(old_id or "")
    n = str(new_id or "")
    for fn in listeners:
        try:
            fn(o, n)
        except Exception:
            pass


def get_active_account_id() -> str:
    return str(get_current_id() or "")
def _load() -> dict:
    global _cache
    if _cache is not None:
        return _cache
    if _ACCOUNTS_FILE.exists():
        try:
            with open(_ACCOUNTS_FILE, "r", encoding="utf-8") as f:
                _cache = json.load(f)
        except Exception:
            _cache = {"accounts": [], "current_id": None}
    else:
        _cache = {"accounts": [], "current_id": None}
    return _cache
def _save(data: dict) -> None:
    global _cache
    _ACCOUNTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(_ACCOUNTS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    _cache = data
def list_accounts() -> List[dict]:
    data = _load()
    return data.get("accounts", [])
def get_current_id() -> Optional[str]:
    return _load().get("current_id")
def get_current_account() -> Optional[dict]:
    accs = list_accounts()
    cid = get_current_id()
    if not cid:
        return accs[0] if accs else None
    return next((a for a in accs if a.get("id") == cid), accs[0] if accs else None)
def get_account(account_id: str) -> Optional[dict]:
    return next((a for a in list_accounts() if a.get("id") == account_id), None)
def add_account(username: str = "", password: str = "", steam_id: str = "", display_name: str = "", avatar_url: str = "") -> dict:
    data = _load()
    accs = data.get("accounts", [])
    aid = str(uuid.uuid4())[:8]
    acc = {
        "id": aid,
        "username": (username or "").strip(),
        "password": (password or "").strip(),
        "steam_id": (steam_id or "").strip(),
        "display_name": (display_name or "").strip(),
        "avatar_url": (avatar_url or "").strip(),
    }
    accs.append(acc)
    if not data.get("current_id"):
        data["current_id"] = aid
    data["accounts"] = accs
    _save(data)
    return acc
def update_account(account_id: str, **kwargs: Any) -> Optional[dict]:
    data = _load()
    accs = data.get("accounts", [])
    allowed = (
        "username",
        "password",
        "steam_id",
        "display_name",
        "avatar_url",
        "currency_code",
        "region_code",
        "region_check_ok",
        "region_check_error",
        "region_checked_at",
        "currency_checked_at",
        "wallet_currency_id",
        "manual_currency_locked",
    )
    for a in accs:
        if a.get("id") == account_id:
            for k, v in kwargs.items():
                if k in allowed:
                    a[k] = (v or "").strip() if isinstance(v, str) else v
            _save(data)
            return a
    return None
def delete_account(account_id: str) -> bool:
    data = _load()
    accs = [a for a in data.get("accounts", []) if a.get("id") != account_id]
    if len(accs) == len(data.get("accounts", [])):
        return False
    old_id = data.get("current_id")
    data["accounts"] = accs
    if old_id == account_id:
        data["current_id"] = accs[0]["id"] if accs else None
    _save(data)
    if old_id == account_id:
        notify_account_switched(old_id, data.get("current_id"))
    return True
def set_current(account_id: str) -> bool:
    data = _load()
    if not any(a.get("id") == account_id for a in data.get("accounts", [])):
        return False
    old_id = data.get("current_id")
    if old_id == account_id:
        return True
    data["current_id"] = account_id
    _save(data)
    notify_account_switched(old_id, account_id)
    return True
def replace_all(data: dict) -> None:
    old_id = get_current_id()
    payload = {
        "accounts": list(data.get("accounts", [])),
        "current_id": data.get("current_id"),
    }
    _save(payload)
    notify_account_switched(old_id, payload.get("current_id"))
def get_profile_dir(account_id: Optional[str] = None) -> Path:
    base = get_config_dir() / "playwright_steam"
    if account_id:
        return base / account_id
    cur = get_current_account()
    if cur:
        return base / cur.get("id", "default")
    return base / "default"
