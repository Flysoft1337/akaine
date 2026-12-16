from __future__ import annotations

import datetime
import hashlib
import io
import os
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from flask import Blueprint, Response, make_response, jsonify, request, send_from_directory

from core.account_provisioning import ValidationError as ProvisionValidationError
from core.account_provisioning import validate_password
from core.config_manager import Config
from core.constant import Constant
from core.error import NoData, RedeemUnavailable
from core.limiter import ArcLimiter
from core.password_hash import hash_password, verify_password
from core.redeem import UserRedeem
from core.user import UserAuth, UserOnline
from core.qq_access import suspended
from web.admin_ops import kick_single_game_session, kick_user_sessions, parse_ban_status, send_fragment_present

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
from . import admin as portal_admin
from .render_cache import RenderDiskCache, render_lock

USER_CODE_RE = re.compile(r"^[0-9]{9}$")
SONG_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

_DIFF_SHORT = {0: "PST", 1: "PRS", 2: "FTR", 3: "BYD", 4: "ETR"}
_CC_COLS = ("rating_pst", "rating_prs", "rating_ftr", "rating_byn", "rating_etr")
_RATING_KEYS = ("pst", "prs", "ftr", "byn", "etr")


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

    def _get_log_db() -> Path:
        raw = log_db_path if log_db_path is not None else getattr(Constant, "SQLITE_LOG_DATABASE_PATH", None)
        return _resolve_db_path(raw, root, "database/arcaea_log.db")

    def _get_cache() -> RenderDiskCache:
        configured = cache_dir if cache_dir is not None else getattr(Config, "PORTAL_RENDER_CACHE_DIR", "")
        target = Path(configured) if configured else (root / ".cache" / "portal-render")
        return RenderDiskCache(target, max_entries=240)

    login_ip_limiter = ArcLimiter(getattr(Config, "PORTAL_LOGIN_RATE_LIMIT", "15/5 minutes"), "portal_login_ip")
    login_user_limiter = ArcLimiter(getattr(Config, "PORTAL_LOGIN_RATE_LIMIT", "15/5 minutes"), "portal_login_user")
    render_limiter = ArcLimiter("20/1 minute", "portal_render")
    redeem_limiter = ArcLimiter("10/5 minutes", "portal_redeem")
    friend_limiter = ArcLimiter("20/5 minutes", "portal_friend_ops")

    from . import studio
    bp = Blueprint("portal", __name__, url_prefix="/portal/api")

    @bp.before_request
    def _check_enabled():
        if not getattr(Config, "ENABLE_PLAYER_PORTAL", False):
            return jsonify({"error": "portal_disabled", "message": "玩家门户暂未开放"}), 404
        return None

    @bp.after_request
    def _security_headers(response: Response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        if request.method == "GET" and response.status_code == 200 and request.endpoint in {
            "portal.player_b30", "portal.player_summary", "portal.global_leaderboard",
            "portal.list_charts", "portal.chart_leaderboard", "portal.search_players",
        }:
            response.add_etag()
            if request.if_none_match.contains_weak(response.get_etag()[0]):
                response.status_code = 304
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
            "rating", "time_played", "favorite_character",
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
        if ban["is_banned"] or suspended(conn, sess.user_id):
            revoke_session(sess.sid)
            return None, None
        return sess, row

    @bp.record_once
    def _install_admin(state):
        portal_admin.install(state.app, _get_game_db, _current_viewer)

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
            "rating", "time_played", "favorite_character",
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
        favorite = row.get("favorite_character")
        if favorite is not None and int(favorite) >= 0:
            char_tbl = "user_char_full" if getattr(Config, "CHARACTER_FULL_UNLOCK", False) else "user_char"
            if char_tbl in tables:
                partner = conn.execute(
                    f"SELECT is_uncapped, is_uncapped_override FROM {char_tbl} WHERE user_id = ? AND character_id = ?",
                    (uid, int(favorite)),
                ).fetchone()
                if partner:
                    char_id = int(favorite)
                    is_uncapped = bool(partner[0]) and not bool(partner[1])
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
        b50_avg: Optional[float] = None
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
            b50_rows = conn.execute(
                "SELECT rating FROM best_score WHERE user_id = ? AND rating > 0 ORDER BY rating DESC, score DESC, song_id, difficulty LIMIT 50",
                (uid,),
            ).fetchall()
            if b50_rows:
                b50_avg = sum(float(r["rating"]) for r in b50_rows) / 50.0

        b10_avg = sum(float(r["rating"]) for r in b50_rows[:10]) / 10 if b50_avg is not None else None

        summary = {
            "decoration": studio.profile(conn, uid),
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
            "b50_avg": round(b50_avg, 4) if (show_ptt and b50_avg is not None) else None,
            "b10_avg": round(b10_avg, 4) if (show_ptt and b10_avg is not None) else None,
            "stats": {
                "total_scores": total_scores,
                "pm_count": pm_count,
                "fr_count": fr_count,
                "ex_plus_count": ex_plus_count,
            },
        }
        if include_private_meta and "portal_admin" in tables and getattr(Config, "ENABLE_WEB_ADMIN", False):
            summary["portal_role"] = portal_admin.role_for(conn, uid)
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
            b50_rows = conn.execute(
                "SELECT song_id, difficulty FROM best_score WHERE user_id = ? AND rating > 0 ORDER BY rating DESC, score DESC, song_id, difficulty LIMIT 50",
                (uid,),
            ).fetchall()
            for idx, b_row in enumerate(b50_rows, 1):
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
            if suspended(conn, uid):
                revoke_session(sess.sid)
                return jsonify(error="group_suspended", message="已暂停访问，请重新加入 QQ 群或联系管理员"), 403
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
    @bp.get("/players/<target>/b50")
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
            b50_avg: Optional[float] = None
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
                    "ORDER BY b.rating DESC, b.score DESC, b.song_id, b.difficulty LIMIT 50",
                    (uid,),
                ).fetchall()
                items = [_format_score_item(dict(r), rank=idx) for idx, r in enumerate(rows, 1)]
                if items:
                    b50_avg = sum(float(x["rating"]) for x in rows[:50]) / 50.0

            b10_avg = sum(float(r["rating"]) for r in rows[:10]) / 10 if items else None

            hide_rating = bool(int(player.get("is_hide_rating") or 0))
            show_ptt = is_self or not hide_rating
            overview = {}
            if request.args.get("overview") == "1":
                overview["player"] = _build_summary(conn, player, is_self=is_self, include_private_meta=is_self)
            return jsonify({
                **overview,
                "player_name": str(player["name"]),
                "is_hide_rating": hide_rating,
                "is_self": is_self,
                "b50_avg": round(b50_avg, 4) if (show_ptt and b50_avg is not None) else None,
                "b10_avg": round(b10_avg, 4) if (show_ptt and b10_avg is not None) else None,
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
    @bp.get("/players/<target>/render/b50")
    def render_b30(target: str):
        style = (request.args.get("style") or "wide").strip().lower()
        theme = request.args.get("theme", "classic")
        if theme not in ("classic", "ocean", "plum") or style not in {"wide", "vertical"}:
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
                return jsonify({"error": "no_scores", "message": "暂无足够成绩生成 B50"}), 404
            sig_scores = [
                (
                    r[0],
                    r[1],
                    r[2],
                    round(float(r[3] or 0), 4),
                    r[4],
                    int(r[5] or 0),
                    int(r[6] or 0),
                    int(r[7] or 0),
                    int(r[8] or 0),
                    int(r[9] or 0),
                )
                for r in conn.execute(
                    "SELECT song_id, difficulty, score, rating, COALESCE(best_clear_type, clear_type), "
                    "perfect_count, shiny_perfect_count, near_count, miss_count, time_played "
                    "FROM best_score WHERE user_id = ? AND rating > 0 ORDER BY rating DESC, score DESC, song_id, difficulty LIMIT 50",
                    (uid,),
                ).fetchall()
            ]
            if not sig_scores:
                return jsonify({"error": "no_scores", "message": "暂无足够成绩生成 B50"}), 404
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
            }
        finally:
            if not _ro_pooled:
                conn.close()

        cache = _get_cache()
        if theme != "classic":
            sig_payload["theme"] = theme
        cache_key = cache.make_key("b50-v1", sig_payload)
        preview = not download and request.args.get("preview") == "1"
        preview_key = cache.make_key("b50-preview-v1", sig_payload)
        with render_lock(cache_key):
            image_bytes = cache.get(preview_key, "jpg") if preview else None
            if image_bytes is None:
                image_bytes = cache.get(cache_key, "jpg")
                resize = preview
            else:
                resize = False
            cached = image_bytes is not None
            if image_bytes is None:
                limiter_key = f"user:{viewer_uid}" if viewer_uid is not None else f"ip:{_client_ip()}"
                if not render_limiter.hit(limiter_key):
                    return jsonify({"error": "rate_limited", "message": "图片生成过于频繁，请稍后再试"}), 429
                b30n_gen, _, bot_core = _load_renderers(root, assets)
                try:
                    image_bytes = (
                        b30n_gen.render_b30n2(db_path, uid, show_hidden_ptt=is_self, **({"theme": theme} if theme != "classic" else {}))
                        if style == "wide"
                        else b30n_gen.render_b30n(db_path, uid, show_hidden_ptt=is_self, **({"theme": theme} if theme != "classic" else {}))
                    )
                except bot_core.ValidationError:
                    return jsonify({"error": "no_scores", "message": "暂无足够成绩生成 B50"}), 404
                cache.put(cache_key, "jpg", image_bytes)

            if resize:
                from PIL import Image
                with Image.open(io.BytesIO(image_bytes)) as image:
                    image.thumbnail((1536 if style == "wide" else 1200, 3600), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    image.save(buf, "JPEG", quality=80, progressive=True)
                    image_bytes = buf.getvalue()
                cache.put(preview_key, "jpg", image_bytes)

        resp = Response(image_bytes, mimetype="image/jpeg")
        resp.headers["X-Render-Cache"] = "HIT" if cached else "MISS"
        if preview:
            resp.headers["Cache-Control"] = "private, no-cache, must-revalidate"
            resp.set_etag(hashlib.sha256(image_bytes).hexdigest())
            resp.make_conditional(request)
        if download:
            safe_name = _safe_filename_part(str(player.get("name") or "player"))
            resp.headers["Content-Disposition"] = f'attachment; filename="arclight_b50_{safe_name}_{style}.jpg"'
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
        with render_lock(cache_key):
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
        with render_lock(cache_key):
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

    @bp.get("/leaderboard/live")
    @bp.get("/leaderboard")
    def global_leaderboard():
        try:
            limit = max(1, min(100, int(request.args.get("limit", "50"))))
            offset = max(0, int(request.args.get("offset", "0")))
        except ValueError:
            return jsonify({"error": "invalid_pagination", "message": "分页参数无效"}), 400

        conn, _ro_pooled = open_game_ro_pooled(_get_game_db())
        try:
            cols = _user_columns(conn)
            tables = _existing_tables(conn)
            pub_cond = "COALESCE(u.is_profile_public, 0) = 1" if "is_profile_public" in cols else "1 = 1"
            hidden_ids = {int(x) for x in getattr(Config, "HIDE_GLOBAL_RANK_USER_IDS", ()) or ()}
            if "user_kvdata" in tables:
                kv_rows = conn.execute(
                    "SELECT user_id FROM user_kvdata WHERE class = 'setting' AND key = 'hide_global_rank' AND value = '1'"
                ).fetchall()
                hidden_ids.update(int(r[0]) for r in kv_rows)

            where_parts = [
                "COALESCE(u.password, '') != ''",
                pub_cond,
                "COALESCE(u.is_hide_rating, 0) = 0",
                "COALESCE(u.rating_ptt, 0) > 0",
            ]
            params: list[Any] = []
            if hidden_ids:
                ph = ",".join(["?"] * len(hidden_ids))
                where_parts.append(f"u.user_id NOT IN ({ph})")
                params.extend(sorted(hidden_ids))

            where_sql = " AND ".join(where_parts)
            total = int(conn.execute(f"SELECT COUNT(*) FROM user u WHERE {where_sql}", tuple(params)).fetchone()[0])

            score_join = ""
            score_sel = "0 AS total_scores, 0 AS pm_count"
            if "best_score" in tables:
                score_sel = "COALESCE(sc.total_scores, 0) AS total_scores, COALESCE(sc.pm_count, 0) AS pm_count"
                score_join = (
                    "LEFT JOIN (SELECT user_id, COUNT(*) AS total_scores, "
                    "SUM(CASE WHEN COALESCE(best_clear_type, clear_type) = 3 THEN 1 ELSE 0 END) AS pm_count "
                    "FROM best_score GROUP BY user_id) sc ON sc.user_id = u.user_id"
                )

            rows = conn.execute(
                f"SELECT u.user_id, u.name, u.user_code, u.rating_ptt, u.character_id, "
                f"COALESCE(u.is_char_uncapped, 0) AS is_char_uncapped, "
                f"COALESCE(u.is_char_uncapped_override, 0) AS is_char_uncapped_override, "
                f"{score_sel} "
                f"FROM user u {score_join} "
                f"WHERE {where_sql} "
                f"ORDER BY u.rating_ptt DESC, u.user_id ASC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()

            items = []
            for idx, r in enumerate(rows):
                raw_ptt = int(r["rating_ptt"] or 0)
                items.append({
                    "rank": offset + idx + 1,
                    "user_id": int(r["user_id"]),
                    "name": str(r["name"]),
                    "user_code": str(r["user_code"]),
                    "rating_ptt": round(raw_ptt / 100.0, 3),
                    "ptt_display": _format_ptt(raw_ptt),
                    "character_id": int(r["character_id"] or 0),
                    "is_char_uncapped": bool(r["is_char_uncapped"]) and not bool(r["is_char_uncapped_override"]),
                    "total_scores": int(r["total_scores"] or 0),
                    "pm_count": int(r["pm_count"] or 0),
                })
            return _publicly_cacheable(jsonify({"items": items, "total": total, "limit": limit, "offset": offset}))
        finally:
            if not _ro_pooled:
                conn.close()

    # --- public chart index cache -----------------------------------------------------
    # /charts used to re-run a full best_score aggregate plus per-chart CC math on every
    # page view and every search keystroke. It was the only portal endpoint that fell
    # over under concurrency (12 ms -> 386 ms p95 at 40 parallel, GIL-bound). The
    # expensive part is query-independent, so it is built once per data change and then
    # filtered/paginated per request.
    _CHART_CACHE_TTL_DEFAULT = 20.0
    _CHART_CACHE_MAX_ENTRIES = 8
    _chart_cache: dict[tuple, tuple[float, list]] = {}
    _chart_cache_lock = threading.Lock()

    def _publicly_cacheable(response: Response) -> Response:
        """Allow CDN caching for anonymous-invariant public directory reads.

        charts/leaderboard output does not vary by login state (self-hidden players are
        excluded for everyone), so one cached body is correct for all visitors. The
        blueprint default stays `private, no-store`; set PORTAL_PUBLIC_API_CACHE_MAX_AGE
        to 0 to switch this off.
        """
        age = int(getattr(Config, "PORTAL_PUBLIC_API_CACHE_MAX_AGE", 20) or 0)
        if age > 0 and not request.path.endswith("/leaderboard/live"):
            response.headers["Cache-Control"] = f"public, max-age={age}"
        return response

    def _chart_cache_key(conn: sqlite3.Connection) -> tuple:
        """(file identity, data_version) - the inode part survives a restored/replaced DB."""
        try:
            st = os.stat(_get_game_db())
            file_id: tuple = (st.st_dev, st.st_ino)
        except OSError:
            file_id = (0, 0)
        try:
            gen = int(conn.execute("PRAGMA data_version").fetchone()[0])
        except sqlite3.Error:
            gen = -1
        return (file_id, gen)

    def _build_chart_index(conn: sqlite3.Connection) -> list:
        tables = _existing_tables(conn)
        if "chart" not in tables:
            return []
        play_stats: dict[str, tuple[int, int]] = {}
        if "best_score" in tables:
            for sr in conn.execute(
                "SELECT song_id, COUNT(*) AS cnt, "
                "SUM(CASE WHEN COALESCE(best_clear_type, clear_type) = 3 THEN 1 ELSE 0 END) AS pm_cnt "
                "FROM best_score GROUP BY song_id"
            ).fetchall():
                play_stats[str(sr["song_id"])] = (int(sr["cnt"] or 0), int(sr["pm_cnt"] or 0))
        index = []
        for r in conn.execute(
            "SELECT song_id, name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr "
            "FROM chart ORDER BY song_id ASC"
        ).fetchall():
            sid = str(r["song_id"])
            title = str(r["name"] or sid)
            pcnt, pmcnt = play_stats.get(sid, (0, 0))
            index.append({
                "song_id": sid,
                "title": title,
                "ratings": {
                    key: (round(int(r[col]) / 10.0, 1) if r[col] is not None and int(r[col]) > 0 else None)
                    for key, col in zip(_RATING_KEYS, _CC_COLS)
                },
                "play_count": pcnt,
                "pm_count": pmcnt,
            })
        return index

    def _chart_index(conn: sqlite3.Connection) -> list:
        ttl = float(getattr(Config, "PORTAL_CHART_CACHE_TTL", _CHART_CACHE_TTL_DEFAULT) or 0)
        if ttl <= 0:
            return _build_chart_index(conn)
        key = _chart_cache_key(conn)
        now = time.monotonic()
        with _chart_cache_lock:
            hit = _chart_cache.get(key)
            if hit is not None and now - hit[0] < ttl:
                return hit[1]
        built = _build_chart_index(conn)
        with _chart_cache_lock:
            if len(_chart_cache) >= _CHART_CACHE_MAX_ENTRIES:
                _chart_cache.clear()
            _chart_cache[key] = (time.monotonic(), built)
        return built

    def _chart_row_matches(row: dict, q: str, diff_filter: Optional[int], min_cc, max_cc) -> bool:
        if q and q not in row["song_id"].lower() and q not in row["title"].lower():
            return False
        ccs = [row["ratings"][k] for k in _RATING_KEYS]
        if diff_filter is not None and ccs[diff_filter] is None:
            return False
        if min_cc is None and max_cc is None:
            return True
        check_vals = [ccs[diff_filter]] if diff_filter is not None else [c for c in ccs if c is not None]
        return any(
            v is not None
            and (min_cc is None or v >= min_cc - 1e-6)
            and (max_cc is None or v <= max_cc + 1e-6)
            for v in check_vals
        )

    @bp.get("/charts")
    def list_charts():
        q = (request.args.get("q") or "").strip().lower()
        diff_arg = (request.args.get("difficulty") or "all").strip().lower()
        raw_min = (request.args.get("min_cc") or "").strip()
        raw_max = (request.args.get("max_cc") or "").strip()
        try:
            page = max(1, int(request.args.get("page", "1")))
            per_page = max(1, min(60, int(request.args.get("per_page", "30"))))
            min_cc = float(raw_min) if raw_min != "" else None
            max_cc = float(raw_max) if raw_max != "" else None
        except ValueError:
            return jsonify({"error": "invalid_query", "message": "查询参数无效"}), 400

        diff_filter: Optional[int] = None
        if diff_arg in {"0", "1", "2", "3", "4"}:
            diff_filter = int(diff_arg)

        conn, _ro_pooled = open_game_ro_pooled(_get_game_db())
        try:
            base = _chart_index(conn)
            matched = [
                row for row in base
                if _chart_row_matches(row, q, diff_filter, min_cc, max_cc)
            ]
            total = len(matched)
            start = (page - 1) * per_page
            return _publicly_cacheable(jsonify({
                "items": matched[start:start + per_page],
                "total": total,
                "page": page,
                "per_page": per_page,
            }))
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.get("/charts/<song_id>/<int:difficulty>/leaderboard")
    def chart_leaderboard(song_id: str, difficulty: int):
        if not SONG_ID_RE.fullmatch(song_id):
            return jsonify({"error": "invalid_song_id", "message": "无效的曲目 ID"}), 400
        if difficulty not in {0, 1, 2, 3, 4}:
            return jsonify({"error": "invalid_difficulty", "message": "无效的难度参数"}), 400

        conn, _ro_pooled = open_game_ro_pooled(_get_game_db())
        try:
            tables = _existing_tables(conn)
            if "chart" not in tables:
                return jsonify({"error": "not_found", "message": "曲库数据不存在"}), 404
            crow = conn.execute(
                f"SELECT song_id, name, {_CC_COLS[difficulty]} AS raw_cc FROM chart WHERE song_id = ?",
                (song_id,),
            ).fetchone()
            if crow is None:
                return jsonify({"error": "chart_not_found", "message": "未找到该曲目"}), 404

            raw_cc = int(crow["raw_cc"] or -1)
            const = round(raw_cc / 10.0, 1) if raw_cc > 0 else None
            items = []
            if "best_score" in tables:
                cols = _user_columns(conn)
                pub_cond = "COALESCE(u.is_profile_public, 0) = 1" if "is_profile_public" in cols else "1 = 1"
                rows = conn.execute(
                    f"""
                    SELECT bs.score, COALESCE(bs.best_clear_type, bs.clear_type) AS clear_type,
                           bs.rating, bs.time_played, bs.perfect_count, bs.shiny_perfect_count,
                           bs.near_count, bs.miss_count,
                           u.name, u.user_code, u.character_id,
                           COALESCE(u.is_char_uncapped, 0) AS is_char_uncapped,
                           COALESCE(u.is_char_uncapped_override, 0) AS is_char_uncapped_override
                    FROM best_score bs
                    JOIN user u ON u.user_id = bs.user_id
                    WHERE bs.song_id = ? AND bs.difficulty = ?
                      AND COALESCE(u.password, '') != '' AND {pub_cond}
                    ORDER BY bs.score DESC, bs.time_played ASC
                    LIMIT 50
                    """,
                    (song_id, difficulty),
                ).fetchall()
                for idx, r in enumerate(rows):
                    sc = int(r["score"] or 0)
                    ct = int(r["clear_type"] or 0)
                    items.append({
                        "rank": idx + 1,
                        "name": str(r["name"]),
                        "user_code": str(r["user_code"]),
                        "score": sc,
                        "grade": _score_grade(sc),
                        "clear_type": ct,
                        "clear_short": _clear_short(ct),
                        "rating": round(float(r["rating"] or 0.0), 4),
                        "pure": int(r["perfect_count"] or 0),
                        "shiny": int(r["shiny_perfect_count"] or 0),
                        "near": int(r["near_count"] or 0),
                        "miss": int(r["miss_count"] or 0),
                        "time_played": _normalize_ts(r["time_played"]),
                        "character_id": int(r["character_id"] or 0),
                        "is_char_uncapped": bool(r["is_char_uncapped"]) and not bool(r["is_char_uncapped_override"]),
                    })

            return jsonify({
                "chart": {
                    "song_id": str(crow["song_id"]),
                    "title": str(crow["name"] or crow["song_id"]),
                    "difficulty": difficulty,
                    "difficulty_name": _DIFF_SHORT.get(difficulty, "FTR"),
                    "constant": const,
                },
                "items": items,
            })
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.get("/players/<target>/stats")
    def player_stats(target: str):
        conn, _ro_pooled = open_game_ro_pooled(_get_game_db())
        try:
            sess, _ = _current_viewer(conn)
            viewer_uid = sess.user_id if sess else None
            player, is_self, err = _resolve_target(conn, target, viewer_uid)
            if err is not None:
                return err

            uid = int(player["user_id"])
            hide_rating = bool(int(player.get("is_hide_rating") or 0))
            show_ptt = is_self or not hide_rating
            tables = _existing_tables(conn)

            grade_dist = {k: 0 for k in ("PM", "FR", "EX+", "EX", "AA", "A", "B", "C", "D")}
            bucket_defs = [
                ("<=7", 0.0, 7.9),
                ("8", 8.0, 8.9),
                ("9", 9.0, 9.6),
                ("9+", 9.7, 9.9),
                ("10", 10.0, 10.6),
                ("10+", 10.7, 10.9),
                ("11+", 11.0, 99.0),
            ]
            buckets = {
                label: {"label": label, "played": 0, "ex_plus": 0, "fr": 0, "pm": 0, "total_charts": 0}
                for label, _, _ in bucket_defs
            }

            if "chart" in tables:
                for cr in conn.execute(
                    "SELECT rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr FROM chart"
                ).fetchall():
                    for col in _CC_COLS:
                        val = cr[col]
                        if val is not None and int(val) > 0:
                            cc = int(val) / 10.0
                            for label, lo, hi in bucket_defs:
                                if lo <= cc <= hi:
                                    buckets[label]["total_charts"] += 1
                                    break

            if "best_score" in tables:
                chart_join = "LEFT JOIN chart c ON c.song_id = bs.song_id" if "chart" in tables else ""
                chart_cols = (
                    "c.rating_pst, c.rating_prs, c.rating_ftr, c.rating_byn, c.rating_etr"
                    if "chart" in tables
                    else "NULL, NULL, NULL, NULL, NULL"
                )
                for sr in conn.execute(
                    f"SELECT bs.difficulty, bs.score, COALESCE(bs.best_clear_type, bs.clear_type) AS ct, {chart_cols} "
                    f"FROM best_score bs {chart_join} WHERE bs.user_id = ?",
                    (uid,),
                ).fetchall():
                    sc = int(sr[1] or 0)
                    ct = int(sr[2] or 0)
                    if ct == 3:
                        grade_dist["PM"] += 1
                    elif ct == 2:
                        grade_dist["FR"] += 1
                    else:
                        grade_dist[_score_grade(sc)] += 1

                    diff = int(sr[0] or 0)
                    raw_cc = sr[3 + diff] if 0 <= diff <= 4 else None
                    if raw_cc is not None and int(raw_cc) > 0:
                        cc = int(raw_cc) / 10.0
                        for label, lo, hi in bucket_defs:
                            if lo <= cc <= hi:
                                b = buckets[label]
                                b["played"] += 1
                                if sc >= 9_900_000:
                                    b["ex_plus"] += 1
                                if ct in (2, 3):
                                    b["fr"] += 1
                                if ct == 3:
                                    b["pm"] += 1
                                break

            ptt_history: list[dict[str, Any]] = []
            recent_activity: list[dict[str, Any]] = []
            log_path = _get_log_db()
            if log_path.is_file():
                try:
                    lconn = sqlite3.connect(f"file:{log_path}?mode=ro", uri=True, timeout=3)
                    lconn.row_factory = sqlite3.Row
                    try:
                        ltables = {
                            str(r[0])
                            for r in lconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                        }
                        if show_ptt and "user_rating" in ltables:
                            r_rows = lconn.execute(
                                "SELECT time, rating_ptt FROM user_rating WHERE user_id = ? ORDER BY time DESC LIMIT 60",
                                (uid,),
                            ).fetchall()
                            for r in reversed(r_rows):
                                ptt_history.append({
                                    "time": _normalize_ts(r["time"]),
                                    "ptt": round(float(r["rating_ptt"] or 0.0), 3),
                                })
                        if "user_score" in ltables:
                            cutoff_ms = int((time.time() - 30 * 86400) * 1000)
                            s_rows = lconn.execute(
                                "SELECT time_played FROM user_score WHERE user_id = ? AND time_played >= ? ORDER BY time_played",
                                (uid, cutoff_ms // 1000),
                            ).fetchall()
                            day_counts: dict[str, int] = {}
                            for sr in s_rows:
                                sec = _normalize_ts(sr["time_played"])
                                if sec >= cutoff_ms // 1000:
                                    dkey = datetime.datetime.fromtimestamp(sec, tz=datetime.timezone(datetime.timedelta(hours=8))).strftime("%m-%d")
                                    day_counts[dkey] = day_counts.get(dkey, 0) + 1
                            recent_activity = [
                                {"date": k, "count": day_counts[k]}
                                for k in day_counts
                            ]
                    finally:
                        lconn.close()
                except sqlite3.Error:
                    pass

            return jsonify({
                "grade_distribution": grade_dist,
                "cc_buckets": [buckets[label] for label, _, _ in bucket_defs],
                "ptt_history": ptt_history,
                "recent_activity": recent_activity,
                "is_hide_rating": not show_ptt,
            })
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.get("/compare")
    def compare_players():
        target_a = (request.args.get("a") or "").strip()
        target_b = (request.args.get("b") or "").strip()
        if not target_a or not target_b:
            return jsonify({"error": "missing_targets", "message": "请输入两位玩家的用户名或好友码"}), 400

        conn, _ro_pooled = open_game_ro_pooled(_get_game_db())
        try:
            sess, _ = _current_viewer(conn)
            viewer_uid = sess.user_id if sess else None
            pa, is_self_a, err_a = _resolve_target(conn, target_a, viewer_uid)
            if err_a is not None:
                return err_a
            pb, is_self_b, err_b = _resolve_target(conn, target_b, viewer_uid)
            if err_b is not None:
                return err_b

            uid_a = int(pa["user_id"])
            uid_b = int(pb["user_id"])
            sum_a = _build_summary(conn, pa, is_self=is_self_a)
            sum_b = _build_summary(conn, pb, is_self=is_self_b)

            tables = _existing_tables(conn)
            shared_scores = []
            a_wins = 0
            b_wins = 0
            ties = 0
            if "best_score" in tables:
                chart_join = "LEFT JOIN chart c ON c.song_id = a.song_id" if "chart" in tables else ""
                title_col = "COALESCE(c.name, a.song_id) AS title" if "chart" in tables else "a.song_id AS title"
                cc_cols = (
                    ", c.rating_pst, c.rating_prs, c.rating_ftr, c.rating_byn, c.rating_etr"
                    if "chart" in tables
                    else ""
                )
                rows = conn.execute(
                    f"""
                    SELECT a.song_id, a.difficulty, {title_col},
                           a.score AS a_score, COALESCE(a.best_clear_type, a.clear_type) AS a_ct,
                           b.score AS b_score, COALESCE(b.best_clear_type, b.clear_type) AS b_ct
                           {cc_cols}
                    FROM best_score a
                    JOIN best_score b ON a.song_id = b.song_id AND a.difficulty = b.difficulty
                    {chart_join}
                    WHERE a.user_id = ? AND b.user_id = ?
                    ORDER BY ABS(a.score - b.score) DESC, a.song_id ASC
                    LIMIT 200
                    """,
                    (uid_a, uid_b),
                ).fetchall()
                for r in rows:
                    diff = int(r["difficulty"] or 0)
                    sc_a = int(r["a_score"] or 0)
                    sc_b = int(r["b_score"] or 0)
                    ct_a = int(r["a_ct"] or 0)
                    ct_b = int(r["b_ct"] or 0)
                    if sc_a > sc_b:
                        winner = "a"
                        a_wins += 1
                    elif sc_b > sc_a:
                        winner = "b"
                        b_wins += 1
                    else:
                        winner = "tie"
                        ties += 1
                    cc = None
                    if "chart" in tables and 0 <= diff <= 4:
                        raw_cc = r[_CC_COLS[diff]]
                        if raw_cc is not None and int(raw_cc) > 0:
                            cc = round(int(raw_cc) / 10.0, 1)
                    shared_scores.append({
                        "song_id": str(r["song_id"]),
                        "title": str(r["title"]),
                        "difficulty": diff,
                        "difficulty_name": _DIFF_SHORT.get(diff, "FTR"),
                        "constant": cc,
                        "a_score": sc_a,
                        "b_score": sc_b,
                        "delta": sc_a - sc_b,
                        "a_grade": _score_grade(sc_a),
                        "b_grade": _score_grade(sc_b),
                        "a_clear": _clear_short(ct_a),
                        "b_clear": _clear_short(ct_b),
                        "winner": winner,
                    })

            return jsonify({
                "player_a": sum_a,
                "player_b": sum_b,
                "summary": {
                    "shared_count": len(shared_scores),
                    "a_wins": a_wins,
                    "b_wins": b_wins,
                    "ties": ties,
                },
                "shared_scores": shared_scores,
            })
        finally:
            if not _ro_pooled:
                conn.close()

    room_lock = threading.Lock()
    room_snapshot = None
    room_expiry = 0.0

    @bp.get("/linkplay/rooms")
    def linkplay_rooms():
        nonlocal room_expiry, room_snapshot
        host = str(getattr(Config, "LINKPLAY_HOST", "") or "").strip()
        port = int(getattr(Config, "LINKPLAY_TCP_PORT", 0) or 0)
        display_host = str(getattr(Config, "LINKPLAY_DISPLAY_HOST", "") or "").strip()
        if not host or port <= 0:
            return jsonify({"status": "disabled", "display_host": display_host, "rooms": []})
        with room_lock:
            if time.monotonic() >= room_expiry:
                room_snapshot = fetch_rooms()
                room_expiry = time.monotonic() + 1.0
            return jsonify(display_host=display_host, **room_snapshot)

    def fetch_rooms():
        try:
            from core.linkplay import RemoteMultiPlayer

            remote = RemoteMultiPlayer()
            remote.timeout = 1.0
            data = remote.get_rooms(offset=0, limit=30)
            raw_rooms = data.get("rooms", []) if isinstance(data, dict) else []
            rooms = []
            for rm in raw_rooms:
                if not isinstance(rm, dict):
                    continue
                players = [
                    {
                        "name": str(pl.get("name") or "Player"),
                        "is_host": bool(pl.get("is_host")),
                    }
                    for pl in (rm.get("players") or [])
                    if isinstance(pl, dict)
                ]
                count = int(rm.get("player_count", len(players)))
                capacity = int(rm.get("max_players") or 4)
                state = int(rm.get("state") or 0)
                token = rm.get("share_token")
                # Match Store.join_room: matchmaking rooms require a match ticket.
                can_join = (0 < count < capacity and state in (0, 1, 2)
                            and not rm.get("is_public") and isinstance(token, str)
                            and re.fullmatch(r"[A-Za-z0-9]{10}", token))
                rooms.append({
                    "room_code": str(rm.get("room_code") or ""),
                    "share_token": token if can_join else None,
                    "is_public": bool(rm.get("is_public")),
                    "state": state,
                    "player_count": count,
                    "max_players": capacity,
                    "song_idx": rm.get("song_idx"),
                    "players": players,
                })
            return {"status": "online", "rooms": rooms}
        except Exception:
            return {"status": "offline", "rooms": []}

    @bp.post("/account/redeem")
    def account_redeem_code():
        ip = _client_ip()
        db_path = _get_game_db()
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(conn)
        finally:
            if not _ro_pooled:
                conn.close()
        if sess is None:
            return jsonify({"error": "unauthorized", "message": "请先登录"}), 401
        if not verify_csrf(sess):
            return jsonify({"error": "csrf_invalid", "message": "安全校验失败，请刷新页面重试"}), 403
        if not redeem_limiter.hit(f"user:{sess.user_id}:{ip}"):
            return jsonify({"error": "rate_limited", "message": "兑换过于频繁，请稍后再试"}), 429

        body = request.get_json(silent=True) or {}
        code = str(body.get("code") or "").strip()
        if not code or len(code) > 64:
            return jsonify({"error": "invalid_code", "message": "请输入有效的兑换码"}), 400

        rw = open_game_rw(db_path)
        rw.row_factory = None
        try:
            c = rw.cursor()
            u = UserOnline(c, sess.user_id)
            ur = UserRedeem(c, u)
            try:
                ur.claim_user_redeem(code)
            except NoData:
                rw.rollback()
                return jsonify({"error": "redeem_not_found", "message": "兑换码不存在"}), 404
            except RedeemUnavailable as exc:
                rw.rollback()
                msg = "您已领取过该兑换码" if getattr(exc, "error_code", 0) == 506 else "该兑换码已被使用或已失效"
                return jsonify({"error": "redeem_unavailable", "message": msg}), 409

            mailbox_frags = int(ur.fragment or 0)
            if mailbox_frags > 0:
                send_fragment_present(c, mailbox_frags, user_id=sess.user_id)
            items_out = [
                {"item_id": i.item_id, "type": i.item_type, "amount": int(i.amount or 1)}
                for i in ur.items
            ]
            rw.commit()
            return jsonify({
                "ok": True,
                "code": code,
                "items": items_out,
                "mailbox_fragments": mailbox_frags,
            })
        finally:
            rw.close()

    @bp.get("/account/settings")
    def account_settings():
        me = make_response(get_me())
        if not me.get_json().get("authenticated"):
            return jsonify({"error": "unauthorized", "message": "请先登录"}), 401
        data = {"user": me.get_json()["user"]}
        for key, handler in (("characters", account_characters), ("friends", account_friends),
                             ("presents", account_presents), ("sessions", account_sessions)):
            result = make_response(handler())
            if result.status_code != 200:
                return result
            data[key] = result.get_json()
        return jsonify(data)

    @bp.get("/account/presents")
    def account_presents():
        db_path = _get_game_db()
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(conn)
            if sess is None:
                return jsonify({"error": "unauthorized", "message": "请先登录"}), 401
            tables = _existing_tables(conn)
            if not {"user_present", "present"}.issubset(tables):
                return jsonify({"items": []})
            rows = conn.execute(
                """
                SELECT p.present_id, p.description, p.expire_ts
                FROM user_present up
                JOIN present p ON p.present_id = up.present_id
                WHERE up.user_id = ?
                ORDER BY p.expire_ts ASC
                """,
                (sess.user_id,),
            ).fetchall()
            pi_map: dict[str, list[dict[str, Any]]] = {}
            if rows and "present_item" in tables:
                pids = [str(r["present_id"]) for r in rows]
                ph = ",".join(["?"] * len(pids))
                for ir in conn.execute(
                    f"SELECT present_id, item_id, type, amount FROM present_item WHERE present_id IN ({ph})",
                    tuple(pids),
                ).fetchall():
                    pi_map.setdefault(str(ir["present_id"]), []).append({
                        "item_id": str(ir["item_id"]),
                        "type": str(ir["type"]),
                        "amount": int(ir["amount"] or 1),
                    })
            now_ms = int(time.time() * 1000)
            out = []
            for r in rows:
                pid = str(r["present_id"])
                exp_ms = int(r["expire_ts"] or 0)
                out.append({
                    "present_id": pid,
                    "description": str(r["description"] or ""),
                    "expire_ts": _normalize_ts(exp_ms),
                    "expired": exp_ms > 0 and exp_ms < now_ms,
                    "items": pi_map.get(pid, []),
                })
            return jsonify({"items": out})
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.get("/account/sessions")
    def account_sessions():
        db_path = _get_game_db()
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(conn)
            if sess is None:
                return jsonify({"error": "unauthorized", "message": "请先登录"}), 401
            tables = _existing_tables(conn)
            if "login" not in tables:
                return jsonify({"items": []})
            rows = conn.execute(
                "SELECT access_token, login_ip, login_device, login_time FROM login WHERE user_id = ? ORDER BY login_time DESC",
                (sess.user_id,),
            ).fetchall()
            items = [
                {
                    "token_id": hashlib.sha256(str(r["access_token"]).encode("utf-8")).hexdigest()[:16],
                    "ip": str(r["login_ip"] or "—"),
                    "device": str(r["login_device"] or "—"),
                    "login_time": _normalize_ts(r["login_time"]),
                }
                for r in rows
            ]
            return jsonify({"items": items})
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.post("/account/sessions/revoke")
    def account_revoke_single_session():
        db_path = _get_game_db()
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(conn)
        finally:
            if not _ro_pooled:
                conn.close()
        if sess is None:
            return jsonify({"error": "unauthorized", "message": "请先登录"}), 401
        if not verify_csrf(sess):
            return jsonify({"error": "csrf_invalid", "message": "安全校验失败，请刷新页面重试"}), 403

        body = request.get_json(silent=True) or {}
        token_id = str(body.get("token_id") or "").strip()
        if not token_id:
            return jsonify({"error": "invalid_token_id", "message": "无效的设备标识"}), 400

        rw = open_game_rw(db_path)
        try:
            ok = kick_single_game_session(rw.cursor(), sess.user_id, token_id)
            rw.commit()
            if not ok:
                return jsonify({"error": "not_found", "message": "未找到对应的游戏设备会话"}), 404
            return jsonify({"ok": True})
        finally:
            rw.close()

    @bp.get("/account/characters")
    def account_characters():
        db_path = _get_game_db()
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, user_row = _current_viewer(conn)
            if sess is None or user_row is None:
                return jsonify({"error": "unauthorized", "message": "请先登录"}), 401
            tables = _existing_tables(conn)
            char_tbl = "user_char_full" if getattr(Config, "CHARACTER_FULL_UNLOCK", False) else "user_char"
            if char_tbl not in tables or "character" not in tables:
                return jsonify({"items": [], "favorite_character": -1, "character_id": int(user_row.get("character_id") or 0)})
            rows = conn.execute(
                f"""
                SELECT uc.character_id, uc.level, COALESCE(uc.is_uncapped, 0) AS is_uncapped,
                       COALESCE(uc.is_uncapped_override, 0) AS is_uncapped_override,
                       c.name
                FROM {char_tbl} uc
                JOIN character c ON c.character_id = uc.character_id
                WHERE uc.user_id = ?
                ORDER BY uc.character_id ASC
                """,
                (sess.user_id,),
            ).fetchall()
            cur_cid = int(user_row.get("character_id") or 0)
            fav_cid = int(user_row.get("favorite_character") if user_row.get("favorite_character") is not None else -1)
            items = [
                {
                    "character_id": int(r["character_id"]),
                    "name": str(r["name"] or f"Character #{r['character_id']}"),
                    "level": int(r["level"] or 1),
                    "is_uncapped": bool(r["is_uncapped"]) and not bool(r["is_uncapped_override"]),
                    "is_selected": int(r["character_id"]) == cur_cid,
                    "is_favorite": int(r["character_id"]) == fav_cid,
                }
                for r in rows
            ]
            return jsonify({"items": items, "favorite_character": fav_cid, "character_id": cur_cid})
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.post("/account/profile")
    def account_update_profile():
        db_path = _get_game_db()
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(conn)
        finally:
            if not _ro_pooled:
                conn.close()
        if sess is None:
            return jsonify({"error": "unauthorized", "message": "请先登录"}), 401
        if not verify_csrf(sess):
            return jsonify({"error": "csrf_invalid", "message": "安全校验失败，请刷新页面重试"}), 403

        body = request.get_json(silent=True) or {}
        rw = open_game_rw(db_path)
        try:
            cols = _user_columns(rw)
            tables = _existing_tables(rw)
            updates: dict[str, Any] = {}
            if "is_profile_public" in body and "is_profile_public" in cols:
                updates["is_profile_public"] = 1 if bool(body["is_profile_public"]) else 0
            if "is_hide_rating" in body and "is_hide_rating" in cols:
                updates["is_hide_rating"] = 1 if bool(body["is_hide_rating"]) else 0
            if "favorite_character" in body and "favorite_character" in cols:
                try:
                    fav = int(body["favorite_character"])
                except (TypeError, ValueError):
                    return jsonify({"error": "invalid_character", "message": "无效的搭档编号"}), 400
                if fav != -1:
                    char_tbl = "user_char_full" if getattr(Config, "CHARACTER_FULL_UNLOCK", False) else "user_char"
                    if char_tbl in tables:
                        owned = rw.execute(
                            f"SELECT 1 FROM {char_tbl} WHERE user_id = ? AND character_id = ?",
                            (sess.user_id, fav),
                        ).fetchone()
                        if not owned:
                            return jsonify({"error": "character_not_owned", "message": "尚未拥有该搭档"}), 400
                updates["favorite_character"] = fav

            if updates:
                set_sql = ", ".join(f"{k} = ?" for k in updates.keys())
                rw.execute(
                    f"UPDATE user SET {set_sql} WHERE user_id = ?",
                    (*updates.values(), sess.user_id),
                )
                rw.commit()

            row = _load_user_by_id(rw, sess.user_id)
            return jsonify({"ok": True, "user": _build_summary(rw, row, is_self=True) if row else None})
        finally:
            rw.close()

    @bp.get("/account/friends")
    def account_friends():
        db_path = _get_game_db()
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(conn)
            if sess is None:
                return jsonify({"error": "unauthorized", "message": "请先登录"}), 401
            if "friend" not in _existing_tables(conn):
                return jsonify({"items": [], "max_friend": Constant.MAX_FRIEND_COUNT})
            rows = conn.execute(
                """
                SELECT u.user_id, u.name, u.user_code, u.character_id,
                       COALESCE(u.is_char_uncapped, 0) AS is_char_uncapped,
                       COALESCE(u.is_char_uncapped_override, 0) AS is_char_uncapped_override,
                       CASE WHEN COALESCE(u.is_hide_rating, 0) = 0 THEN u.rating_ptt END AS rating_ptt,
                       EXISTS(SELECT 1 FROM friend b
                              WHERE b.user_id_me = u.user_id AND b.user_id_other = f.user_id_me) AS is_mutual
                FROM friend f JOIN user u ON u.user_id = f.user_id_other
                WHERE f.user_id_me = ?
                ORDER BY u.name COLLATE NOCASE
                """,
                (sess.user_id,),
            ).fetchall()
            items = [
                {
                    "user_id": int(r["user_id"]),
                    "name": str(r["name"]),
                    "user_code": str(r["user_code"]),
                    "character_id": int(r["character_id"] or 0),
                    "is_char_uncapped": bool(r["is_char_uncapped"]) and not bool(r["is_char_uncapped_override"]),
                    "rating_ptt": round(int(r["rating_ptt"]) / 100.0, 3) if r["rating_ptt"] is not None else None,
                    "ptt_display": _format_ptt(int(r["rating_ptt"])) if r["rating_ptt"] is not None else None,
                    "is_mutual": bool(r["is_mutual"]),
                }
                for r in rows
            ]
            return jsonify({"items": items, "max_friend": Constant.MAX_FRIEND_COUNT})
        finally:
            if not _ro_pooled:
                conn.close()

    @bp.post("/account/friends/add")
    def account_friend_add():
        ip = _client_ip()
        db_path = _get_game_db()
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(conn)
        finally:
            if not _ro_pooled:
                conn.close()
        if sess is None:
            return jsonify({"error": "unauthorized", "message": "请先登录"}), 401
        if not verify_csrf(sess):
            return jsonify({"error": "csrf_invalid", "message": "安全校验失败，请刷新页面重试"}), 403
        if not friend_limiter.hit(f"user:{sess.user_id}:{ip}"):
            return jsonify({"error": "rate_limited", "message": "操作过于频繁，请稍后再试"}), 429

        body = request.get_json(silent=True) or {}
        code = str(body.get("friend_code") or "").strip()
        if not USER_CODE_RE.match(code):
            return jsonify({"error": "invalid_code", "message": "请输入 9 位数字好友码"}), 400

        rw = open_game_rw(db_path)
        try:
            rw.execute("BEGIN IMMEDIATE")
            target = rw.execute("SELECT user_id FROM user WHERE user_code = ?", (code,)).fetchone()
            if target is None:
                rw.rollback()
                return jsonify({"error": "not_found", "message": "未找到该好友码对应的玩家"}), 404
            other = int(target[0])
            if other == sess.user_id:
                rw.rollback()
                return jsonify({"error": "self_add", "message": "不能添加自己为好友"}), 400
            if rw.execute("SELECT 1 FROM friend WHERE user_id_me = ? AND user_id_other = ?", (sess.user_id, other)).fetchone():
                rw.rollback()
                return jsonify({"error": "already_friend", "message": "对方已经是你的好友"}), 409
            count = rw.execute("SELECT count(*) FROM friend WHERE user_id_me = ?", (sess.user_id,)).fetchone()[0]
            if count >= Constant.MAX_FRIEND_COUNT:
                rw.rollback()
                return jsonify({"error": "friend_list_full", "message": "好友列表已满"}), 409
            rw.execute("INSERT INTO friend (user_id_me, user_id_other) VALUES (?, ?)", (sess.user_id, other))
            row = rw.execute("SELECT name, user_code FROM user WHERE user_id = ?", (other,)).fetchone()
            rw.commit()
            return jsonify({"ok": True, "friend": {"user_id": other, "name": str(row[0]), "user_code": str(row[1])}})
        except sqlite3.Error:
            rw.rollback()
            return jsonify({"error": "db_error", "message": "操作失败，请稍后重试"}), 500
        finally:
            rw.close()

    @bp.post("/account/friends/remove")
    def account_friend_remove():
        db_path = _get_game_db()
        conn, _ro_pooled = open_game_ro_pooled(db_path)
        try:
            sess, _ = _current_viewer(conn)
        finally:
            if not _ro_pooled:
                conn.close()
        if sess is None:
            return jsonify({"error": "unauthorized", "message": "请先登录"}), 401
        if not verify_csrf(sess):
            return jsonify({"error": "csrf_invalid", "message": "安全校验失败，请刷新页面重试"}), 403

        body = request.get_json(silent=True) or {}
        try:
            other = int(body.get("user_id"))
        except (TypeError, ValueError):
            return jsonify({"error": "invalid_user", "message": "无效的玩家编号"}), 400
        if other <= 0 or other == sess.user_id:
            return jsonify({"error": "invalid_user", "message": "无效的玩家编号"}), 400

        rw = open_game_rw(db_path)
        try:
            cur = rw.execute("DELETE FROM friend WHERE user_id_me = ? AND user_id_other = ?", (sess.user_id, other))
            rw.commit()
            if not cur.rowcount:
                return jsonify({"error": "not_found", "message": "对方不是你的好友"}), 404
            return jsonify({"ok": True})
        except sqlite3.Error:
            rw.rollback()
            return jsonify({"error": "db_error", "message": "操作失败，请稍后重试"}), 500
        finally:
            rw.close()

    studio.register(bp, _get_game_db, _get_log_db, _current_viewer, _CC_COLS, login_ip_limiter, _client_ip)
    return bp
