"""Validate and restore the player JSON produced by player_export.

Two-step workflow (preview -> apply) with a staged payload and a digest that
binds the payload to the player's current data fingerprint. Apply runs in a
single transaction across the game DB and the ATTACHed log DB, then kicks the
player's game sessions so an online client cannot overwrite the restore.
"""
import base64
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from core.constant import Constant
from core.util import normalize_time_played

from .player_export import GAME_TABLES, LOG_TABLES, USER_FIELDS, collect_player

SAVE_TEXT_FIELDS = ("scores_data", "clearlamps_data", "clearedsongs_data", "unlocklist_data", "story_data")
SAVE_FIELDS = ("user_id",) + SAVE_TEXT_FIELDS + ("createdAt", "finalestate_data")
MAX_ROWS_PER_TABLE = 100000
MAX_FILE_BYTES = 32 * 1024 * 1024
STAGING_TTL = 3600
# Hard caps on the staging directory: previews are cheap to issue and each payload
# may be up to MAX_FILE_BYTES, so bound both the entry count and the total size.
MAX_STAGED_FILES = 24
MAX_STAGED_BYTES = 256 * 1024 * 1024
SONG_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
CODE_RE = re.compile(r"^[0-9]{9}$")
DIGEST_RE = re.compile(r"^[a-f0-9]{64}$")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SCORE_TABLES = ("best_score", "recent30", "user_score")


class PlayerImportError(ValueError):
    pass


def _staging_dir() -> Path:
    d = Path(Constant.SQLITE_DATABASE_PATH).resolve().parent / "player_import_staging"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _purge_staging(d: Path, reserve: int = 0) -> None:
    cutoff = time.time() - STAGING_TTL
    survivors = []
    for p in list(d.glob("*.json")) + list(d.glob(".*.tmp")):
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_mtime < cutoff:
            try:
                p.unlink()
            except OSError:
                pass
            continue
        survivors.append((st.st_mtime, st.st_size, p))
    # Drop the oldest entries until both caps are satisfied again. `reserve` keeps
    # room for the file the caller is about to write, so the cap holds afterwards.
    survivors.sort()
    file_limit = max(0, MAX_STAGED_FILES - reserve)
    total = sum(size for _, size, _ in survivors)
    while survivors and (len(survivors) > file_limit or total > MAX_STAGED_BYTES):
        mtime, size, path = survivors.pop(0)
        total -= size
        try:
            path.unlink()
        except OSError:
            pass


def _quote_ident(name: str, kind: str) -> str:
    """Validate and quote a SQL identifier built from payload-supplied names."""
    if not isinstance(name, str) or not IDENT_RE.match(name):
        raise PlayerImportError(f"{kind}名称非法：{name!r}")
    return f'"{name}"'


def _columns(conn, table, schema="main"):
    return {r[1] for r in conn.execute(f"PRAGMA {schema}.table_info({table})")}


def _b64_value(value):
    if isinstance(value, dict) and set(value) == {"base64"} and isinstance(value["base64"], str):
        try:
            base64.b64decode(value["base64"], validate=True)
        except (ValueError, TypeError) as exc:
            raise PlayerImportError("base64 数据无效") from exc
        return value
    return value


def _decode_row(row):
    return {k: base64.b64decode(v["base64"]) if isinstance(v, dict) and set(v) == {"base64"} else v
            for k, v in row.items()}


def _check_score_row(row, table):
    sid = row.get("song_id")
    if not isinstance(sid, str) or not SONG_RE.match(sid):
        raise PlayerImportError(f"{table} 含非法 song_id")
    if type(row.get("difficulty")) is not int or not 0 <= row["difficulty"] <= 4:
        raise PlayerImportError(f"{table} 含非法 difficulty")
    if type(row.get("score")) is not int or not 0 <= row["score"] <= 10100000:
        raise PlayerImportError(f"{table} 含非法 score")
    tp = row.get("time_played")
    if tp is not None:
        if type(tp) is not int or tp < 0:
            raise PlayerImportError(f"{table} 含非法 time_played")
        row["time_played"] = normalize_time_played(tp)
    for key in ("clear_type", "best_clear_type"):
        if key in row and row[key] is not None and (type(row[key]) is not int or not 0 <= row[key] <= 5):
            raise PlayerImportError(f"{table} 含非法 {key}")


def _check_save_row(row):
    if set(row) - set(SAVE_FIELDS):
        raise PlayerImportError("user_save 含未知字段")
    for field in SAVE_TEXT_FIELDS:
        raw = row.get(field)
        if raw is None:
            continue
        if not isinstance(raw, str):
            raise PlayerImportError(f"user_save.{field} 应为 JSON 字符串")
        try:
            section = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise PlayerImportError(f"user_save.{field} 不是有效 JSON") from exc
        if not isinstance(section, dict) or not isinstance(section.get(""), list):
            raise PlayerImportError(f"user_save.{field} 格式应为 {{\"\": [...]}}")
        if field in ("scores_data", "clearlamps_data", "clearedsongs_data"):
            keys = set()
            for item in section[""]:
                if not isinstance(item, dict) or not isinstance(item.get("song_id"), str) \
                        or type(item.get("difficulty")) is not int:
                    raise PlayerImportError(f"user_save.{field} 含非法条目")
                key = (item["song_id"], item["difficulty"])
                if key in keys:
                    raise PlayerImportError(f"user_save.{field} 含重复谱面")
                keys.add(key)
    if row.get("createdAt") is not None and type(row["createdAt"]) is not int:
        raise PlayerImportError("user_save.createdAt 应为毫秒整数")
    if row.get("finalestate_data") is not None and not isinstance(row["finalestate_data"], str):
        raise PlayerImportError("user_save.finalestate_data 应为字符串")


def validate(conn, payload):
    """Validate structure and semantics; returns the target uid. Mutates time_played normalization."""
    if not isinstance(payload, dict) or type(payload.get("version")) is not int or payload["version"] != 1:
        raise PlayerImportError("不是有效的玩家导出文件（version 应为 1）")
    user = payload.get("user")
    if not isinstance(user, dict) or type(user.get("user_id")) is not int or user["user_id"] <= 0:
        raise PlayerImportError("缺少有效的 user.user_id")
    uid = user["user_id"]
    if set(user) - set(USER_FIELDS):
        raise PlayerImportError("user 含未知字段")
    if not conn.execute("SELECT 1 FROM user WHERE user_id=?", (uid,)).fetchone():
        raise PlayerImportError(f"目标玩家 #{uid} 不存在，请先创建账号")
    name = user.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 32:
        raise PlayerImportError("用户名无效")
    code = user.get("user_code")
    if not isinstance(code, str) or not CODE_RE.match(code):
        raise PlayerImportError("好友码应为 9 位数字")
    if conn.execute("SELECT 1 FROM user WHERE name=? AND user_id<>?", (name, uid)).fetchone():
        raise PlayerImportError(f"用户名 {name} 已被其他玩家使用")
    if conn.execute("SELECT 1 FROM user WHERE user_code=? AND user_id<>?", (code, uid)).fetchone():
        raise PlayerImportError(f"好友码 {code} 已被其他玩家使用")
    if "rating_ptt" in user and (type(user["rating_ptt"]) not in (int, float) or user["rating_ptt"] < 0):
        raise PlayerImportError("rating_ptt 无效")

    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    log_path = Path(Constant.SQLITE_LOG_DATABASE_PATH).resolve()
    log_tables = set()
    log_cols: dict[str, set[str]] = {}
    if log_path.is_file():
        with closing(sqlite3.connect(log_path.as_uri() + "?mode=ro", uri=True)) as log:
            log.row_factory = sqlite3.Row
            log_tables = {r[0] for r in log.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for name in sorted(log_tables):
                log_cols[name] = {r[1] for r in log.execute(f'PRAGMA table_info("{name}")')}
    for table, rows in payload.items():
        if table in ("version", "created", "user"):
            continue
        if table not in GAME_TABLES + LOG_TABLES:
            raise PlayerImportError(f"未知数据表 {table}")
        if not isinstance(rows, list) or len(rows) > MAX_ROWS_PER_TABLE:
            raise PlayerImportError(f"{table} 行数无效或超过 {MAX_ROWS_PER_TABLE}")
        if table in GAME_TABLES and table not in tables and rows:
            raise PlayerImportError(f"当前数据库缺少表 {table}")
        if table in LOG_TABLES and table not in log_tables and rows:
            raise PlayerImportError(f"日志库缺少表 {table}")
        if table in GAME_TABLES:
            cols = _columns(conn, table)
        else:
            # Log tables must be whitelisted against the log DB too; otherwise
            # payload keys would be interpolated straight into the INSERT.
            cols = log_cols.get(table)
        if table == "user_save" and len(rows) > 1:
            raise PlayerImportError("user_save 至多一行")
        for row in rows:
            if not isinstance(row, dict) or row.get("user_id") != uid:
                raise PlayerImportError(f"{table} 含无效行或 user_id 不符")
            if cols is not None and set(row) - cols:
                raise PlayerImportError(f"{table} 含未知字段")
            for key, value in list(row.items()):
                row[key] = _b64_value(value)
            if table in SCORE_TABLES:
                _check_score_row(row, table)
            elif table == "best_pass_score":
                _check_score_row({**row, "time_played": None}, table)
            elif table == "user_save":
                _check_save_row(row)
    return uid


def _fingerprint(conn, uid):
    data = collect_player(conn, uid)
    data.pop("created", None)
    blob = json.dumps(data, sort_keys=True, ensure_ascii=False,
                      default=lambda b: {"base64": base64.b64encode(b).decode()})
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _digest(uid, fingerprint, payload):
    blob = json.dumps([uid, fingerprint, payload], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def preview_import(conn, payload):
    """Validate, stage and build a preview. Returns (preview_dict, digest)."""
    uid = validate(conn, payload)
    fingerprint = _fingerprint(conn, uid)
    digest = _digest(uid, fingerprint, payload)
    d = _staging_dir()
    _purge_staging(d, reserve=1)
    staged = {"uid": uid, "payload": payload, "fingerprint": fingerprint, "staged": int(time.time())}
    tmp = d / f".{digest}.tmp"
    tmp.write_text(json.dumps(staged, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / f"{digest}.json")

    current = collect_player(conn, uid)
    table_rows = []
    for table in GAME_TABLES + LOG_TABLES:
        exported = len(payload.get(table, []))
        existing = len(current.get(table, []))
        if exported or existing:
            table_rows.append((table, exported, existing))
    user_changes = []
    for field in USER_FIELDS:
        if field == "user_id":
            continue
        new = payload["user"].get(field)
        old = current["user"].get(field)
        if new != old:
            user_changes.append((field, old, new))
    preview = {
        "uid": uid,
        "name": current["user"].get("name"),
        "export_name": payload["user"].get("name"),
        "tables": table_rows,
        "user_changes": user_changes,
        "exported_at": payload.get("created"),
    }
    return preview, digest


def apply_import(conn, digest, uid):
    """Apply a staged import atomically. Returns a summary dict."""
    if not isinstance(digest, str) or not DIGEST_RE.match(digest):
        raise PlayerImportError("无效的预览凭证")
    if type(uid) is not int or uid <= 0:
        raise PlayerImportError("无效的玩家编号")
    path = _staging_dir() / f"{digest}.json"
    if not path.is_file():
        raise PlayerImportError("预览已过期，请重新上传文件预览")
    try:
        staged = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PlayerImportError("预览凭证损坏，请重新预览") from exc
    if staged.get("uid") != uid:
        raise PlayerImportError("预览凭证与玩家不符")
    payload = staged["payload"]

    log_path = Path(Constant.SQLITE_LOG_DATABASE_PATH).resolve()
    has_log = any(payload.get(t) for t in LOG_TABLES)
    if has_log and not log_path.is_file():
        raise PlayerImportError("日志库文件不存在，无法回灌游玩记录")

    summary = {"uid": uid, "tables": {}, "kicked": 0}
    try:
        conn.execute("BEGIN IMMEDIATE")
        validate(conn, payload)
        fingerprint = _fingerprint(conn, uid)
        if fingerprint != staged.get("fingerprint") or _digest(uid, fingerprint, payload) != digest:
            raise PlayerImportError("玩家数据在预览后已变化，请重新预览")
        if has_log:
            conn.execute("ATTACH DATABASE ? AS logdb", (str(log_path),))
        updates = {k: v for k, v in payload["user"].items() if k != "user_id"}
        if updates:
            conn.execute("UPDATE user SET " + ",".join(f"{k}=?" for k in updates) + " WHERE user_id=?",
                         (*updates.values(), uid))
        for table in GAME_TABLES:
            rows = payload.get(table)
            if rows is None:
                continue
            if table == "user_save":
                _apply_save(conn, uid, rows)
            else:
                conn.execute(f"DELETE FROM {table} WHERE user_id=?", (uid,))
                _insert_rows(conn, rows, table)
            summary["tables"][table] = len(rows)
        for table in LOG_TABLES:
            rows = payload.get(table)
            if rows is None:
                continue
            conn.execute(f"DELETE FROM logdb.{table} WHERE user_id=?", (uid,))
            _insert_rows(conn, rows, table, schema="logdb")
            summary["tables"][table] = len(rows)
        from web.admin_ops import kick_user_sessions
        summary["kicked"] = kick_user_sessions(conn.cursor(), uid)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        try:
            conn.execute("DETACH DATABASE logdb")
        except sqlite3.Error:
            pass
        try:
            path.unlink()
        except OSError:
            pass
    return summary


def _apply_save(conn, uid, rows):
    if not rows:
        conn.execute("DELETE FROM user_save WHERE user_id=?", (uid,))
        return
    row = rows[0]
    fields = {k: row[k] for k in SAVE_FIELDS if k != "user_id" and k in row}
    exists = conn.execute("SELECT 1 FROM user_save WHERE user_id=?", (uid,)).fetchone()
    if exists:
        sets = ",".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE user_save SET {sets} WHERE user_id=?", (*fields.values(), uid))
    else:
        # column order: user_id, scores, clearlamps, clearedsongs, unlocklist, installid, devicemodel, story, createdAt, finalestate
        ordered = {
            "user_id": uid,
            "scores_data": fields.get("scores_data"),
            "clearlamps_data": fields.get("clearlamps_data"),
            "clearedsongs_data": fields.get("clearedsongs_data"),
            "unlocklist_data": fields.get("unlocklist_data"),
            "installid_data": '{"val":""}',
            "devicemodelname_data": '{"val":""}',
            "story_data": fields.get("story_data"),
            "createdAt": fields.get("createdAt"),
            "finalestate_data": fields.get("finalestate_data"),
        }
        conn.execute("INSERT INTO user_save (" + ",".join(ordered) + ") VALUES (" + ",".join("?" * len(ordered)) + ")",
                     tuple(ordered.values()))


def _insert_rows(conn, rows, table, schema="main"):
    target = f"{_quote_ident(schema, '库名')}.{_quote_ident(table, '表名')}"
    groups = {}
    for row in rows:
        decoded = _decode_row(row)
        quoted = tuple(_quote_ident(col, '字段名') for col in decoded)
        groups.setdefault(quoted, []).append(tuple(decoded.values()))
    for cols, values in groups.items():
        # Safe by construction: `target` and every entry of `cols` passed
        # _quote_ident() (IDENT_RE allowlist + double quoting); only the row
        # *values* are interpolated-free, bound via placeholders.
        conn.executemany(f"INSERT INTO {target} (" + ",".join(cols) + ") VALUES (" + ",".join("?" * len(cols)) + ")", values)