import hashlib
import json
import os
import secrets
import sqlite3
import ssl
import time
from contextlib import closing
from pathlib import Path

from flask import g, abort, flash, redirect, render_template, request, url_for

from core.constant import Constant
from core.progression import reward_settings, save_reward_settings
from portal.auth import open_game_rw
from web.admin_ops import send_fragment_present, kick_user_sessions
from web.login import login_required


def save_game_notice(conn, title, body):
    # Devices can retain the dismissed test version 1 even after withdrawal.
    conn.execute("CREATE TABLE IF NOT EXISTS client_notice_counter("
                 "id INTEGER PRIMARY KEY CHECK(id=1), ver INTEGER NOT NULL)")
    conn.execute("INSERT OR IGNORE INTO client_notice_counter VALUES(1,1)")
    conn.execute("UPDATE client_notice_counter SET ver="
                 "MAX(ver,COALESCE((SELECT MAX(ver) FROM client_notice),0))+?",
                 (int(bool(body)),))
    if not body:
        conn.execute("DELETE FROM client_notice")
        return 0
    ver = conn.execute("SELECT ver FROM client_notice_counter WHERE id=1").fetchone()[0]
    conn.execute("INSERT INTO client_notice VALUES(?,?,?,?)", (ver, title, body, int(time.time())))
    return ver


def system_stats():
    stats = {}
    try:
        mem = {k.rstrip(":"): int(v) for k, v, *_ in (line.split() for line in Path("/proc/meminfo").read_text().splitlines())}
        stats["可用内存"] = str(mem["MemAvailable"] // 1024) + " MiB"
        stats["CPU 负载 · 1 分钟"] = str(round(os.getloadavg()[0], 2))
        def sample():
            rows = [line.split(":")[1].split() for line in Path("/proc/net/dev").read_text().splitlines()[2:]
                    if line.split(":")[0].strip() != "lo"]
            cpu = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
            return time.monotonic(), sum(cpu), cpu[3]+cpu[4], [sum(int(r[i]) for r in rows) for i in (0, 8)]
        start, total, idle, net = sample()
        time.sleep(.15)
        end, total2, idle2, net2 = sample()
        if total2 > total:
            stats["CPU 使用率"] = f"{100*(1-(idle2-idle)/(total2-total)):.1f}%"
        stats["入站 / 出站 Mbps"] = " / ".join(f"{(b-a)*8/(end-start)/1e6:.2f}" for a,b in zip(net, net2))
    except OSError:
        pass
    try:
        from cryptography import x509
        pem = ssl.get_server_certificate(("127.0.0.1", 443), timeout=1)
        cert = x509.load_pem_x509_certificate(pem.encode())
        stats["本机默认证书到期 UTC"] = cert.not_valid_after_utc.strftime("%Y-%m-%d %H:%M")
    except (ImportError, OSError, ValueError, AttributeError):
        stats["本机默认证书到期 UTC"] = "无法读取"
    return stats


def inventory(target):
    root = Path(Constant.SONG_FILE_FOLDER_PATH).resolve()
    manifest = root.parent / "song_metadata.json"
    if not manifest.is_file():
        return [], ["缺少 song_metadata.json"]
    catalog = json.loads(manifest.read_text("utf8"))
    if target is None:
        return sorted(catalog), []
    issues = []
    for song, entry in catalog.items():
        if target and target != song:
            continue
        for name in entry["files"]:
            path = (root / song / name).resolve()
            if not path.is_relative_to(root) or not path.is_file() or not path.stat().st_size:
                issues.append(f"{song}/{name} 缺失或为空")
            elif target:
                with path.open("rb") as fp:
                    md5 = hashlib.md5()
                    for block in iter(lambda: fp.read(262144), b""):
                        md5.update(block)
                    if md5.hexdigest() != entry["hashes"].get(name):
                        issues.append(f"{song}/{name} MD5 不符")
    return sorted(catalog), issues


def register(bp):
    @bp.route("/qq-members", methods=["GET", "POST"])
    @login_required
    def qq_members():
        from portal.qq_membership import manage
        with closing(open_game_rw(Constant.SQLITE_DATABASE_PATH)) as db, db:
            if request.method == "POST":
                try:
                    manage(db, request.form.get("action"), request.form.get("identity"),
                           str(g.user["username"]))
                except ValueError:
                    abort(400)
                return redirect(url_for("index.qq_members"), code=303)
            policy = db.execute("""SELECT enabled,datetime(checked,'unixepoch','+8 hours') AS checked
                                 FROM portal_qq_policy WHERE id=1""").fetchone()
            rows = db.execute("""SELECT s.*, u.name, q.user_id,
                      datetime(s.due,'unixepoch','+8 hours') AS deadline
                      FROM portal_qq_state s JOIN portal_qq_invite q USING(identity)
                      LEFT JOIN user u ON u.user_id=q.user_id WHERE q.user_id IS NOT NULL
                      ORDER BY s.paused DESC, s.due DESC, u.name""").fetchall()
            events = db.execute("""SELECT datetime(l.stamp,'unixepoch','+8 hours') AS stamp,
                      u.name,s.suffix,l.action,l.actor FROM portal_qq_log l
                      LEFT JOIN portal_qq_state s USING(identity) LEFT JOIN portal_qq_invite q USING(identity)
                      LEFT JOIN user u ON u.user_id=q.user_id ORDER BY l.id DESC LIMIT 100""").fetchall()
        return render_template("web/qq_members.html", policy=policy, rows=rows, events=events), 200, {
            "Cache-Control": "private, no-store"}

    @bp.get("/performance")
    @login_required
    def performance():
        from core.query_metrics import recent_queries
        from portal.performance import measurements
        from portal.telemetry import resource_history

        hours = request.args.get("hours",24,type=int)
        if hours not in (1,24,168):
            abort(400)
        try:
            charts = resource_history(hours)
        except sqlite3.Error:
            charts = []
        try:
            result, stamp = Path("/var/lib/arclight-verify/latest").read_text().split()
            check = ("通过" if result=="ok" else "失败") + time.strftime(" · %Y-%m-%d %H:%M", time.gmtime(int(stamp)+28800))
        except (OSError,ValueError):
            check = "暂无校验结果"
        return render_template("web/performance.html", charts=charts, hours=hours,
                               rows=measurements.summary(), queries=recent_queries(), check=check), 200, {"Cache-Control":"private, no-store"}

    @bp.route("/operations", methods=["GET", "POST"])
    @login_required
    def operations():
        codes = []
        issued = None
        with closing(open_game_rw(Constant.SQLITE_DATABASE_PATH)) as conn:
            if request.method == "POST":
                action = request.form.get("action")
                with conn:
                    if action == "memory-settings":
                        try:
                            save_reward_settings(conn, request.form.get("per_clear", type=int),
                                                 request.form.get("bonus", type=int))
                        except ValueError:
                            abort(400)
                        flash("源点奖励已保存")
                        return redirect(url_for("index.operations", _anchor="memories"), code=303)
                    if action == "export":
                        from portal.player_export import download_player
                        return download_player(conn, request.form.get("uid", type=int))
                    elif action == "import":
                        from portal.player_import import MAX_FILE_BYTES, PlayerImportError, preview_import
                        upload = request.files.get("file")
                        if upload is None:
                            abort(400)
                        raw = upload.read(MAX_FILE_BYTES + 1)
                        if len(raw) > MAX_FILE_BYTES:
                            flash("导入文件超过 32 MiB 上限")
                            return redirect(url_for("index.operations"), code=303)
                        try:
                            preview, digest = preview_import(conn, json.loads(raw))
                        except (PlayerImportError, ValueError, UnicodeDecodeError) as exc:
                            flash(f"导入文件无效：{exc}")
                            return redirect(url_for("index.operations"), code=303)
                        return render_template("web/player_import.html", preview=preview, digest=digest), 200, {"Cache-Control": "private, no-store"}
                    elif action == "import-apply":
                        from portal.player_import import PlayerImportError, apply_import
                        try:
                            summary = apply_import(conn, request.form.get("digest", ""), request.form.get("uid", type=int))
                        except PlayerImportError as exc:
                            flash(str(exc))
                            return redirect(url_for("index.operations"), code=303)
                        except sqlite3.Error:
                            flash("数据库写入失败，已回滚，请稍后重试")
                            return redirect(url_for("index.operations"), code=303)
                        flash(f"已回灌玩家 #{summary['uid']}（{sum(summary['tables'].values())} 行，踢出 {summary['kicked']} 条游戏会话）")
                        return redirect(url_for("index.operations"), code=303)
                    elif action == "notice":
                        body = request.form.get("body","").strip()
                        if not 1 <= len(body) <= 500:
                            abort(400)
                        conn.execute("INSERT INTO portal_notice(body,created) VALUES(?,?)",(body,int(time.time())))
                    elif action == "news":
                        body = request.form.get("body", "").strip()
                        if len(body) > 1000:
                            abort(400)
                        conn.execute("INSERT OR REPLACE INTO portal_news VALUES(1,?)", (body,))
                    elif action == "game-notice":
                        # 游内原生公告：空内容 = 撤下；否则 ver+1 重新发布，已“不再显示”的玩家会再次看到
                        title = request.form.get("gtitle", "").strip()
                        body = request.form.get("gbody", "").strip()
                        if len(title) > 60 or len(body) > 2000:
                            abort(400)
                        nxt = save_game_notice(conn, title, body)
                        if nxt:
                            flash(f"游内公告已发布：v{nxt}")
                            return redirect(url_for("index.operations"), code=303)
                    elif action == "invite":
                        issued = request.form.get("invite_nonce","")
                        count = request.form.get("count",type=int)
                        if not count or not 1 <= count <= 100 or len(issued)!=32 or any(c not in "0123456789abcdef" for c in issued):
                            abort(400)
                        conn.execute("BEGIN IMMEDIATE")
                        if conn.execute("SELECT 1 FROM portal_invite_batch WHERE batch_id=?", (issued,)).fetchone():
                            flash("本批邀请码已生成，未重复发码。请查看批次记录。")
                            return redirect(url_for("index.operations"),code=303)
                        hours = request.form.get("hours", "24")
                        label = request.form.get("label", "").strip()
                        if not hours.isascii() or not hours.isdigit() or len(hours)>3 or not 1 <= int(hours) <= 720 or len(label)>40:
                            abort(400)
                        conn.execute("INSERT INTO portal_invite_label VALUES(?,?)", (issued,label))
                        expires = int(time.time()) + int(hours)*3600
                        for position in range(1,count+1):
                            code = secrets.token_urlsafe(20)
                            digest = hashlib.sha256(code.encode()).hexdigest()
                            conn.execute("INSERT INTO portal_invite VALUES(?,?)", (digest,expires))
                            conn.execute("INSERT INTO portal_invite_batch VALUES(?,?,?)", (digest,issued,position))
                            codes.append(code)
                    elif action == "revoke":
                        digest = request.form.get("digest")
                        batch_id = request.form.get("batch_id")
                        now = int(time.time())
                        if batch_id and not digest:
                            where = "expires>? AND digest IN (SELECT digest FROM portal_invite_batch WHERE batch_id=?)"
                            args = (now,batch_id)
                        elif digest and not batch_id:
                            where = "expires>? AND (digest=? OR ?='all')"
                            args = (now,digest,digest)
                        else:
                            abort(400)
                        conn.execute("INSERT INTO portal_invite_history SELECT digest,expires,'已撤销',?,NULL FROM portal_invite WHERE "+where, (now,*args))
                        conn.execute("DELETE FROM portal_invite WHERE "+where,args)
                    elif action in ("gift","kick"):
                        ids = set(request.form.getlist("players", type=int))
                        amount = request.form.get("amount", type=int)
                        if not ids or len(ids)>100 or (action=="gift" and (not amount or not 1 <= amount <= 9999)) or not request.form.get("confirm"):
                            abort(400)
                        nonce = request.form.get("nonce","")
                        if len(nonce)!=32:
                            abort(400)
                        actor = str(g.user.get("username","admin") if isinstance(g.user,dict) else g.user)
                        if not conn.execute("INSERT OR IGNORE INTO portal_batch VALUES(?,?,?,?)",
                                            (nonce,int(time.time()),actor,"")).rowcount:
                            flash("这批操作已经处理，请查看执行记录。")
                            return redirect(url_for("index.operations"),code=303)
                        selected = [(i,conn.execute("SELECT name FROM user WHERE user_id=?", (i,)).fetchone()) for i in sorted(ids)]
                        if any(not row for _,row in selected):
                            abort(400)
                        details = []
                        for uid,row in selected:
                            if action == "kick":
                                removed = kick_user_sessions(conn.cursor(), uid)
                                result = f"清理 {removed} 条登录及令牌记录，门户会话已失效"
                            else:
                                pid,_ = send_fragment_present(conn.cursor(), amount, uid)
                                result = f"发放 {amount} 残片 · {pid}"
                            details.append(f"{row[0]} (#{uid}) · {result}")
                        conn.execute("UPDATE portal_batch SET details=? WHERE nonce=?", ("\n".join(details),nonce))
                    else:
                        abort(400)
                if not codes:
                    flash("操作完成")
                    return redirect(url_for("index.operations"), code=303)
            players = conn.execute("SELECT user_id,name FROM user ORDER BY name").fetchall()
            names = dict(players)
            rewards = reward_settings(conn)
            news = conn.execute("SELECT body FROM portal_news WHERE id=1").fetchone()
            try:
                gnotice = conn.execute(
                    "SELECT ver, title, body, datetime(updated,'unixepoch','+8 hours') "
                    "FROM client_notice ORDER BY ver DESC LIMIT 1").fetchone()
            except sqlite3.OperationalError:
                gnotice = None
            signups = dict(conn.execute("""SELECT date(join_date/1000,'unixepoch','+8 hours'),count(*) FROM user GROUP BY 1"""))
            pending = conn.execute("SELECT count(*) FROM portal_invite WHERE expires>?", (int(time.time()),)).fetchone()[0]
            labels = dict(conn.execute("SELECT batch_id,label FROM portal_invite_label"))
            groups = {}
            rows = conn.execute("""WITH records AS (
                SELECT digest,expires,CASE WHEN expires>? THEN '可使用' ELSE '已过期' END AS state,
                    NULL AS account,NULL AS changed FROM portal_invite
                UNION ALL SELECT digest,expires,state,account,changed FROM portal_invite_history)
                SELECT b.batch_id,b.position,r.digest,datetime(r.expires,'unixepoch','+8 hours'),r.state,
                       r.account,datetime(r.changed,'unixepoch','+8 hours')
                FROM records r LEFT JOIN portal_invite_batch b ON b.digest=r.digest
                ORDER BY r.expires DESC,b.batch_id,b.position""",(int(time.time()),))
            for batch_id,pos,digest,expiry,state,account,changed in rows:
                group = groups.setdefault(batch_id,dict(label=labels.get(batch_id),expiry=expiry,records=[],available=0,used=0,revoked=0,expired=0))
                group[{"可使用":"available","已使用":"used","已撤销":"revoked","已过期":"expired"}[state]] += 1
                group["records"].append((pos,digest,expiry,state,account,changed))
            batches = conn.execute("SELECT datetime(created,'unixepoch','+8 hours'),actor,details FROM portal_batch ORDER BY rowid DESC LIMIT 20").fetchall()
        days, flags = [], []
        path = Path(Constant.SQLITE_LOG_DATABASE_PATH).resolve()
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                rows = db.execute("""WITH recent AS (SELECT user_id,song_id,score,
                    CASE WHEN time_played>100000000000 THEN time_played/1000 ELSE time_played END AS t
                    FROM user_score WHERE time_played>=?)
                    SELECT *,lag(t) OVER (PARTITION BY user_id ORDER BY t) AS prev FROM recent WHERE t>=? ORDER BY t DESC""",
                    (int(time.time())-31*86400,)*2)
                counts = {}
                for r in rows:
                    day = time.strftime("%Y-%m-%d", time.gmtime(r["t"]+28800))
                    active, n = counts.get(day, (set(),0))
                    active.add(r["user_id"])
                    counts[day] = active, n+1
                    reason = "分数越界" if not 0 <= r["score"] <= 10100000 else "间隔不足 15 秒" if r["prev"] and r["t"]-r["prev"]<15 else ""
                    if reason and len(flags)<100:
                        flags.append((time.strftime("%m-%d %H:%M:%S", time.gmtime(r["t"]+28800)), names.get(r["user_id"], "已删除"), r["song_id"], r["score"], reason))
                for i in range(30):
                    day = time.strftime("%Y-%m-%d", time.gmtime(time.time()+28800-i*86400))
                    active, n = counts.get(day, (set(),0))
                    days.append((day,len(active),signups.get(day,0),n))
        target = request.args.get("song")
        songs, issues = inventory(target)
        if target and target not in songs:
            abort(400)
        from portal.telemetry import report
        response = render_template("web/operations.html", traffic=report(True), **dict(players=players, news=news, gnotice=gnotice, rewards=rewards, pending=pending, codes=codes,
            issued=issued,groups=groups,invite_nonce=secrets.token_hex(16),batches=batches,nonce=secrets.token_hex(16),days=days, flags=flags, stats=system_stats(), songs=songs, issues=issues, target=target))
        return response, 200, {"Cache-Control":"private, no-store"}
