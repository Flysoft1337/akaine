"""Issue one revocable invitation per QQ identity, without storing QQ numbers."""
import hashlib
import hmac
import secrets
import sqlite3
import time
from contextlib import closing

from .qq_membership import identity_for

COMMANDS = {"/申请邀请码", "/我的邀请码", "/我的绑定", "/注册帮助", "/我的主页"}
HELP = "群内发送 /申请邀请码，打开私聊链接设置账号密码。/我的邀请码 可重发有效链接，/我的绑定 可查询绑定。请勿转发链接。"


def handle_command(database, key, qq, command, portal):
    if command == "/注册帮助":
        return HELP
    identity = identity_for(key, qq)

    def make_code(nonce):
        return hmac.digest(key, f"invite:{identity}:{nonce}".encode(), "sha256").hex()[:32]

    with closing(sqlite3.connect(database, uri=True, timeout=4)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        row = db.execute("""SELECT q.user_id, u.name, q.nonce, i.expires, q.digest
            FROM portal_qq_invite q LEFT JOIN user u ON q.user_id=u.user_id
            LEFT JOIN portal_invite i ON i.digest=q.digest WHERE q.identity=?""", (identity,)).fetchone()
        if command == "/我的主页":
            if row and row[1]:
                return f"登录绑定的游戏账号后查看个人主页\n{portal}/me"
            return "未找到绑定账号。新玩家可发送 /申请邀请码，已有账号请联系管理员。"
        if row and row[0] is not None:
            return "已绑定游戏账号 " + row[1] if row[1] else "已有绑定记录，请联系管理员。"
        if command == "/我的绑定":
            return "尚未绑定游戏账号。"
        if row and row[3] and row[3] > now:
            code = make_code(row[2])
            if hashlib.sha256(code.encode()).hexdigest() != row[4]:
                raise RuntimeError("Invitation key mismatch")
        elif command == "/申请邀请码":
            db.execute("""INSERT INTO portal_qq_state(identity, suffix, present) VALUES(?,?,1)
                          ON CONFLICT(identity) DO UPDATE SET present=1, released=0, due=NULL""",
                       (identity, qq[-4:]))
            nonce = secrets.token_hex(16)
            code = make_code(nonce)
            digest = hashlib.sha256(code.encode()).hexdigest()
            if row and row[3] is not None:
                db.execute("DELETE FROM portal_invite WHERE digest=?", (row[4],))
                db.execute("INSERT INTO portal_invite_history VALUES(?,?,?,?,NULL)",
                           (row[4], row[3], "已过期", now))
            db.execute("INSERT INTO portal_invite VALUES(?,?)", (digest, now + 86400))
            db.execute("INSERT INTO portal_invite_label VALUES(?,?)", (nonce, "QQ 群申请"))
            db.execute("INSERT INTO portal_invite_batch VALUES(?,?,1)", (digest, nonce))
            db.execute("""INSERT INTO portal_qq_invite(identity,nonce,digest) VALUES(?,?,?)
                          ON CONFLICT(identity) DO UPDATE SET nonce=excluded.nonce, digest=excluded.digest""",
                       (identity, nonce, digest))
        else:
            return "暂无有效邀请码，请在群内发送 /申请邀请码。"
    return f"Arclight 一次性注册链接（首次申请后 24 小时内有效，请勿转发）\n{portal}/join#invite={code}\n如链接打不开，可手动输入邀请码：{code}"
