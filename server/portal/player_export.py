import base64
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from flask import Response, abort
from core.constant import Constant

GAME_TABLES = ("best_score","best_pass_score","recent30","user_char","user_char_full","user_course",
               "user_item","user_mission","user_world","portal_profile","user_present","user_save")
LOG_TABLES = ("user_score","user_rating")
USER_FIELDS = ("user_id","name","user_code","join_date","rating_ptt","character_id","favorite_character",
               "ticket","stamina","current_map","prog_boost","showcase_characters")
SAVE_FIELDS = "user_id,scores_data,clearlamps_data,clearedsongs_data,unlocklist_data,story_data,createdAt,finalestate_data"


def collect_player(conn, uid):
    """Snapshot of one player's exportable data. Caller manages transactions."""
    # dict(r) below requires named columns; do not rely on the caller setting it.
    if conn.row_factory is not sqlite3.Row:
        conn.row_factory = sqlite3.Row
    player = conn.execute("SELECT " + ",".join(USER_FIELDS) + " FROM user WHERE user_id=?", (uid,)).fetchone()
    if not player:
        raise LookupError(f"user {uid} not found")
    result = {"version": 1, "created": int(time.time()), "user": dict(player)}
    tables = _existing_tables(conn)
    for table in GAME_TABLES:
        if table not in tables:
            result[table] = []
            continue
        fields = SAVE_FIELDS if table == "user_save" else "*"
        result[table] = [dict(r) for r in conn.execute(f"SELECT {fields} FROM {table} WHERE user_id=?", (uid,))]
    log_path = Path(Constant.SQLITE_LOG_DATABASE_PATH).resolve()
    if log_path.is_file():
        with closing(sqlite3.connect(log_path.as_uri()+"?mode=ro",uri=True)) as log:
            log.row_factory = sqlite3.Row
            log_tables = {r[0] for r in log.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in LOG_TABLES:
                result[table] = [dict(r) for r in log.execute(f"SELECT * FROM {table} WHERE user_id=?", (uid,))] if table in log_tables else []
    else:
        for table in LOG_TABLES:
            result[table] = []
    return result


def _existing_tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def download_player(conn, uid):
    # A savepoint works whether or not the caller already opened a transaction, and
    # always pairs with RELEASE/ROLLBACK - a bare BEGIN here used to leak the
    # transaction onto whoever else touched the connection.
    conn.execute("SAVEPOINT player_export")
    result: dict = {}
    try:
        result = collect_player(conn, uid)
    except LookupError:
        conn.execute("ROLLBACK TO player_export")
        conn.execute("RELEASE player_export")
        abort(404)
    except Exception:
        conn.execute("ROLLBACK TO player_export")
        conn.execute("RELEASE player_export")
        raise
    conn.execute("RELEASE player_export")
    return Response(json.dumps(result,ensure_ascii=False,default=lambda b: {"base64":base64.b64encode(b).decode()}),
                    mimetype="application/json", headers={"Cache-Control":"private, no-store",
                    "Content-Disposition":f"attachment; filename=player-{uid}.json"})