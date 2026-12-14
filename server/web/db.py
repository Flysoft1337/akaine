from __future__ import annotations

import math


def open_db():
    """Return a database connection via web.index.Connect so test patches apply uniformly."""
    import web.index as index_mod

    return index_mod.Connect()


def is_number(s) -> bool:
    try:
        return math.isfinite(float(s))
    except (TypeError, ValueError):
        return False


def find_user_id(c, name: str, user_code: str):
    if user_code:
        row = c.execute(
            "select user_id from user where user_code = :a",
            {"a": user_code},
        ).fetchone()
    elif name:
        row = c.execute(
            "select user_id from user where name = :a",
            {"a": name},
        ).fetchone()
    else:
        return None
    return row[0] if row else None
