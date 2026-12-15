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
from portal.auth import open_game_rw
from web.admin_ops import send_fragment_present, kick_user_sessions
from web.login import login_required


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
    @bp.route("/operations", methods=["GET", "POST"])
    @login_required
    def operations():
        code = None
        with closing(open_game_rw(Constant.SQLITE_DATABASE_PATH)) as conn:
            if request.method == "POST":
                action = request.form.get("action")
                with conn:
                    if action == "news":
                        body = request.form.get("body", "").strip()
                        if len(body) > 1000:
                            abort(400)
                        conn.execute("INSERT OR REPLACE INTO portal_news VALUES(1,?)", (body,))
                    elif action == "invite":
                        code = secrets.token_urlsafe(20)
                        conn.execute("DELETE FROM portal_invite WHERE expires<=?", (int(time.time()),))
                        conn.execute("INSERT INTO portal_invite VALUES(?,?)", (hashlib.sha256(code.encode()).hexdigest(), int(time.time())+86400))
                    elif action == "revoke":
                        conn.execute("DELETE FROM portal_invite")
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
                if not code:
                    flash("操作完成")
                    return redirect(url_for("index.operations"), code=303)
            players = conn.execute("SELECT user_id,name FROM user ORDER BY name").fetchall()
            names = dict(players)
            news = conn.execute("SELECT body FROM portal_news WHERE id=1").fetchone()
            signups = dict(conn.execute("""SELECT date(join_date/1000,'unixepoch','+8 hours'),count(*) FROM user GROUP BY 1"""))
            pending = conn.execute("SELECT count(*) FROM portal_invite WHERE expires>?", (int(time.time()),)).fetchone()[0]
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
        response = render_template("web/operations.html", **dict(players=players, news=news, pending=pending, code=code,
            batches=batches,nonce=secrets.token_hex(16),days=days, flags=flags, stats=system_stats(), songs=songs, issues=issues, target=target))
        return response, 200, {"Cache-Control":"private, no-store"}
