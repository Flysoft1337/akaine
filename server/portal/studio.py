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
    predictions = {}
    for row in conn.execute("SELECT song_id,name," + ",".join(cols) + " FROM chart ORDER BY name"):
        for diff, raw in enumerate(row[2:]):
            if not raw or raw <= 0:
                continue
            key = row[0], diff
            high, rating, ct = best.get(key, (None, 0, None))
            cc = raw / 10
            # Outside the top 50, equal constants produce the same replacement.
            group = (raw, ratings.get(key))
            if group not in predictions:
                predicted = Score.calculate_rating(cc, score, clear)
                values = ratings.copy()
                values[key] = max(predicted, rating or 0)
                after = stored_potential(potential_v7(values.values())) / 100
                predictions[group] = predicted, after
            predicted, after = predictions[group]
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
                invite = conn.execute("DELETE FROM portal_invite WHERE digest=? AND expires>? RETURNING expires",
                                      (digest, int(time.time()))).fetchone() if ready(conn) else None
                if not invite:
                    return jsonify(message="邀请码无效或已过期"), 400
                if conn.execute("SELECT 1 FROM user WHERE name=? COLLATE NOCASE OR user_code=?",
                                (data["name"].strip(), data["name"].strip())).fetchone():
                    raise ValueError("name taken")
                account = provision_account(conn.cursor(), data["name"], data["password"])
                conn.execute("UPDATE portal_qq_invite SET user_id=?, bound_at=? WHERE digest=? AND user_id IS NULL",
                             (account["user_id"], int(time.time()), digest))
                conn.execute("INSERT INTO portal_invite_history VALUES(?,?,?,?,?)",
                             (digest, invite[0], "已使用", int(time.time()), data["name"].strip()))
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
        return jsonify(result)

    @bp.get("/studio/log")
    def records():
        with game_ro_session(game()) as conn:
            sess, _ = viewer(conn)
            if not sess:
                return jsonify(message="请先登录"), 401
            uid = sess.user_id
            mode = request.args.get("mode", "chart")
            if mode == "friends":
                friends = dict(conn.execute("""SELECT u.user_id,u.name FROM friend f JOIN user u
                    ON f.user_id_other=u.user_id WHERE f.user_id_me=? AND u.is_profile_public=1
                    AND coalesce(u.ban_flag,0)=0""", (uid,)))
                if not friends:
                    return jsonify(feed=[])
        if not log().is_file():
            return jsonify(message="暂无日志"), 404
        with closing(sqlite3.connect(log().resolve().as_uri()+"?mode=ro", uri=True)) as db:
            if mode == "friends":
                marks = ",".join("?" for _ in friends)
                rows = db.execute(f"""WITH latest AS (
                    SELECT user_id,song_id,difficulty,time_played,score FROM user_score
                    WHERE user_id IN ({marks}) ORDER BY time_played DESC LIMIT 30)
                    SELECT l.*, (SELECT max(s.score) FROM user_score s WHERE s.user_id=l.user_id
                    AND s.song_id=l.song_id AND s.difficulty=l.difficulty AND s.time_played<l.time_played)
                    FROM latest l ORDER BY time_played DESC""", tuple(friends))
                return jsonify(feed=[dict(name=friends[f], song=s, diff=d, time=t, score=v,
                    record=prev is not None and v>prev) for f,s,d,t,v,prev in rows])
            if mode == "report":
                from datetime import datetime, timezone, timedelta
                period = request.args.get("period","")
                try:
                    dt = datetime.strptime(period, "%Y" if len(period)==4 else "%Y-%m").replace(
                        tzinfo=timezone(timedelta(hours=8)))
                    end = dt.replace(year=dt.year+1,month=1) if len(period)==4 or dt.month==12 else dt.replace(month=dt.month+1)
                except ValueError:
                    return jsonify(message="无效日期"),400
                start, stop = int(dt.timestamp()),int(end.timestamp())
                args = (uid,start,stop,start*1000,stop*1000)
                rows = db.execute("""SELECT song_id,difficulty,time_played,score FROM user_score WHERE user_id=?
                    AND ((time_played>=? AND time_played<?) OR (time_played>=? AND time_played<?))
                    ORDER BY CASE WHEN time_played>100000000000 THEN time_played/1000 ELSE time_played END""", args)
                days, gains = {}, {}
                for song,diff,t,score in rows:
                    day = time.strftime("%Y-%m-%d", time.gmtime((t//1000 if t>10**11 else t)+28800))
                    days[day] = days.get(day,0)+1
                    key = f"{song}:{diff}"
                    first,best = gains.get(key,(score,score))
                    gains[key] = first,max(best,score)
                top = sorted(((b-a,k) for k,(a,b) in gains.items() if b>a),reverse=True)[:3]
                history = db.execute("""SELECT rating_ptt FROM user_rating WHERE user_id=? AND
                    ((time>=? AND time<?) OR (time>=? AND time<?))
                    ORDER BY CASE WHEN time>100000000000 THEN time/1000 ELSE time END""", args).fetchall()
                return jsonify(days=days,top=[dict(k=k,gain=g) for g,k in top],
                               change=round(history[-1][0]-history[0][0],3) if len(history)>1 else None)
            if mode == "count":
                return jsonify(count=db.execute("SELECT count(*) FROM user_score WHERE user_id=?", (uid,)).fetchone()[0])
            sql = "SELECT song_id,difficulty,time_played,score FROM user_score WHERE user_id=?"
            params = [uid]
            if mode != "export":
                sql += " AND song_id=? AND difficulty=?"
                params.extend([request.args.get("song"),request.args.get("diff",type=int)])
            return jsonify(plays=db.execute(sql+" ORDER BY time_played",params).fetchall())

    @bp.get("/history")
    def history():
        from .telemetry import report
        return jsonify(days=report())

    @bp.get("/messages")
    def messages():
        from core.sql import Connect
        from core.config_manager import Config
        with game_ro_session(game()) as conn:
            sess, _ = viewer(conn)
            if not sess:
                return jsonify(message="请重新登录"), 401
            uid = sess.user_id
            friends = conn.execute("""SELECT u.user_id,u.name FROM friend f JOIN user u ON u.user_id=f.user_id_me
                WHERE f.user_id_other=? AND NOT EXISTS(SELECT 1 FROM friend b
                WHERE b.user_id_me=? AND b.user_id_other=u.user_id)""",(uid,uid)).fetchall()
            news = conn.execute("SELECT body FROM portal_news WHERE id=1").fetchone()
            notices = conn.execute("SELECT id,body,created FROM portal_notice ORDER BY id DESC LIMIT 20").fetchall()
            gifts = conn.execute("""SELECT count(*) FROM user_present u JOIN present p ON p.present_id=u.present_id
                WHERE u.user_id=? AND p.expire_ts>?""",(uid,int(time.time()*1000))).fetchone()[0]
        invites = []
        with Connect(in_memory=True) as cursor:
            invites = cursor.execute("""SELECT sender_name,timestamp FROM notification
                WHERE user_id=? AND type='room_inv' AND timestamp>? ORDER BY timestamp DESC""",
                (uid,int(time.time()*1000)-Config.NOTIFICATION_EXPIRE_TIME)).fetchall()
        return jsonify(friends=[list(r) for r in friends],news=news[0] if news else "",
                       notices=[list(r) for r in notices],gifts=gifts,invites=invites)

    @bp.post("/messages/follow/<int:other>")
    def follow_back(other):
        from core.constant import Constant
        with closing(open_game_rw(game())) as conn, conn:
            sess, _ = viewer(conn)
            if not sess or not verify_csrf(sess):
                return jsonify(message="请重新登录"), 403
            uid = sess.user_id
            conn.execute("BEGIN IMMEDIATE")
            if uid==other or not conn.execute("SELECT 1 FROM friend WHERE user_id_me=? AND user_id_other=?", (other,uid)).fetchone():
                return jsonify(message="好友关系已变更"), 409
            if conn.execute("SELECT count(*) FROM friend WHERE user_id_me=?", (uid,)).fetchone()[0]>=Constant.MAX_FRIEND_COUNT:
                return jsonify(message="好友列表已满"), 409
            conn.execute("INSERT OR IGNORE INTO friend VALUES(?,?)",(uid,other))
            return jsonify(ok=True)

    @bp.get("/health")
    def health():
        from core import maintenance
        try:
            with game_ro_session(game()) as conn:
                database = bool(conn.execute("SELECT 1 FROM chart LIMIT 1").fetchone())
        except sqlite3.Error:
            database = False
        return jsonify(database=database, maintenance=maintenance.is_enabled())
