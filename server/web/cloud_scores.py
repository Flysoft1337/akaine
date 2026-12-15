"""Merge server bests into the score sections of an existing 7.3.1 save.

Syncs scores, clear lamps and per-chart grades (clearedsongs), and refreshes
createdAt (Unix milliseconds) so clients treat the cloud save as newer.
"""
import hashlib
import json
import time

from core.score import Score
from core.util import normalize_time_played


def _index(section, name):
    if not isinstance(section, dict) or not isinstance(section.get(""), list):
        raise ValueError(f"{name} 应为 {{\"\": [...]}} 结构")
    result = {}
    for pos, row in enumerate(section[""]):
        if not isinstance(row, dict) or not isinstance(row.get("song_id"), str) or type(row.get("difficulty")) is not int:
            raise ValueError(f"{name} 第 {pos} 项缺少合法的 song_id/difficulty")
        key = row["song_id"], row["difficulty"]
        if key in result:
            raise ValueError(f"{name} 存在重复谱面 {key[0]}/{key[1]}")
        result[key] = row
    return result


def prepare(conn, uid):
    save = conn.execute(
        "SELECT scores_data,clearlamps_data,clearedsongs_data,createdAt FROM user_save WHERE user_id=?", (uid,)
    ).fetchone()
    if not save:
        return None
    scores, lamps = [json.loads(raw or "null") for raw in save[:2]]
    by_score, by_lamp = _index(scores, "scores_data"), _index(lamps, "clearlamps_data")
    cleared_raw = save[2]
    if cleared_raw is None:
        cleared = {"": []}
    else:
        cleared = json.loads(cleared_raw)
    by_grade = _index(cleared, "clearedsongs_data")
    rows = conn.execute("""SELECT song_id,difficulty,score,shiny_perfect_count,perfect_count,
        near_count,miss_count,health,modifier,time_played,coalesce(best_clear_type,clear_type,0) AS lamp
        FROM best_score WHERE user_id=? ORDER BY song_id,difficulty""", (uid,)).fetchall()
    changes = []
    grades = []
    lower = 0
    added = 0
    for row in rows:
        key = row["song_id"], row["difficulty"]
        fields = dict(row)
        lamp = fields.pop("lamp")
        if type(fields["score"]) is not int:
            raise ValueError(f"best_score {key[0]}/{key[1]} 的 score 不是整数")
        fields = {k: v if v is not None else 0 for k,v in fields.items()}
        fields["time_played"] = normalize_time_played(fields["time_played"])
        base = dict(song_id=key[0], difficulty=key[1], ct=0)
        old = by_score.get(key)
        old_lamp = by_lamp.get(key)
        score = {**base, "version": 1, **(old or {}), **fields}
        clear = {**base, **(old_lamp or {}), "clear_type": lamp}
        grade = Score.get_song_grade(score["score"])
        old_grade_row = by_grade.get(key)
        grade_row = {"song_id": key[0], "difficulty": key[1], **(old_grade_row or {}), "grade": grade}
        if old_grade_row is None or old_grade_row.get("grade") != grade:
            grades.append((*key, old_grade_row.get("grade") if old_grade_row else None, grade))
            if old_grade_row is None:
                cleared[""].append(grade_row)
                by_grade[key] = grade_row
            else:
                old_grade_row.update(grade_row)
        if score == old and clear == old_lamp:
            continue
        previous = old.get("score") if old else None
        if old and type(previous) is not int:
            raise ValueError(f"scores_data {key[0]}/{key[1]} 的 score 不是整数")
        added += old is None
        lower += old is not None and previous > score["score"]
        changes.append((*key, previous, score["score"], old_lamp.get("clear_type") if old_lamp else None, lamp))
        if old is None:
            scores[""].append(score)
        else:
            old.update(score)
        if old_lamp is None:
            lamps[""].append(clear)
        else:
            old_lamp.update(clear)
    payload = json.dumps(scores), json.dumps(lamps), json.dumps(cleared), int(time.time() * 1000)
    # createdAt is deliberately excluded: it is regenerated on every prepare() call.
    digest = hashlib.sha256(json.dumps([uid, list(save), payload[:3]]).encode()).hexdigest()
    return dict(changes=changes, grades=grades, added=added, lower=lower, digest=digest), payload