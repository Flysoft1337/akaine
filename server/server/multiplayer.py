from __future__ import annotations

import html
import json
import logging
import re

from flask import Blueprint, abort, make_response, request

from core.config_manager import Config
from core.error import ArcError, RateLimit
from core.limiter import ArcLimiter
from core.linkplay import MatchStore, Player, RemoteMultiPlayer, Room
from core.notification import RoomInviteNotification
from core.sql import Connect

from .auth import auth_required
from .func import arc_try, success_return

bp = Blueprint('multiplayer', __name__, url_prefix='/multiplayer')

_room_action_limiter = ArcLimiter('20/minute', 'linkplay_room_action')
_room_poll_limiter = ArcLimiter('60/minute', 'linkplay_room_poll')
_chat_send_limiter = ArcLimiter('45/minute', 'linkplay_chat_send')
_chat_poll_limiter = ArcLimiter('180/minute', 'linkplay_chat_poll')
_chat_ip_limiter = ArcLimiter('60/minute', 'linkplay_chat_ip')

_ROOM_CODE_RE = re.compile(r'^[A-Za-z0-9]{6}$')
_SHARE_TOKEN_RE = re.compile(r'^[A-Za-z0-9]{10}$')


def _require_linkplay_enabled() -> None:
    if not Config.LINKPLAY_HOST:
        raise ArcError('The link play server is unavailable.', 151, status=404)


def _check_rate_limit(limiter: ArcLimiter, user_id: int) -> None:
    if not limiter.hit(str(user_id)):
        raise RateLimit('Too many Link Play requests.', status=429)


def _require_json_dict() -> dict:
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ArcError('Invalid JSON payload.', status=400)
    return payload


def _require_song_map(payload: dict) -> dict:
    song_map = payload.get('clientSongMap')
    if not isinstance(song_map, dict):
        raise ArcError('Missing or invalid clientSongMap.', status=400)
    return song_map


def _validate_room_code(room_code: str) -> str:
    if not isinstance(room_code, str) or not _ROOM_CODE_RE.fullmatch(room_code):
        raise ArcError('Invalid room code.', 1202, status=400)
    return room_code.upper()


def _validate_share_token(share_token) -> str:
    if not isinstance(share_token, str) or not _SHARE_TOKEN_RE.fullmatch(share_token):
        raise ArcError('Invalid shareToken.', status=400)
    return share_token


def _display_endpoint() -> str:
    return request.host.split(':')[0] if Config.LINKPLAY_DISPLAY_HOST == '' else Config.LINKPLAY_DISPLAY_HOST


def _client_ip() -> str:
    return request.remote_addr or 'unknown'


def _parse_chat_token(payload: dict) -> int:
    raw_token = payload.get('token')
    try:
        token = int(raw_token)
    except (TypeError, ValueError) as e:
        raise ArcError('Invalid token.', 108, status=400) from e
    if not (1 <= token < (1 << 63)):
        raise ArcError('Invalid token.', 108, status=400)
    return token


def _parse_chat_since(payload: dict) -> int:
    raw_since = payload.get('since', 0)
    try:
        return max(0, int(raw_since))
    except (TypeError, ValueError) as e:
        raise ArcError('Invalid since.', status=400) from e


@bp.route('/me/room/create', methods=['POST'])
@auth_required(request)
@arc_try
def room_create(user_id):
    _require_linkplay_enabled()
    _check_rate_limit(_room_action_limiter, user_id)
    request_payload = _require_json_dict()
    song_map = _require_song_map(request_payload)

    with Connect() as c:
        logging.info(
            'ROOM_CREATE_REQUEST: protocolVersion=%s clientSongMap_entries=%s',
            request_payload.get('protocolVersion'),
            len(song_map))
        x = RemoteMultiPlayer()
        user = Player(c, user_id)
        user.get_song_unlock(song_map)
        x.create_room(user)
        r = x.to_dict()
        r['endPoint'] = _display_endpoint()
        r['port'] = int(Config.LINKPLAY_UDP_PORT)
        logging.info(
            'ROOM_CREATE_RESPONSE: roomCode=%s roomId=%s playerId=%s unlockBytes=%s endPoint=%s port=%s',
            r.get('roomCode'),
            r.get('roomId'),
            r.get('playerId'),
            len(x.room.song_unlock),
            r.get('endPoint'),
            r.get('port'))
        return success_return(r)


@bp.route('/me/room/join/<room_code>', methods=['POST'])
@auth_required(request)
@arc_try
def room_join(user_id, room_code):
    _require_linkplay_enabled()
    _check_rate_limit(_room_action_limiter, user_id)
    room_code = _validate_room_code(room_code)
    payload = _require_json_dict()
    song_map = _require_song_map(payload)

    with Connect() as c:
        x = RemoteMultiPlayer()
        user = Player(c, user_id)
        user.get_song_unlock(song_map)
        room = Room()
        room.room_code = room_code
        x.join_room(room, user)
        r = x.to_dict()
        r['endPoint'] = _display_endpoint()
        r['port'] = int(Config.LINKPLAY_UDP_PORT)
        return success_return(r)


@bp.route('/me/update', methods=['POST'])
@auth_required(request)
@arc_try
def multiplayer_update(user_id):
    _require_linkplay_enabled()
    _check_rate_limit(_room_poll_limiter, user_id)
    payload = _require_json_dict()
    raw_token = payload.get('token')
    try:
        token = int(raw_token)
    except (TypeError, ValueError) as e:
        raise ArcError('Invalid token.', status=400) from e
    if not (1 <= token < (1 << 64)):
        raise ArcError('Invalid token.', status=400)

    with Connect() as c:
        x = RemoteMultiPlayer()
        user = Player(c, user_id)
        user.token = token
        x.update_room(user)
        r = x.to_dict()
        r['endPoint'] = _display_endpoint()
        r['port'] = int(Config.LINKPLAY_UDP_PORT)
        return success_return(r)


@bp.route('/me/room/<room_code>/invite', methods=['POST'])
@auth_required(request)
@arc_try
def room_invite(user_id, room_code):
    _require_linkplay_enabled()
    _check_rate_limit(_room_action_limiter, user_id)
    room_code = _validate_room_code(room_code)

    other_user_id = request.form.get('to', type=int)
    if other_user_id is None or other_user_id <= 0 or other_user_id == user_id:
        raise ArcError('Invalid invite target.', status=400)

    x = RemoteMultiPlayer()
    share_token = x.select_room(room_code=room_code)['share_token']

    with Connect(in_memory=True) as c_m:
        with Connect() as c:
            sender = Player(c, user_id)
            sender.select_user_about_link_play()
            n = RoomInviteNotification.from_sender(
                sender, Player(c, other_user_id), share_token, c_m)
            n.insert()

    return success_return({})


@bp.route('/me/room/status', methods=['POST'])
@auth_required(request)
@arc_try
def room_status(user_id):
    _require_linkplay_enabled()
    _check_rate_limit(_room_poll_limiter, user_id)
    share_token = _validate_share_token(request.form.get('shareToken', type=str))

    x = RemoteMultiPlayer()
    room_code = x.select_room(share_token=share_token)['room_code']

    return success_return({
        'roomId': room_code,
    })


@bp.route('/me/matchmaking/join/', methods=['POST'])
@auth_required(request)
@arc_try
def matchmaking_join(user_id):
    _require_linkplay_enabled()
    _check_rate_limit(_room_action_limiter, user_id)
    payload = _require_json_dict()
    song_map = _require_song_map(payload)

    with Connect() as c:
        user = Player(None, user_id)
        user.get_song_unlock(song_map)

        x = MatchStore(c)
        x.init_player(user)
        r = x.match(user_id)

        if r is None:
            return success_return({
                'userId': user_id,
                'status': 2,
            })

        r['endPoint'] = _display_endpoint()
        r['port'] = int(Config.LINKPLAY_UDP_PORT)
        return success_return(r)


@bp.route('/me/matchmaking/status/', methods=['POST'])
@auth_required(request)
@arc_try
def matchmaking_status(user_id):
    _require_linkplay_enabled()
    _check_rate_limit(_room_poll_limiter, user_id)

    with Connect() as c:
        r = MatchStore(c).match(user_id)
        if r is None:
            return success_return({
                'userId': user_id,
                'status': 0,
            })

        r['endPoint'] = _display_endpoint()
        r['port'] = int(Config.LINKPLAY_UDP_PORT)
        return success_return(r)


@bp.route('/me/matchmaking/leave/', methods=['POST'])
@auth_required(request)
@arc_try
def matchmaking_leave(user_id):
    _require_linkplay_enabled()
    _check_rate_limit(_room_poll_limiter, user_id)

    MatchStore().clear_player(user_id)

    return success_return({})


@bp.route('/chat/send', methods=['POST'])
@arc_try
def chat_send():
    _require_linkplay_enabled()
    if not _chat_ip_limiter.hit(_client_ip()):
        raise RateLimit('Too many Link Play chat requests.', status=429)
    payload = _require_json_dict()
    token = _parse_chat_token(payload)
    since = _parse_chat_since(payload)
    text = payload.get('text')
    if not isinstance(text, str):
        raise ArcError('Invalid chat message.', 1298, status=400)
    if not _chat_send_limiter.hit(str(token)):
        raise RateLimit('Too many Link Play chat messages.', status=429)

    data = RemoteMultiPlayer().chat_send(token, text, since)
    return success_return(data)


@bp.route('/chat/poll', methods=['POST'])
@arc_try
def chat_poll():
    _require_linkplay_enabled()
    payload = _require_json_dict()
    try:
        token = _parse_chat_token(payload)
    except ArcError:
        _chat_ip_limiter.hit(_client_ip())
        raise
    since = _parse_chat_since(payload)
    if not _chat_poll_limiter.hit(str(token)):
        raise RateLimit('Too many Link Play chat polls.', status=429)

    try:
        data = RemoteMultiPlayer().chat_poll(token, since)
    except ArcError as e:
        if e.error_code == 108 and not _chat_ip_limiter.hit(_client_ip()):
            raise RateLimit('Too many Link Play chat requests.', status=429) from e
        raise
    return success_return(data)


def render_room_share_page(share_token: str):
    """Render mobile-friendly Link Play room invite & Android Intent launch page."""
    if not isinstance(share_token, str) or not _SHARE_TOKEN_RE.fullmatch(share_token):
        abort(404)

    room_code: str | None = None
    if Config.LINKPLAY_HOST:
        try:
            room_code = RemoteMultiPlayer().select_room(share_token=share_token).get('room_code')
        except ArcError:
            room_code = None

    host = (request.host or '47.100.211.146').split(':')[0]
    safe_token = html.escape(share_token, quote=True)
    safe_host = html.escape(host, quote=True)
    intent_url = f'intent://{safe_host}/{safe_token}#Intent;scheme=https;package=top.flysoft.arclight;end'

    if room_code:
        safe_code = html.escape(str(room_code), quote=True)
        status_badge = '<span class="badge ok">房间在线</span>'
        code_block = f'''
        <div class="code-box">
          <div class="code-label">6 位房间码</div>
          <div class="code-value" id="roomCode">{safe_code}</div>
          <button class="btn secondary" id="copyBtn" type="button" onclick="copyCode()">复制房间码</button>
        </div>'''
        auto_launch_js = f'if (isAndroid && !isInApp) {{ setTimeout(function() {{ window.location.href = {json.dumps(intent_url)}; }}, 250); }}'
        js_code_var = json.dumps(str(room_code))
    else:
        status_badge = '<span class="badge off">房间已关闭或邀请已过期</span>'
        code_block = '''
        <div class="code-box expired">
          <div class="code-label">邀请状态</div>
          <div class="expired-text">未找到活跃房间，请向房主获取最新房间码或邀请链接。</div>
        </div>'''
        auto_launch_js = ''
        js_code_var = '""'

    page = f'''<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
  <title>Arclight Link Play 房间邀请</title>
  <style>
    :root {{ color-scheme: dark; }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
      padding: 20px; background: radial-gradient(circle at top, #23203d, #0f101a 70%);
      color: #eef1f8; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}
    .card {{
      width: 100%; max-width: 420px; padding: 24px; border-radius: 18px;
      background: rgba(24, 26, 42, 0.92); border: 1px solid rgba(255, 255, 255, 0.1);
      box-shadow: 0 20px 50px rgba(0, 0, 0, 0.45);
    }}
    .head {{ display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 14px; }}
    h1 {{ margin: 0; font-size: 20px; font-weight: 700; letter-spacing: 0.3px; }}
    .badge {{ font-size: 12px; padding: 4px 10px; border-radius: 999px; font-weight: 600; }}
    .badge.ok {{ background: rgba(46, 204, 113, 0.16); color: #6ee7a0; border: 1px solid rgba(46, 204, 113, 0.35); }}
    .badge.off {{ background: rgba(231, 76, 60, 0.16); color: #ff8b80; border: 1px solid rgba(231, 76, 60, 0.35); }}
    .sub {{ margin: 0 0 18px; color: #a7b0c7; font-size: 14px; line-height: 1.5; }}
    .code-box {{
      padding: 16px; border-radius: 14px; text-align: center; margin-bottom: 16px;
      background: rgba(255, 255, 255, 0.04); border: 1px solid rgba(255, 255, 255, 0.08);
    }}
    .code-label {{ font-size: 12px; color: #9aa4be; margin-bottom: 6px; }}
    .code-value {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 34px; font-weight: 800; letter-spacing: 6px; color: #ffffff; margin-bottom: 12px;
    }}
    .expired-text {{ font-size: 14px; color: #cbd2e4; line-height: 1.5; }}
    .btn {{
      display: block; width: 100%; padding: 13px 16px; border-radius: 12px; border: 0;
      font-size: 15px; font-weight: 600; text-align: center; text-decoration: none; cursor: pointer;
    }}
    .btn.primary {{ background: linear-gradient(135deg, #6c5ce7, #4f8cff); color: #fff; margin-bottom: 10px; }}
    .btn.secondary {{ background: rgba(255, 255, 255, 0.1); color: #eef1f8; }}
    .btn.outline {{
      background: transparent; color: #b9c3dc; border: 1px solid rgba(255, 255, 255, 0.16);
      margin-top: 10px; font-size: 14px; padding: 11px 14px;
    }}
    .tip {{
      display: none; margin: 12px 0 0; padding: 10px 12px; border-radius: 10px; font-size: 13px;
      line-height: 1.5; background: rgba(255, 193, 7, 0.12); color: #ffd970;
      border: 1px solid rgba(255, 193, 7, 0.28);
    }}
  </style>
</head>
<body>
  <main class="card">
    <div class="head">
      <h1>Arclight Link Play</h1>
      {status_badge}
    </div>
    <p class="sub">邀请口令：<code>{safe_token}</code></p>
    {code_block}
    <a class="btn primary" href="{intent_url}">打开 Arclight 加入房间</a>
    <a class="btn outline" href="/app/Arclight-7.3.1.apk">下载 / 更新 Arclight 客户端 (APK)</a>
    <div class="tip" id="uaTip">检测到当前在微信 / QQ 内打开，若无法直接拉起游戏，请点击右上角「在浏览器中打开」，或复制上方 6 位房间码在游戏内手动加入。</div>
  </main>
  <script>
    var ua = navigator.userAgent || "";
    var isAndroid = /Android/i.test(ua);
    var isInApp = /MicroMessenger|QQ\\//i.test(ua);
    if (isInApp) {{ document.getElementById("uaTip").style.display = "block"; }}
    function copyCode() {{
      var code = {js_code_var};
      if (!code) return;
      var btn = document.getElementById("copyBtn");
      if (navigator.clipboard && navigator.clipboard.writeText) {{
        navigator.clipboard.writeText(code).then(function() {{ btn.textContent = "已复制: " + code; }});
      }} else {{
        var ta = document.createElement("textarea");
        ta.value = code;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
        btn.textContent = "已复制: " + code;
      }}
    }}
    {auto_launch_js}
  </script>
</body>
</html>'''
    resp = make_response(page, 200)
    resp.headers['Content-Type'] = 'text/html; charset=utf-8'
    resp.headers['Cache-Control'] = 'no-store'
    return resp
