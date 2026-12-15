from __future__ import annotations

import threading
from typing import Optional

_LOCK = threading.Lock()
_LOADED = False
_ENABLED = False
_MESSAGE = ""

_KEY_ENABLED = "maintenance_enabled"
_KEY_MESSAGE = "maintenance_message"


def reset_cache() -> None:
    global _LOADED, _ENABLED, _MESSAGE
    with _LOCK:
        _LOADED = False
        _ENABLED = False
        _MESSAGE = ""


def load_from_db(c) -> dict:
    global _LOADED, _ENABLED, _MESSAGE
    enabled = False
    message = ""
    try:
        rows = c.execute(
            "SELECT id, value FROM config WHERE id IN (?, ?)",
            (_KEY_ENABLED, _KEY_MESSAGE),
        ).fetchall()
        kv = {str(r[0]): ("" if r[1] is None else str(r[1])) for r in rows}
        enabled = kv.get(_KEY_ENABLED, "0").strip() in ("1", "true", "True", "yes")
        message = kv.get(_KEY_MESSAGE, "").strip()
    except Exception:
        enabled = False
        message = ""
    with _LOCK:
        _ENABLED = enabled
        _MESSAGE = message
        _LOADED = True
    return {"enabled": enabled, "message": message}


def is_enabled() -> bool:
    with _LOCK:
        return _ENABLED


def get_state(c: Optional[object] = None) -> dict:
    with _LOCK:
        loaded = _LOADED
        enabled = _ENABLED
        message = _MESSAGE
    if not loaded and c is not None:
        return load_from_db(c)
    return {"enabled": enabled, "message": message}


def set_state(c, enabled: bool, message: str = "") -> dict:
    global _LOADED, _ENABLED, _MESSAGE
    clean_msg = str(message or "").strip()[:300]
    flag = bool(enabled)
    c.execute(
        "INSERT OR REPLACE INTO config (id, value) VALUES (?, ?)",
        (_KEY_ENABLED, "1" if flag else "0"),
    )
    c.execute(
        "INSERT OR REPLACE INTO config (id, value) VALUES (?, ?)",
        (_KEY_MESSAGE, clean_msg),
    )
    with _LOCK:
        _ENABLED = flag
        _MESSAGE = clean_msg
        _LOADED = True
    return {"enabled": flag, "message": clean_msg}
