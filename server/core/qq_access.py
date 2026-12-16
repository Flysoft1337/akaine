"""Membership holds are independent of game bans and passwords."""
import sqlite3


def suspended(db, uid):
    try:
        return db.execute("""SELECT 1 FROM portal_qq_invite q
            JOIN portal_qq_state s USING(identity) WHERE q.user_id=? AND s.paused=1""", (uid,)).fetchone() is not None
    except sqlite3.OperationalError as exc:
        if str(exc) not in ("no such table: portal_qq_invite", "no such table: portal_qq_state"):
            raise
        return False


def token_owner(cursor, token):
    # The bot revokes sessions in another process. Never cache bound accounts.
    try:
        cursor.execute("""SELECT l.user_id,q.identity FROM login l
            LEFT JOIN portal_qq_invite q ON q.user_id=l.user_id
            LEFT JOIN portal_qq_state s ON s.identity=q.identity
            WHERE l.access_token=? AND coalesce(s.paused,0)=0""", (token,))
    except sqlite3.OperationalError as exc:
        if str(exc) not in ("no such table: portal_qq_invite", "no such table: portal_qq_state"):
            raise
        cursor.execute("SELECT user_id,NULL FROM login WHERE access_token=?", (token,))
    return cursor.fetchone()
