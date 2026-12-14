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
from core.password_hash import hash_password as hash_user_password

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


def _format_ts(raw_ts, ms: bool = True) -> str:
    if raw_ts is None:
        return "—"
    try:
        ts = int(raw_ts)
    except (TypeError, ValueError):
        return "—"
    if ts <= 0:
        return "—"
    if ms and ts > 10**11:
        ts //= 1000
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    except (OSError, ValueError):
        return "—"


def parse_ban_status(password: Optional[str], ban_flag: Optional[str]) -> dict:
    permanent = password == ""
    temp_active = False
    temp_expire_ts = 0
    temp_days = 0
    if isinstance(ban_flag, str) and ":" in ban_flag:
        parts = ban_flag.split(":", 1)
        try:
            temp_days = int(parts[0])
            temp_expire_ts = int(parts[1])
            now_ms = int(time.time() * 1000)
            if temp_expire_ts > now_ms:
                temp_active = True
        except (TypeError, ValueError):
            pass
    return {
        "is_banned": permanent or temp_active,
        "permanent": permanent,
        "temp_active": temp_active,
        "temp_expire_ts": temp_expire_ts,
        "temp_expire_str": _format_ts(temp_expire_ts, ms=True) if temp_active else "",
        "temp_days": temp_days,
    }


def unban_user(c, user_id: int, new_password: Optional[str] = None) -> str:
    uid = int(user_id)
    row = c.execute("SELECT password, ban_flag FROM user WHERE user_id = ?", (uid,)).fetchone()
    if not row:
        raise ValueError("玩家不存在")
    status = parse_ban_status(row[0], row[1])
    if status["permanent"] and not new_password:
        raise ValueError("该玩家为清空密码的永久封禁，解除需填写新密码。")
    if new_password:
        c.execute(
            "UPDATE user SET password = ?, ban_flag = NULL WHERE user_id = ?",
            (hash_user_password(new_password), uid),
        )
        kick_user_sessions(c, uid)
        return "已重置密码并解除封禁。"
    c.execute("UPDATE user SET ban_flag = NULL WHERE user_id = ?", (uid,))
    return "已清除临时封禁标记。"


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
    if item_type != "fragment":
        exists = c.execute(
            "SELECT 1 FROM item WHERE item_id = ? AND type = ?",
            (clean_id, item_type),
        ).fetchone()
        if not exists:
            raise ValueError("物品编号不存在。")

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

        new_lvl = max(1, min(default_max, int(level))) if level is not None else min(cur_lvl, default_max)
        new_exp = float(Constant.LEVEL_STEPS.get(new_lvl, cur_exp)) if level is not None else cur_exp
        if default_uncap == 0:
            new_uncap = 0
        else:
            new_uncap = int(is_uncapped) if is_uncapped is not None else cur_uncap
            if new_lvl > 20 and new_uncap == 0 and is_uncapped is None:
                new_uncap = 1
        new_ov = cur_ov if new_uncap else 0

        c.execute(
            f"INSERT OR REPLACE INTO {tbl}(user_id, character_id, level, exp, is_uncapped, is_uncapped_override, skill_flag) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (uid, cid, new_lvl, new_exp, new_uncap, new_ov, cur_flag),
        )

    equipped = c.execute("SELECT character_id FROM user WHERE user_id = ?", (uid,)).fetchone()
    if equipped and int(equipped[0] or -1) == cid:
        if default_uncap == 0 or (is_uncapped == 0):
            c.execute(
                "UPDATE user SET is_char_uncapped = 0, is_char_uncapped_override = 0 WHERE user_id = ?",
                (uid,),
            )
        elif is_uncapped == 1 or (level is not None and int(level) > 20 and default_uncap):
            c.execute("UPDATE user SET is_char_uncapped = 1 WHERE user_id = ?", (uid,))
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


def _check_linkplay_status() -> tuple[str, int]:
    host = str(getattr(Config, "LINKPLAY_HOST", "") or "").strip()
    port = int(getattr(Config, "LINKPLAY_TCP_PORT", 0) or 0)
    if not host or port <= 0:
        return "disabled", 0
    try:
        from core.linkplay import RemoteMultiPlayer
        data = RemoteMultiPlayer().get_rooms(offset=0, limit=50)
        rooms = data.get("rooms", []) if isinstance(data, dict) else []
        return "online", len(rooms)
    except Exception:
        return "offline", 0


def _collect_safe_runtime_config() -> list[tuple[str, str]]:
    keys = (
        "ALLOW_APPVERSION",
        "CLIENT_7_3_ENABLED",
        "CHARACTER_FULL_UNLOCK",
        "SAVE_FULL_UNLOCK",
        "WORLD_SONG_FULL_UNLOCK",
        "WORLD_SCENERY_FULL_UNLOCK",
        "DYNAMIC_PACKS_ENABLED",
        "DYNAMIC_PACKS_FULL_CATALOG",
        "LOGIN_DEVICE_NUMBER_LIMIT",
        "DOWNLOAD_TIMES_LIMIT",
        "IS_APRILFOOLS",
        "BUNDLE_DOWNLOAD_LINK_PREFIX_APP_OVERRIDES",
        "DOWNLOAD_LINK_PREFIX_7_3_1",
        "LINKPLAY_DISPLAY_HOST",
    )
    items = []
    for k in keys:
        if hasattr(Config, k):
            items.append((k, repr(getattr(Config, k))))
    return items


def collect_system_status(c) -> dict:
    tables = _existing_tables(c)
    user_count = int(c.execute("SELECT COUNT(*) FROM user").fetchone()[0]) if "user" in tables else 0
    banned_count = 0
    if "user" in tables:
        for pwd, bflag in c.execute("SELECT password, ban_flag FROM user").fetchall():
            if parse_ban_status(pwd, bflag)["is_banned"]:
                banned_count += 1
    score_count = int(c.execute("SELECT COUNT(*) FROM best_score").fetchone()[0]) if "best_score" in tables else 0
    recent_count = int(c.execute("SELECT COUNT(*) FROM recent30").fetchone()[0]) if "recent30" in tables else 0
    chart_count = int(c.execute("SELECT COUNT(*) FROM chart").fetchone()[0]) if "chart" in tables else 0
    char_count = int(c.execute("SELECT COUNT(*) FROM character").fetchone()[0]) if "character" in tables else 0
    session_count = int(c.execute("SELECT COUNT(*) FROM login").fetchone()[0]) if "login" in tables else 0

    sessions = []
    if "login" in tables and "user" in tables:
        srows = c.execute(
            "SELECT l.user_id, u.name, u.user_code, l.login_ip, l.login_device, l.login_time "
            "FROM login l LEFT JOIN user u ON u.user_id = l.user_id "
            "ORDER BY l.login_time DESC LIMIT 50"
        ).fetchall()
        for r in srows:
            sessions.append({
                "user_id": r[0],
                "name": r[1] or f"#{r[0]}",
                "user_code": r[2] or "",
                "login_ip": r[3] or "—",
                "login_device": r[4] or "—",
                "login_time": _format_ts(r[5], ms=True),
            })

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

    linkplay_status, linkplay_rooms = _check_linkplay_status()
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
        "linkplay_status": linkplay_status,
        "linkplay_rooms": linkplay_rooms,
        "sessions": sessions,
        "runtime_config": _collect_safe_runtime_config(),
        "backups": backups[:15],
        "bot_db_exists": bot_db.is_file(),
    }


def get_player_detail(c, user_id: int) -> Optional[dict]:
    uid = int(user_id)
    row = c.execute("SELECT * FROM user WHERE user_id = ?", (uid,)).fetchone()
    if not row:
        return None
    cols = {r[1]: idx for idx, r in enumerate(c.execute("PRAGMA table_info(user)").fetchall())}

    def col(name, default=None):
        idx = cols.get(name)
        return row[idx] if idx is not None else default

    tables = _existing_tables(c)
    ban_info = parse_ban_status(col("password"), col("ban_flag"))
    hide_global_rank = False
    if "user_kvdata" in tables:
        kv = c.execute(
            "SELECT value FROM user_kvdata WHERE user_id = ? AND class = 'user' AND key = 'hide_global_rank' LIMIT 1",
            (uid,),
        ).fetchone()
        if kv and str(kv[0]).strip().lower() in ("1", "true", "yes"):
            hide_global_rank = True

    sessions = []
    if "login" in tables:
        for r in c.execute(
            "SELECT login_ip, login_device, login_time FROM login WHERE user_id = ? ORDER BY login_time DESC",
            (uid,),
        ).fetchall():
            sessions.append({"ip": r[0] or "—", "device": r[1] or "—", "time": _format_ts(r[2], ms=True)})

    friends = []
    if "friend" in tables:
        frows = c.execute(
            "SELECT f.user_id_other, u.name, u.user_code, u.rating_ptt, "
            "EXISTS(SELECT 1 FROM friend f2 WHERE f2.user_id_me = f.user_id_other AND f2.user_id_other = f.user_id_me) AS is_mutual "
            "FROM friend f LEFT JOIN user u ON u.user_id = f.user_id_other WHERE f.user_id_me = ? ORDER BY f.user_id_other",
            (uid,),
        ).fetchall()
        for r in frows:
            friends.append({
                "user_id": r[0],
                "name": r[1] or f"#{r[0]}",
                "user_code": r[2] or "",
                "rating_ptt": r[3],
                "is_mutual": bool(r[4]),
            })

    presents = []
    if "user_present" in tables and "present" in tables:
        for r in c.execute(
            "SELECT up.present_id, p.description, p.expire_ts FROM user_present up "
            "LEFT JOIN present p ON p.present_id = up.present_id WHERE up.user_id = ? ORDER BY up.present_id",
            (uid,),
        ).fetchall():
            presents.append({
                "present_id": r[0],
                "description": r[1] or "",
                "expire": _format_ts(r[2], ms=True),
            })

    worlds = []
    if "user_world" in tables:
        for r in c.execute(
            "SELECT map_id, curr_position, curr_capture, is_locked FROM user_world WHERE user_id = ? ORDER BY map_id",
            (uid,),
        ).fetchall():
            worlds.append({
                "map_id": r[0],
                "curr_position": r[1] or 0,
                "curr_capture": round(float(r[2] or 0), 2),
                "is_locked": bool(r[3]),
            })

    courses = []
    if "user_course" in tables:
        for r in c.execute(
            "SELECT course_id, high_score, best_clear_type FROM user_course WHERE user_id = ? ORDER BY course_id",
            (uid,),
        ).fetchall():
            courses.append({"course_id": r[0], "high_score": r[1] or 0, "clear_type": r[2] or 0})

    mission_stats = {"cleared": 0, "claimed": 0, "total": 0}
    if "user_mission" in tables:
        for st, cnt in c.execute(
            "SELECT status, COUNT(*) FROM user_mission WHERE user_id = ? GROUP BY status",
            (uid,),
        ).fetchall():
            mission_stats["total"] += int(cnt)
            if st == 2:
                mission_stats["cleared"] = int(cnt)
            elif st == 4:
                mission_stats["claimed"] = int(cnt)

    save_info = None
    if "user_save" in tables:
        sr = c.execute(
            "SELECT createdAt, installid_data, devicemodelname_data FROM user_save WHERE user_id = ?",
            (uid,),
        ).fetchone()
        if sr:
            save_info = {
                "created_at": _format_ts(sr[0], ms=True),
                "device_id": sr[1] or "—",
                "device_name": sr[2] or "—",
            }

    items = []
    if "user_item" in tables:
        for r in c.execute(
            "SELECT type, item_id, amount FROM user_item WHERE user_id = ? ORDER BY type, item_id",
            (uid,),
        ).fetchall():
            items.append({"type": r[0], "item_id": r[1], "amount": r[2]})

    chars = []
    char_tbl = "user_char_full" if Config.CHARACTER_FULL_UNLOCK and "user_char_full" in tables else "user_char"
    if char_tbl in tables and "character" in tables:
        for r in c.execute(
            f"SELECT uc.character_id, ch.name, uc.level, uc.is_uncapped, uc.is_uncapped_override "
            f"FROM {char_tbl} uc LEFT JOIN character ch ON ch.character_id = uc.character_id "
            "WHERE uc.user_id = ? ORDER BY uc.character_id",
            (uid,),
        ).fetchall():
            chars.append({
                "character_id": r[0],
                "name": r[1] or f"#{r[0]}",
                "level": r[2],
                "is_uncapped": bool(r[3]),
                "is_uncapped_override": bool(r[4]),
            })

    world_lock_ts = int(col("world_mode_locked_end_ts", 0) or 0)
    now_ms = int(time.time() * 1000)
    return {
        "user_id": uid,
        "name": col("name"),
        "user_code": col("user_code"),
        "rating_ptt": col("rating_ptt"),
        "ticket": col("ticket"),
        "character_id": col("character_id"),
        "stamina": compute_current_stamina(col("max_stamina_ts", 0), col("stamina", 12)),
        "join_date": _format_ts(col("join_date"), ms=True),
        "time_played": _format_ts(col("time_played"), ms=True),
        "is_hide_rating": bool(col("is_hide_rating", 0)),
        "is_profile_public": bool(col("is_profile_public", 1)) if col("is_profile_public", 1) is not None else True,
        "hide_global_rank": hide_global_rank,
        "ban_info": ban_info,
        "world_locked": world_lock_ts > now_ms,
        "world_locked_until": _format_ts(world_lock_ts, ms=True) if world_lock_ts > now_ms else "",
        "beyond_boost_gauge": col("beyond_boost_gauge", 0),
        "save_info": save_info,
        "sessions": sessions,
        "friends": friends,
        "presents": presents,
        "worlds": worlds,
        "courses": courses,
        "mission_stats": mission_stats,
        "items": items,
        "chars": chars,
    }


def add_friend_pair(c, user_id: int, target_user_id: int, mutual: bool = False) -> None:
    uid = int(user_id)
    tid = int(target_user_id)
    if uid == tid:
        raise ValueError("不能将自己添加为好友。")
    if not c.execute("SELECT 1 FROM user WHERE user_id = ?", (tid,)).fetchone():
        raise ValueError("目标玩家不存在。")
    c.execute("INSERT OR IGNORE INTO friend(user_id_me, user_id_other) VALUES (?, ?)", (uid, tid))
    if mutual:
        c.execute("INSERT OR IGNORE INTO friend(user_id_me, user_id_other) VALUES (?, ?)", (tid, uid))


def remove_friend_link(c, user_id: int, target_user_id: int, mutual: bool = False) -> None:
    uid = int(user_id)
    tid = int(target_user_id)
    c.execute("DELETE FROM friend WHERE user_id_me = ? AND user_id_other = ?", (uid, tid))
    if mutual:
        c.execute("DELETE FROM friend WHERE user_id_me = ? AND user_id_other = ?", (tid, uid))


def revoke_user_present(c, user_id: int, present_id: str) -> bool:
    cur = c.execute(
        "DELETE FROM user_present WHERE user_id = ? AND present_id = ?",
        (int(user_id), str(present_id).strip()),
    )
    return int(cur.rowcount or 0) > 0


def clear_world_lock(c, user_id: int) -> None:
    cols = {r[1] for r in c.execute("PRAGMA table_info(user)").fetchall()}
    if "world_mode_locked_end_ts" in cols:
        c.execute("UPDATE user SET world_mode_locked_end_ts = 0 WHERE user_id = ?", (int(user_id),))


def query_play_log(c_main, limit: int = 50, offset: int = 0, user_id: Optional[int] = None, song_id: str = "") -> tuple[list[dict], bool]:
    log_db = Path(Constant.SQLITE_LOG_DATABASE_PATH).resolve()
    if not log_db.is_file():
        return [], False
    names = {r[0]: r[1] for r in c_main.execute("SELECT user_id, name FROM user").fetchall()}
    conn = sqlite3.connect(f"file:{log_db}?mode=ro", uri=True, timeout=10)
    try:
        tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_score'").fetchone()
        if not tbl:
            return [], False
        where = []
        params: list = []
        if user_id is not None:
            where.append("user_id = ?")
            params.append(int(user_id))
        if song_id:
            where.append("song_id LIKE ?")
            params.append(f"%{song_id}%")
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        rows = conn.execute(
            f"SELECT user_id, song_id, difficulty, time_played, score, shiny_perfect_count, perfect_count, "
            f"near_count, miss_count, clear_type, rating FROM user_score {clause} "
            "ORDER BY time_played DESC LIMIT ? OFFSET ?",
            (*params, limit + 1, offset),
        ).fetchall()
        has_more = len(rows) > limit
        records = []
        for r in rows[:limit]:
            records.append({
                "user_id": r[0],
                "name": names.get(r[0], f"#{r[0]}"),
                "song_id": r[1],
                "difficulty": r[2],
                "time_played": _format_ts(r[3], ms=False),
                "score": r[4],
                "shiny_perfect_count": r[5],
                "perfect_count": r[6],
                "near_count": r[7],
                "miss_count": r[8],
                "clear_type": r[9],
                "rating": round(float(r[10] or 0), 3),
            })
        return records, has_more
    finally:
        conn.close()


def query_rating_history(user_id: int, limit: int = 30) -> list[dict]:
    log_db = Path(Constant.SQLITE_LOG_DATABASE_PATH).resolve()
    if not log_db.is_file():
        return []
    conn = sqlite3.connect(f"file:{log_db}?mode=ro", uri=True, timeout=10)
    try:
        tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_rating'").fetchone()
        if not tbl:
            return []
        rows = conn.execute(
            "SELECT time, rating_ptt FROM user_rating WHERE user_id = ? ORDER BY time DESC LIMIT ?",
            (int(user_id), int(limit)),
        ).fetchall()
        return [
            {"date": _format_ts(r[0], ms=False)[:10], "rating_ptt": r[1]}
            for r in rows
        ]
    finally:
        conn.close()


def edit_song(c, song_id: str, name_en: Optional[str], ratings: dict[str, int]) -> bool:
    row = c.execute("SELECT name FROM chart WHERE song_id = ?", (song_id,)).fetchone()
    if not row:
        return False
    updates = {}
    if name_en:
        updates["name"] = name_en[:200]
    for col_name in ("rating_pst", "rating_prs", "rating_ftr", "rating_byn", "rating_etr"):
        if col_name in ratings and ratings[col_name] is not None:
            updates[col_name] = int(ratings[col_name])
    if not updates:
        return True
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    c.execute(f"UPDATE chart SET {set_clause} WHERE song_id = ?", (*updates.values(), song_id))
    return True
