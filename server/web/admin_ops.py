from __future__ import annotations

import gzip
import hashlib
import hmac
import math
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

from core.account_provisioning import USERNAME_PATTERN
from core.config_manager import Config
from core.constant import Constant
from core.mission import MISSION_DICT
from core.password_hash import hash_password as hash_user_password
from core.ptt_v7 import best_potential, stored_potential
from core.score import Score
from core.user import User, UserOnline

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
    try:
        from core.user import UserAuth

        UserAuth.invalidate_user_tokens(int(user_id))
    except ImportError:
        pass
    try:
        from portal.auth import revoke_user_sessions

        revoke_user_sessions(int(user_id))
    except ImportError:
        pass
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
    is_uncapped_override: Optional[int] = None,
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

    final_uncap = default_uncap
    active_tbl = "user_char_full" if getattr(Config, "CHARACTER_FULL_UNLOCK", False) and "user_char_full" in tables else "user_char"
    final_uncap = default_uncap
    final_ov = 0
    for tbl in ("user_char", "user_char_full"):
        if tbl not in tables:
            continue
        existing = c.execute(
            f"SELECT level, exp, is_uncapped, is_uncapped_override, skill_flag FROM {tbl} "
            "WHERE user_id = ? AND character_id = ?",
            (uid, cid),
        ).fetchone()
        cur_lvl = int(existing[0] or default_max) if existing else default_max
        cur_exp = float(existing[1] or 0) if existing else float(Constant.LEVEL_STEPS.get(cur_lvl, 0))
        cur_uncap = int(existing[2] or 0) if existing else default_uncap
        cur_ov = int(existing[3] or 0) if existing else 0
        cur_flag = int(existing[4] or 0) if existing else 0

        new_lvl = max(1, min(default_max, int(level))) if level is not None else min(cur_lvl, default_max)
        new_exp = float(Constant.LEVEL_STEPS.get(new_lvl, cur_exp)) if level is not None else cur_exp
        if default_uncap == 0:
            new_uncap = 0
        else:
            new_uncap = int(is_uncapped) if is_uncapped is not None else cur_uncap
            if new_lvl > 20 and new_uncap == 0 and is_uncapped is None:
                new_uncap = 1
        req_ov = int(is_uncapped_override) if is_uncapped_override is not None else cur_ov
        new_ov = (1 if req_ov else 0) if new_uncap else 0
        if tbl == active_tbl:
            final_uncap = new_uncap
            final_ov = new_ov

        c.execute(
            f"INSERT OR REPLACE INTO {tbl}(user_id, character_id, level, exp, is_uncapped, is_uncapped_override, skill_flag) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (uid, cid, new_lvl, new_exp, new_uncap, new_ov, cur_flag),
        )

    equipped = c.execute("SELECT character_id FROM user WHERE user_id = ?", (uid,)).fetchone()
    if equipped and equipped[0] is not None and int(equipped[0]) == cid:
        c.execute(
            "UPDATE user SET is_char_uncapped = ?, is_char_uncapped_override = ? WHERE user_id = ?",
            (final_uncap, final_ov, uid),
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
        "ENABLE_PLAYER_PORTAL",
        "PORTAL_RENDER_CACHE_DIR",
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
        "maintenance": _get_maintenance_state(c),
    }


def _get_maintenance_state(c) -> dict:
    from core import maintenance

    return maintenance.get_state(c)


def list_banned_users(c) -> list[dict]:
    if "user" not in _existing_tables(c):
        return []
    now_ms = int(time.time() * 1000)
    rows = c.execute(
        "SELECT user_id, name, user_code, rating_ptt, password, ban_flag FROM user ORDER BY user_id DESC"
    ).fetchall()
    out: list[dict] = []
    for uid, name, ucode, ptt, pwd, bflag in rows:
        info = parse_ban_status(pwd, bflag)
        if not info["permanent"] and not info["temp_active"]:
            continue
        rem_str = ""
        if info["temp_active"] and info["temp_expire_ts"]:
            rem_sec = max(0, (info["temp_expire_ts"] - now_ms) // 1000)
            hrs, rem_m = divmod(rem_sec // 60, 60)
            rem_str = f"{hrs}h {rem_m}m"
        out.append({
            "user_id": int(uid),
            "name": name or "",
            "user_code": ucode or "",
            "rating_ptt": int(ptt or 0),
            "permanent": info["permanent"],
            "temp_active": info["temp_active"],
            "expire_str": info["temp_expire_str"] or "永久",
            "remaining_str": rem_str or "永久",
        })
    return out


def temp_ban_user(c, user_id: int, duration_hours: float) -> str:
    hrs = float(duration_hours)
    if not math.isfinite(hrs) or hrs < 0.1 or hrs > 8760:
        raise ValueError("封禁时长需在 0.1 至 8760 小时之间。")
    expire_ms = int(time.time() * 1000 + hrs * 3600 * 1000)
    c.execute(
        "UPDATE user SET ban_flag = ? WHERE user_id = ?",
        (f"1:{expire_ms}", int(user_id)),
    )
    kick_user_sessions(c, int(user_id))
    return _format_ts(expire_ms, ms=True)


def list_active_sessions(c, q: str = "", limit: int = 200) -> dict:
    tables = _existing_tables(c)
    needle = (q or "").strip().lower()
    game_sessions: list[dict] = []
    if "login" in tables and "user" in tables:
        rows = c.execute(
            """
            SELECT l.access_token, l.user_id, u.name, u.user_code, l.login_ip, l.login_device, l.login_time
            FROM login l
            JOIN user u ON u.user_id = l.user_id
            ORDER BY l.login_time DESC
            LIMIT ?
            """,
            (max(1, min(500, int(limit))),),
        ).fetchall()
        for tok, uid, name, ucode, ip, dev, ts in rows:
            tok_id = hashlib.sha256(str(tok).encode("utf-8")).hexdigest()[:16]
            item = {
                "token_id": tok_id,
                "user_id": int(uid),
                "name": name or "",
                "user_code": ucode or "",
                "ip": ip or "—",
                "device": dev or "—",
                "login_time": _format_ts(ts, ms=True),
            }
            if needle:
                hay = f"{item['name']} {item['user_code']} {item['ip']} {item['device']}".lower()
                if needle not in hay:
                    continue
            game_sessions.append(item)

    portal_sessions: list[dict] = []
    try:
        from portal.auth import list_sessions as list_portal_sessions
    except ImportError:
        list_portal_sessions = None
    if list_portal_sessions is not None:
        # PortalSession is a dataclass: attribute access, not dict access. Only an
        # absent portal module may be tolerated here - anything else must surface.
        raw_portal = list_portal_sessions()
        uids = list({int(s.user_id) for s in raw_portal})
        uname_map: dict[int, tuple[str, str]] = {}
        if uids and "user" in tables:
            ph = ",".join(["?"] * len(uids))
            for uid, name, ucode in c.execute(
                f"SELECT user_id, name, user_code FROM user WHERE user_id IN ({ph})",
                tuple(uids),
            ).fetchall():
                uname_map[int(uid)] = (name or "", ucode or "")
        for s in raw_portal:
            uid = int(s.user_id)
            uname, ucode = uname_map.get(uid, (f"#{uid}", ""))
            item = {
                "sid": s.sid,
                "user_id": uid,
                "name": uname,
                "user_code": ucode,
                "ip": s.ip or "—",
                "user_agent": (s.user_agent or "—")[:64],
                "created_at": _format_ts(s.created_at, ms=False),
                "expires_at": _format_ts(s.expires_at, ms=False),
            }
            if needle:
                hay = f"{item['name']} {item['user_code']} {item['ip']} {item['user_agent']}".lower()
                if needle not in hay:
                    continue
            portal_sessions.append(item)
    return {"game_sessions": game_sessions, "portal_sessions": portal_sessions}


def kick_single_game_session(c, user_id: int, token_id: str) -> bool:
    uid = int(user_id)
    target_id = (token_id or "").strip().lower()
    if not target_id or "login" not in _existing_tables(c):
        return False
    rows = c.execute(
        "SELECT access_token FROM login WHERE user_id = ?",
        (uid,),
    ).fetchall()
    removed = False
    for (tok,) in rows:
        digest = hashlib.sha256(str(tok).encode("utf-8")).hexdigest()[:16]
        if hmac.compare_digest(digest, target_id):
            c.execute(
                "DELETE FROM login WHERE user_id = ? AND access_token = ?",
                (uid, tok),
            )
            removed = True
    if removed:
        try:
            from core.user import UserAuth

            UserAuth.invalidate_user_tokens(uid)
        except ImportError:
            pass
    return removed


def broadcast_present(
    c,
    description: str,
    item_type: str,
    item_id: str,
    amount: int,
    expire_days: int = 30,
    include_banned: bool = False,
) -> tuple[str, int]:
    desc = (description or "").strip()[:120]
    itype = (item_type or "").strip()
    iid = (item_id or "").strip()
    amt = int(amount)
    days = int(expire_days)
    if not desc:
        raise ValueError("礼物描述不能为空。")
    if itype not in ("fragment", "memory", "core", "pack", "single", "world_song", "character"):
        raise ValueError("不支持的礼物道具类型。")
    if not iid:
        raise ValueError("请填写道具 ID。")
    if amt <= 0 or amt > 1000000:
        raise ValueError("数量需在 1 至 1,000,000 之间。")
    if days < 1 or days > 3650:
        raise ValueError("有效天数需在 1 至 3650 天之间。")

    present_id = f"bc_{int(time.time() * 1000)}_{secrets.token_hex(3)}"
    expire_ts = int(time.time() * 1000) + days * 86400 * 1000
    c.execute(
        "INSERT INTO present (present_id, expire_ts, description) VALUES (?, ?, ?)",
        (present_id, expire_ts, desc),
    )
    c.execute(
        "INSERT OR IGNORE INTO item (item_id, type, is_available) VALUES (?, ?, 1)",
        (iid, itype),
    )
    c.execute(
        "INSERT INTO present_item (present_id, item_id, type, amount) VALUES (?, ?, ?, ?)",
        (present_id, iid, itype, amt),
    )
    if include_banned:
        uids = [int(r[0]) for r in c.execute("SELECT user_id FROM user").fetchall()]
    else:
        uids = [
            int(r[0])
            for r in c.execute("SELECT user_id FROM user WHERE COALESCE(password, '') != ''").fetchall()
        ]
    if uids:
        c.executemany(
            "INSERT OR IGNORE INTO user_present (user_id, present_id) VALUES (?, ?)",
            [(uid, present_id) for uid in uids],
        )
    return present_id, len(uids)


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
            "SELECT value FROM user_kvdata WHERE user_id = ? AND class = 'setting' AND key = 'hide_global_rank' LIMIT 1",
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
            f"SELECT uc.character_id, ch.name, uc.level, uc.is_uncapped, uc.is_uncapped_override, "
            "COALESCE(ch.max_level, 20), COALESCE(ch.is_uncapped, 0) "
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
                "max_level": int(r[5] or 20),
                "can_uncap": bool(r[6]),
            })

    scores = []
    if "best_score" in tables:
        has_chart = "chart" in tables
        chart_join = "LEFT JOIN chart ch ON ch.song_id = b.song_id" if has_chart else ""
        title_col = "COALESCE(ch.name, b.song_id)" if has_chart else "b.song_id"
        for r in c.execute(
            f"SELECT b.song_id, {title_col}, b.difficulty, b.score, b.shiny_perfect_count, "
            "b.perfect_count, b.near_count, b.miss_count, b.health, b.modifier, b.time_played, "
            "b.best_clear_type, b.clear_type, b.rating "
            f"FROM best_score b {chart_join} WHERE b.user_id = ? ORDER BY b.rating DESC, b.score DESC",
            (uid,),
        ).fetchall():
            scores.append({
                "song_id": r[0],
                "song_name": r[1],
                "difficulty": int(r[2] or 0),
                "score": int(r[3] or 0),
                "shiny_perfect_count": int(r[4] or 0),
                "perfect_count": int(r[5] or 0),
                "near_count": int(r[6] or 0),
                "miss_count": int(r[7] or 0),
                "health": int(r[8] or 0),
                "modifier": int(r[9] or 0),
                "time_played": _format_ts(r[10], ms=False),
                "best_clear_type": int(r[11] or 0),
                "clear_type": int(r[12] or 0),
                "rating": round(float(r[13] or 0), 4),
            })

    mission_map = {}
    if "user_mission" in tables:
        for mid, st in c.execute(
            "SELECT mission_id, status FROM user_mission WHERE user_id = ?", (uid,)
        ).fetchall():
            mission_map[mid] = int(st or 0)
    missions = [
        {"mission_id": mid, "status": mission_map.get(mid, 0)}
        for mid in MISSION_DICT
    ]

    role_id = "user"
    if "user_role" in tables:
        rrow = c.execute("SELECT role_id FROM user_role WHERE user_id = ? LIMIT 1", (uid,)).fetchone()
        if rrow and rrow[0]:
            role_id = str(rrow[0])
    all_roles = ["user"]
    if "role" in tables:
        for (rid,) in c.execute("SELECT role_id FROM role ORDER BY role_id").fetchall():
            if rid not in all_roles:
                all_roles.append(rid)

    all_chars = (
        c.execute("SELECT character_id, name, COALESCE(max_level, 20), COALESCE(is_uncapped, 0) FROM character ORDER BY character_id").fetchall()
        if "character" in tables else []
    )
    all_items = (
        c.execute("SELECT item_id, type FROM item ORDER BY type, item_id").fetchall()
        if "item" in tables else []
    )
    all_presents = (
        c.execute("SELECT present_id, COALESCE(description, '') FROM present ORDER BY expire_ts DESC").fetchall()
        if "present" in tables else []
    )
    all_courses = (
        c.execute("SELECT course_id, COALESCE(course_name, course_id) FROM course ORDER BY course_id").fetchall()
        if "course" in tables else []
    )
    all_charts = (
        c.execute("SELECT song_id, COALESCE(name, song_id) FROM chart ORDER BY song_id").fetchall()
        if "chart" in tables else []
    )

    world_lock_ts = int(col("world_mode_locked_end_ts", 0) or 0)
    fragstam_ts = int(col("next_fragstam_ts", 0) or 0)
    now_ms = int(time.time() * 1000)
    return {
        "user_id": uid,
        "name": col("name"),
        "user_code": col("user_code"),
        "email": col("email", "") or "",
        "rating_ptt": col("rating_ptt"),
        "ticket": col("ticket", 0) or 0,
        "character_id": col("character_id", 0) or 0,
        "favorite_character": col("favorite_character", -1) if col("favorite_character") is not None else -1,
        "is_skill_sealed": bool(col("is_skill_sealed", 0)),
        "is_char_uncapped": bool(col("is_char_uncapped", 0)),
        "is_char_uncapped_override": bool(col("is_char_uncapped_override", 0)),
        "stamina": compute_current_stamina(col("max_stamina_ts", 0), col("stamina", 12)),
        "join_date": _format_ts(col("join_date"), ms=True),
        "time_played": _format_ts(col("time_played"), ms=True),
        "is_hide_rating": bool(col("is_hide_rating", 0)),
        "is_profile_public": bool(col("is_profile_public", 1)) if col("is_profile_public", 1) is not None else True,
        "max_stamina_notification_enabled": bool(col("max_stamina_notification_enabled", 0)),
        "mp_notification_enabled": bool(col("mp_notification_enabled", 1)) if col("mp_notification_enabled", 1) is not None else True,
        "hide_global_rank": hide_global_rank,
        "ban_info": ban_info,
        "world_locked": world_lock_ts > now_ms,
        "world_locked_until": _format_ts(world_lock_ts, ms=True) if world_lock_ts > now_ms else "",
        "fragstam_cooldown_active": fragstam_ts > now_ms,
        "fragstam_cooldown_until": _format_ts(fragstam_ts, ms=True) if fragstam_ts > now_ms else "",
        "current_map": col("current_map", "") or "",
        "prog_boost": int(col("prog_boost", 0) or 0),
        "beyond_boost_gauge": round(float(col("beyond_boost_gauge", 0) or 0), 2),
        "kanae_stored_prog": round(float(col("kanae_stored_prog", 0) or 0), 2),
        "insight_state": int(col("insight_state", 4) if col("insight_state") is not None else 4),
        "custom_banner": col("custom_banner", "") or "",
        "world_rank_score": round(float(col("world_rank_score", 0) or 0), 2),
        "showcase_characters": col("showcase_characters", "[-1,-1,-1]") or "[-1,-1,-1]",
        "role_id": role_id,
        "all_roles": all_roles,
        "save_info": save_info,
        "sessions": sessions,
        "friends": friends,
        "presents": presents,
        "worlds": worlds,
        "courses": courses,
        "mission_stats": mission_stats,
        "missions": missions,
        "scores": scores,
        "items": items,
        "chars": chars,
        "all_chars": all_chars,
        "all_items": all_items,
        "all_presents": all_presents,
        "all_courses": all_courses,
        "all_charts": all_charts,
    }


def update_player_profile(c, user_id: int, data: dict) -> None:
    uid = int(user_id)
    if not c.execute("SELECT 1 FROM user WHERE user_id = ?", (uid,)).fetchone():
        raise ValueError("玩家不存在")

    cols = {r[1] for r in c.execute("PRAGMA table_info(user)").fetchall()}
    tables = _existing_tables(c)
    updates: dict = {}

    new_name = (data.get("name") or "").strip()
    if new_name:
        if not USERNAME_PATTERN.fullmatch(new_name):
            raise ValueError("用户名限 3 至 16 位英文字母或数字。")
        if c.execute("SELECT 1 FROM user WHERE name = ? AND user_id != ?", (new_name, uid)).fetchone():
            raise ValueError("用户名已存在。")
        updates["name"] = new_name

    new_code = (data.get("user_code") or "").strip()
    if new_code:
        if not (len(new_code) == 9 and new_code.isdigit()):
            raise ValueError("好友码必须为 9 位数字。")
        if c.execute("SELECT 1 FROM user WHERE user_code = ? AND user_id != ?", (new_code, uid)).fetchone():
            raise ValueError("好友码已存在。")
        updates["user_code"] = new_code

    if "email" in data and "email" in cols:
        updates["email"] = str(data.get("email") or "").strip()[:128]

    raw_ptt = (data.get("rating_ptt") or "").strip()
    if raw_ptt != "":
        try:
            ptt_val = float(raw_ptt)
        except ValueError:
            raise ValueError("Potential 格式无效。")
        if not math.isfinite(ptt_val) or not (0 <= ptt_val <= 20):
            raise ValueError("Potential 需在 0 至 20 之间。")
        updates["rating_ptt"] = stored_potential(ptt_val)

    raw_ticket = (data.get("ticket") or "").strip()
    if raw_ticket != "":
        try:
            ticket_val = int(raw_ticket)
        except ValueError:
            raise ValueError("Memories 余额必须为整数。")
        if ticket_val < 0:
            raise ValueError("Memories 余额不能为负数。")
        updates["ticket"] = ticket_val

    raw_char = (data.get("character_id") or "").strip()
    if raw_char != "":
        try:
            cid = int(raw_char)
        except ValueError:
            raise ValueError("搭档编号必须为整数。")
        if not c.execute("SELECT 1 FROM character WHERE character_id = ?", (cid,)).fetchone():
            raise ValueError("搭档编号不存在。")
        updates["character_id"] = cid
        char_tbl = "user_char_full" if Config.CHARACTER_FULL_UNLOCK and "user_char_full" in tables else "user_char"
        if char_tbl in tables:
            crow = c.execute(
                f"SELECT is_uncapped, is_uncapped_override FROM {char_tbl} WHERE user_id = ? AND character_id = ?",
                (uid, cid),
            ).fetchone()
            if crow:
                if "is_char_uncapped" in cols:
                    updates["is_char_uncapped"] = int(crow[0] or 0)
                if "is_char_uncapped_override" in cols:
                    updates["is_char_uncapped_override"] = int(crow[1] or 0)

    raw_fav = (data.get("favorite_character") or "").strip()
    if raw_fav != "" and "favorite_character" in cols:
        try:
            fav = int(raw_fav)
        except ValueError:
            raise ValueError("展示搭档编号必须为整数。")
        if fav < -1:
            raise ValueError("展示搭档编号无效。")
        updates["favorite_character"] = fav

    for bool_col in (
        "is_skill_sealed",
        "is_hide_rating",
        "is_profile_public",
        "max_stamina_notification_enabled",
        "mp_notification_enabled",
    ):
        if bool_col in data and bool_col in cols:
            updates[bool_col] = 1 if str(data[bool_col]).strip() in ("1", "true", "on") else 0

    if "current_map" in data and "current_map" in cols:
        updates["current_map"] = str(data.get("current_map") or "").strip()[:128]

    if "custom_banner" in data and "custom_banner" in cols:
        updates["custom_banner"] = str(data.get("custom_banner") or "").strip()[:128]

    raw_pb = (data.get("prog_boost") or "").strip()
    if raw_pb != "" and "prog_boost" in cols:
        try:
            pb = int(raw_pb)
        except ValueError:
            raise ValueError("源韵强化值无效。")
        if pb not in (0, 300):
            raise ValueError("源韵强化仅支持 0 或 300。")
        updates["prog_boost"] = pb

    raw_bbg = (data.get("beyond_boost_gauge") or "").strip()
    if raw_bbg != "" and "beyond_boost_gauge" in cols:
        try:
            bbg = float(raw_bbg)
        except ValueError:
            raise ValueError("Beyond Boost 格式无效。")
        if not math.isfinite(bbg) or not (0 <= bbg <= 200):
            raise ValueError("Beyond Boost 需在 0 至 200 之间。")
        updates["beyond_boost_gauge"] = bbg

    raw_kanae = (data.get("kanae_stored_prog") or "").strip()
    if raw_kanae != "" and "kanae_stored_prog" in cols:
        try:
            kv = float(raw_kanae)
        except ValueError:
            raise ValueError("群愿存储进度格式无效。")
        if not math.isfinite(kv) or kv < 0:
            raise ValueError("群愿存储进度不能为负数。")
        updates["kanae_stored_prog"] = kv

    raw_insight = (data.get("insight_state") or "").strip()
    if raw_insight != "" and "insight_state" in cols:
        try:
            ins = int(raw_insight)
        except ValueError:
            raise ValueError("Insight 状态必须为整数。")
        if not (0 <= ins <= 6):
            raise ValueError("Insight 状态需在 0 至 6 之间。")
        updates["insight_state"] = ins

    if updates:
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        c.execute(f"UPDATE user SET {set_clause} WHERE user_id = ?", (*updates.values(), uid))

    raw_stam = (data.get("stamina") or "").strip()
    if raw_stam != "":
        try:
            stam_val = int(raw_stam)
        except ValueError:
            raise ValueError("体力值必须为整数。")
        if not (0 <= stam_val <= 999):
            raise ValueError("体力值需在 0 至 999 之间。")
        set_user_stamina(c, uid, stam_val)

    if "hide_global_rank" in data and "user_kvdata" in tables:
        hide_val = "1" if str(data["hide_global_rank"]).strip() in ("1", "true", "on") else "0"
        c.execute(
            "INSERT OR REPLACE INTO user_kvdata(user_id, class, key, idx, value) VALUES (?, 'setting', 'hide_global_rank', 0, ?)",
            (uid, hide_val),
        )

    raw_role = (data.get("role_id") or "").strip()
    if raw_role and "user_role" in tables:
        if raw_role == "user":
            c.execute("DELETE FROM user_role WHERE user_id = ?", (uid,))
        else:
            if "role" in tables and not c.execute("SELECT 1 FROM role WHERE role_id = ?", (raw_role,)).fetchone():
                raise ValueError("指定的 API 角色不存在。")
            c.execute("DELETE FROM user_role WHERE user_id = ?", (uid,))
            c.execute("INSERT INTO user_role(user_id, role_id) VALUES (?, ?)", (uid, raw_role))


def reset_fragstam_cooldown(c, user_id: int) -> None:
    cols = {r[1] for r in c.execute("PRAGMA table_info(user)").fetchall()}
    if "next_fragstam_ts" in cols:
        c.execute("UPDATE user SET next_fragstam_ts = 0 WHERE user_id = ?", (int(user_id),))


def recalc_player_ptt_and_rank(c, user_id: int) -> float:
    uid = int(user_id)
    new_ptt = stored_potential(best_potential(c, uid))
    c.execute("UPDATE user SET rating_ptt = ? WHERE user_id = ?", (new_ptt, uid))
    UserOnline(c, uid).update_global_rank()
    c.execute(
        "UPDATE user SET world_rank_score = 0 WHERE user_id = ? AND NOT EXISTS "
        "(SELECT 1 FROM best_score WHERE user_id = ? AND difficulty IN (2, 3, 4))",
        (uid, uid),
    )
    return new_ptt / 100


def upsert_user_score(
    c,
    user_id: int,
    song_id: str,
    difficulty: int,
    score: int,
    shiny_perfect_count: int,
    perfect_count: int,
    near_count: int,
    miss_count: int,
    clear_type: int,
    best_clear_type: Optional[int] = None,
) -> float:
    uid = int(user_id)
    sid = str(song_id).strip()
    diff = int(difficulty)
    if diff not in (0, 1, 2, 3, 4):
        raise ValueError("无效的谱面难度。")
    if score < 0 or shiny_perfect_count < 0 or perfect_count < 0 or near_count < 0 or miss_count < 0:
        raise ValueError("分数与判定数不能为负数。")
    if clear_type not in (0, 1, 2, 3, 4, 5):
        raise ValueError("无效的通关状态。")
    best_ct = int(best_clear_type) if best_clear_type is not None else clear_type
    if best_ct not in (0, 1, 2, 3, 4, 5):
        raise ValueError("无效的最佳通关状态。")

    chart = c.execute(
        "SELECT rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr FROM chart WHERE song_id = ?",
        (sid,),
    ).fetchone()
    if not chart:
        raise ValueError("歌曲编号不存在。")
    raw_const = chart[diff]
    if raw_const is None or int(raw_const) < 0:
        defnum = -1.0
        rating = -1.0
        score_v2 = 0.0
    else:
        defnum = int(raw_const) / 10
        rating = Score.calculate_rating(defnum, int(score), best_ct)
        score_v2 = Score.calculate_score_v2(defnum, shiny_perfect_count, perfect_count, near_count, miss_count)

    existing = c.execute(
        "SELECT health, modifier FROM best_score WHERE user_id = ? AND song_id = ? AND difficulty = ?",
        (uid, sid, diff),
    ).fetchone()
    health = int(existing[0]) if existing and existing[0] is not None else 100
    modifier = int(existing[1]) if existing and existing[1] is not None else 0
    time_played = int(time.time())

    c.execute(
        "INSERT OR REPLACE INTO best_score("
        "user_id, song_id, difficulty, score, shiny_perfect_count, perfect_count, near_count, miss_count, "
        "health, modifier, time_played, best_clear_type, clear_type, rating, score_v2) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (uid, sid, diff, int(score), int(shiny_perfect_count), int(perfect_count), int(near_count), int(miss_count),
         health, modifier, time_played, best_ct, int(clear_type), rating, score_v2),
    )

    tables = _existing_tables(c)
    if "best_pass_score" in tables:
        if Score.get_song_state(best_ct) > 0:
            c.execute(
                "INSERT OR REPLACE INTO best_pass_score(user_id, song_id, difficulty, score) VALUES (?, ?, ?, ?)",
                (uid, sid, diff, int(score)),
            )
        else:
            c.execute(
                "DELETE FROM best_pass_score WHERE user_id = ? AND song_id = ? AND difficulty = ?",
                (uid, sid, diff),
            )

    if "recent30" in tables:
        r30_rows = c.execute(
            "SELECT r_index, song_id, difficulty, time_played FROM recent30 WHERE user_id = ?",
            (uid,),
        ).fetchall()
        matched = [int(r[0]) for r in r30_rows if r[1] == sid and int(r[2]) == diff]
        if matched:
            r_index = matched[0]
        else:
            used = {int(r[0]) for r in r30_rows if r[0] is not None}
            free = [idx for idx in range(30) if idx not in used]
            if free:
                r_index = free[0]
            else:
                oldest = min(
                    r30_rows,
                    key=lambda r: (int(r[3] or 0), int(r[0] or 0)),
                )
                r_index = int(oldest[0])
        c.execute(
            "INSERT OR REPLACE INTO recent30("
            "user_id, r_index, time_played, song_id, difficulty, score, shiny_perfect_count, "
            "perfect_count, near_count, miss_count, health, modifier, clear_type, rating) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uid, r_index, time_played, sid, diff, int(score), int(shiny_perfect_count),
                int(perfect_count), int(near_count), int(miss_count), health, modifier,
                int(best_ct), rating,
            ),
        )

    user_cols = {str(r[1]) for r in c.execute("PRAGMA table_info(user)").fetchall()}
    latest_updates = [
        ("song_id", sid),
        ("difficulty", diff),
        ("score", int(score)),
        ("shiny_perfect_count", int(shiny_perfect_count)),
        ("perfect_count", int(perfect_count)),
        ("near_count", int(near_count)),
        ("miss_count", int(miss_count)),
        ("health", health),
        ("modifier", modifier),
        ("time_played", time_played * 1000),
        ("clear_type", int(best_ct)),
        ("rating", rating),
    ]
    present = [(col, val) for col, val in latest_updates if col in user_cols]
    if present:
        assign_sql = ", ".join(f"{col} = ?" for col, _ in present)
        c.execute(
            f"UPDATE user SET {assign_sql} WHERE user_id = ?",
            tuple(val for _, val in present) + (uid,),
        )

    recalc_player_ptt_and_rank(c, uid)
    return rating


def delete_user_single_score(c, user_id: int, song_id: str, difficulty: int) -> bool:
    uid = int(user_id)
    sid = str(song_id).strip()
    diff = int(difficulty)
    cur = c.execute(
        "DELETE FROM best_score WHERE user_id = ? AND song_id = ? AND difficulty = ?",
        (uid, sid, diff),
    )
    c.execute(
        "DELETE FROM recent30 WHERE user_id = ? AND song_id = ? AND difficulty = ?",
        (uid, sid, diff),
    )
    recalc_player_ptt_and_rank(c, uid)
    return int(cur.rowcount or 0) > 0


def upsert_user_world(c, user_id: int, map_id: str, curr_position: int, curr_capture: float, is_locked: bool) -> None:
    mid = str(map_id).strip()
    if not mid:
        raise ValueError("地图编号不能为空。")
    if int(curr_position) < 0 or float(curr_capture) < 0:
        raise ValueError("地图步数与进度不能为负数。")
    c.execute(
        "INSERT OR REPLACE INTO user_world(user_id, map_id, curr_position, curr_capture, is_locked) VALUES (?, ?, ?, ?, ?)",
        (int(user_id), mid, int(curr_position), float(curr_capture), 1 if is_locked else 0),
    )


def delete_user_world(c, user_id: int, map_id: str) -> bool:
    cur = c.execute(
        "DELETE FROM user_world WHERE user_id = ? AND map_id = ?",
        (int(user_id), str(map_id).strip()),
    )
    return int(cur.rowcount or 0) > 0


def upsert_user_course(c, user_id: int, course_id: str, high_score: int, best_clear_type: int) -> None:
    cid = str(course_id).strip()
    if not cid:
        raise ValueError("段位编号不能为空。")
    if int(high_score) < 0 or int(best_clear_type) not in (0, 1, 2, 3, 4, 5):
        raise ValueError("段位分数或通关状态无效。")
    c.execute(
        "INSERT OR REPLACE INTO user_course(user_id, course_id, high_score, best_clear_type) VALUES (?, ?, ?, ?)",
        (int(user_id), cid, int(high_score), int(best_clear_type)),
    )


def delete_user_course(c, user_id: int, course_id: str) -> bool:
    cur = c.execute(
        "DELETE FROM user_course WHERE user_id = ? AND course_id = ?",
        (int(user_id), str(course_id).strip()),
    )
    return int(cur.rowcount or 0) > 0


def set_user_mission_status(c, user_id: int, mission_id: str, status: int) -> None:
    uid = int(user_id)
    if mission_id == "__claim_all__":
        c.executemany(
            "INSERT OR REPLACE INTO user_mission(user_id, mission_id, status) VALUES (?, ?, 4)",
            [(uid, mid) for mid in MISSION_DICT],
        )
        return
    if mission_id == "__reset_all__":
        c.execute("DELETE FROM user_mission WHERE user_id = ?", (uid,))
        return
    if mission_id not in MISSION_DICT:
        raise ValueError("任务编号不存在。")
    st = int(status)
    if st not in (0, 1, 2, 3, 4):
        raise ValueError("任务状态无效。")
    if st == 0:
        c.execute("DELETE FROM user_mission WHERE user_id = ? AND mission_id = ?", (uid, mission_id))
    else:
        c.execute(
            "INSERT OR REPLACE INTO user_mission(user_id, mission_id, status) VALUES (?, ?, ?)",
            (uid, mission_id, st),
        )


def delete_user_item(c, user_id: int, item_type: str, item_id: str) -> bool:
    cur = c.execute(
        "DELETE FROM user_item WHERE user_id = ? AND type = ? AND item_id = ?",
        (int(user_id), str(item_type).strip(), str(item_id).strip()),
    )
    return int(cur.rowcount or 0) > 0


def deliver_present_to_user(c, user_id: int, present_id: str) -> None:
    pid = str(present_id).strip()
    if not pid or not c.execute("SELECT 1 FROM present WHERE present_id = ?", (pid,)).fetchone():
        raise ValueError("奖励编号不存在。")
    c.execute("INSERT OR IGNORE INTO user_present(user_id, present_id) VALUES (?, ?)", (int(user_id), pid))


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
    normalized = dict(ratings)
    if "rating_byd" in normalized and "rating_byn" not in normalized:
        normalized["rating_byn"] = normalized["rating_byd"]
    for col_name in ("rating_pst", "rating_prs", "rating_ftr", "rating_byn", "rating_etr"):
        if col_name in normalized and normalized[col_name] is not None:
            updates[col_name] = int(normalized[col_name])
    if not updates:
        return True
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    c.execute(f"UPDATE chart SET {set_clause} WHERE song_id = ?", (*updates.values(), song_id))
    return True


def get_song_for_edit(c, song_id: str) -> Optional[dict]:
    clean = (song_id or "").strip()
    if not clean:
        return None
    row = c.execute(
        "SELECT song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr "
        "FROM chart WHERE song_id = ? LIMIT 1",
        (clean,),
    ).fetchone()
    if not row:
        return None
    return {
        "song_id": row[0],
        "name_en": row[1] or "",
        "rating_pst": row[2],
        "rating_prs": row[3],
        "rating_ftr": row[4],
        "rating_byd": row[5],
        "rating_etr": row[6],
    }


def quick_find_player(c, query: str) -> tuple[Optional[int], int]:
    q = (query or "").strip()
    if not q:
        return None, 0
    if q.isdigit():
        if len(q) == 9:
            row = c.execute("SELECT user_id FROM user WHERE user_code = ? LIMIT 1", (q,)).fetchone()
            if row:
                return int(row[0]), 1
        row = c.execute("SELECT user_id FROM user WHERE user_id = ? LIMIT 1", (int(q),)).fetchone()
        if row:
            return int(row[0]), 1
    row = c.execute("SELECT user_id FROM user WHERE LOWER(name) = LOWER(?) LIMIT 1", (q,)).fetchone()
    if row:
        return int(row[0]), 1
    like_q = f"%{q.lower()}%"
    rows = c.execute(
        "SELECT user_id FROM user WHERE LOWER(name) LIKE ? OR user_code LIKE ? LIMIT 2",
        (like_q, like_q),
    ).fetchall()
    if len(rows) == 1:
        return int(rows[0][0]), 1
    return None, len(rows)


def query_players_filtered(c, q: str = "", status: str = "all", sort: str = "ptt_desc") -> list[dict]:
    cols = {str(r[1]) for r in c.execute("PRAGMA table_info(user)").fetchall()}
    has_pub = "is_profile_public" in cols
    pub_expr = "COALESCE(u.is_profile_public, 0)" if has_pub else "0"
    hide_expr = "COALESCE(u.is_hide_rating, 0)" if "is_hide_rating" in cols else "0"
    tables = _existing_tables(c)
    score_cnt_expr = (
        "(SELECT COUNT(*) FROM best_score b WHERE b.user_id = u.user_id)"
        if "best_score" in tables
        else "0"
    )
    rows = c.execute(
        f"SELECT u.user_id, u.name, u.user_code, u.join_date, u.rating_ptt, u.ticket, u.stamina, u.max_stamina_ts, "
        f"u.password, u.ban_flag, {hide_expr} AS is_hide_rating, {pub_expr} AS is_profile_public, "
        f"u.song_id, u.difficulty, u.score, u.time_played, {score_cnt_expr} AS score_count "
        "FROM user u"
    ).fetchall()

    clean_q = q.strip().lower()
    items = []
    for r in rows:
        uid = int(r[0])
        name = str(r[1] or "")
        user_code = str(r[2] or "")
        ban = parse_ban_status(r[8], r[9])
        hide_ptt = bool(int(r[10] or 0))
        pub_profile = bool(int(r[11] or 0))

        if clean_q and clean_q not in name.lower() and clean_q not in user_code.lower() and clean_q != str(uid):
            continue
        if status == "active" and ban["is_banned"]:
            continue
        if status == "banned" and not ban["is_banned"]:
            continue
        if status == "hidden_ptt" and not hide_ptt:
            continue
        if status == "private" and pub_profile:
            continue

        items.append({
            "user_id": uid,
            "name": name,
            "user_code": user_code,
            "join_date_raw": int(r[3] or 0),
            "join_date": _format_ts(r[3], ms=True),
            "rating_ptt": float(r[4]) if r[4] is not None else 0.0,
            "ticket": int(r[5] or 0),
            "stamina": compute_current_stamina(r[7], r[6]),
            "ban_info": ban,
            "is_hide_rating": hide_ptt,
            "is_profile_public": pub_profile,
            "last_song": r[12] or "",
            "last_score": r[14] or 0,
            "last_played": _format_ts(r[15], ms=True),
            "score_count": int(r[16] or 0),
        })

    if sort == "join_desc":
        items.sort(key=lambda x: x["join_date_raw"], reverse=True)
    elif sort == "id_asc":
        items.sort(key=lambda x: x["user_id"])
    elif sort == "name_asc":
        items.sort(key=lambda x: x["name"].lower())
    else:
        items.sort(key=lambda x: (x["rating_ptt"], -x["user_id"]), reverse=True)
    return items


def query_leaderboard(
    c,
    page: int = 1,
    per_page: int = 50,
    include_hidden: bool = True,
    include_banned: bool = False,
) -> tuple[list[dict], int, bool]:
    cols = {str(r[1]) for r in c.execute("PRAGMA table_info(user)").fetchall()}
    pub_expr = "COALESCE(u.is_profile_public, 0)" if "is_profile_public" in cols else "0"
    hide_expr = "COALESCE(u.is_hide_rating, 0)" if "is_hide_rating" in cols else "0"
    tables = _existing_tables(c)
    if "best_score" in tables:
        score_sub = (
            "(SELECT COUNT(*) FROM best_score b WHERE b.user_id = u.user_id)",
            "(SELECT COUNT(*) FROM best_score b WHERE b.user_id = u.user_id AND COALESCE(b.best_clear_type, b.clear_type) = 3)",
            "(SELECT COUNT(*) FROM best_score b WHERE b.user_id = u.user_id AND COALESCE(b.best_clear_type, b.clear_type) = 2)",
        )
    else:
        score_sub = ("0", "0", "0")

    rows = c.execute(
        f"SELECT u.user_id, u.name, u.user_code, u.rating_ptt, u.password, u.ban_flag, "
        f"{hide_expr} AS is_hide_rating, {pub_expr} AS is_profile_public, "
        f"{score_sub[0]}, {score_sub[1]}, {score_sub[2]} "
        "FROM user u ORDER BY COALESCE(u.rating_ptt, 0) DESC, u.user_id ASC"
    ).fetchall()

    filtered = []
    for r in rows:
        ban = parse_ban_status(r[4], r[5])
        hide = bool(int(r[6] or 0))
        if not include_banned and ban["is_banned"]:
            continue
        if not include_hidden and hide:
            continue
        filtered.append({
            "user_id": int(r[0]),
            "name": str(r[1] or ""),
            "user_code": str(r[2] or ""),
            "rating_ptt": float(r[3]) if r[3] is not None else 0.0,
            "is_banned": ban["is_banned"],
            "is_hide_rating": hide,
            "is_profile_public": bool(int(r[7] or 0)),
            "total_scores": int(r[8] or 0),
            "pm_count": int(r[9] or 0),
            "fr_count": int(r[10] or 0),
        })

    total = len(filtered)
    page = max(1, int(page))
    per_page = max(1, min(100, int(per_page)))
    start = (page - 1) * per_page
    sliced = filtered[start : start + per_page]
    for idx, item in enumerate(sliced, start + 1):
        item["rank"] = idx
    has_more = (start + per_page) < total
    return sliced, total, has_more


def clean_expired_temp_bans(c) -> int:
    now_ms = int(time.time() * 1000)
    rows = c.execute("SELECT user_id, ban_flag FROM user WHERE ban_flag IS NOT NULL AND ban_flag != ''").fetchall()
    cleaned = 0
    for uid, bflag in rows:
        if isinstance(bflag, str) and ":" in bflag:
            try:
                expire_ts = int(bflag.split(":", 1)[1])
                if expire_ts <= now_ms:
                    c.execute("UPDATE user SET ban_flag = NULL WHERE user_id = ?", (uid,))
                    cleaned += 1
            except (TypeError, ValueError):
                continue
    return cleaned


def repair_all_user_entitlements(c) -> dict[str, int]:
    from core.content_grants import grant_missing_content, grant_missing_full_characters

    if not c.connection.in_transaction:
        c.execute("BEGIN")
    user_ids = [int(r[0]) for r in c.execute("SELECT user_id FROM user ORDER BY user_id").fetchall()]
    content_granted = 0
    chars_granted = 0
    for uid in user_ids:
        res = grant_missing_content(c, uid)
        content_granted += int(res.get("inserted", 0)) + int(res.get("raised_null_or_zero_to_one", 0))
        chars_granted += max(0, int(grant_missing_full_characters(c, uid) or 0))
    return {
        "users_checked": len(user_ids),
        "content_granted": content_granted,
        "chars_granted": chars_granted,
    }


def _portal_render_cache_dir() -> Path:
    configured = getattr(Config, "PORTAL_RENDER_CACHE_DIR", "")
    if configured:
        return Path(configured)
    return Path(Constant.SQLITE_DATABASE_PATH).resolve().parents[1] / ".cache" / "portal-render"


def collect_portal_ops_status(c) -> dict:
    sessions_data = []
    try:
        from portal.auth import list_sessions

        active = list_sessions()
        user_map = {}
        if active:
            uids = sorted({s.user_id for s in active})
            placeholders = ",".join("?" for _ in uids)
            for r in c.execute(
                f"SELECT user_id, name, user_code FROM user WHERE user_id IN ({placeholders})",
                tuple(uids),
            ).fetchall():
                user_map[int(r[0])] = (str(r[1] or ""), str(r[2] or ""))
        for s in active:
            uname, ucode = user_map.get(s.user_id, (f"#{s.user_id}", ""))
            sessions_data.append({
                "sid": s.sid,
                "sid_short": s.sid[:10],
                "user_id": s.user_id,
                "name": uname,
                "user_code": ucode,
                "ip": s.ip or "—",
                "user_agent": s.user_agent or "—",
                "created_at": _format_ts(int(s.created_at), ms=False),
                "expires_at": _format_ts(int(s.expires_at), ms=False),
            })
    except ImportError:
        pass

    cache_dir = _portal_render_cache_dir()
    file_count = 0
    total_bytes = 0
    if cache_dir.is_dir():
        for p in cache_dir.iterdir():
            if p.is_file() and p.suffix.lower() in {".jpg", ".png"}:
                file_count += 1
                try:
                    total_bytes += p.stat().st_size
                except OSError:
                    pass

    return {
        "enabled": bool(getattr(Config, "ENABLE_PLAYER_PORTAL", False)),
        "sessions": sessions_data,
        "cache_dir": str(cache_dir),
        "cache_files": file_count,
        "cache_mb": round(total_bytes / (1024 * 1024), 2),
    }


def clear_portal_render_cache() -> int:
    cache_dir = _portal_render_cache_dir()
    if not cache_dir.is_dir():
        return 0
    removed = 0
    for p in cache_dir.iterdir():
        if p.is_file() and p.suffix.lower() in {".jpg", ".png"}:
            try:
                p.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def collect_dashboard_overview(c) -> dict:
    from web.audit import query_audit_logs

    tables = _existing_tables(c)
    users = int(c.execute("SELECT COUNT(*) FROM user").fetchone()[0]) if "user" in tables else 0
    banned = 0
    recent_players = []
    if "user" in tables:
        for pwd, bflag in c.execute("SELECT password, ban_flag FROM user").fetchall():
            if parse_ban_status(pwd, bflag)["is_banned"]:
                banned += 1
        for r in c.execute(
            "SELECT user_id, name, user_code, rating_ptt, join_date FROM user ORDER BY user_id DESC LIMIT 6"
        ).fetchall():
            recent_players.append({
                "user_id": r[0],
                "name": r[1],
                "user_code": r[2],
                "rating_ptt": float(r[3]) if r[3] is not None else 0.0,
                "join_date": _format_ts(r[4], ms=True),
            })

    best_scores = int(c.execute("SELECT COUNT(*) FROM best_score").fetchone()[0]) if "best_score" in tables else 0
    charts = int(c.execute("SELECT COUNT(*) FROM chart").fetchone()[0]) if "chart" in tables else 0
    game_sessions = int(c.execute("SELECT COUNT(*) FROM login").fetchone()[0]) if "login" in tables else 0

    portal_sessions = 0
    try:
        from portal.auth import list_sessions

        portal_sessions = len(list_sessions())
    except ImportError:
        pass

    linkplay_status, linkplay_rooms = _check_linkplay_status()
    disk = shutil.disk_usage(Path(Constant.SQLITE_DATABASE_PATH).resolve().parent)
    recent_plays = query_play_log(c, limit=8, offset=0)
    recent_audits, _ = query_audit_logs(page=1, per_page=8)

    return {
        "counts": {
            "users": users,
            "banned": banned,
            "game_sessions": game_sessions,
            "portal_sessions": portal_sessions,
            "best_scores": best_scores,
            "charts": charts,
        },
        "linkplay_status": linkplay_status,
        "linkplay_rooms": linkplay_rooms,
        "disk": {
            "free_gb": round(disk.free / (1024 ** 3), 2),
            "used_pct": round((disk.used / disk.total) * 100, 1) if disk.total else 0.0,
        },
        "recent_plays": recent_plays,
        "recent_players": recent_players,
        "recent_audits": recent_audits,
        "maintenance": _get_maintenance_state(c),
    }
