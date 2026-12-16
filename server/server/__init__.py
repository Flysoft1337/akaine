from flask import Blueprint, current_app, jsonify, request

from core.config_manager import Config

from . import (auth, course, friend, multiplayer, notice, others, present, probe,
               purchase, score, user, world, mission)


__bp_old = Blueprint('old_server', __name__)


@__bp_old.route('/<path:any>', methods=['GET', 'POST'])  # 旧版 API 提示
def server_hello(any):
    return jsonify({"success": False, "error_code": 5})


def get_bps():
    def string_to_list(s):
        if isinstance(s, str):
            s = [s]
        elif not isinstance(s, list):
            s = []
        return s

    bp = Blueprint('server', __name__)

    # Temporary census: record each distinct game path once per process so we can see
    # what the live 7.3.1 client actually requests (decides whether remote config can
    # piggyback on featurestatus or needs client code). Paths only - no query, no user
    # data - and never allowed to affect the request.
    seen_paths = set()

    @bp.before_request
    def _client_path_census():
        try:
            if len(seen_paths) >= 400:
                return None
            key = (request.method, request.path)
            if key in seen_paths:
                return None
            seen_paths.add(key)
            current_app.logger.warning(
                "CLIENT_PATH %s %s av=%s auth=%s",
                key[0], key[1], request.headers.get("AppVersion", "-"),
                bool(request.headers.get("Authorization")))
        except Exception:
            return None
        return None
    list(map(bp.register_blueprint, [user.bp2, user.bp, auth.bp, friend.bp, score.bp,
                                     world.bp, purchase.bp, present.bp, others.bp, multiplayer.bp, course.bp, mission.bp,
                                     probe.bp, notice.bp]))

    bps = [Blueprint(x, __name__, url_prefix=x)
           for x in string_to_list(Config.GAME_API_PREFIX)]
    for x in bps:
        x.register_blueprint(bp)

    old_bps = [Blueprint(x, __name__, url_prefix=x)
               for x in string_to_list(Config.OLD_GAME_API_PREFIX)]
    for x in old_bps:
        x.register_blueprint(__bp_old)

    return bps + old_bps
