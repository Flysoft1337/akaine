"""Mount the existing admin views under the portal cookie path."""
import hmac
from contextlib import closing

from flask import abort, flash, g, redirect, render_template, request, url_for

from core.config_manager import Config
from .auth import game_ro_session, open_game_rw, revoke_user_sessions

PREFIX = "/portal/api/admin"
STAFF = frozenset("""
    index quick_jump all_player create_player player_detail player_edit_profile
    player_kick_sessions player_unlock_world player_recalc_ptt player_reset_fragstam
    player_send_fragments player_reset_password player_temp_ban player_ban_perm
    player_unban_full player_unban_temp player_save_score player_delete_score
    player_save_world player_delete_world player_save_course player_delete_course
    player_save_mission player_save_char player_unlock_all_chars player_save_item
    player_delete_item player_unlock_all_items player_deliver_present player_revoke_present
    player_add_friend player_remove_friend leaderboard play_log single_player_score
    single_player_ptt single_chart_top all_song all_present change_present add_present
    delete_present deliver_present broadcast_present all_redeem change_redeem
    add_redeem delete_redeem one_redeem
""".split())


def role_for(conn, uid):
    row = conn.execute("SELECT role FROM portal_admin WHERE user_id=?", (uid,)).fetchone()
    return row[0] if row else None


def install(app, db_path, current_viewer):
    if "index" not in app.blueprints:
        return
    original = app.wsgi_app

    def mount(env, start_response):
        path = env["PATH_INFO"]
        if path.startswith(PREFIX + "/web/") or path in {
            PREFIX + "/static/admin.css", PREFIX + "/static/dusk.svg", PREFIX + "/static/portal-admin.css"
        }:
            env["SCRIPT_NAME"] = PREFIX
            env["PATH_INFO"] = path[len(PREFIX):]
            env["portal.admin"] = True
        return original(env, start_response)

    app.wsgi_app = mount

    @app.before_request
    def authorize_portal_admin():
        if not request.environ.get("portal.admin") or request.endpoint == "static":
            return
        if request.blueprint != "index" or not Config.ENABLE_PLAYER_PORTAL or not Config.ENABLE_WEB_ADMIN:
            abort(404)
        with game_ro_session(db_path()) as conn:
            sess, viewer = current_viewer(conn)
            if not sess:
                abort(401)
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='portal_admin'").fetchone():
                abort(403)
            role = role_for(conn, sess.user_id)
            if role not in ("super", "admin"):
                abort(403)
            endpoint = request.endpoint.split(".")[-1]
            if endpoint == "player_delete_account" and request.view_args.get("user_id") == sess.user_id:
                abort(403)
            if role == "admin":
                if endpoint not in STAFF or "role_id" in request.form:
                    abort(403)
                target = request.view_args.get("user_id")
                if target is not None and role_for(conn, target):
                    abort(403)
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                token = request.form.get("csrf_token", "")
                if not hmac.compare_digest(token.encode(), sess.csrf_val.encode()):
                    abort(403)
            g.portal_role = role
            g.portal_csrf = sess.csrf_val
            g.user = {"user_id": sess.user_id, "username": viewer["name"]}

    @app.context_processor
    def portal_context():
        if not g.get("portal_role"):
            return {}
        return {"session": {"_csrf_token": g.portal_csrf}, "staff_routes": STAFF}

    @app.after_request
    def private_admin(response):
        if request.environ.get("portal.admin") and request.endpoint != "static":
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Frame-Options"] = "DENY"
        return response

    app.add_url_rule("/web/permissions", "index.permissions", permissions, methods=["GET", "POST"])
    app.extensions["portal_admin_db"] = db_path


def permissions():
    from flask import current_app
    if g.get("portal_role") != "super":
        abort(403)
    with closing(open_game_rw(current_app.extensions["portal_admin_db"]())) as conn:
        if request.method == "POST":
            uid = request.form.get("user_id", type=int)
            role = request.form.get("role")
            if uid is None or uid == g.user["user_id"] or role not in ("super", "admin", "player"):
                abort(400)
            conn.execute("BEGIN IMMEDIATE")
            if role_for(conn, g.user["user_id"]) != "super":
                abort(403)
            if not conn.execute("SELECT 1 FROM user WHERE user_id=?", (uid,)).fetchone():
                abort(404)
            conn.execute("DELETE FROM portal_admin WHERE user_id=?", (uid,))
            if role != "player":
                conn.execute("INSERT INTO portal_admin VALUES (?, ?)", (uid, role))
            conn.commit()
            revoke_user_sessions(uid)
            flash("权限已更新，目标账号需重新登录门户。")
            return redirect(url_for("index.permissions"), code=303)
        players = conn.execute(
            "SELECT u.user_id, u.name, a.role FROM user u LEFT JOIN portal_admin a USING(user_id) "
            "ORDER BY a.role DESC, u.user_id"
        ).fetchall()
        return render_template("web/permissions.html", players=players)
