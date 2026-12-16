"""Read-only probes for endpoints the 7.3.1 client references but this server never
implemented.

Both the remote-config idea (`featurestatus/me/...`) and the in-game announcement idea
(`notification/me`) hinge on one unknown: does the live client actually request these
paths? Today they simply 404 and the game runs fine, so these handlers keep returning
404 with byte-identical behaviour and only add one log line. Answering 404 is deliberate:
until we know the expected payload shape, inventing one could change client behaviour.

Remove this module once the question is answered.
"""

import logging

from flask import Blueprint, abort, request

log = logging.getLogger("akaine.clientprobe")

bp = Blueprint("probe", __name__)


@bp.route("/featurestatus/me/<path:feature>", methods=["GET", "POST"])
@bp.route("/notification/me", methods=["POST"])  # GET is already served by others.py
@bp.route("/notification/me/<path:rest>", methods=["GET", "POST"])
def client_probe(feature=None, rest=None):
    # WARNING, not INFO: Config.ALLOW_INFO_LOG is False in production, which silently
    # swallows informational lines and made the first probe deployment look like "0 hits".
    log.warning(
        "CLIENT_PROBE %s %s appversion=%s auth=%s query=%s",
        request.method,
        request.path,
        request.headers.get("AppVersion", "-"),
        bool(request.headers.get("Authorization")),
        dict(request.args.items(multi=True)),
    )
    abort(404)
