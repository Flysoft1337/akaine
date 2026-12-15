import hashlib
import sqlite3
import time
from contextlib import closing

from flask import jsonify, request

from core.account_provisioning import provision_account, ValidationError
from core.ptt_v7 import potential_v7, stored_potential
from .auth import game_ro_session, open_game_rw, verify_csrf


def ready(conn):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='portal_profile'").fetchone())


def profile(conn, uid):
    if ready(conn):
        row = conn.execute("SELECT bio,palette,badge FROM portal_profile WHERE user_id=?", (uid,)).fetchone()
        if row:
            return dict(row)
    return {}


def analysis(conn, uid, cols, score, clear):
    from core.score import Score
    rows = conn.execute("SELECT song_id,difficulty,score,rating,coalesce(best_clear_type,clear_type) FROM best_score WHERE user_id=?", (uid,))
    best = {(r[0], r[1]): r[2:] for r in rows}
    top = sorted(best, key=lambda k: best[k][1] or 0, reverse=True)[:50]
    ratings = {k: best[k][1] or 0 for k in top}
    current = stored_potential(potential_v7(ratings.values())) / 100
    charts = []
    for row in conn.execute("SELECT song_id,name," + ",".join(cols) + " FROM chart ORDER BY name"):
        for diff, raw in enumerate(row[2:]):
            if not raw or raw <= 0:
                continue
            key = row[0], diff
            high, rating, ct = best.get(key, (None, 0, None))
            cc = raw / 10
            predicted = Score.calculate_rating(cc, score, clear)
            values = ratings.copy()
            values[key] = max(predicted, rating or 0)
            after = stored_potential(potential_v7(values.values())) / 100
            charts.append(dict(id=row[0], title=row[1] or row[0], diff=diff, cc=cc, high=high,
                               ct=ct, rating=rating, predicted=round(predicted, 4), after=round(after, 3)))
    return dict(current=round(current, 3), charts=charts)


def register(bp, game, log, viewer, cols, limiter, client_ip):
    @bp.get("/news")
    def news():
        with game_ro_session(game()) as conn:
            row = conn.execute("SELECT body FROM portal_news WHERE id=1").fetchone() if ready(conn) else None
            return jsonify(body=row[0] if row else "")

    @bp.post("/join")
    def join():
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not all(isinstance(data.get(k), str) for k in ("code", "name", "password")):
            return jsonify(message="请填写完整"), 400
        if not limiter.hit("join:" + client_ip()):
            return jsonify(message="尝试过于频繁"), 429
        digest = hashlib.sha256(data["code"].strip().encode()).hexdigest()
        try:
            with closing(open_game_rw(game())) as conn, conn:
                if not ready(conn) or not conn.execute("DELETE FROM portal_invite WHERE digest=? AND expires>?",
                                                       (digest, int(time.time()))).rowcount:
                    return jsonify(message="邀请码无效或已过期"), 400
                if conn.execute("SELECT 1 FROM user WHERE name=? COLLATE NOCASE OR user_code=?",
                                (data["name"].strip(), data["name"].strip())).fetchone():
                    raise ValueError("name taken")
                provision_account(conn.cursor(), data["name"], data["password"])
        except (ValidationError, ValueError, sqlite3.IntegrityError):
            return jsonify(message="请检查用户名是否可用及密码格式"), 400
        return jsonify(ok=True)

    @bp.post("/studio/profile")
    def decorate():
        with closing(open_game_rw(game())) as conn, conn:
            sess, _ = viewer(conn)
            if not sess or not verify_csrf(sess):
                return jsonify(message="请重新登录"), 403
            data = request.get_json(silent=True)
            if (not isinstance(data, dict) or not isinstance(data.get("bio"), str) or len(data["bio"]) > 80
                    or data.get("palette") not in ("default", "sky", "rose")
                    or data.get("badge") not in ("", "PM", "FR", "EX+")):
                return jsonify(message="资料无效"), 400
            conn.execute("INSERT OR REPLACE INTO portal_profile VALUES(?,?,?,?)",
                         (sess.user_id, data["bio"].strip(), data["palette"], data["badge"]))
            return jsonify(ok=True)

    @bp.get("/studio")
    def studio_data():
        with game_ro_session(game()) as conn:
            sess, _ = viewer(conn)
            if not sess:
                return jsonify(message="请先登录"), 401
            uid = sess.user_id
            score = request.args.get("score", 9800000, type=int)
            if not 0 <= score <= 10000000:
                return jsonify(message="分数应在 0 到 10000000 之间"), 400
            result = analysis(conn, uid, cols, score, int(request.args.get("clear") != "0"))
            if "simulate" in request.args:
                return jsonify(result)
            result["profile"] = profile(conn, uid)
            friends = conn.execute("""SELECT u.name,u.user_code,
                CASE WHEN coalesce(u.is_hide_rating,0)=0 THEN u.rating_ptt END AS ptt,
                (SELECT max(b.time_played) FROM best_score b WHERE b.user_id=u.user_id) AS recent
                FROM friend f JOIN user u ON u.user_id=f.user_id_other WHERE f.user_id_me=?
                AND u.is_profile_public=1 AND coalesce(u.ban_flag,0)=0 ORDER BY ptt DESC""", (uid,))
            result["friends"] = [dict(r) for r in friends]
        result["history"] = []
        result["plays"] = []
        if log().is_file():
            with closing(sqlite3.connect(log().as_uri() + "?mode=ro", uri=True)) as db:
                result["history"] = db.execute("SELECT time,rating_ptt FROM user_rating WHERE user_id=? ORDER BY time", (uid,)).fetchall()
                result["plays"] = db.execute("SELECT song_id,difficulty,time_played,score FROM user_score WHERE user_id=? ORDER BY time_played", (uid,)).fetchall()
        return jsonify(result)
