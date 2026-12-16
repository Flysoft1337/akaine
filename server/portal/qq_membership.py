"""Reconcile only invitation identities, never persist the full QQ roster."""
import hmac
import sqlite3
import time
from contextlib import closing

from .auth import revoke_user_sessions

GRACE = 300


def identity_for(key, qq):
    return hmac.digest(key, f"qq:{qq}".encode(), "sha256").hex()


def verified_roster(info, members, group, bot):
    if not isinstance(info, dict) or str(info.get("group_id")) != group:
        return None
    if not isinstance(members, list) or len(members) != info.get("member_count"):
        return None
    ids = set()
    for member in members:
        if not isinstance(member, dict) or str(member.get("group_id")) != group:
            return None
        uid = str(member.get("user_id"))
        if not uid.isascii() or not uid.isdigit() or not 5 <= len(uid) <= 12 or uid in ids:
            return None
        ids.add(uid)
    return ids if bot in ids else None


def log(db, identity, action, actor="SnowLuma"):
    db.execute("INSERT INTO portal_qq_log(stamp,identity,action,actor) VALUES(unixepoch(),?,?,?)",
               (identity, action, actor))


def manage(db, action, identity, actor):
    db.execute("BEGIN IMMEDIATE")
    if action in ("enable", "disable"):
        enabled = int(action == "enable")
        if not db.execute("UPDATE portal_qq_policy SET enabled=? WHERE id=1 AND enabled<>?",
                          (enabled, enabled)).rowcount:
            return
        db.execute("UPDATE portal_qq_state SET paused=0,due=NULL")
        log(db, None, "启用自动暂停" if enabled else "关闭自动暂停并解除群限制", actor)
        return
    changes = {
        "release": ("paused=0,due=NULL,released=1", "手动放行至下次入群"),
        "allow": ("exempt=1,paused=0,due=NULL", "加入白名单"),
        "remove": ("exempt=0,released=0", "移出白名单"),
    }
    if action not in changes:
        raise ValueError()
    fields, label = changes[action]
    if not db.execute(f"UPDATE portal_qq_state SET {fields} WHERE identity=?", (identity,)).rowcount:
        raise ValueError()
    log(db, identity, label, actor)


def reconcile(database, key, members=None, departed=None, now=None):
    # A notice starts the grace period. Only a fresh complete roster can suspend.
    now = int(time.time()) if now is None else now
    roster = {identity_for(key, uid): uid[-4:] for uid in members} if members is not None else None
    with closing(sqlite3.connect(database, uri=True, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        enabled = db.execute("SELECT enabled FROM portal_qq_policy WHERE id=1").fetchone()[0]
        if roster is not None:
            db.execute("UPDATE portal_qq_policy SET checked=? WHERE id=1", (now,))
        db.execute("INSERT OR IGNORE INTO portal_qq_state(identity) SELECT identity FROM portal_qq_invite")
        rows = db.execute("""SELECT s.*, q.user_id,q.digest,i.expires FROM portal_qq_state s
                JOIN portal_qq_invite q USING(identity) LEFT JOIN portal_invite i ON i.digest=q.digest
                WHERE q.user_id IS NOT NULL OR i.expires>?""", (now,)).fetchall()
        for r in rows:
            ident, uid = r["identity"], r["user_id"]
            if roster is None and ident != departed:
                continue
            if roster is not None and ident in roster:
                if r["present"] != 1 or not r["suffix"]:
                    db.execute("""UPDATE portal_qq_state SET present=1,due=NULL,paused=0,
                               released=0,suffix=? WHERE identity=?""", (roster[ident], ident))
                    log(db, ident, "重新入群，解除群限制" if r["paused"] else "已确认在群")
                continue
            if r["present"] != 0:
                db.execute("UPDATE portal_qq_state SET present=0 WHERE identity=?", (ident,))
                log(db, ident, "退群通知" if roster is None else "核验不在群")
            if not enabled or r["exempt"] or r["released"] or r["paused"]:
                continue
            if uid is None:
                db.execute("DELETE FROM portal_invite WHERE digest=?", (r["digest"],))
                db.execute("INSERT INTO portal_invite_history VALUES(?,?,?,?,NULL)",
                           (r["digest"], r["expires"], "已撤销", now))
                log(db, ident, "撤销未使用邀请码")
            elif r["due"] is None:
                db.execute("UPDATE portal_qq_state SET due=? WHERE identity=?", (now+GRACE, ident))
                log(db, ident, "进入 5 分钟宽限期")
            elif roster is not None and now >= r["due"]:
                db.execute("UPDATE portal_qq_state SET paused=1,due=NULL WHERE identity=?", (ident,))
                db.execute("DELETE FROM login WHERE user_id=?", (uid,))
                db.execute("DELETE FROM api_login WHERE user_id=?", (uid,))
                revoke_user_sessions(uid)
                log(db, ident, "宽限期结束，暂停账号")
        due = db.execute("SELECT min(due) FROM portal_qq_state").fetchone()[0]
        return due
