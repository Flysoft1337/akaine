import base64
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from flask import Response, abort
from core.constant import Constant


def download_player(conn, uid):
    conn.execute("BEGIN")
    player = conn.execute("SELECT user_id,name,user_code,join_date,rating_ptt,character_id,favorite_character,"
                          "ticket,stamina,current_map,prog_boost,showcase_characters FROM user WHERE user_id=?", (uid,)).fetchone()
    if not player:
        abort(404)
    result = {"version": 1, "created": int(time.time()), "user": dict(player)}
    tables = ("best_score","best_pass_score","recent30","user_char","user_char_full","user_course",
              "user_item","user_mission","user_world","portal_profile","user_present","user_save")
    for table in tables:
        fields = "scores_data,clearlamps_data,clearedsongs_data,unlocklist_data,story_data,createdAt,finalestate_data" if table == "user_save" else "*"
        result[table] = [dict(r) for r in conn.execute(f"SELECT {fields} FROM {table} WHERE user_id=?", (uid,))]
    with closing(sqlite3.connect(Path(Constant.SQLITE_LOG_DATABASE_PATH).resolve().as_uri()+"?mode=ro",uri=True)) as log:
        log.row_factory = sqlite3.Row
        log.execute("BEGIN")
        for table in ("user_score","user_rating"):
            result[table] = [dict(r) for r in log.execute(f"SELECT * FROM {table} WHERE user_id=?", (uid,))]
    return Response(json.dumps(result,ensure_ascii=False,default=lambda b: {"base64":base64.b64encode(b).decode()}),
                    mimetype="application/json", headers={"Cache-Control":"private, no-store",
                    "Content-Disposition":f"attachment; filename=player-{uid}.json"})
