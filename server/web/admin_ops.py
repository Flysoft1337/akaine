from __future__ import annotations

import gzip
import hashlib
import os
import re
import secrets
import shutil
import socket
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Optional

from core.config_manager import Config
from core.constant import Constant

GRANTABLE_ITEM_TYPES = frozenset({
    "core",
    "pick_ticket",
    "anni5tix",
    "world_song",
    "world_unlock",
    "single",
    "pack",
    "course_banner",
    "fragment",
})
UNLOCK_CONTENT_TYPES = ("pack", "single", "world_song", "world_unlock", "course_banner")
USER_SCOPED_TABLES = (
    "login",
    "api_login",
    "songplay_token",
    "best_score",
    "best_pass_score",
    "recent30",
    "user_char",
    "user_char_full",
    "user_course",
    "user_item",
    "user_mission",
    "user_present",
    "user_redeem",
    "user_role",
    "user_save",
    "user_world",
    "user_kvdata",
    "user",
)
KEY_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def _existing_tables(c) -> set[str]:
    return {
        str(row[0])
        for row in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }


def compute_current_stamina(max_stamina_ts: Optional[int], raw_stamina: Optional[int]) -> int:
    stored = int(raw_stamina) if raw_stamina is not None else Constant.MAX_STAMINA
    if not max_stamina_ts:
        return stored
    val = round(
        Constant.MAX_STAMINA
        - (int(max_stamina_ts) - int(time.time() * 1000)) / Constant.STAMINA_RECOVER_TICK
    )
    if val >= Constant.MAX_STAMINA:
        return stored if stored >= Constant.MAX_STAMINA else Constant.MAX_STAMINA
    return max(0, val)


def set_user_stamina(c, user_id: int, stamina: int) -> tuple[int, int]:
    now_ms = int(time.time() * 1000)
    max_stamina_ts = now_ms - (int(stamina) - Constant.MAX_STAMINA) * Constant.STAMINA_RECOVER_TICK
    c.execute(
        "UPDATE user SET max_stamina_ts = ?, stamina = ? WHERE user_id = ?",
        (max_stamina_ts, int(stamina), int(user_id)),
    )
    return int(stamina), max_stamina_ts


def kick_user_sessions(c, user_id: int) -> int:
    tables = _existing_tables(c)
    removed = 0
    for tbl in ("login", "api_login", "songplay_token"):
        if tbl in tables:
            cur = c.execute(f"DELETE FROM {tbl} WHERE user_id = ?", (int(user_id),))
            removed += max(0, int(cur.rowcount or 0))
    return removed


def delete_user_completely(c, user_id: int) -> None:
    tables = _existing_tables(c)
    uid = int(user_id)
    if "friend" in tables:
        c.execute("DELETE FROM friend WHERE user_id_me = ? OR user_id_other = ?", (uid, uid))
    for tbl in USER_SCOPED_TABLES:
        if tbl in tables:
            c.execute(f"DELETE FROM {tbl} WHERE user_id = ?", (uid,))


def grant_user_item(c, user_id: int, item_type: str, item_id: str, amount: int, mode: str) -> int:
    if item_type not in GRANTABLE_ITEM_TYPES:
        raise ValueError("不支持的物品类型。")
    if mode not in {"set", "add"}:
        raise ValueError("无效的操作模式。")
    uid = int(user_id)
    clean_id = item_id.strip()
    if not clean_id:
        raise ValueError("物品编号不能为空。")

    row = c.execute(
        "SELECT amount FROM user_item WHERE user_id = ? AND item_id = ? AND type = ?",
        (uid, clean_id, item_type),
    ).fetchone()
    current = int(row[0]) if row and row[0] is not None else 0
    new_amount = current + int(amount) if mode == "add" else int(amount)
    new_amount = max(0, new_amount)

    if new_amount <= 0 and item_type != "fragment":
        c.execute(
            "DELETE FROM user_item WHERE user_id = ? AND item_id = ? AND type = ?",
            (uid, clean_id, item_type),
        )
        return 0

    c.execute(
        "INSERT OR REPLACE INTO user_item(user_id, item_id, type, amount) VALUES (?, ?, ?, ?)",
        (uid, clean_id, item_type, new_amount),
    )
    return new_amount


def send_fragment_present(
    c,
    amount: int,
    user_id: Optional[int] = None,
    expire_days: int = 30,
) -> tuple[str, int]:
    if int(amount) <= 0:
        raise ValueError("残片数量必须大于 0。")
    now_ms = int(time.time() * 1000)
    expire_ts = now_ms + int(expire_days) * 86400 * 1000
    present_id = f"admin_frag_{now_ms}_{secrets.token_hex(3)}"
    description = f"Admin Fragments (+{int(amount)})"

    c.execute(
        "INSERT OR IGNORE INTO item(item_id, type, is_available) VALUES ('fragment', 'fragment', 1)"
    )
    c.execute(
        "INSERT INTO present(present_id, expire_ts, description) VALUES (?, ?, ?)",
        (present_id, expire_ts, description),
    )
    c.execute(
        "INSERT INTO present_item(present_id, item_id, type, amount) VALUES (?, 'fragment', 'fragment', ?)",
        (present_id, int(amount)),
    )
    if user_id is not None:
        c.execute(
            "INSERT OR IGNORE INTO user_present(user_id, present_id) VALUES (?, ?)",
            (int(user_id), present_id),
        )
        return present_id, 1

    c.execute(
        "INSERT OR IGNORE INTO user_present(user_id, present_id) SELECT user_id, ? FROM user",
        (present_id,),
    )
    count = int(c.execute("SELECT COUNT(*) FROM user").fetchone()[0])
    return present_id, count


def unlock_all_user_characters(c, user_id: int) -> int:
    tables = _existing_tables(c)
    uid = int(user_id)
    chars = c.execute("SELECT character_id, max_level, is_uncapped FROM character").fetchall()
    if not chars:
        return 0
    rows = []
    for cid, max_level, is_uncapped in chars:
        lvl = int(max_level or 20)
        exp = Constant.LEVEL_STEPS.get(lvl, 25000 if lvl >= 30 else 10000)
        uncap = 1 if is_uncapped else 0
        rows.append((uid, int(cid), lvl, exp, uncap, 0, 0))

    for tbl in ("user_char", "user_char_full"):
        if tbl in tables:
            c.executemany(
                f"INSERT OR REPLACE INTO {tbl}(user_id, character_id, level, exp, is_uncapped, is_uncapped_override, skill_flag) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
    return len(rows)


def set_single_user_character(
    c,
    user_id: int,
    character_id: int,
    level: Optional[int] = None,
    is_uncapped: Optional[int] = None,
) -> bool:
    char_row = c.execute(
        "SELECT max_level, is_uncapped FROM character WHERE character_id = ?",
        (int(character_id),),
    ).fetchone()
    if not char_row:
        return False

    tables = _existing_tables(c)
    uid = int(user_id)
    cid = int(character_id)
    default_max = int(char_row[0] or 20)
    default_uncap = 1 if char_row[1] else 0

    for tbl in ("user_char", "user_char_full"):
        if tbl not in tables:
            continue
        existing = c.execute(
            f"SELECT level, exp, is_uncapped, is_uncapped_override, skill_flag FROM {tbl} "
            "WHERE user_id = ? AND character_id = ?",
            (uid, cid),
        ).fetchone()
        cur_lvl = int(existing[0]) if existing else default_max
        cur_exp = float(existing[1]) if existing else float(Constant.LEVEL_STEPS.get(cur_lvl, 0))
        cur_uncap = int(existing[2]) if existing else default_uncap
        cur_ov = int(existing[3]) if existing else 0
        cur_flag = int(existing[4]) if existing else 0

        new_lvl = max(1, min(30, int(level))) if level is not None else cur_lvl
        new_exp = float(Constant.LEVEL_STEPS.get(new_lvl, cur_exp)) if level is not None else cur_exp
        new_uncap = int(is_uncapped) if is_uncapped is not None else cur_uncap
        if new_lvl > 20 and new_uncap == 0 and is_uncapped is None:
            new_uncap = 1

        c.execute(
            f"INSERT OR REPLACE INTO {tbl}(user_id, character_id, level, exp, is_uncapped, is_uncapped_override, skill_flag) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (uid, cid, new_lvl, new_exp, new_uncap, cur_ov, cur_flag),
        )
    return True


def unlock_all_user_content(c, user_id: int) -> int:
    tables = _existing_tables(c)
    uid = int(user_id)
    placeholders = ",".join("?" for _ in UNLOCK_CONTENT_TYPES)
    items = c.execute(
        f"SELECT item_id, type FROM item WHERE type IN ({placeholders})",
        UNLOCK_CONTENT_TYPES,
    ).fetchall()
    if items:
        c.executemany(
            "INSERT OR IGNORE INTO user_item(user_id, item_id, type, amount) VALUES (?, ?, ?, 1)",
            [(uid, row[0], row[1]) for row in items],
        )
    if "user_world" in tables:
        c.execute("UPDATE user_world SET is_locked = 0 WHERE user_id = ?", (uid,))
    cols = {row[1] for row in c.execute("PRAGMA table_info(user)").fetchall()}
    if "world_mode_locked_end_ts" in cols:
        c.execute("UPDATE user SET world_mode_locked_end_ts = 0 WHERE user_id = ?", (uid,))
    return len(items)


def get_api_key_db_path() -> Path:
    return Path(Constant.SQLITE_DATABASE_PATH).resolve().parent / "discord_bot.db"


def _ensure_api_key_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS external_api_key (
            key_hash TEXT PRIMARY KEY,
            created_by TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            scope TEXT NOT NULL DEFAULT 'admin',
            label TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS external_api_ban (
            discord_id TEXT PRIMARY KEY,
            banned_by TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            banned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """
    )


def list_external_api_keys() -> list[dict]:
    db_path = get_api_key_db_path()
    if not db_path.is_file():
        return []
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_api_key'"
        ).fetchone()
        if not exists:
            return []
        rows = conn.execute(
            "SELECT key_hash, created_by, created_at, COALESCE(scope, 'admin') AS scope, "
            "COALESCE(label, '') AS label "
            "FROM external_api_key ORDER BY created_at DESC"
        ).fetchall()
        return [
            {
                "key_hash": str(r["key_hash"]),
                "key_prefix": str(r["key_hash"])[:12],
                "created_by": str(r["created_by"]),
                "created_at": str(r["created_at"] or ""),
                "scope": str(r["scope"]),
                "label": str(r["label"]),
            }
            for r in rows
        ]
    finally:
        conn.close()


def create_external_api_key(scope: str, label: str, created_by: str = "web-admin") -> str:
    clean_scope = scope.strip().lower()
    if clean_scope not in {"admin", "community"}:
        raise ValueError("无效的权限范围。")
    clean_label = label.strip()[:64]
    db_path = get_api_key_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    token = "ak_" + secrets.token_urlsafe(32)
    key_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()

    conn = sqlite3.connect(db_path, timeout=10)
    try:
        _ensure_api_key_schema(conn)
        conn.execute(
            "INSERT INTO external_api_key (key_hash, created_by, scope, label) VALUES (?, ?, ?, ?)",
            (key_hash, created_by, clean_scope, clean_label),
        )
        conn.commit()
    finally:
        conn.close()
    try:
        os.chmod(db_path, 0o600)
    except OSError:
        pass
    return token


def revoke_external_api_key(key_hash: str) -> bool:
    clean = key_hash.strip().lower()
    if not KEY_HASH_RE.fullmatch(clean):
        return False
    db_path = get_api_key_db_path()
    if not db_path.is_file():
        return False
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        cur = conn.execute("DELETE FROM external_api_key WHERE key_hash = ?", (clean,))
        conn.commit()
        return int(cur.rowcount or 0) > 0
    finally:
        conn.close()


def _backup_sqlite_to_temp(db_path: Path) -> Path:
    fd, tmp_name = tempfile.mkstemp(prefix=f"{db_path.stem}-", suffix=".db")
    os.close(fd)
    tmp_path = Path(tmp_name)
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=15)
    dst = sqlite3.connect(tmp_path)
    try:
        src.backup(dst)
        check = dst.execute("PRAGMA integrity_check").fetchone()
        if not check or str(check[0]).lower() != "ok":
            raise RuntimeError(f"数据库完整性校验失败: {check}")
    except Exception:
        dst.close()
        src.close()
        tmp_path.unlink(missing_ok=True)
        raise
    dst.close()
    src.close()
    return tmp_path


def create_online_backup(db_path: Path, backup_dir: Path) -> Path:
    if not db_path.is_file():
        raise FileNotFoundError(f"数据库不存在: {db_path}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    out_path = backup_dir / f"{db_path.stem}-{ts}.db.gz"
    tmp_path = _backup_sqlite_to_temp(db_path)
    try:
        with tmp_path.open("rb") as f_in, gzip.open(out_path, "wb", compresslevel=6) as f_out:
            shutil.copyfileobj(f_in, f_out)
    finally:
        tmp_path.unlink(missing_ok=True)
    try:
        os.chmod(out_path, 0o600)
    except OSError:
        pass
    return out_path


def export_db_gzip_bytes(db_path: Path) -> tuple[bytes, str]:
    if not db_path.is_file():
        raise FileNotFoundError(f"数据库不存在: {db_path}")
    ts = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    filename = f"{db_path.stem}-{ts}.db.gz"
    tmp_path = _backup_sqlite_to_temp(db_path)
    try:
        data = gzip.compress(tmp_path.read_bytes(), compresslevel=6)
    finally:
        tmp_path.unlink(missing_ok=True)
    return data, filename


def _check_linkplay_status() -> str:
    port = int(getattr(Config, "LINKPLAY_TCP_PORT", 10901) or 0)
    if port <= 0:
        return "disabled"
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return "online"
    except OSError:
        return "offline"


def collect_system_status(c) -> dict:
    tables = _existing_tables(c)
    user_count = int(c.execute("SELECT COUNT(*) FROM user").fetchone()[0]) if "user" in tables else 0
    banned_count = (
        int(c.execute("SELECT COUNT(*) FROM user WHERE COALESCE(password, '') = ''").fetchone()[0])
        if "user" in tables
        else 0
    )
    score_count = int(c.execute("SELECT COUNT(*) FROM best_score").fetchone()[0]) if "best_score" in tables else 0
    recent_count = int(c.execute("SELECT COUNT(*) FROM recent30").fetchone()[0]) if "recent30" in tables else 0
    chart_count = int(c.execute("SELECT COUNT(*) FROM chart").fetchone()[0]) if "chart" in tables else 0
    char_count = int(c.execute("SELECT COUNT(*) FROM character").fetchone()[0]) if "character" in tables else 0
    session_count = int(c.execute("SELECT COUNT(*) FROM login").fetchone()[0]) if "login" in tables else 0

    game_db = Path(Constant.SQLITE_DATABASE_PATH).resolve()
    log_db = Path(Constant.SQLITE_LOG_DATABASE_PATH).resolve()
    bot_db = get_api_key_db_path()

    db_files = []
    for label, p in (("arcaea_database.db", game_db), ("arcaea_log.db", log_db), ("discord_bot.db", bot_db)):
        if p.is_file():
            st = p.stat()
            db_files.append({
                "name": label,
                "size_kb": round(st.st_size / 1024, 1),
                "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
            })
        else:
            db_files.append({"name": label, "size_kb": 0.0, "mtime": "—"})

    disk = shutil.disk_usage(game_db.parent)
    backups = []
    for bdir in (Path("/var/backups/arclight-db"), game_db.parent / "backup"):
        if bdir.is_dir():
            for fp in sorted(bdir.glob("*.db.gz"), key=lambda x: x.stat().st_mtime, reverse=True)[:12]:
                st = fp.stat()
                backups.append({
                    "name": fp.name,
                    "dir": str(bdir),
                    "size_kb": round(st.st_size / 1024, 1),
                    "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                })

    return {
        "counts": {
            "users": user_count,
            "banned": banned_count,
            "best_scores": score_count,
            "recent_scores": recent_count,
            "charts": chart_count,
            "characters": char_count,
            "sessions": session_count,
            "api_keys": len(list_external_api_keys()),
        },
        "db_files": db_files,
        "disk": {
            "total_gb": round(disk.total / (1024 ** 3), 2),
            "free_gb": round(disk.free / (1024 ** 3), 2),
            "used_pct": round((disk.used / disk.total) * 100, 1) if disk.total else 0.0,
        },
        "linkplay_status": _check_linkplay_status(),
        "backups": backups[:15],
        "bot_db_exists": bot_db.is_file(),
    }
