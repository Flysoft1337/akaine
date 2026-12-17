"""Read-only portal commands for the existing OneBot connection."""
import base64
import json
from functools import cache
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit, unquote

from .qq_membership import identity_for
from .routes import _format_ptt, _load_renderers
from web.admin_ops import parse_ban_status
from aiohttp import ClientSession, ClientTimeout, ClientError

SCORES = {"/B50", "/最近", "/PTT"}
PUBLIC = {"/帮助", "/下载", "/服况", "/联机", "/查定数"}


@cache
def ins_songs():
    path = Path(__file__).resolve().parents[1] / "database/songs/songlist"
    songs = json.loads(path.read_bytes())["songs"]
    return {s["id"] for s in songs if any(
        d["ratingClass"] == 3 and d.get("ratingClassAlias") == 1 for d in s["difficulties"]
    )}


def chart_label(song_id, key):
    if key.lower() in ("byn", "byd"):
        return "INS" if song_id in ins_songs() else "BYD"
    return key.upper()


async def fetch_portal(path, **params):
    async with ClientSession(timeout=ClientTimeout(total=5)) as client:
        async with client.get("http://127.0.0.1:18082/portal/api/" + path, params=params,
                              allow_redirects=False) as response:
            response.raise_for_status()
            return await response.json()


async def public_reply(command, portal):
    if command == "/帮助":
        return (
            "Arclight 群助手\n"
            "群里直接发指令，无需 @\n\n"
            "【常用】群内回复\n"
            "/下载　/服况　/联机\n"
            "/查定数 曲名或歌曲 ID\n\n"
            "【查分】私聊回复 · 需绑定\n"
            "/B50　/最近　/PTT\n\n"
            "【账号】私聊回复\n"
            "/申请邀请码　/我的邀请码\n"
            "/我的绑定　/我的主页\n"
            "/注册帮助"
        )
    if command == "/下载":
        return f"Arclight 安卓客户端下载与安装说明\n{portal}/download"
    try:
        if command == "/服况":
            health = await fetch_portal("health")
            status = "维护中" if health["maintenance"] else "在线" if health["database"] else "数据库异常"
            return f"游戏服务 · {status}\n{portal}/status"
        if command == "/联机":
            result = await fetch_portal("linkplay/rooms")
            status = {"online": "在线", "disabled": "未启用", "offline": "离线"}.get(result["status"], "未知")
            count = f" · {len(result['rooms'])} 个房间" if result["status"] == "online" else ""
            return f"Link Play · {status}{count}\n{portal}/linkplay"
        query = command.removeprefix("/查定数").strip()
        if not query:
            return "用法：/查定数 曲名或歌曲 ID，例如 /查定数 Fracture Ray"
        result = await fetch_portal("charts", q=query, per_page=5)
        lines = []
        for row in result["items"]:
            values = "  ".join(f"{chart_label(row['song_id'], key)} {value:.1f}" for key in ("pst","prs","ftr","byn","etr")
                               if (value := row["ratings"].get(key)) is not None)
            lines.append(f"{row['title']}\n{values}")
        if result["total"] > 5:
            lines.append(f"共 {result['total']} 首，仅显示前 5 首。请补充关键词。")
        return "\n".join(lines) or "未找到曲目，请尝试歌曲 ID。"
    except (ClientError, TimeoutError, ValueError, KeyError, TypeError):
        return f"暂时无法查询，请稍后重试。\n{portal}/status"


def score_reply(database, key, qq, command):
    """Resolve only the sender's binding. No player identifier comes from the message."""
    with closing(sqlite3.connect(database, uri=True, timeout=4)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("""SELECT u.user_id,u.name,u.rating_ptt,u.password,u.ban_flag,s.paused
            FROM portal_qq_invite q JOIN user u ON u.user_id=q.user_id
            LEFT JOIN portal_qq_state s ON s.identity=q.identity
            WHERE q.identity=?""", (identity_for(key, qq),)).fetchone()
        if not row:
            return "当前 QQ 尚未绑定游戏账号。新玩家请发送 /申请邀请码，已有账号请联系管理员。"
        if row["paused"] or parse_ban_status(row["password"], row["ban_flag"])["is_banned"]:
            return "账号已暂停或封禁，暂时无法查分。"
        uid = row["user_id"]
        if command == "/PTT":
            ptt = row["rating_ptt"]
            return f"{row['name']} · PTT {_format_ptt(float(ptt)) if ptt is not None else '--'}"
    root = Path(__file__).resolve().parents[1]
    path = Path(unquote(urlsplit(str(database)).path)) if str(database).startswith("file:") else Path(database)
    renderer, _, core = _load_renderers(root, root / "assets")
    if command == "/最近":
        scores = core.BotRepository(path, ":memory:").get_recent_scores(uid, limit=5)
        if not scores:
            return "暂无最近游玩记录。"
        lines = [f"{row['name']} · 最近 {len(scores)} 次游玩（北京时间）"]
        for score in scores:
            stamp = core.normalize_timestamp_seconds(score.time_played)
            when = time.strftime("%m-%d %H:%M", time.gmtime(stamp + 28800)) if stamp else "--"
            lines.append(f"{when}  {score.song_title or score.song_id} [{chart_label(score.song_id, score.difficulty)}]\n"
                         f"{score.score:,} · {score.clear_type} · 单曲 {score.rating:.3f}")
        return "\n".join(lines)
    if command != "/B50":
        raise ValueError("Unknown score command")
    try:
        image = renderer.render_b30n2(path, uid, show_hidden_ptt=True)
    except core.ValidationError:
        return "暂无可生成 B50 的成绩。"
    return [{"type": "image", "data": {"file": "base64://" + base64.b64encode(image).decode("ascii")}}]
