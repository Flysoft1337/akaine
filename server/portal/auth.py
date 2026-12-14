from __future__ import annotations

import atexit
import hmac
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from flask import Response, request

from core.sql import Connect

PORTAL_COOKIE_NAME = "arclight_portal_sid"
PORTAL_CSRF_HEADER = "X-Portal-CSRF"
PORTAL_SESSION_TTL = 7 * 24 * 3600
PORTAL_MAX_SESSIONS = 1024

_LOCK = threading.Lock()
_SESSIONS: dict[str, "PortalSession"] = {}


@dataclass
class PortalSession:
    sid: str
    user_id: int
    csrf_val: str
    created_at: float
    expires_at: float
    ip: str
    user_agent: str


def _prune_expired(now: float) -> None:
    expired = [sid for sid, sess in _SESSIONS.items() if sess.expires_at <= now]
    for sid in expired:
        _SESSIONS.pop(sid, None)


def create_session(user_id: int, ip: str, user_agent: str) -> PortalSession:
    now = time.time()
    sess = PortalSession(
        sid=secrets.token_urlsafe(32),
        user_id=int(user_id),
        csrf_val=secrets.token_urlsafe(32),
        created_at=now,
        expires_at=now + PORTAL_SESSION_TTL,
        ip=ip[:64],
        user_agent=user_agent[:160],
    )
    with _LOCK:
        _prune_expired(now)
        while len(_SESSIONS) >= PORTAL_MAX_SESSIONS:
            _SESSIONS.pop(next(iter(_SESSIONS)), None)
        _SESSIONS[sess.sid] = sess
    return sess


def get_session(sid: Optional[str]) -> Optional[PortalSession]:
    if not isinstance(sid, str) or not sid:
        return None
    now = time.time()
    with _LOCK:
        _prune_expired(now)
        sess = _SESSIONS.get(sid)
        if sess is None:
            return None
        return sess


def revoke_session(sid: Optional[str]) -> None:
    if not isinstance(sid, str) or not sid:
        return
    with _LOCK:
        _SESSIONS.pop(sid, None)


def revoke_user_sessions(user_id: int, keep_sid: Optional[str] = None) -> int:
    uid = int(user_id)
    removed = 0
    with _LOCK:
        targets = [
            sid
            for sid, sess in _SESSIONS.items()
            if sess.user_id == uid and sid != keep_sid
        ]
        for sid in targets:
            _SESSIONS.pop(sid, None)
            removed += 1
    return removed


def clear_all_sessions() -> None:
    with _LOCK:
        _SESSIONS.clear()


def list_sessions() -> list[PortalSession]:
    now = time.time()
    with _LOCK:
        _prune_expired(now)
        return sorted(_SESSIONS.values(), key=lambda s: s.created_at, reverse=True)


def is_https_request() -> bool:
    proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
    return bool(request.is_secure or proto == "https")


def set_session_cookie(response: Response, sid: str) -> None:
    response.set_cookie(
        PORTAL_COOKIE_NAME,
        sid,
        max_age=PORTAL_SESSION_TTL,
        httponly=True,
        samesite="Lax",
        secure=is_https_request(),
        path="/portal/api",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        PORTAL_COOKIE_NAME,
        path="/portal/api",
        httponly=True,
        samesite="Lax",
        secure=is_https_request(),
    )


def verify_csrf(sess: PortalSession) -> bool:
    provided = request.headers.get(PORTAL_CSRF_HEADER, "")
    if not isinstance(provided, str) or not provided:
        return False
    return hmac.compare_digest(sess.csrf_val, provided)


_RO_THREAD_POOL = threading.local()
_RO_POOL_LOCK = threading.Lock()
_ALL_RO_POOLED_CONNS: set[sqlite3.Connection] = set()


def close_all_ro_pooled() -> None:
    with _RO_POOL_LOCK:
        conns = list(_ALL_RO_POOLED_CONNS)
        _ALL_RO_POOLED_CONNS.clear()
    for conn in conns:
        try:
            conn.close()
        except Exception:
            pass
    pool_map = getattr(_RO_THREAD_POOL, "conns", None)
    if isinstance(pool_map, dict):
        pool_map.clear()


Connect.register_pool_cleanup(close_all_ro_pooled)
atexit.register(close_all_ro_pooled)


def open_game_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA mmap_size = 67108864")
    conn.execute("PRAGMA cache_size = -8000")
    return conn


def open_game_ro_pooled(path: Path) -> tuple[sqlite3.Connection, bool]:
    if not Connect._POOL_ENABLED:
        return open_game_ro(path), False
    try:
        st = os.stat(path)
        file_id = (st.st_dev, st.st_ino)
    except OSError:
        return open_game_ro(path), False
    key = os.path.abspath(path)
    pool_map = getattr(_RO_THREAD_POOL, "conns", None)
    if pool_map is None:
        pool_map = {}
        _RO_THREAD_POOL.conns = pool_map
    cached = pool_map.get(key)
    if cached is not None:
        cached_id, cached_conn = cached
        if cached_id == file_id:
            try:
                cached_conn.execute("SELECT 1").fetchone()
                return cached_conn, True
            except sqlite3.ProgrammingError:
                pool_map.pop(key, None)
                with _RO_POOL_LOCK:
                    _ALL_RO_POOLED_CONNS.discard(cached_conn)
        else:
            pool_map.pop(key, None)
            with _RO_POOL_LOCK:
                _ALL_RO_POOLED_CONNS.discard(cached_conn)
            try:
                cached_conn.close()
            except Exception:
                pass
    conn = open_game_ro(path)
    pool_map[key] = (file_id, conn)
    with _RO_POOL_LOCK:
        _ALL_RO_POOLED_CONNS.add(conn)
    return conn, True


@contextmanager
def game_ro_session(path: Path):
    conn, pooled = open_game_ro_pooled(path)
    try:
        yield conn
    finally:
        if not pooled:
            conn.close()


def open_game_rw(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA mmap_size = 67108864")
    conn.execute("PRAGMA cache_size = -8000")
    return conn
