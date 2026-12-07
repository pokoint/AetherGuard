"""Unified writable data and static asset paths for both desktop and Android Chaquopy."""
from __future__ import annotations

import os
from pathlib import Path

_APP_ROOT = Path(__file__).resolve().parent.parent


def get_app_dir() -> Path:
    return _APP_ROOT


def get_data_dir() -> Path:
    env = os.environ.get("AETHERSWAP_DATA_DIR", "").strip()
    base = Path(env) if env else _APP_ROOT
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_config_dir() -> Path:
    cfg = get_data_dir() / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    return cfg


def get_output_cards_dir() -> Path:
    out = get_data_dir() / "output_cards"
    out.mkdir(parents=True, exist_ok=True)
    return out


def get_static_dir() -> Path:
    env = os.environ.get("AETHERSWAP_STATIC_DIR", "").strip()
    if env:
        p = Path(env)
        if p.exists():
            return p
    return _APP_ROOT


def get_web_dir() -> Path:
    return get_static_dir() / "web"


def get_flags_dir() -> Path:
    return get_static_dir() / "flags"


def get_images_dir() -> Path:
    return get_static_dir() / "images"
