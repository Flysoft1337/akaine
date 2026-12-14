from __future__ import annotations

import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Optional

from flask import Blueprint, Response, jsonify, request, send_from_directory

from core.account_provisioning import ValidationError as ProvisionValidationError
from core.account_provisioning import validate_password
from core.config_manager import Config
from core.constant import Constant
from core.limiter import ArcLimiter
from core.password_hash import hash_password, verify_password
from web.admin_ops import kick_user_sessions, parse_ban_status

from .auth import (
    PORTAL_COOKIE_NAME,
    PortalSession,
    clear_session_cookie,
    create_session,
    get_session,
    open_game_ro_pooled,
    open_game_rw,
    revoke_session,
    revoke_user_sessions,
    set_session_cookie,
    verify_csrf,
)
from .render_cache import RenderDiskCache

USER_CODE_RE = re.compile(r"^[0-9]{9}$")
SONG_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

_DIFF_SHORT = {0: "PST", 1: "PRS", 2: "FTR", 3: "BYD", 4: "ETR"}
_CC_COLS = ("rating_pst", "rating_prs", "rating_ftr", "rating_byn", "rating_etr")


def _load_renderers(root: Path, asset_root: Path):
    tools_dir = str(root / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import b30n_generator
    import discord_bot_core
    import score_card_renderer

    for mod in (score_card_renderer, b30n_generator):
        if hasattr(mod, "JACKETS_DIR"):
            mod.JACKETS_DIR = asset_root / "jackets"
        if hasattr(mod, "CHAR_DIR"):
            mod.CHAR_DIR = asset_root / "char"
        if hasattr(mod, "IMG_DIR"):
            mod.IMG_DIR = asset_root / "img"
        if hasattr(mod, "THEME_DIR"):
            mod.THEME_DIR = asset_root / "card_theme"
    return b30n_generator, score_card_renderer, discord_bot_core


def _client_ip() -> str:
    return request.remote_addr or "unknown"


_SCHEMA_CACHE_TABLES: dict[tuple[str, int], set[str]] = {}
_SCHEMA_CACHE_USER_COLS: dict[tuple[str, int], set[str]] = {}


def _db_cache_key(conn: sqlite3.Connection) -> Optional[tuple[str, int]]:
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        if not row or not row[2]:
            return None
        db_file = str(row[2])
        return (db_file, os.stat(db_file).st_mtime_ns)
    except OSError:
        return None


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    key = _db_cache_key(conn)
    if key is not None:
        cached = _SCHEMA_CACHE_TABLES.get(key)
        if cached is not None:
            return cached
    res = {
        str(r[0])
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if key is not None:
        if len(_SCHEMA_CACHE_TABLES) >= 16:
            _SCHEMA_CACHE_TABLES.clear()
        _SCHEMA_CACHE_TABLES[key] = res
    return res


def _user_columns(conn: sqlite3.Connection) -> set[str]:
    key = _db_cache_key(conn)
    if key is not None:
        cached = _SCHEMA_CACHE_USER_COLS.get(key)
        if cached is not None:
            return cached
    res = {str(r[1]) for r in conn.execute("PRAGMA table_info(user)").fetchall()}
    if key is not None:
        if len(_SCHEMA_CACHE_USER_COLS) >= 16:
            _SCHEMA_CACHE_USER_COLS.clear()
        _SCHEMA_CACHE_USER_COLS[key] = res
    return res


def _resolve_db_path(raw: Optional[str | Path], root: Path, default_rel: str) -> Path:
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else (root / p)
    return root / default_rel


def _score_grade(score: int) -> str:
    if score >= 9_900_000:
        return "EX+"
    if score >= 9_800_000:
        return "EX"
    if score >= 9_500_000:
        return "AA"
    if score >= 9_200_000:
        return "A"
    if score >= 8_900_000:
        return "B"
    if score >= 8_600_000:
        return "C"
    return "D"


def _clear_short(clear_type: int) -> str:
    return {
        0: "TL",
        1: "NC",
        2: "FR",
        3: "PM",
        4: "EC",
        5: "HC",
    }.get(int(clear_type), "NC")


def _normalize_ts(raw_ts: Any) -> int:
    try:
        ts = int(raw_ts or 0)
    except (TypeError, ValueError):
        return 0
    if ts > 10**11:
        ts //= 1000
    return max(0, ts)


def _format_ptt(raw_ptt: float) -> str:
    if raw_ptt < 0:
        return "--"
    val = raw_ptt / 100.0
    if abs(val * 100 - round(val * 100)) < 1e-6:
        return f"{val:.2f}"
    return f"{val:.3f}".rstrip("0").rstrip(".")


def _safe_filename_part(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")
    return cleaned[:32] or "player"


def create_blueprint(
    game_db_path: str | Path | None = None,
    log_db_path: str | Path | None = None,
    asset_root: str | Path | None = None,
    cache_dir: str | Path | None = None,
) -> Blueprint:
    root = Path(os.environ.get("LYGUS_SERVER_ROOT", Path(__file__).resolve().parents[1]))
    assets = Path(asset_root or root / "assets")

    def _get_game_db() -> Path:
        raw = game_db_path if game_db_path is not None else getattr(Constant, "SQLITE_DATABASE_PATH", None)
        return _resolve_db_path(raw, root, "database/arcaea_database.db")

    def _get_cache() -> RenderDiskCache:
        configured = cache_dir if cache_dir is not None else getattr(Config, "PORTAL_RENDER_CACHE_DIR", "")
        target = Path(configured) if configured else (root / ".cache" / "portal-render")
        return RenderDiskCache(target, max_entries=240)

    login_ip_limiter = ArcLimiter(getattr(Config, "PORTAL_LOGIN_RATE_LIMIT", "15/5 minutes"), "portal_login_ip")
    login_user_limiter = ArcLimiter(getattr(Config, "PORTAL_LOGIN_RATE_LIMIT", "15/5 minutes"), "portal_login_user")
    render_limiter = ArcLimiter("20/1 minute", "portal_render")

    bp = Blueprint("portal", __name__, url_prefix="/portal/api")

    @bp.before_request
    def _check_enabled():
        if not getattr(Config, "ENABLE_PLAYER_PORTAL", False):
            return jsonify({"error": "portal_disabled", "message": "玩家门户暂未开放"}), 404
        return None

    @bp.after_request
    def _security_headers(response: Response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        if "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "private, no-store"
        return response

    def _load_user_by_id(conn: sqlite3.Connection, user_id: int) -> Optional[dict]:
        cols = _user_columns(conn)
        select_fields = [
            "user_id", "name", "user_code", "password", "ban_flag", "join_date",
            "rating_ptt", "character_id",
            "COALESCE(is_char_uncapped, 0) AS is_char_uncapped",
            "COALESCE(is_char_uncapped_override, 0) AS is_char_uncapped_override",
            "COALESCE(is_hide_rating, 0) AS is_hide_rating",
            "COALESCE(is_profile_public, 0) AS is_profile_public"
            if "is_profile_public" in cols
            else "0 AS is_profile_public",
        ]
        for extra in (
            "song_id", "difficulty", "score", "shiny_perfect_count",
            "perfect_count", "near_count", "miss_count", "clear_type",
            "rating", "time_played",
        ):
            select_fields.append(extra if extra in cols else f"NULL AS {extra}")
        row = conn.execute(
            f"SELECT {', '.join(select_fields)} FROM user WHERE user_id = ? LIMIT 1",
            (int(user_id),),
        ).fetchone()
        return dict(row) if row is not None else None

    def _current_viewer(conn: sqlite3.Connection) -> tuple[Optional[PortalSession], Optional[dict]]:
        sid = request.cookies.get(PORTAL_COOKIE_NAME)
        sess = get_session(sid)
        if sess is None:
            return None, None
        row = _load_user_by_id(conn, sess.user_id)
        if row is None:
            revoke_session(sess.sid)
            return None, None
        ban = parse_ban_status(row.get("password"), row.get("ban_flag"))
        if ban["is_banned"]:
            revoke_session(sess.sid)
            return None, None
        return sess, row

    def _resolve_target(
        conn: sqlite3.Connection,
        target: str,
        viewer_uid: Optional[int],
    ) -> tuple[Optional[dict], bool, Optional[tuple[Response, int]]]:
        clean = (target or "").strip()
        if clean == "me":
            if viewer_uid is None:
                return None, False, (jsonify({"error": "unauthorized", "message": "请先登录"}), 401)
            row = _load_user_by_id(conn, viewer_uid)
            if row is None:
                return None, False, (jsonify({"error": "player_not_found", "message": "玩家不存在"}), 404)
            return row, True, None

        if not clean or len(clean) > 64:
            return None, False, (jsonify({"error": "invalid_target", "message": "无效的玩家标识"}), 400)

        cols = _user_columns(conn)
        select_fields = [
            "user_id", "name", "user_code", "password", "ban_flag", "join_date",
            "rating_ptt", "character_id",
            "COALESCE(is_char_uncapped, 0) AS is_char_uncapped",
            "COALESCE(is_char_uncapped_override, 0) AS is_char_uncapped_override",
            "COALESCE(is_hide_rating, 0) AS is_hide_rating",
            "COALESCE(is_profile_public, 0) AS is_profile_public"
            if "is_profile_public" in cols
            else "0 AS is_profile_public",
        ]
        for extra in (
            "song_id", "difficulty", "score", "shiny_perfect_count",
            "perfect_count", "near_count", "miss_count", "clear_type",
            "rating", "time_played",
        ):
            select_fields.append(extra if extra in cols else f"NULL AS {extra}")

        if USER_CODE_RE.fullmatch(clean):
            where = "user_code = ?"
            param = clean
        else:
            where = "LOWER(name) = LOWER(?)"
            param = clean

        row_obj = conn.execute(
            f"SELECT {', '.join(select_fields)} FROM user WHERE {where} LIMIT 1",
            (param,),
        ).fetchone()
        if row_obj is None:
            return None, False, (jsonify({"error": "player_not_found", "message": "未找到该玩家"}), 404)
        row = dict(row_obj)
        if (row.get("password") or "") == "":
            return None, False, (jsonify({"error": "player_not_found", "message": "未找到该玩家"}), 404)

        is_self = viewer_uid is not None and int(row["user_id"]) == int(viewer_uid)
        if not is_self and int(row.get("is_profile_public") or 0) != 1:
            return None, False, (jsonify({"error": "profile_private", "message": "该玩家未公开主页"}), 403)
        return row, is_self, None

    def _build_summary(
        conn: sqlite3.Connection,
        row: dict,
        *,
        is_self: bool,
        include_private_meta: bool = False,
    ) -> dict:
        uid = int(row["user_id"])
        tables = _existing_tables(conn)
        user_cols = _user_columns(conn)
        is_hide_rating = bool(int(row.get("is_hide_rating") or 0))
        show_ptt = is_self or not is_hide_rating
        raw_ptt = (
            float(row["rating_ptt"])
            if (show_ptt and row.get("rating_ptt") is not None)
            else -1.0
        )

        server_rank: Optional[int] = None
        if raw_ptt >= 0:
            hide_expr = "COALESCE(is_hide_rating, 0)" if "is_hide_rating" in user_cols else "0"
            rank_row = conn.execute(
                f"SELECT COUNT(*) FROM user WHERE COALESCE(password, '') != '' "
                f"AND (CASE WHEN {hide_expr} = 1 THEN -1 ELSE COALESCE(rating_ptt, -1) END) > ?",
                (raw_ptt,),
            ).fetchone()
            server_rank = int(rank_row[0]) + 1 if rank_row else 1

        char_id = int(row["character_id"]) if row.get("character_id") is not None else 0
        is_uncapped = bool(row.get("is_char_uncapped")) and not bool(row.get("is_char_uncapped_override"))
        char_name = ""
        if "character" in tables:
            crow = conn.execute(
                "SELECT name FROM character WHERE character_id = ? LIMIT 1",
                (char_id,),
            ).fetchone()
            if crow and crow["name"]:
                char_name = str(crow["name"])

        total_scores = 0
        pm_count = 0
        fr_count = 0
        ex_plus_count = 0
        b30_avg: Optional[float] = None
        if "best_score" in tables:
            agg = conn.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN COALESCE(best_clear_type, clear_type) = 3 THEN 1 ELSE 0 END) AS pm_cnt, "
                "SUM(CASE WHEN COALESCE(best_clear_type, clear_type) = 2 THEN 1 ELSE 0 END) AS fr_cnt, "
                "SUM(CASE WHEN score >= 9900000 THEN 1 ELSE 0 END) AS exp_cnt "
                "FROM best_score WHERE user_id = ?",
                (uid,),
            ).fetchone()
            if agg:
                total_scores = int(agg["total"] or 0)
                pm_count = int(agg["pm_cnt"] or 0)
                fr_count = int(agg["fr_cnt"] or 0)
                ex_plus_count = int(agg["exp_cnt"] or 0)
            b30_rows = conn.execute(
                "SELECT rating FROM best_score WHERE user_id = ? AND rating > 0 ORDER BY rating DESC, score DESC LIMIT 30",
                (uid,),
            ).fetchall()
            if b30_rows:
                b30_avg = sum(float(r["rating"]) for r in b30_rows) / 30.0

        r10_avg: Optional[float] = None
        if "recent30" in tables:
            r10_rows = conn.execute(
                "SELECT MAX(rating) AS rating FROM recent30 WHERE user_id = ? AND rating > 0 "
                "GROUP BY song_id, difficulty ORDER BY rating DESC LIMIT 10",
                (uid,),
            ).fetchall()
            if r10_rows:
                r10_avg = sum(float(r["rating"]) for r in r10_rows) / len(r10_rows)

        summary = {
            "user_id": uid,
            "name": str(row.get("name") or ""),
            "user_code": str(row.get("user_code") or ""),
            "join_date": _normalize_ts(row.get("join_date")),
            "rating_ptt": raw_ptt,
            "ptt_display": _format_ptt(raw_ptt),
            "is_hide_rating": is_hide_rating,
            "is_profile_public": bool(int(row.get("is_profile_public") or 0)),
            "is_self": is_self,
            "server_rank": server_rank,
            "character_id": char_id,
            "character_name": char_name,
            "is_char_uncapped": is_uncapped,
            "b30_avg": round(b30_avg, 4) if (show_ptt and b30_avg is not None) else None,
            "r10_avg": round(r10_avg, 4) if (show_ptt and r10_avg is not None) else None,
            "stats": {
                "total_scores": total_scores,
                "pm_count": pm_count,
                "fr_count": fr_count,
                "ex_plus_count": ex_plus_count,
            },
        }
        if include_private_meta:
            active_sessions = 0
            if "login" in tables:
                cnt_row = conn.execute(
                    "SELECT COUNT(*) FROM login WHERE user_id = ?",
                    (uid,),
                ).fetchone()
                active_sessions = int(cnt_row[0] or 0) if cnt_row else 0
            summary["active_game_sessions"] = active_sessions
        return summary

    def _load_recent_rows(conn: sqlite3.Connection, player: dict) -> list[dict]:
        tables = _existing_tables(conn)
        uid = int(player["user_id"])
        has_chart = "chart" in tables
        chart_join = "LEFT JOIN chart c ON c.song_id = r.song_id" if has_chart else ""
        chart_cols = (
            "c.name AS title, c.rating_pst, c.rating_prs, c.rating_ftr, c.rating_byn, c.rating_etr"
            if has_chart
            else "r.song_id AS title, -1 AS rating_pst, -1 AS rating_prs, -1 AS rating_ftr, -1 AS rating_byn, -1 AS rating_etr"
        )
        play_rows: list[dict] = []
        if "recent30" in tables:
            play_rows = [
                dict(r)
                for r in conn.execute(
                    f"SELECT r.song_id, r.difficulty, r.score, r.clear_type, r.rating, r.time_played, "
                    f"r.perfect_count, r.shiny_perfect_count, r.near_count, r.miss_count, {chart_cols} "
                    f"FROM recent30 r {chart_join} WHERE r.user_id = ? "
                    "ORDER BY r.time_played DESC, r.r_index DESC LIMIT 30",
                    (uid,),
                ).fetchall()
            ]
        if player.get("song_id"):
            latest_song_id = str(player["song_id"])
            latest_title = latest_song_id
            latest_ccs = (-1, -1, -1, -1, -1)
            if has_chart:
                crow = conn.execute(
                    "SELECT name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr FROM chart WHERE song_id = ? LIMIT 1",
                    (latest_song_id,),
                ).fetchone()
                if crow is not None:
                    latest_title = str(crow["name"] or latest_song_id)
                    latest_ccs = (
                        crow["rating_pst"],
                        crow["rating_prs"],
                        crow["rating_ftr"],
                        crow["rating_byn"],
                        crow["rating_etr"],
                    )
            latest_row = {
                "song_id": latest_song_id,
                "difficulty": int(player["difficulty"]) if player.get("difficulty") is not None else 2,
                "score": int(player.get("score") or 0),
                "clear_type": int(player.get("clear_type") or 0),
                "rating": float(player.get("rating") or 0.0),
                "time_played": int(player.get("time_played") or 0),
                "perfect_count": int(player.get("perfect_count") or 0),
                "shiny_perfect_count": int(player.get("shiny_perfect_count") or 0),
                "near_count": int(player.get("near_count") or 0),
                "miss_count": int(player.get("miss_count") or 0),
                "title": latest_title,
                "rating_pst": latest_ccs[0],
                "rating_prs": latest_ccs[1],
                "rating_ftr": latest_ccs[2],
                "rating_byn": latest_ccs[3],
                "rating_etr": latest_ccs[4],
            }
            if not play_rows:
                play_rows = [latest_row]
            else:
                latest_ts = _normalize_ts(latest_row["time_played"])
                top = play_rows[0]
                top_ts = _normalize_ts(top["time_played"])
                same_as_top = (
                    str(top["song_id"]) == latest_song_id
                    and int(top["difficulty"] if top.get("difficulty") is not None else 2) == latest_row["difficulty"]
                    and int(top.get("score") or 0) == latest_row["score"]
                    and abs(top_ts - latest_ts) <= 2
                )
                if not same_as_top and latest_ts >= top_ts:
                    play_rows = [latest_row, *play_rows][:30]
        return play_rows

    def _format_score_item(row: dict, rank: Optional[int] = None) -> dict:
        diff = int(row.get("difficulty") if row.get("difficulty") is not None else 2)
        score = int(row.get("score") or 0)
        clear_type = int(row.get("ct") if "ct" in row else (row.get("clear_type") or 0))
        rating = float(row.get("rating") or 0.0)
        constant = None
        if 0 <= diff < len(_CC_COLS):
            raw_cc = row.get(_CC_COLS[diff])
            if raw_cc is not None and int(raw_cc) > 0:
                constant = round(int(raw_cc) / 10.0, 1)
        item = {
            "song_id": str(row["song_id"]),
            "title": str(row.get("title") or row["song_id"]),
            "difficulty": diff,
            "difficulty_name": _DIFF_SHORT.get(diff, "FTR"),
            "constant": constant,
            "score": score,
            "grade": _score_grade(score),
            "clear_type": clear_type,
            "clear_short": _clear_short(clear_type),
            "rating": round(rating, 4),
            "pure": int(row.get("perfect_count") or 0),
            "shiny": int(row.get("shiny_perfect_count") or 0),
            "near": int(row.get("near_count") or 0),
            "miss": int(row.get("miss_count") or 0),
            "time_played": _normalize_ts(row.get("time_played")),
        }
        if rank is not None:
            item["rank"] = rank
        return item

    def _build_score_card(
        conn: sqlite3.Connection,
        bot_core,
        player: dict,
        play_row: dict,
        *,
        is_self: bool,
        is_recent: bool,
        recent_index: int = 1,
        recent_total: int = 1,
    ):
        tables = _existing_tables(conn)
        song_id = str(play_row["song_id"])
        diff_id = int(play_row["difficulty"] if play_row.get("difficulty") is not None else 2)
        score = int(play_row.get("score") or 0)
        clear_type_id = int(play_row.get("clear_type") or 0)
        rating = float(play_row.get("rating") or 0.0)
        time_played = _normalize_ts(play_row.get("time_played"))

        title = song_id
        constant = None
        if "chart" in tables:
            crow = conn.execute(
                "SELECT name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr FROM chart WHERE song_id = ? LIMIT 1",
                (song_id,),
            ).fetchone()
            if crow is not None:
                title = str(crow["name"] or song_id)
                if 0 <= diff_id < len(_CC_COLS):
                    raw_cc = crow[_CC_COLS[diff_id]]
                    if raw_cc is not None and int(raw_cc) > 0:
                        constant = round(int(raw_cc) / 10.0, 1)

        pb_score = None
        pb_delta = None
        chart_rank = None
        chart_total_players = 0
        b30_rank = None
        uid = int(player["user_id"])
        if "best_score" in tables:
            pb_row = conn.execute(
                "SELECT score FROM best_score WHERE user_id = ? AND song_id = ? AND difficulty = ?",
                (uid, song_id, diff_id),
            ).fetchone()
            if pb_row is not None:
                pb_score = int(pb_row["score"])
                pb_delta = score - pb_score
            lb_row = conn.execute(
                "SELECT COUNT(*) AS total_players, "
                "SUM(CASE WHEN score > ? THEN 1 ELSE 0 END) AS higher_count "
                "FROM best_score WHERE song_id = ? AND difficulty = ?",
                (pb_score if pb_score is not None else score, song_id, diff_id),
            ).fetchone()
            if lb_row is not None and int(lb_row["total_players"]) > 0:
                chart_total_players = int(lb_row["total_players"])
                if pb_score is not None or not is_recent:
                    chart_rank = int(lb_row["higher_count"] or 0) + 1
            b30_rows = conn.execute(
                "SELECT song_id, difficulty FROM best_score WHERE user_id = ? AND rating > 0 ORDER BY rating DESC, score DESC LIMIT 30",
                (uid,),
            ).fetchall()
            for idx, b_row in enumerate(b30_rows, 1):
                if str(b_row["song_id"]) == song_id and int(b_row["difficulty"]) == diff_id:
                    b30_rank = idx
                    break

        hide_rating = bool(int(player.get("is_hide_rating") or 0))
        show_ptt = is_self or not hide_rating
        raw_ptt = (
            float(player["rating_ptt"])
            if (show_ptt and player.get("rating_ptt") is not None)
            else -1
        )
        is_uncapped = bool(player.get("is_char_uncapped")) and not bool(player.get("is_char_uncapped_override"))
        character_id = int(player["character_id"]) if player.get("character_id") is not None else None

        return bot_core.ScoreCardData(
            username=str(player["name"]),
            user_ptt=_format_ptt(raw_ptt),
            song_id=song_id,
            song_title=title,
            difficulty_id=diff_id,
            difficulty=bot_core.difficulty_name(diff_id),
            constant=constant,
            score=score,
            grade=bot_core.score_grade(score),
            clear_type_id=clear_type_id,
            clear_type=bot_core.clear_type_name(clear_type_id),
            clear_short=bot_core.clear_type_short(clear_type_id),
            pure_count=int(play_row.get("perfect_count") or 0),
            shiny_pure_count=int(play_row.get("shiny_perfect_count") or 0),
            near_count=int(play_row.get("near_count") or 0),
            miss_count=int(play_row.get("miss_count") or 0),
            rating=rating,
            time_played=time_played,
            is_recent=is_recent,
            recent_index=recent_index,
            recent_total=recent_total,
            pb_score=pb_score,
            pb_delta=pb_delta,
            b30_rank=b30_rank,
            chart_rank=chart_rank,
            chart_total_players=chart_total_players,
            user_code=str(player.get("user_code") or ""),
            character_id=character_id,
            is_char_uncapped=is_uncapped,
            raw_ptt=raw_ptt,
        )

    @bp.get("/me")
    def get_me():
        conn, _ro_pooled = open_game_ro_pooled(_get_game_db())
        try:
            sess, row = _current_viewer(conn)
            if sess is None or row is None:
                resp = jsonify({"authenticated": False})
                if request.cookies.get(PORTAL_COOKIE_NAME):
                    clear_session_cookie(resp)
                return resp
            summary = _build_summary(conn, row, is_self=True, include_private_meta=True)
            return jsonify({"authenticated": True, "csrf": sess.csrf_val, "user": summary})
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.post("/auth/login")
    def login():
        ip = _client_ip()
        if not login_ip_limiter.hit(ip):
            return jsonify({"error": "rate_limited", "message": "登录尝试过于频繁，请稍后再试"}), 429

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "invalid_request", "message": "请求格式错误"}), 400
        username = str(payload.get("username") or "").strip()
        password = payload.get("password")
        if not username or not isinstance(password, str) or not password or len(username) > 64:
            return jsonify({"error": "invalid_credentials", "message": "请输入用户名/好友码和密码"}), 400

        if not login_user_limiter.hit(username.lower()):
            return jsonify({"error": "rate_limited", "message": "该账号登录尝试过于频繁，请稍后再试"}), 429

        db_path = _get_game_db()
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            if USER_CODE_RE.fullmatch(username):
                row_obj = conn.execute(
                    "SELECT user_id, name, password, ban_flag FROM user WHERE user_code = ? LIMIT 1",
                    (username,),
                ).fetchone()
            else:
                row_obj = conn.execute(
                    "SELECT user_id, name, password, ban_flag FROM user WHERE LOWER(name) = LOWER(?) LIMIT 1",
                    (username,),
                ).fetchone()
        finally:
            if not _ro_pooled:
                conn.close()

        if row_obj is None:
            return jsonify({"error": "invalid_credentials", "message": "用户名或密码错误"}), 401

        uid = int(row_obj["user_id"])
        stored_hash = row_obj["password"]
        ban = parse_ban_status(stored_hash, row_obj["ban_flag"])
        if ban["is_banned"]:
            msg = (
                f"账号已被临时封禁至 {ban['temp_expire_str']}"
                if ban["temp_active"]
                else "账号已被封禁，请联系管理员"
            )
            return jsonify({"error": "account_banned", "message": msg}), 403

        ok, needs_rehash = verify_password(password, stored_hash or "")
        if not ok:
            return jsonify({"error": "invalid_credentials", "message": "用户名或密码错误"}), 401

        if needs_rehash:
            rw = open_game_rw(db_path)
            try:
                rw.execute(
                    "UPDATE user SET password = ? WHERE user_id = ?",
                    (hash_password(password), uid),
                )
                rw.commit()
            finally:
                rw.close()

        sess = create_session(uid, ip, request.headers.get("User-Agent", ""))
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            user_row = _load_user_by_id(conn, uid)
            summary = _build_summary(conn, user_row, is_self=True, include_private_meta=True)
        finally:
            if not _ro_pooled:
                conn.close()

        resp = jsonify({"authenticated": True, "csrf": sess.csrf_val, "user": summary})
        set_session_cookie(resp, sess.sid)
        return resp

    @bp.post("/auth/logout")
    def logout():
        sid = request.cookies.get(PORTAL_COOKIE_NAME)
        sess = get_session(sid)
        if sess is not None:
            if not verify_csrf(sess):
                return jsonify({"error": "invalid_csrf", "message": "CSRF 校验失败，请刷新页面"}), 403
            revoke_session(sess.sid)
        resp = jsonify({"ok": True})
        clear_session_cookie(resp)
        return resp

    @bp.post("/account/password")
    def change_password():
        db_path = _get_game_db()
        ro, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(ro)
        finally:
            if not _ro_pooled:
                ro.close()
        if sess is None:
            return jsonify({"error": "unauthorized", "message": "请先登录"}), 401
        if not verify_csrf(sess):
            return jsonify({"error": "invalid_csrf", "message": "CSRF 校验失败，请刷新页面"}), 403

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "invalid_request", "message": "请求格式错误"}), 400
        current_pw = payload.get("current_password")
        new_pw = payload.get("new_password")
        if not isinstance(current_pw, str) or not current_pw or not isinstance(new_pw, str):
            return jsonify({"error": "invalid_request", "message": "请完整填写当前密码与新密码"}), 400
        try:
            validate_password(new_pw)
        except ProvisionValidationError as exc:
            msg = str(exc)
            if "whitespace" in msg.lower():
                zh = "新密码首尾不能包含空格"
            else:
                zh = "新密码长度需为 8 至 32 位"
            return jsonify({"error": "invalid_new_password", "message": zh}), 400
        if new_pw == current_pw:
            return jsonify({"error": "same_password", "message": "新密码不能与当前密码相同"}), 400

        rw = open_game_rw(db_path)
        try:
            row = rw.execute(
                "SELECT password, ban_flag FROM user WHERE user_id = ? LIMIT 1",
                (sess.user_id,),
            ).fetchone()
            if row is None:
                return jsonify({"error": "player_not_found", "message": "账号不存在"}), 404
            ban = parse_ban_status(row["password"], row["ban_flag"])
            if ban["is_banned"]:
                return jsonify({"error": "account_banned", "message": "账号处于封禁状态"}), 403
            ok, _ = verify_password(current_pw, row["password"] or "")
            if not ok:
                return jsonify({"error": "wrong_password", "message": "当前密码不正确"}), 400
            rw.execute(
                "UPDATE user SET password = ? WHERE user_id = ?",
                (hash_password(new_pw), sess.user_id),
            )
            kicked = kick_user_sessions(rw, sess.user_id)
            rw.commit()
        finally:
            rw.close()

        revoke_user_sessions(sess.user_id, keep_sid=None)
        new_sess = create_session(sess.user_id, _client_ip(), request.headers.get("User-Agent", ""))
        resp = jsonify({
            "ok": True,
            "csrf": new_sess.csrf_val,
            "kicked_game_sessions": kicked,
            "message": "密码修改成功，游戏客户端及其他网页会话已下线",
        })
        set_session_cookie(resp, new_sess.sid)
        return resp

    @bp.post("/account/revoke-sessions")
    def revoke_all_sessions():
        db_path = _get_game_db()
        ro, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(ro)
        finally:
            if not _ro_pooled:
                ro.close()
        if sess is None:
            return jsonify({"error": "unauthorized", "message": "请先登录"}), 401
        if not verify_csrf(sess):
            return jsonify({"error": "invalid_csrf", "message": "CSRF 校验失败，请刷新页面"}), 403

        rw = open_game_rw(db_path)
        try:
            kicked = kick_user_sessions(rw, sess.user_id)
            rw.commit()
        finally:
            rw.close()
        revoke_user_sessions(sess.user_id, keep_sid=sess.sid)
        return jsonify({
            "ok": True,
            "kicked_game_sessions": kicked,
            "message": f"已下线 {kicked} 个游戏客户端登录会话",
        })

    @bp.get("/players/search")
    def search_players():
        q = (request.args.get("q") or "").strip()
        if len(q) > 64:
            return jsonify({"error": "invalid_query", "message": "搜索关键词过长"}), 400
        try:
            limit = int(request.args.get("limit", 12))
        except ValueError:
            limit = 12
        limit = max(1, min(24, limit))

        conn, _ro_pooled = open_game_ro_pooled(_get_game_db())
        try:
            sess, _ = _current_viewer(conn)
            viewer_uid = sess.user_id if sess else None
            cols = _user_columns(conn)
            if "is_profile_public" not in cols:
                return jsonify({"items": []})
            hide_expr = "COALESCE(is_hide_rating, 0)" if "is_hide_rating" in cols else "0"
            uncap_expr = "COALESCE(is_char_uncapped, 0)" if "is_char_uncapped" in cols else "0"
            uncap_ov_expr = "COALESCE(is_char_uncapped_override, 0)" if "is_char_uncapped_override" in cols else "0"

            where_parts = [
                "COALESCE(is_profile_public, 0) = 1",
                "COALESCE(password, '') != ''",
            ]
            params: list[Any] = []
            if q:
                where_parts.append("(LOWER(name) LIKE ? OR user_code = ?)")
                params.extend([f"%{q.lower()}%", q])

            rows = conn.execute(
                f"SELECT user_id, name, user_code, rating_ptt, character_id, "
                f"{hide_expr} AS is_hide_rating, {uncap_expr} AS is_char_uncapped, "
                f"{uncap_ov_expr} AS is_char_uncapped_override "
                f"FROM user WHERE {' AND '.join(where_parts)} "
                f"ORDER BY (CASE WHEN {hide_expr} = 1 THEN -1 ELSE COALESCE(rating_ptt, -1) END) DESC, user_id ASC "
                "LIMIT ?",
                (*params, limit),
            ).fetchall()

            items = []
            for r in rows:
                is_self = viewer_uid is not None and int(r["user_id"]) == viewer_uid
                hide = bool(int(r["is_hide_rating"] or 0))
                raw_ptt = float(r["rating_ptt"]) if ((is_self or not hide) and r["rating_ptt"] is not None) else -1.0
                items.append({
                    "user_id": int(r["user_id"]),
                    "name": str(r["name"]),
                    "user_code": str(r["user_code"]),
                    "rating_ptt": raw_ptt,
                    "ptt_display": _format_ptt(raw_ptt),
                    "is_hide_rating": hide,
                    "character_id": int(r["character_id"]) if r["character_id"] is not None else 0,
                    "is_char_uncapped": bool(r["is_char_uncapped"]) and not bool(r["is_char_uncapped_override"]),
                })
            return jsonify({"items": items})
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.get("/players/<target>/summary")
    def player_summary(target: str):
        conn, _ro_pooled = open_game_ro_pooled(_get_game_db())
        try:
            sess, _ = _current_viewer(conn)
            viewer_uid = sess.user_id if sess else None
            player, is_self, err = _resolve_target(conn, target, viewer_uid)
            if err is not None:
                return err
            summary = _build_summary(conn, player, is_self=is_self, include_private_meta=is_self)
            return jsonify({"player": summary})
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.get("/players/<target>/b30")
    def player_b30(target: str):
        conn, _ro_pooled = open_game_ro_pooled(_get_game_db())
        try:
            sess, _ = _current_viewer(conn)
            viewer_uid = sess.user_id if sess else None
            player, is_self, err = _resolve_target(conn, target, viewer_uid)
            if err is not None:
                return err

            uid = int(player["user_id"])
            tables = _existing_tables(conn)
            items: list[dict] = []
            b30_avg: Optional[float] = None
            if "best_score" in tables:
                has_chart = "chart" in tables
                chart_join = "LEFT JOIN chart c ON c.song_id = b.song_id" if has_chart else ""
                chart_cols = (
                    "c.name AS title, c.rating_pst, c.rating_prs, c.rating_ftr, c.rating_byn, c.rating_etr"
                    if has_chart
                    else "b.song_id AS title, -1 AS rating_pst, -1 AS rating_prs, -1 AS rating_ftr, -1 AS rating_byn, -1 AS rating_etr"
                )
                rows = conn.execute(
                    f"SELECT b.song_id, b.difficulty, b.score, COALESCE(b.best_clear_type, b.clear_type) AS ct, "
                    f"b.rating, b.perfect_count, b.shiny_perfect_count, b.near_count, b.miss_count, b.time_played, "
                    f"{chart_cols} FROM best_score b {chart_join} "
                    "WHERE b.user_id = ? AND b.rating > 0 "
                    "ORDER BY b.rating DESC, b.score DESC LIMIT 40",
                    (uid,),
                ).fetchall()
                items = [_format_score_item(dict(r), rank=idx) for idx, r in enumerate(rows, 1)]
                if items:
                    b30_avg = sum(float(x["rating"]) for x in items[:30]) / 30.0

            r10_avg: Optional[float] = None
            if "recent30" in tables:
                r10_rows = conn.execute(
                    "SELECT MAX(rating) AS rating FROM recent30 WHERE user_id = ? AND rating > 0 "
                    "GROUP BY song_id, difficulty ORDER BY rating DESC LIMIT 10",
                    (uid,),
                ).fetchall()
                if r10_rows:
                    r10_avg = sum(float(r["rating"]) for r in r10_rows) / len(r10_rows)

            hide_rating = bool(int(player.get("is_hide_rating") or 0))
            show_ptt = is_self or not hide_rating
            return jsonify({
                "player_name": str(player["name"]),
                "is_hide_rating": hide_rating,
                "is_self": is_self,
                "b30_avg": round(b30_avg, 4) if (show_ptt and b30_avg is not None) else None,
                "r10_avg": round(r10_avg, 4) if (show_ptt and r10_avg is not None) else None,
                "items": items,
            })
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.get("/players/<target>/scores")
    def player_scores(target: str):
        q = (request.args.get("q") or "").strip().lower()
        diff_arg = (request.args.get("difficulty") or "all").strip().lower()
        clear_arg = (request.args.get("clear") or "all").strip().lower()
        sort_arg = (request.args.get("sort") or "rating").strip().lower()
        order_arg = (request.args.get("order") or "desc").strip().lower()
        try:
            limit = max(1, min(100, int(request.args.get("limit", 50))))
            offset = max(0, int(request.args.get("offset", 0)))
        except ValueError:
            return jsonify({"error": "invalid_pagination", "message": "分页参数无效"}), 400

        conn, _ro_pooled = open_game_ro_pooled(_get_game_db())
        try:
            sess, _ = _current_viewer(conn)
            viewer_uid = sess.user_id if sess else None
            player, _, err = _resolve_target(conn, target, viewer_uid)
            if err is not None:
                return err

            tables = _existing_tables(conn)
            if "best_score" not in tables:
                return jsonify({"items": [], "total": 0, "limit": limit, "offset": offset})

            uid = int(player["user_id"])
            has_chart = "chart" in tables
            chart_join = "LEFT JOIN chart c ON c.song_id = b.song_id" if has_chart else ""
            chart_cols = (
                "c.name AS title, c.rating_pst, c.rating_prs, c.rating_ftr, c.rating_byn, c.rating_etr"
                if has_chart
                else "b.song_id AS title, -1 AS rating_pst, -1 AS rating_prs, -1 AS rating_ftr, -1 AS rating_byn, -1 AS rating_etr"
            )
            where_parts = ["b.user_id = ?"]
            params: list[Any] = [uid]

            if q:
                if has_chart:
                    where_parts.append("(LOWER(b.song_id) LIKE ? OR LOWER(COALESCE(c.name, '')) LIKE ?)")
                    params.extend([f"%{q}%", f"%{q}%"])
                else:
                    where_parts.append("LOWER(b.song_id) LIKE ?")
                    params.append(f"%{q}%")

            if diff_arg != "all":
                diff_map = {"0": 0, "pst": 0, "1": 1, "prs": 1, "2": 2, "ftr": 2, "3": 3, "byd": 3, "4": 4, "etr": 4}
                if diff_arg not in diff_map:
                    return jsonify({"error": "invalid_difficulty", "message": "无效的难度筛选"}), 400
                where_parts.append("b.difficulty = ?")
                params.append(diff_map[diff_arg])

            if clear_arg != "all":
                if clear_arg == "pm":
                    where_parts.append("COALESCE(b.best_clear_type, b.clear_type) = 3")
                elif clear_arg == "fr":
                    where_parts.append("COALESCE(b.best_clear_type, b.clear_type) = 2")
                elif clear_arg == "clear":
                    where_parts.append("COALESCE(b.best_clear_type, b.clear_type) IN (1, 4, 5)")
                elif clear_arg == "fail":
                    where_parts.append("COALESCE(b.best_clear_type, b.clear_type) = 0")
                else:
                    return jsonify({"error": "invalid_clear", "message": "无效的通关状态筛选"}), 400

            where_sql = " AND ".join(where_parts)
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM best_score b {chart_join} WHERE {where_sql}",
                    tuple(params),
                ).fetchone()[0]
            )

            direction = "ASC" if order_arg == "asc" else "DESC"
            if sort_arg == "score":
                order_sql = f"b.score {direction}, b.rating DESC"
            elif sort_arg == "time":
                order_sql = f"b.time_played {direction}, b.score DESC"
            elif sort_arg == "constant" and has_chart:
                cc_case = (
                    "CASE b.difficulty "
                    "WHEN 0 THEN COALESCE(c.rating_pst, 0) "
                    "WHEN 1 THEN COALESCE(c.rating_prs, 0) "
                    "WHEN 2 THEN COALESCE(c.rating_ftr, 0) "
                    "WHEN 3 THEN COALESCE(c.rating_byn, 0) "
                    "WHEN 4 THEN COALESCE(c.rating_etr, 0) "
                    "ELSE 0 END"
                )
                order_sql = f"{cc_case} {direction}, b.score DESC"
            else:
                order_sql = f"b.rating {direction}, b.score DESC"

            rows = conn.execute(
                f"SELECT b.song_id, b.difficulty, b.score, COALESCE(b.best_clear_type, b.clear_type) AS ct, "
                f"b.rating, b.perfect_count, b.shiny_perfect_count, b.near_count, b.miss_count, b.time_played, "
                f"{chart_cols} FROM best_score b {chart_join} WHERE {where_sql} "
                f"ORDER BY {order_sql} LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()

            return jsonify({
                "items": [_format_score_item(dict(r)) for r in rows],
                "total": total,
                "limit": limit,
                "offset": offset,
            })
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.get("/players/<target>/recent")
    def player_recent(target: str):
        conn, _ro_pooled = open_game_ro_pooled(_get_game_db())
        try:
            sess, _ = _current_viewer(conn)
            viewer_uid = sess.user_id if sess else None
            player, _, err = _resolve_target(conn, target, viewer_uid)
            if err is not None:
                return err
            rows = _load_recent_rows(conn, player)
            items = []
            for idx, r in enumerate(rows, 1):
                formatted = _format_score_item(r)
                formatted["index"] = idx
                items.append(formatted)
            return jsonify({"items": items})
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.get("/players/<target>/render/b30")
    def render_b30(target: str):
        style = (request.args.get("style") or "wide").strip().lower()
        if style not in {"wide", "vertical"}:
            return jsonify({"error": "invalid_style", "message": "无效的样式参数"}), 400
        download = request.args.get("download") == "1"

        db_path = _get_game_db()
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(conn)
            viewer_uid = sess.user_id if sess else None
            player, is_self, err = _resolve_target(conn, target, viewer_uid)
            if err is not None:
                return err

            uid = int(player["user_id"])
            tables = _existing_tables(conn)
            if "best_score" not in tables:
                return jsonify({"error": "no_scores", "message": "暂无足够成绩生成 B30"}), 404
            sig_scores = [
                (r[0], r[1], r[2], round(float(r[3] or 0), 4), r[4])
                for r in conn.execute(
                    "SELECT song_id, difficulty, score, rating, COALESCE(best_clear_type, clear_type) "
                    "FROM best_score WHERE user_id = ? AND rating > 0 ORDER BY rating DESC, score DESC LIMIT 50",
                    (uid,),
                ).fetchall()
            ]
            if not sig_scores:
                return jsonify({"error": "no_scores", "message": "暂无足够成绩生成 B30"}), 404
            r10_sig = []
            if "recent30" in tables:
                r10_sig = [
                    round(float(r[0] or 0), 4)
                    for r in conn.execute(
                        "SELECT rating FROM recent30 WHERE user_id = ? AND rating > 0 ORDER BY rating DESC LIMIT 10",
                        (uid,),
                    ).fetchall()
                ]
            sig_payload = {
                "uid": uid,
                "style": style,
                "is_self": is_self,
                "name": player.get("name"),
                "ptt": player.get("rating_ptt"),
                "hide": int(player.get("is_hide_rating") or 0),
                "char": player.get("character_id"),
                "uncap": int(bool(player.get("is_char_uncapped")) and not bool(player.get("is_char_uncapped_override"))),
                "scores": sig_scores,
                "r10": r10_sig,
            }
        finally:
            if not _ro_pooled:
                conn.close()

        cache = _get_cache()
        cache_key = cache.make_key("b30", sig_payload)
        image_bytes = cache.get(cache_key, "jpg")
        if image_bytes is None:
            limiter_key = f"user:{viewer_uid}" if viewer_uid is not None else f"ip:{_client_ip()}"
            if not render_limiter.hit(limiter_key):
                return jsonify({"error": "rate_limited", "message": "图片生成过于频繁，请稍后再试"}), 429
            b30n_gen, _, bot_core = _load_renderers(root, assets)
            try:
                image_bytes = (
                    b30n_gen.render_b30n2(db_path, uid, show_hidden_ptt=is_self)
                    if style == "wide"
                    else b30n_gen.render_b30n(db_path, uid, show_hidden_ptt=is_self)
                )
            except bot_core.ValidationError:
                return jsonify({"error": "no_scores", "message": "暂无足够成绩生成 B30"}), 404
            cache.put(cache_key, "jpg", image_bytes)

        resp = Response(image_bytes, mimetype="image/jpeg")
        if download:
            safe_name = _safe_filename_part(str(player.get("name") or "player"))
            resp.headers["Content-Disposition"] = f'attachment; filename="arclight_b30_{safe_name}_{style}.jpg"'
        return resp

    @bp.get("/players/<target>/render/recent")
    def render_recent(target: str):
        try:
            index = int(request.args.get("index", "1"))
        except ValueError:
            return jsonify({"error": "invalid_index", "message": "无效的序号"}), 400
        if not 1 <= index <= 30:
            return jsonify({"error": "invalid_index", "message": "序号范围应为 1~30"}), 400
        download = request.args.get("download") == "1"

        db_path = _get_game_db()
        _, card_renderer, bot_core = _load_renderers(root, assets)
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(conn)
            viewer_uid = sess.user_id if sess else None
            player, is_self, err = _resolve_target(conn, target, viewer_uid)
            if err is not None:
                return err

            play_rows = _load_recent_rows(conn, player)
            if not play_rows or index > len(play_rows):
                return jsonify({"error": "no_scores", "message": "未找到对应的最近游玩记录"}), 404
            chosen = play_rows[index - 1]
            card = _build_score_card(
                conn,
                bot_core,
                player,
                chosen,
                is_self=is_self,
                is_recent=True,
                recent_index=index,
                recent_total=len(play_rows),
            )
            sig_payload = {
                "uid": int(player["user_id"]),
                "is_self": is_self,
                "hide": int(player.get("is_hide_rating") or 0),
                "ptt": player.get("rating_ptt") if is_self or not int(player.get("is_hide_rating") or 0) else -1,
                "song_id": card.song_id,
                "diff": card.difficulty_id,
                "score": card.score,
                "tp": card.time_played,
                "idx": index,
                "tot": len(play_rows),
                "pb": card.pb_score,
                "b30_rank": card.b30_rank,
                "chart_rank": card.chart_rank,
                "char": card.character_id,
                "uncap": card.is_char_uncapped,
            }
        finally:
            if not _ro_pooled:
                conn.close()

        cache = _get_cache()
        cache_key = cache.make_key("recent", sig_payload)
        image_bytes = cache.get(cache_key, "png")
        if image_bytes is None:
            limiter_key = f"user:{viewer_uid}" if viewer_uid is not None else f"ip:{_client_ip()}"
            if not render_limiter.hit(limiter_key):
                return jsonify({"error": "rate_limited", "message": "图片生成过于频繁，请稍后再试"}), 429
            image_bytes = card_renderer.render_score_card(card)
            cache.put(cache_key, "png", image_bytes)

        resp = Response(image_bytes, mimetype="image/png")
        if download:
            safe_song = _safe_filename_part(card.song_id)
            resp.headers["Content-Disposition"] = f'attachment; filename="arclight_recent_{safe_song}.png"'
        return resp

    @bp.get("/players/<target>/render/score")
    def render_score(target: str):
        song_id = (request.args.get("song_id") or "").strip()
        if not SONG_ID_RE.fullmatch(song_id):
            return jsonify({"error": "invalid_song_id", "message": "无效的曲目 ID"}), 400
        raw_diff = request.args.get("difficulty")
        parsed_diff: Optional[int] = None
        if raw_diff is not None and raw_diff.strip() != "":
            try:
                parsed_diff = int(raw_diff)
            except ValueError:
                return jsonify({"error": "invalid_difficulty", "message": "无效的难度参数"}), 400
            if parsed_diff not in {0, 1, 2, 3, 4}:
                return jsonify({"error": "invalid_difficulty", "message": "无效的难度参数"}), 400
        download = request.args.get("download") == "1"

        db_path = _get_game_db()
        _, card_renderer, bot_core = _load_renderers(root, assets)
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(conn)
            viewer_uid = sess.user_id if sess else None
            player, is_self, err = _resolve_target(conn, target, viewer_uid)
            if err is not None:
                return err

            tables = _existing_tables(conn)
            if "best_score" not in tables:
                return jsonify({"error": "score_not_found", "message": "未找到该曲目的最佳成绩"}), 404

            uid = int(player["user_id"])
            if parsed_diff is not None:
                score_row = conn.execute(
                    "SELECT song_id, difficulty, score, COALESCE(best_clear_type, clear_type) AS clear_type, "
                    "rating, time_played, perfect_count, shiny_perfect_count, near_count, miss_count "
                    "FROM best_score WHERE user_id = ? AND song_id = ? AND difficulty = ? LIMIT 1",
                    (uid, song_id, parsed_diff),
                ).fetchone()
            else:
                score_row = conn.execute(
                    "SELECT song_id, difficulty, score, COALESCE(best_clear_type, clear_type) AS clear_type, "
                    "rating, time_played, perfect_count, shiny_perfect_count, near_count, miss_count "
                    "FROM best_score WHERE user_id = ? AND song_id = ? ORDER BY difficulty DESC LIMIT 1",
                    (uid, song_id),
                ).fetchone()
            if score_row is None:
                return jsonify({"error": "score_not_found", "message": "未找到该曲目的最佳成绩"}), 404

            card = _build_score_card(
                conn,
                bot_core,
                player,
                dict(score_row),
                is_self=is_self,
                is_recent=False,
            )
            sig_payload = {
                "uid": uid,
                "is_self": is_self,
                "hide": int(player.get("is_hide_rating") or 0),
                "ptt": player.get("rating_ptt") if is_self or not int(player.get("is_hide_rating") or 0) else -1,
                "song_id": card.song_id,
                "diff": card.difficulty_id,
                "score": card.score,
                "ct": card.clear_type_id,
                "tp": card.time_played,
                "b30_rank": card.b30_rank,
                "chart_rank": card.chart_rank,
                "char": card.character_id,
                "uncap": card.is_char_uncapped,
            }
        finally:
            if not _ro_pooled:
                conn.close()

        cache = _get_cache()
        cache_key = cache.make_key("score", sig_payload)
        image_bytes = cache.get(cache_key, "png")
        if image_bytes is None:
            limiter_key = f"user:{viewer_uid}" if viewer_uid is not None else f"ip:{_client_ip()}"
            if not render_limiter.hit(limiter_key):
                return jsonify({"error": "rate_limited", "message": "图片生成过于频繁，请稍后再试"}), 429
            image_bytes = card_renderer.render_score_card(card)
            cache.put(cache_key, "png", image_bytes)

        resp = Response(image_bytes, mimetype="image/png")
        if download:
            safe_song = _safe_filename_part(card.song_id)
            resp.headers["Content-Disposition"] = f'attachment; filename="arclight_score_{safe_song}_{card.difficulty}.png"'
        return resp

    @bp.get("/assets/jacket/<song_id>")
    def asset_jacket(song_id: str):
        if not SONG_ID_RE.fullmatch(song_id):
            return jsonify({"error": "invalid_song_id"}), 400
        _, card_renderer, _ = _load_renderers(root, assets)
        path = card_renderer.find_jacket_path(song_id)
        if path is None or not path.is_file():
            return jsonify({"error": "not_found"}), 404
        resp = send_from_directory(path.parent, path.name, conditional=True)
        resp.headers["Cache-Control"] = "public, max-age=604800"
        return resp

    @bp.get("/assets/char/<int:character_id>")
    def asset_char(character_id: int):
        if character_id < 0 or character_id > 9999:
            return jsonify({"error": "invalid_character_id"}), 400
        uncapped = request.args.get("uncapped") == "1"
        _, card_renderer, _ = _load_renderers(root, assets)
        path = card_renderer.find_partner_icon_path(character_id, uncapped)
        if path is None or not path.is_file():
            return jsonify({"error": "not_found"}), 404
        resp = send_from_directory(path.parent, path.name, conditional=True)
        resp.headers["Cache-Control"] = "public, max-age=604800"
        return resp

    return bp
