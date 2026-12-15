from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from time import monotonic

from flask import Blueprint, Response, g, jsonify, request, send_from_directory


PLAYER_COLUMNS = (
    "user_id", "name", "join_date", "user_code", "rating_ptt", "character_id",
    "is_char_uncapped", "is_char_uncapped_override", "is_hide_rating", "song_id",
    "difficulty", "score", "shiny_perfect_count", "perfect_count", "near_count",
    "miss_count", "health", "modifier", "time_played", "clear_type", "rating",
    "is_profile_public", "showcase_characters",
)
BEST_SCORE_COLUMNS = (
    "user_id", "song_id", "difficulty", "score", "shiny_perfect_count",
    "perfect_count", "near_count", "miss_count", "health", "modifier",
    "time_played", "best_clear_type", "clear_type", "rating", "score_v2",
)
RECENT_SCORE_COLUMNS = (
    "user_id", "r_index", "time_played", "song_id", "difficulty", "score",
    "shiny_perfect_count", "perfect_count", "near_count", "miss_count", "health",
    "modifier", "clear_type", "rating",
)
PLAY_COLUMNS = (
    "user_id", "song_id", "difficulty", "time_played", "score",
    "shiny_perfect_count", "perfect_count", "near_count", "miss_count", "health",
    "modifier", "clear_type", "rating",
)
USER_CODE_PATTERN = re.compile(r"^[0-9]{9}$")
SONG_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
CHART_COLUMNS = (
    "song_id", "name", "rating_pst", "rating_prs", "rating_ftr", "rating_byn",
    "rating_etr",
)
ASSET_PART_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+$")
ASSET_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ANONYMOUS_REQUEST_LIMIT = 300
ANONYMOUS_WINDOW_SECONDS = 60
COMMUNITY_REQUEST_LIMIT = 60
ADMIN_REQUEST_LIMIT = 300
KEY_WINDOW_SECONDS = 60
MAX_TRACKED_KEYS = 4096
ASSET_LIST_CACHE_TTL_SECONDS = 300
DIFFICULTY_ALIASES = {
    "0": 0,
    "pst": 0,
    "past": 0,
    "1": 1,
    "prs": 1,
    "present": 1,
    "2": 2,
    "ftr": 2,
    "future": 2,
    "3": 3,
    "byd": 3,
    "beyond": 3,
    "4": 4,
    "etr": 4,
    "eternal": 4,
}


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


def _readonly(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def _public_until(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("public_until_requires_timezone")
    return parsed.astimezone(timezone.utc)


def create_blueprint(
    game_db_path: str | Path | None = None,
    log_db_path: str | Path | None = None,
    mapping_db_path: str | Path | None = None,
    asset_root: str | Path | None = None,
    public_until: str | datetime | None = None,
    anonymous_limit: int = ANONYMOUS_REQUEST_LIMIT,
    anonymous_window_seconds: int = ANONYMOUS_WINDOW_SECONDS,
    community_limit: int = COMMUNITY_REQUEST_LIMIT,
    admin_limit: int = ADMIN_REQUEST_LIMIT,
    key_window_seconds: int = KEY_WINDOW_SECONDS,
) -> Blueprint:
    root = Path(os.environ.get("LYGUS_SERVER_ROOT", Path(__file__).resolve().parents[1]))
    game_db = Path(game_db_path or root / "database/arcaea_database.db")
    log_db = Path(log_db_path or root / "database/arcaea_log.db")
    mapping_db = Path(mapping_db_path or root / "database/discord_bot.db")
    assets = Path(asset_root or root / "assets")
    raw_public_until = public_until if public_until is not None else os.environ.get("EXTERNAL_API_PUBLIC_UNTIL", "").strip()
    anonymous_deadline = _public_until(raw_public_until) if raw_public_until else None
    if (
        anonymous_limit < 1
        or anonymous_window_seconds < 1
        or community_limit < 1
        or admin_limit < 1
        or key_window_seconds < 1
    ):
        raise ValueError("invalid_anonymous_rate_limit")
    anonymous_requests: deque[float] = deque()
    anonymous_lock = Lock()
    key_requests: dict[str, deque[float]] = {}
    key_lock = Lock()
    asset_cache: dict[str, tuple[float, list[str]]] = {}
    asset_cache_lock = Lock()
    bp = Blueprint("external_v1", __name__, url_prefix="/external/v1")

    def anonymous_active() -> bool:
        return anonymous_deadline is not None and datetime.now(timezone.utc) < anonymous_deadline

    def allow_anonymous_request() -> bool:
        now = monotonic()
        cutoff = now - anonymous_window_seconds
        with anonymous_lock:
            while anonymous_requests and anonymous_requests[0] <= cutoff:
                anonymous_requests.popleft()
            if len(anonymous_requests) >= anonymous_limit:
                return False
            anonymous_requests.append(now)
            return True

    def allow_key_request(bucket_key: str, limit: int) -> tuple[bool, int]:
        now = monotonic()
        cutoff = now - key_window_seconds
        with key_lock:
            window = key_requests.get(bucket_key)
            if window is not None:
                while window and window[0] <= cutoff:
                    window.popleft()
            if len(key_requests) >= MAX_TRACKED_KEYS and bucket_key not in key_requests:
                stale = [
                    k for k, q in key_requests.items()
                    if not q or q[-1] <= cutoff
                ]
                for k in stale:
                    del key_requests[k]
                if len(key_requests) >= MAX_TRACKED_KEYS:
                    oldest = next(iter(key_requests))
                    del key_requests[oldest]
            if window is None:
                window = deque()
                key_requests[bucket_key] = window
            if len(window) >= limit:
                return False, 0
            window.append(now)
            return True, max(0, limit - len(window))

    def is_restricted() -> bool:
        return getattr(g, "external_api_scope", "community") != "admin"

    def page_args() -> tuple[int, int]:
        try:
            limit = int(request.args.get("limit", 100))
            offset = int(request.args.get("offset", 0))
        except ValueError:
            raise ValueError("invalid_pagination")
        if not 1 <= limit <= 200 or not 0 <= offset <= 1_000_000:
            raise ValueError("invalid_pagination")
        return limit, offset

    def rows(connection: sqlite3.Connection, query: str, parameters: tuple) -> list[dict]:
        return [dict(row) for row in connection.execute(query, parameters).fetchall()]

    @bp.before_request
    def authenticate():
        header = request.headers.get("Authorization", "")
        if anonymous_active() and not header:
            g.external_api_auth_mode = "public-temporary"
            g.external_api_scope = "community"
            if not allow_anonymous_request():
                response = jsonify({"error": "rate_limited"})
                response.headers["Retry-After"] = str(anonymous_window_seconds)
                return response, 429
            return None
        if not header.startswith("Bearer ") or len(header) > 263:
            return jsonify({"error": "unauthorized"}), 401
        token = header[7:]
        if not token or any(character.isspace() for character in token):
            return jsonify({"error": "unauthorized"}), 401
        key_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        try:
            connection = _readonly(mapping_db)
            try:
                columns = {
                    row[1]
                    for row in connection.execute("PRAGMA table_info(external_api_key)")
                }
                scope_expr = "COALESCE(scope, 'admin')" if "scope" in columns else "'admin'"
                found = connection.execute(
                    f"SELECT created_by, {scope_expr} AS scope FROM external_api_key WHERE key_hash = ? LIMIT 1",
                    (key_hash,),
                ).fetchone()
                if found is not None and found["scope"] == "community":
                    ban_exists = connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_api_ban'"
                    ).fetchone()
                    if ban_exists is not None:
                        banned = connection.execute(
                            "SELECT 1 FROM external_api_ban WHERE discord_id = ? LIMIT 1",
                            (str(found["created_by"]),),
                        ).fetchone()
                        if banned is not None:
                            found = None
            finally:
                connection.close()
        except sqlite3.Error:
            return jsonify({"error": "api_unavailable"}), 503
        if found is None:
            return jsonify({"error": "unauthorized"}), 401
        scope = "community" if found["scope"] == "community" else "admin"
        limit = community_limit if scope == "community" else admin_limit
        allowed, remaining = allow_key_request(key_hash, limit)
        g.external_api_auth_mode = f"bearer-{scope}"
        g.external_api_scope = scope
        g.external_api_rate_limit = limit
        g.external_api_rate_remaining = remaining
        if not allowed:
            response = jsonify({"error": "rate_limited"})
            response.headers["Retry-After"] = str(key_window_seconds)
            return response, 429
        return None

    @bp.after_request
    def secure_response(response):
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-External-API-Auth-Mode"] = getattr(
            g, "external_api_auth_mode", "unauthorized"
        )
        if hasattr(g, "external_api_scope"):
            response.headers["X-External-API-Scope"] = g.external_api_scope
        if hasattr(g, "external_api_rate_limit"):
            response.headers["X-RateLimit-Limit"] = str(g.external_api_rate_limit)
            response.headers["X-RateLimit-Remaining"] = str(
                getattr(g, "external_api_rate_remaining", 0)
            )
        if anonymous_deadline is not None:
            response.headers["X-External-API-Public-Until"] = (
                anonymous_deadline.isoformat().replace("+00:00", "Z")
            )
        return response

    @bp.get("")
    def meta():
        restricted = is_restricted()
        resources = {
            "players": {"path": "/players", "columns": PLAYER_COLUMNS},
            "best-scores": {
                "path": "/best-scores", "columns": BEST_SCORE_COLUMNS,
                "filters": ["user_code"],
            },
            "recent-scores": {
                "path": "/recent-scores", "columns": RECENT_SCORE_COLUMNS,
                "filters": ["user_code"],
            },
            "plays": {
                "path": "/plays", "columns": PLAY_COLUMNS, "filters": ["user_id"],
            },
            "charts": {
                "path": "/charts", "columns": CHART_COLUMNS, "filters": ["song_id"],
            },
        }
        if not restricted:
            resources["assets"] = {
                "paths": ["/assets/jackets", "/assets/characters"],
            }
        resources["render"] = {
            "paths": ["/render/b30", "/render/recent", "/render/score"],
        }
        return jsonify({
            "version": 1,
            "access": {
                "scope": getattr(g, "external_api_scope", "community"),
                "privacy_filtered": restricted,
                "anonymous_active": anonymous_active(),
                "anonymous_until": (
                    anonymous_deadline.isoformat().replace("+00:00", "Z")
                    if anonymous_deadline is not None
                    else None
                ),
                "anonymous_limit_per_window": anonymous_limit,
                "anonymous_window_seconds": anonymous_window_seconds,
                "bearer_supported": True,
                "rate_limit_per_window": getattr(g, "external_api_rate_limit", community_limit),
                "rate_limit_window_seconds": key_window_seconds,
            },
            "pagination": {"default_limit": 100, "max_limit": 200},
            "resources": resources,
        })

    @bp.get("/players")
    def players():
        try:
            limit, offset = page_args()
        except ValueError:
            return jsonify({"error": "invalid_pagination"}), 400
        restricted = is_restricted()
        connection = _readonly(game_db)
        try:
            user_cols = {row[1] for row in connection.execute("PRAGMA table_info(user)").fetchall()}
            select_exprs = []
            for col in PLAYER_COLUMNS:
                if col in user_cols:
                    select_exprs.append(col)
                elif col == "is_profile_public":
                    select_exprs.append("0 AS is_profile_public")
                elif col == "showcase_characters":
                    select_exprs.append("'[-1,-1,-1]' AS showcase_characters")
                else:
                    select_exprs.append(f"NULL AS {col}")
            if restricted:
                where_clause = "WHERE COALESCE(is_profile_public, 0) = 1 " if "is_profile_public" in user_cols else "WHERE 0 "
            else:
                where_clause = ""
            data = rows(
                connection,
                f"SELECT {','.join(select_exprs)} FROM user {where_clause}ORDER BY user_id LIMIT ? OFFSET ?",
                (limit, offset),
            )
        finally:
            connection.close()
        if restricted:
            for item in data:
                if item.get("is_hide_rating"):
                    item["rating_ptt"] = -1
        return jsonify({"data": data, "count": len(data), "limit": limit, "offset": offset})

    @bp.get("/best-scores")
    def best_scores():
        try:
            limit, offset = page_args()
        except ValueError:
            return jsonify({"error": "invalid_pagination"}), 400
        user_code = request.args.get("user_code")
        if user_code is not None and not USER_CODE_PATTERN.fullmatch(user_code):
            return jsonify({"error": "invalid_user_code"}), 400
        restricted = is_restricted()
        selected = ",".join(f"b.{column}" for column in BEST_SCORE_COLUMNS)
        if restricted:
            if user_code is None:
                query = (
                    f"SELECT {selected} FROM best_score b "
                    "JOIN user u ON u.user_id=b.user_id "
                    "WHERE COALESCE(u.is_profile_public, 0) = 1 "
                    "ORDER BY b.user_id,b.rating DESC LIMIT ? OFFSET ?"
                )
                parameters = (limit, offset)
            else:
                query = (
                    f"SELECT {selected} FROM best_score b "
                    "JOIN user u ON u.user_id=b.user_id "
                    "WHERE COALESCE(u.is_profile_public, 0) = 1 AND u.user_code=? "
                    "ORDER BY b.rating DESC LIMIT ? OFFSET ?"
                )
                parameters = (user_code, limit, offset)
        elif user_code is None:
            query = f"SELECT {selected} FROM best_score b ORDER BY b.user_id,b.rating DESC LIMIT ? OFFSET ?"
            parameters = (limit, offset)
        else:
            query = (
                f"SELECT {selected} FROM best_score b JOIN user u ON u.user_id=b.user_id "
                "WHERE u.user_code=? ORDER BY b.rating DESC LIMIT ? OFFSET ?"
            )
            parameters = (user_code, limit, offset)
        connection = _readonly(game_db)
        try:
            data = rows(connection, query, parameters)
        finally:
            connection.close()
        return jsonify({"data": data, "count": len(data), "limit": limit, "offset": offset})

    @bp.get("/recent-scores")
    def recent_scores():
        try:
            limit, offset = page_args()
        except ValueError:
            return jsonify({"error": "invalid_pagination"}), 400
        user_code = request.args.get("user_code")
        if user_code is not None and not USER_CODE_PATTERN.fullmatch(user_code):
            return jsonify({"error": "invalid_user_code"}), 400
        restricted = is_restricted()
        selected = ",".join(f"r.{column}" for column in RECENT_SCORE_COLUMNS)
        if restricted:
            if user_code is None:
                query = (
                    f"SELECT {selected} FROM recent30 r "
                    "JOIN user u ON u.user_id=r.user_id "
                    "WHERE COALESCE(u.is_profile_public, 0) = 1 "
                    "ORDER BY r.user_id,r.time_played DESC LIMIT ? OFFSET ?"
                )
                parameters = (limit, offset)
            else:
                query = (
                    f"SELECT {selected} FROM recent30 r "
                    "JOIN user u ON u.user_id=r.user_id "
                    "WHERE COALESCE(u.is_profile_public, 0) = 1 AND u.user_code=? "
                    "ORDER BY r.time_played DESC LIMIT ? OFFSET ?"
                )
                parameters = (user_code, limit, offset)
        elif user_code is None:
            query = f"SELECT {selected} FROM recent30 r ORDER BY r.user_id,r.time_played DESC LIMIT ? OFFSET ?"
            parameters = (limit, offset)
        else:
            query = (
                f"SELECT {selected} FROM recent30 r JOIN user u ON u.user_id=r.user_id "
                "WHERE u.user_code=? ORDER BY r.time_played DESC LIMIT ? OFFSET ?"
            )
            parameters = (user_code, limit, offset)
        connection = _readonly(game_db)
        try:
            data = rows(connection, query, parameters)
        finally:
            connection.close()
        return jsonify({"data": data, "count": len(data), "limit": limit, "offset": offset})

    @bp.get("/plays")
    def plays():
        try:
            limit, offset = page_args()
            user_id = request.args.get("user_id")
            parsed_user_id = None if user_id is None else int(user_id)
            if parsed_user_id is not None and parsed_user_id < 0:
                raise ValueError
        except ValueError:
            return jsonify({"error": "invalid_query"}), 400
        restricted = is_restricted()
        private_ids: list[int] = []
        if restricted:
            game_conn = _readonly(game_db)
            try:
                if parsed_user_id is not None:
                    vis = game_conn.execute(
                        "SELECT COALESCE(is_profile_public, 0) FROM user WHERE user_id=?",
                        (parsed_user_id,),
                    ).fetchone()
                    if vis is None or int(vis[0]) != 1:
                        return jsonify({"data": [], "count": 0, "limit": limit, "offset": offset})
                else:
                    private_ids = [
                        int(r[0])
                        for r in game_conn.execute(
                            "SELECT user_id FROM user WHERE COALESCE(is_profile_public, 0) != 1"
                        ).fetchall()
                    ]
            finally:
                game_conn.close()
        selected = ",".join(PLAY_COLUMNS)
        if parsed_user_id is not None:
            query = (
                f"SELECT {selected} FROM user_score WHERE user_id=? "
                "ORDER BY time_played DESC LIMIT ? OFFSET ?"
            )
            parameters: tuple = (parsed_user_id, limit, offset)
        elif private_ids:
            placeholders = ",".join("?" for _ in private_ids)
            query = (
                f"SELECT {selected} FROM user_score WHERE user_id NOT IN ({placeholders}) "
                "ORDER BY time_played DESC LIMIT ? OFFSET ?"
            )
            parameters = (*private_ids, limit, offset)
        else:
            query = f"SELECT {selected} FROM user_score ORDER BY time_played DESC LIMIT ? OFFSET ?"
            parameters = (limit, offset)
        connection = _readonly(log_db)
        try:
            data = rows(connection, query, parameters)
        finally:
            connection.close()
        return jsonify({"data": data, "count": len(data), "limit": limit, "offset": offset})

    @bp.get("/charts")
    def charts():
        try:
            limit, offset = page_args()
        except ValueError:
            return jsonify({"error": "invalid_pagination"}), 400
        song_id = request.args.get("song_id")
        if song_id is not None and not SONG_ID_PATTERN.fullmatch(song_id):
            return jsonify({"error": "invalid_song_id"}), 400
        selected = ",".join(CHART_COLUMNS)
        if song_id is None:
            query = f"SELECT {selected} FROM chart ORDER BY song_id LIMIT ? OFFSET ?"
            parameters = (limit, offset)
        else:
            query = f"SELECT {selected} FROM chart WHERE song_id=? LIMIT ? OFFSET ?"
            parameters = (song_id, limit, offset)
        connection = _readonly(game_db)
        try:
            data = rows(connection, query, parameters)
        finally:
            connection.close()
        return jsonify({"data": data, "count": len(data), "limit": limit, "offset": offset})

    def asset_response(folder: str, asset_path: str):
        if is_restricted():
            return jsonify({"error": "assets_forbidden_for_community_key"}), 403
        parts = asset_path.split("/")
        if (
            not parts
            or len(asset_path) > 180
            or any(part in {"", ".", ".."} or not ASSET_PART_PATTERN.fullmatch(part) for part in parts)
            or Path(parts[-1]).suffix.lower() not in ASSET_EXTENSIONS
        ):
            return jsonify({"error": "invalid_asset_path"}), 400
        return send_from_directory(assets / folder, asset_path, conditional=True)

    def asset_listing(folder: str):
        if is_restricted():
            return jsonify({"error": "assets_forbidden_for_community_key"}), 403
        try:
            limit, offset = page_args()
        except ValueError:
            return jsonify({"error": "invalid_pagination"}), 400
        now = monotonic()
        with asset_cache_lock:
            cached = asset_cache.get(folder)
            if cached and (now - cached[0]) < ASSET_LIST_CACHE_TTL_SECONDS:
                files = cached[1]
            else:
                base = assets / folder
                files = sorted(
                    path.relative_to(base).as_posix()
                    for path in base.rglob("*")
                    if path.is_file() and path.suffix.lower() in ASSET_EXTENSIONS
                )
                asset_cache[folder] = (now, files)
        data = files[offset:offset + limit]
        return jsonify({"data": data, "count": len(data), "limit": limit, "offset": offset})

    @bp.get("/assets/jackets")
    def jacket_assets():
        return asset_listing("jackets")

    @bp.get("/assets/characters")
    def character_assets():
        return asset_listing("char")

    @bp.get("/assets/jackets/<path:asset_path>")
    def jacket_asset(asset_path: str):
        return asset_response("jackets", asset_path)

    @bp.get("/assets/characters/<path:asset_path>")
    def character_asset(asset_path: str):
        return asset_response("char", asset_path)

    def resolve_player(connection: sqlite3.Connection, restricted: bool):
        user_code = request.args.get("user_code")
        username = request.args.get("username")
        if user_code is not None:
            user_code = user_code.strip()
            if not USER_CODE_PATTERN.fullmatch(user_code):
                return None, (jsonify({"error": "invalid_user_code"}), 400)
        elif username is not None:
            username = username.strip()
            if not username or len(username) > 64:
                return None, (jsonify({"error": "invalid_username"}), 400)
        else:
            return None, (jsonify({"error": "missing_player_query"}), 400)

        user_cols = {row[1] for row in connection.execute("PRAGMA table_info(user)").fetchall()}
        hide_col = "COALESCE(is_hide_rating, 0)" if "is_hide_rating" in user_cols else "0"
        pub_col = "COALESCE(is_profile_public, 0)" if "is_profile_public" in user_cols else "0"
        uncap_ov_col = "COALESCE(is_char_uncapped_override, 0)" if "is_char_uncapped_override" in user_cols else "0"
        uncap_col = "COALESCE(is_char_uncapped, 0)" if "is_char_uncapped" in user_cols else "0"
        optional_cols = []
        for col, default in (
            ("character_id", "NULL"),
            ("song_id", "NULL"),
            ("difficulty", "NULL"),
            ("score", "0"),
            ("shiny_perfect_count", "0"),
            ("perfect_count", "0"),
            ("near_count", "0"),
            ("miss_count", "0"),
            ("clear_type", "0"),
            ("rating", "0.0"),
            ("time_played", "0"),
        ):
            optional_cols.append(col if col in user_cols else f"{default} AS {col}")

        where_parts = ["user_code = ?"] if user_code is not None else ["LOWER(name) = LOWER(?)"]
        params: list[object] = [user_code if user_code is not None else username]
        if restricted:
            where_parts.append(f"{pub_col} = 1")
        row = connection.execute(
            f"SELECT user_id, name, user_code, rating_ptt, {hide_col} AS is_hide_rating, "
            f"{uncap_ov_col} AS is_char_uncapped_override, {uncap_col} AS is_char_uncapped, "
            f"{', '.join(optional_cols)} "
            f"FROM user WHERE {' AND '.join(where_parts)} LIMIT 1",
            tuple(params),
        ).fetchone()
        if row is None:
            return None, (jsonify({"error": "player_not_found"}), 404)
        return dict(row), None

    def build_score_card(
        connection: sqlite3.Connection,
        bot_core,
        user_row: dict,
        play_row: dict,
        *,
        is_recent: bool,
        recent_index: int = 1,
        recent_total: int = 1,
    ):
        tables = {
            str(r[0])
            for r in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        song_id = str(play_row["song_id"])
        diff_id = int(play_row["difficulty"] if play_row["difficulty"] is not None else 2)
        score = int(play_row["score"] or 0)
        clear_type_id = int(play_row["clear_type"] or 0)
        rating = float(play_row["rating"] or 0.0)
        time_played = bot_core.normalize_timestamp_seconds(int(play_row["time_played"] or 0))
        pure_count = int(play_row["perfect_count"] or 0)
        shiny_count = int(play_row["shiny_perfect_count"] or 0)
        near_count = int(play_row["near_count"] or 0)
        miss_count = int(play_row["miss_count"] or 0)

        title = song_id
        constant = None
        if "chart" in tables:
            chart_row = connection.execute(
                "SELECT name, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr "
                "FROM chart WHERE song_id = ? LIMIT 1",
                (song_id,),
            ).fetchone()
            if chart_row is not None:
                title = str(chart_row["name"] or song_id)
                cc_cols = ("rating_pst", "rating_prs", "rating_ftr", "rating_byn", "rating_etr")
                if 0 <= diff_id < len(cc_cols):
                    raw_cc = chart_row[cc_cols[diff_id]]
                    if raw_cc is not None and int(raw_cc) > 0:
                        constant = round(int(raw_cc) / 10.0, 1)

        pb_score = None
        pb_delta = None
        chart_rank = None
        chart_total_players = 0
        b30_rank = None
        user_id = int(user_row["user_id"])

        if "best_score" in tables:
            pb_row = connection.execute(
                "SELECT score FROM best_score WHERE user_id = ? AND song_id = ? AND difficulty = ?",
                (user_id, song_id, diff_id),
            ).fetchone()
            if pb_row is not None:
                pb_score = int(pb_row["score"])
                pb_delta = score - pb_score
            lb_row = connection.execute(
                "SELECT COUNT(*) AS total_players, "
                "SUM(CASE WHEN score > ? THEN 1 ELSE 0 END) AS higher_count "
                "FROM best_score WHERE song_id = ? AND difficulty = ?",
                (pb_score if pb_score is not None else score, song_id, diff_id),
            ).fetchone()
            if lb_row is not None and int(lb_row["total_players"]) > 0:
                chart_total_players = int(lb_row["total_players"])
                if pb_score is not None or not is_recent:
                    chart_rank = int(lb_row["higher_count"] or 0) + 1
            b30_rows = connection.execute(
                "SELECT song_id, difficulty FROM best_score "
                "WHERE user_id = ? AND rating > 0 ORDER BY rating DESC, score DESC, song_id, difficulty LIMIT 50",
                (user_id,),
            ).fetchall()
            for idx, b_row in enumerate(b30_rows, 1):
                if str(b_row["song_id"]) == song_id and int(b_row["difficulty"]) == diff_id:
                    b30_rank = idx
                    break

        raw_ptt = (
            -1
            if int(user_row["is_hide_rating"]) == 1 or user_row["rating_ptt"] is None
            else float(user_row["rating_ptt"])
        )
        is_uncapped = bool(user_row["is_char_uncapped"]) and not bool(user_row["is_char_uncapped_override"])
        character_id = int(user_row["character_id"]) if user_row["character_id"] is not None else None

        return bot_core.ScoreCardData(
            username=str(user_row["name"]),
            user_ptt=bot_core.format_ptt(raw_ptt),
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
            pure_count=pure_count,
            shiny_pure_count=shiny_count,
            near_count=near_count,
            miss_count=miss_count,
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
            user_code=str(user_row["user_code"] or ""),
            character_id=character_id,
            is_char_uncapped=is_uncapped,
            raw_ptt=raw_ptt,
        )

    @bp.get("/render/b50")
    @bp.get("/render/b30")
    def render_b30():
        style = (request.args.get("style") or "wide").strip().lower()
        if style not in {"wide", "vertical"}:
            return jsonify({"error": "invalid_style"}), 400
        restricted = is_restricted()
        connection = _readonly(game_db)
        try:
            player, err = resolve_player(connection, restricted)
        finally:
            connection.close()
        if err is not None:
            return err

        b30n_gen, _, bot_core = _load_renderers(root, assets)
        try:
            image_bytes = (
                b30n_gen.render_b30n2(game_db, int(player["user_id"]))
                if style == "wide"
                else b30n_gen.render_b30n(game_db, int(player["user_id"]))
            )
        except bot_core.ValidationError:
            return jsonify({"error": "no_scores"}), 404
        return Response(image_bytes, mimetype="image/jpeg")

    @bp.get("/render/recent")
    def render_recent():
        raw_index = request.args.get("index", "1").strip()
        try:
            index = int(raw_index)
        except ValueError:
            return jsonify({"error": "invalid_index"}), 400
        if not 1 <= index <= 30:
            return jsonify({"error": "invalid_index"}), 400

        restricted = is_restricted()
        _, card_renderer, bot_core = _load_renderers(root, assets)
        connection = _readonly(game_db)
        try:
            player, err = resolve_player(connection, restricted)
            if err is not None:
                return err

            tables = {
                str(r[0])
                for r in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            play_rows: list[dict] = []
            if "recent30" in tables:
                play_rows = [
                    dict(r)
                    for r in connection.execute(
                        "SELECT song_id, difficulty, score, clear_type, rating, time_played, "
                        "perfect_count, shiny_perfect_count, near_count, miss_count "
                        "FROM recent30 WHERE user_id = ? "
                        "ORDER BY time_played DESC, r_index DESC LIMIT 30",
                        (int(player["user_id"]),),
                    ).fetchall()
                ]
            if player.get("song_id"):
                latest_row = {
                    "song_id": player["song_id"],
                    "difficulty": player["difficulty"] if player["difficulty"] is not None else 2,
                    "score": player["score"] or 0,
                    "clear_type": player["clear_type"] or 0,
                    "rating": player["rating"] or 0.0,
                    "time_played": player["time_played"] or 0,
                    "perfect_count": player["perfect_count"] or 0,
                    "shiny_perfect_count": player["shiny_perfect_count"] or 0,
                    "near_count": player["near_count"] or 0,
                    "miss_count": player["miss_count"] or 0,
                }
                if not play_rows:
                    play_rows = [latest_row]
                else:
                    latest_ts = bot_core.normalize_timestamp_seconds(int(latest_row["time_played"] or 0))
                    top = play_rows[0]
                    top_ts = bot_core.normalize_timestamp_seconds(int(top["time_played"] or 0))
                    same_as_top = (
                        str(top["song_id"]) == str(latest_row["song_id"])
                        and int(top["difficulty"] if top["difficulty"] is not None else 2)
                        == int(latest_row["difficulty"])
                        and int(top["score"] or 0) == int(latest_row["score"] or 0)
                        and abs(top_ts - latest_ts) <= 2
                    )
                    if not same_as_top and latest_ts >= top_ts:
                        play_rows = [latest_row, *play_rows][:30]

            if not play_rows or index > len(play_rows):
                return jsonify({"error": "no_scores"}), 404

            card = build_score_card(
                connection,
                bot_core,
                player,
                play_rows[index - 1],
                is_recent=True,
                recent_index=index,
                recent_total=len(play_rows),
            )
        finally:
            connection.close()

        image_bytes = card_renderer.render_score_card(card)
        return Response(image_bytes, mimetype="image/png")

    @bp.get("/render/score")
    def render_score():
        song_query = (request.args.get("song") or "").strip()
        if not song_query or len(song_query) > 80:
            return jsonify({"error": "invalid_song_query"}), 400
        raw_diff = request.args.get("difficulty")
        parsed_diff = None
        if raw_diff is not None and raw_diff.strip():
            parsed_diff = DIFFICULTY_ALIASES.get(raw_diff.strip().lower())
            if parsed_diff is None:
                return jsonify({"error": "invalid_difficulty"}), 400

        restricted = is_restricted()
        _, card_renderer, bot_core = _load_renderers(root, assets)
        connection = _readonly(game_db)
        try:
            player, err = resolve_player(connection, restricted)
            if err is not None:
                return err

            tables = {
                str(r[0])
                for r in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "best_score" not in tables:
                return jsonify({"error": "score_not_found"}), 404

            song_id = None
            if "chart" in tables:
                q_lower = song_query.lower()
                charts_rows = connection.execute(
                    "SELECT song_id, name FROM chart"
                ).fetchall()
                exact_id = [r["song_id"] for r in charts_rows if str(r["song_id"]).lower() == q_lower]
                exact_name = [r["song_id"] for r in charts_rows if str(r["name"] or "").lower() == q_lower]
                prefix_match = [
                    r["song_id"]
                    for r in charts_rows
                    if str(r["name"] or "").lower().startswith(q_lower)
                    or str(r["song_id"]).lower().startswith(q_lower)
                ]
                sub_match = [
                    r["song_id"]
                    for r in charts_rows
                    if q_lower in str(r["name"] or "").lower()
                    or q_lower in str(r["song_id"]).lower()
                ]
                for bucket in (exact_id, exact_name, prefix_match, sub_match):
                    if bucket:
                        song_id = str(bucket[0])
                        break
            if song_id is None and SONG_ID_PATTERN.fullmatch(song_query):
                song_id = song_query
            if song_id is None:
                return jsonify({"error": "song_not_found"}), 404

            user_id = int(player["user_id"])
            if parsed_diff is not None:
                score_row = connection.execute(
                    "SELECT song_id, difficulty, score, COALESCE(best_clear_type, clear_type) AS clear_type, "
                    "rating, time_played, perfect_count, shiny_perfect_count, near_count, miss_count "
                    "FROM best_score WHERE user_id = ? AND song_id = ? AND difficulty = ? LIMIT 1",
                    (user_id, song_id, parsed_diff),
                ).fetchone()
            else:
                score_row = connection.execute(
                    "SELECT song_id, difficulty, score, COALESCE(best_clear_type, clear_type) AS clear_type, "
                    "rating, time_played, perfect_count, shiny_perfect_count, near_count, miss_count "
                    "FROM best_score WHERE user_id = ? AND song_id = ? ORDER BY difficulty DESC LIMIT 1",
                    (user_id, song_id),
                ).fetchone()

            if score_row is None:
                return jsonify({"error": "score_not_found"}), 404

            card = build_score_card(
                connection,
                bot_core,
                player,
                dict(score_row),
                is_recent=False,
            )
        finally:
            connection.close()

        image_bytes = card_renderer.render_score_card(card)
        return Response(image_bytes, mimetype="image/png")

    return bp
