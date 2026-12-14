from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Mapping

from core.constant import Constant

_MASKED_FORM_KEYS = frozenset({
    "csrf_token",
    "pwd",
    "pwd2",
    "password",
    "confirm",
    "new_password",
    "current_password",
    "secret",
})


def _log_db_path() -> Path:
    return Path(Constant.SQLITE_LOG_DATABASE_PATH)


def _ensure_audit_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS admin_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts INTEGER NOT NULL,
            admin_user TEXT NOT NULL,
            ip TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            path TEXT NOT NULL,
            target TEXT NOT NULL,
            detail TEXT NOT NULL,
            status_code INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_admin_audit_ts ON admin_audit_log(ts DESC)"
    )


def _extract_target_and_detail(path: str, form_data: Mapping[str, str]) -> tuple[str, str]:
    target = ""
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 3 and parts[1] == "player" and parts[2].isdigit():
        target = f"uid:{parts[2]}"

    for key in ("user_code", "name", "username", "sid", "song_id", "present_id", "code", "character_id", "item_id", "purchase_name", "map_id", "course_id"):
        val = str(form_data.get(key, "")).strip()
        if val and not target:
            target = f"{key}:{val[:40]}"
            break

    pairs = []
    for k, v in form_data.items():
        lk = str(k).lower()
        if lk == "csrf_token":
            continue
        if lk in _MASKED_FORM_KEYS or any(w in lk for w in ("pwd", "pass", "secret")):
            pairs.append(f"{k}=***")
        else:
            sv = str(v).replace("\n", " ").strip()
            if len(sv) > 60:
                sv = sv[:57] + "..."
            if sv:
                pairs.append(f"{k}={sv}")
    detail = ", ".join(pairs)[:300]
    return target[:80], detail


def record_audit_event(
    admin_user: str,
    ip: str,
    endpoint: str,
    path: str,
    form_data: Mapping[str, str],
    status_code: int,
) -> None:
    db_path = _log_db_path()
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), timeout=5)
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            _ensure_audit_table(conn)
            target, detail = _extract_target_and_detail(path, form_data)
            conn.execute(
                "INSERT INTO admin_audit_log (ts, admin_user, ip, endpoint, path, target, detail, status_code) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(time.time() * 1000),
                    str(admin_user)[:64],
                    str(ip)[:64],
                    str(endpoint)[:80],
                    str(path)[:160],
                    target,
                    detail,
                    int(status_code),
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        return


def query_audit_logs(
    q: str = "",
    action: str = "",
    page: int = 1,
    per_page: int = 50,
) -> tuple[list[dict], bool]:
    db_path = _log_db_path()
    if not db_path.is_file():
        return [], False
    page = max(1, int(page))
    per_page = max(1, min(100, int(per_page)))
    offset = (page - 1) * per_page

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='admin_audit_log'"
        ).fetchone()
        if not has_tbl:
            return [], False

        where_parts = []
        params: list[object] = []
        clean_q = q.strip().lower()
        if clean_q:
            where_parts.append(
                "(LOWER(path) LIKE ? OR LOWER(target) LIKE ? OR LOWER(detail) LIKE ? OR LOWER(endpoint) LIKE ?)"
            )
            like_q = f"%{clean_q}%"
            params.extend([like_q, like_q, like_q, like_q])
        clean_act = action.strip().lower()
        if clean_act:
            where_parts.append("(LOWER(endpoint) LIKE ? OR LOWER(path) LIKE ?)")
            like_a = f"%{clean_act}%"
            params.extend([like_a, like_a])

        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
        rows = conn.execute(
            f"SELECT id, ts, admin_user, ip, endpoint, path, target, detail, status_code "
            f"FROM admin_audit_log {where_sql} ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?",
            (*params, per_page + 1, offset),
        ).fetchall()
    finally:
        conn.close()

    has_more = len(rows) > per_page
    items = []
    for r in rows[:per_page]:
        ts_sec = int(r["ts"] or 0) // 1000
        ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts_sec)) if ts_sec > 0 else "—"
        items.append({
            "id": r["id"],
            "ts_str": ts_str,
            "admin_user": r["admin_user"],
            "ip": r["ip"],
            "endpoint": r["endpoint"],
            "path": r["path"],
            "target": r["target"] or "—",
            "detail": r["detail"] or "—",
            "status_code": r["status_code"],
        })
    return items, has_more
