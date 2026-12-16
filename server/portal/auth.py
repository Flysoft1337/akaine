from __future__ import annotations

import atexit
import hashlib
import hmac
import os
import secrets
import sqlite3
from core.query_metrics import TimedConnection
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



@dataclass
class PortalSession:
    sid: str
    user_id: int
    csrf_val: str
    created_at: float
    expires_at: float
    ip: str
    user_agent: str


def _open_sessions(path):
    db = sqlite3.connect(path, check_same_thread=False)
    db.execute("""CREATE TABLE IF NOT EXISTS sessions(
        digest TEXT PRIMARY KEY, uid INTEGER, csrf TEXT, created REAL,
        expires REAL, ip TEXT, agent TEXT)""")
    return db


_sessions = _open_sessions(os.getenv("ARCLIGHT_SESSION_DB") or ":memory:")


def _digest(sid):
    return hashlib.sha256(sid.encode()).hexdigest()


def create_session(user_id: int, ip: str, user_agent: str) -> PortalSession:
    now = time.time()
    sess = PortalSession(secrets.token_urlsafe(32), int(user_id), secrets.token_urlsafe(32),
                         now, now + PORTAL_SESSION_TTL, ip[:64], user_agent[:160])
    with _LOCK, _sessions:
        _sessions.execute("DELETE FROM sessions WHERE expires<=?", (now,))
        _sessions.execute("INSERT INTO sessions VALUES(?,?,?,?,?,?,?)",
                          (_digest(sess.sid), sess.user_id, sess.csrf_val, now, sess.expires_at, sess.ip, sess.user_agent))
        _sessions.execute("""DELETE FROM sessions WHERE rowid IN (
            SELECT rowid FROM sessions ORDER BY created DESC,rowid DESC LIMIT -1 OFFSET ?)""",
                          (PORTAL_MAX_SESSIONS,))
    return sess


def get_session(sid: Optional[str]) -> Optional[PortalSession]:
    if not isinstance(sid, str) or not sid:
        return None
    with _LOCK:
        row = _sessions.execute("""SELECT uid,csrf,created,expires,ip,agent FROM sessions
            WHERE digest=? AND expires>?""", (_digest(sid), time.time())).fetchone()
    return PortalSession(sid, *row) if row else None


def revoke_session(sid: Optional[str]) -> None:
    if not isinstance(sid, str) or not sid:
        return
    with _LOCK, _sessions:
        _sessions.execute("DELETE FROM sessions WHERE digest=?", (_digest(sid),))


def revoke_listed_session(handle: str) -> None:
    if not handle.startswith("ref:"):
        return revoke_session(handle)
    with _LOCK, _sessions:
        _sessions.execute("DELETE FROM sessions WHERE digest=?", (handle[4:],))


def revoke_user_sessions(user_id: int, keep_sid: Optional[str] = None) -> int:
    with _LOCK, _sessions:
        return _sessions.execute("DELETE FROM sessions WHERE uid=? AND digest<>?",
                                 (int(user_id), _digest(keep_sid) if keep_sid else "")).rowcount


def clear_all_sessions() -> None:
    with _LOCK, _sessions:
        _sessions.execute("DELETE FROM sessions")


def list_sessions() -> list[PortalSession]:
    # Admin actions get a revocation handle, never a usable login cookie.
    with _LOCK:
        rows = _sessions.execute("""SELECT 'ref:'||digest,uid,'',created,expires,ip,agent
            FROM sessions WHERE expires>? ORDER BY created DESC""",(time.time(),)).fetchall()
    return [PortalSession(*row) for row in rows]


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
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5, factory=TimedConnection)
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
    conn = sqlite3.connect(str(path), timeout=10, factory=TimedConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA mmap_size = 67108864")
    conn.execute("PRAGMA cache_size = -8000")
    return conn
