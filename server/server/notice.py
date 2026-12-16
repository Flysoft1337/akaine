"""Game-facing announcement feed for the client's native notice dialog.

`GET /notice/me` answers with the newest published notice, or `ver: 0` when nothing is
published. The client stores the last `ver` it dismissed with「不再显示」, so dismissal is
per notice: republishing bumps `ver` and reaches everyone again.

The table is created by portal/studio.sql and may legitimately be absent on a database
that has never run the portal migration, so a missing table is reported as "no notice"
rather than a 500.
"""

import sqlite3

from flask import Blueprint, jsonify

from core.constant import Constant
from core.sql import Connect

bp = Blueprint("notice", __name__, url_prefix="/notice")

EMPTY = {"success": True, "data": {"ver": 0, "title": "", "body": ""}}


@bp.route("/me", methods=["GET"])
def notice_me():
    row = None
    with Connect(Constant.SQLITE_DATABASE_PATH) as c:
        try:
            c.execute("SELECT ver, title, body, updated FROM client_notice "
                      "ORDER BY ver DESC LIMIT 1")
            row = c.fetchone()
        except sqlite3.OperationalError:
            return jsonify(EMPTY)
    if not row:
        return jsonify(EMPTY)
    return jsonify({"success": True, "data": {
        "ver": int(row[0]),
        "title": row[1] or "",
        "body": row[2] or "",
        "updated": int(row[3] or 0),
    }})
