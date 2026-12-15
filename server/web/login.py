import functools
import hmac
import secrets
import threading
import time

from web.i18n import LANGUAGES, admin_language, tr
from core.config_manager import Config
from core.limiter import ArcLimiter
from flask import (Blueprint, abort, flash, g, redirect, render_template,
                   request, session, url_for)

bp = Blueprint('login', __name__, url_prefix='/web')

bp.add_app_template_global(tr, 'tr')
bp.add_app_template_global(admin_language, 'admin_language')
@bp.app_context_processor
def admin_languages():
    return {'admin_languages': LANGUAGES}

web_login_limiter = ArcLimiter(Config.WEB_LOGIN_RATE_LIMIT, 'web_login')
_WEB_SESSION_TTL_SECONDS = 8 * 3600
_MAX_WEB_SESSIONS = 64
_ACTIVE_WEB_SESSIONS: dict[str, float] = {}
_WEB_SESSION_LOCK = threading.Lock()


def _prune_sessions(now: float) -> None:
    expired = [sid for sid, exp in _ACTIVE_WEB_SESSIONS.items() if exp <= now]
    for sid in expired:
        _ACTIVE_WEB_SESSIONS.pop(sid, None)


def get_csrf_token() -> str:
    token = session.get('_csrf_token')
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        session['_csrf_token'] = token
    return token


def enforce_web_guard():
    if not getattr(Config, 'ENABLE_WEB_ADMIN', False):
        abort(404)
    if not getattr(Config, 'ENABLE_LEGACY_WEB_ADMIN', True) and not request.environ.get('portal.admin'):
        # 旧的直连 /web 入口已停用：后台仅可通过 /portal/api/admin/web/（门户挂载）访问。
        abort(404)
    if g.get('portal_role'):
        return None
    if not Config.USERNAME or not Config.PASSWORD or not Config.SECRET_KEY:
        abort(503)
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and request.endpoint != 'login.login':
        sid = session.get('web_sid')
        now = time.time()
        with _WEB_SESSION_LOCK:
            _prune_sessions(now)
            has_session = isinstance(sid, str) and sid in _ACTIVE_WEB_SESSIONS
        if not has_session:
            return redirect(url_for('login.login'))
        expected = session.get('_csrf_token', '')
        provided = request.form.get('csrf_token') or request.headers.get('X-CSRF-Token', '')
        if not expected or not provided or not hmac.compare_digest(str(expected), str(provided)):
            abort(403)
    return None


@bp.before_request
def _guard_login_blueprint():
    return enforce_web_guard()


@bp.route('/login', methods=('GET', 'POST'))
def login():
    # 登录
    if request.method == 'POST':
        client_ip = request.remote_addr or 'unknown'
        if not web_login_limiter.hit(client_ip):
            return tr('登录尝试过于频繁，请稍后再试。'), 429
        username = request.form.get('username', '')
        password = request.form.get('password', '')
        error = None

        user_ok = hmac.compare_digest(username.encode('utf-8'), Config.USERNAME.encode('utf-8'))
        pass_ok = hmac.compare_digest(password.encode('utf-8'), Config.PASSWORD.encode('utf-8'))
        if not (user_ok and pass_ok):
            error = '用户名或密码错误。'

        if error is None:
            now = time.time()
            sid = secrets.token_urlsafe(32)
            with _WEB_SESSION_LOCK:
                _prune_sessions(now)
                while len(_ACTIVE_WEB_SESSIONS) >= _MAX_WEB_SESSIONS:
                    _ACTIVE_WEB_SESSIONS.pop(next(iter(_ACTIVE_WEB_SESSIONS)), None)
                _ACTIVE_WEB_SESSIONS[sid] = now + _WEB_SESSION_TTL_SECONDS
            session.clear()
            session.permanent = True
            session['web_sid'] = sid
            session['_csrf_token'] = secrets.token_urlsafe(32)
            return redirect(url_for('index.index'))

        flash(error)

    return render_template('web/login.html')


@bp.route('/logout')
def logout():
    # 登出
    sid = session.pop('web_sid', None)
    if isinstance(sid, str):
        with _WEB_SESSION_LOCK:
            _ACTIVE_WEB_SESSIONS.pop(sid, None)
    session.clear()
    flash('已退出登录。')
    return redirect(url_for('index.index'))


def login_required(view):
    # 登录验证，写成了修饰器
    @functools.wraps(view)
    def wrapped_view(**kwargs):
        if g.get('portal_role'):
            return view(**kwargs)
        now = time.time()
        sid = session.get('web_sid')
        with _WEB_SESSION_LOCK:
            _prune_sessions(now)
            valid = isinstance(sid, str) and sid in _ACTIVE_WEB_SESSIONS
        if not valid:
            return redirect(url_for('login.login'))

        g.user = {'user_id': sid, 'username': Config.USERNAME}
        return view(**kwargs)

    return wrapped_view
