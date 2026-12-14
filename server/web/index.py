from __future__ import annotations

from flask import Blueprint, g, request

from core.config_manager import Config
from core.sql import Connect
from web.audit import record_audit_event
from web.db import find_user_id as _find_user_id
from web.db import is_number
from web.login import enforce_web_guard
from web.routes import register_all

bp = Blueprint('index', __name__, url_prefix='/web')


@bp.before_request
def _guard_index_blueprint():
    return enforce_web_guard()


@bp.after_request
def _record_admin_audit(response):
    if request.method == 'POST' and g.get('user'):
        forwarded = request.headers.get('X-Forwarded-For', '').split(',')[0].strip()
        ip = forwarded or request.remote_addr or 'unknown'
        record_audit_event(
            admin_user=str(g.user),
            ip=ip,
            endpoint=request.endpoint or '',
            path=request.path,
            form_data=request.form,
            status_code=response.status_code,
        )
    return response


@bp.app_context_processor
def _inject_portal_flag():
    return {
        'portal_enabled': bool(getattr(Config, 'ENABLE_PLAYER_PORTAL', False)),
    }


register_all(bp)
