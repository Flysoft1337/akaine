import json
from urllib.parse import parse_qsl, urlparse

from flask import Blueprint, current_app, g, jsonify, request
from werkzeug.datastructures import ImmutableMultiDict

from core.bundle import BundleDownload
from core.character import UserCharacter
from core.config_manager import Config
from core.constant import Constant
from core.download import DownloadList
from core.error import InputError, RateLimit, ArcError, NoData
from core.item import ItemCharacter
from core.notification import NotificationFactory
from core.sql import Connect
from core.system import GameInfo
from core.user import UserOnline

from .auth import auth_required
from .func import arc_try, error_return, success_return
from .present import present_info
from .purchase import bundle_bundle, bundle_pack, get_single
from .score import song_score_friend
from .user import user_me
from .world import world_all

bp = Blueprint('others', __name__)


@bp.after_request
def no_store_content_bundle(response):
    if request.endpoint and request.endpoint.endswith('.game_content_bundle'):
        response.headers['Cache-Control'] = 'private, no-store'
    return response


@bp.route('/game/info', methods=['GET'])  # 系统信息
def game_info():
    return success_return(GameInfo().to_dict())


@bp.route('/notification/me', methods=['GET'])  # 通知
@auth_required(request)
@arc_try
def notification_me(user_id):
    with Connect(in_memory=True) as c_m:
        x = NotificationFactory(c_m, UserOnline(c_m, user_id))
        return success_return([i.to_dict() for i in x.get_notification()])


@bp.route('/game/content_bundle', methods=['GET'])  # 热更新
@arc_try
def game_content_bundle():
    app_version = request.headers.get('AppVersion')
    bundle_version = request.headers.get('ContentBundle')
    device_id = request.headers.get('DeviceId')
    assetset = request.headers.get('Akaine-Assets')
    with Connect(in_memory=True) as c_m:
        bundle_download = BundleDownload(c_m)
        effective_bundle_version = bundle_version
        bundle_download.set_client_info(
            app_version, effective_bundle_version, device_id, assetset)
        if hasattr(bundle_download, 'set_request_headers'):
            bundle_download.set_request_headers(request.headers)
        ordered_results = bundle_download.get_bundle_list()
        if (not bundle_version or bundle_version == '0.0.0') and len(ordered_results) > 1:
            ordered_results = ordered_results[:1]
        current_app.logger.info(
            'content_bundle request app=%s bundle=%s effective_bundle=%s device=%s results=%s versions=%s assetset=%s',
            app_version,
            bundle_version,
            effective_bundle_version,
            device_id,
            len(ordered_results),
            [item.get('contentBundleVersion') for item in ordered_results],
            bundle_download.assetset or 'none',
        )
        return success_return({
            'orderedResults': ordered_results
        })


@bp.route('/serve/download/me/song', methods=['GET'])  # 歌曲下载
@auth_required(request)
@arc_try
def download_song(user_id):
    with Connect(in_memory=True) as c_m:
        with Connect() as c:
            x = DownloadList(c_m, UserOnline(c, user_id),
                             request.headers.get('AppVersion'))
            x.song_ids = request.args.getlist('sid')
            x.url_flag = json.loads(request.args.get('url', 'true'))
            if x.url_flag and x.is_limited:
                raise RateLimit('You have reached the download limit.', 903)

            x.add_songs()
            return success_return(x.urls)


@bp.route('/finale/progress', methods=['GET'])
def finale_progress():
    # 世界boss血条
    return success_return({'percentage': 100000})


@bp.route('/finale/finale_start', methods=['POST'])
@auth_required(request)
@arc_try
def finale_start(user_id):
    # testify开始，对立再见
    # 但是对立不再见

    with Connect() as c:
        item = ItemCharacter(c)
        item.set_id('55')  # Hikari (Fatalis)
        item.user_claim_item(UserOnline(c, user_id))
        return success_return({})


@bp.route('/finale/finale_end', methods=['POST'])
@auth_required(request)
@arc_try
def finale_end(user_id):

    with Connect() as c:
        item = ItemCharacter(c)
        item.set_id('5')  # Hikari & Tairitsu (Reunion)
        item.user_claim_item(UserOnline(c, user_id))
        return success_return({})


@bp.route('/insight/me/complete/<string:pack_id>', methods=['POST'])
@auth_required(request)
@arc_try
def insight_complete(user_id, pack_id):
    # insight state change
    with Connect() as c:
        u = UserOnline(c, user_id)
        if pack_id == 'eden_append_1':
            item = ItemCharacter(c)
            item.set_id('72')  # Insight (Ascendant - 8th Seeker)
            item.user_claim_item(u)
            u.update_user_one_column('insight_state', 1)
        elif pack_id == 'lephon':
            u.update_user_one_column('insight_state', 3)
        else:
            raise ArcError('Invalid pack_id', 151, status=404)

        return success_return({
            'insight_state': u.insight_state
        })


@bp.route('/applog/me/log', methods=['POST'])
def applog_me():
    # 异常日志，不处理
    return success_return({})



@bp.route('/unlock/me/<path:unlock_id>', methods=['POST'])
@auth_required(request)
@arc_try
def unlock_me(user_id, unlock_id):
    current_app.logger.info(f"unlock_me: user_id={user_id}, unlock_id={unlock_id}")
    with Connect() as c:
        if unlock_id == 'konzetsu_saya':
            item = ItemCharacter(c)
            item.set_id('97')
            item.user_claim_item(UserOnline(c, user_id))
            if Config.CHARACTER_FULL_UNLOCK:
                c.execute('''insert or ignore into user_char_full values(?,?,?,?,?,?,0)''',
                          (user_id, 97, 20, 10000, 0, 0))
            current_app.logger.info(
                f"Successfully unlocked Saya (Absolution) (ID 97) for user {user_id}")
        elif unlock_id.startswith('awaken_'):
            char_name = unlock_id[7:]
            try:
                c.execute('BEGIN IMMEDIATE')
                rows = c.execute('select character_id, skill_id_uncap from character where lower(name) = ?',
                                 (char_name.lower(),)).fetchall()
                if len(rows) != 1 or not rows[0][1]:
                    raise NoData('No such awakening character.', api_error_code=-130)
                char_id = rows[0][0]
                if not c.execute('select 1 from user where user_id = ?', (user_id,)).fetchone():
                    raise NoData('No user.', api_error_code=-3)
                item = ItemCharacter(c)
                item.set_id(str(char_id))
                item.user_claim_item(UserOnline(c, user_id))
                c.execute('update user_char set is_uncapped = 1, is_uncapped_override = 0 where user_id = ? and character_id = ?', (user_id, char_id))
                if Config.CHARACTER_FULL_UNLOCK:
                    c.execute('''insert or ignore into user_char_full
                        (user_id,character_id,level,exp,is_uncapped,is_uncapped_override,skill_flag)
                        select ?,character_id,max_level,case when max_level=30 then 25000 else 10000 end,
                        1,0,0 from character where character_id=?''', (user_id, char_id))
                    c.execute('update user_char_full set is_uncapped = 1, is_uncapped_override = 0 where user_id = ? and character_id = ?', (user_id, char_id))
                c.execute('''update user set is_char_uncapped=1,is_char_uncapped_override=0
                             where user_id=? and character_id=?''', (user_id, char_id))
                character = UserCharacter(c, char_id, UserOnline(c, user_id))
                # Native awakening success consumes the same stats rows as /user/me.
                response = success_return({'updated_characters': [character.to_dict()]})
                current_app.logger.info(f"Successfully awakened character {char_name} (ID {char_id}) for user {user_id}")
                return response
            except Exception as error:
                # Connect commits ArcError and suppresses other failures after rollback.
                c.connection.rollback()
                if not isinstance(error, ArcError):
                    raise ArcError('Character awakening transaction failed.', status=503) from error
                raise
        else:
            current_app.logger.info(f"unlock_me: unhandled generic unlock_id = {unlock_id}")
    return success_return({})


map_dict = {
    '/user/me': user_me,
    '/purchase/bundle/pack': bundle_pack,
    '/serve/download/me/song': download_song,
    '/game/info': game_info,
    '/present/me': present_info,
    '/world/map/me': world_all,
    '/score/song/friend': song_score_friend,
    '/purchase/bundle/bundle': bundle_bundle,
    '/finale/progress': finale_progress,
    '/purchase/bundle/single': get_single
}


@bp.route('/compose/aggregate', methods=['GET'])  # 集成式请求
def aggregate():
    try:
        finally_response = {'success': True, 'value': []}
        raw_calls = request.args.get('calls')
        if not raw_calls:
            return error_return(InputError('Missing calls parameter.'))
        get_list = json.loads(raw_calls)
        if not isinstance(get_list, list) or len(get_list) > 10:
            return error_return(InputError('Invalid calls parameter.'))

        with Connect.shared_connection(Constant.SQLITE_DATABASE_PATH):
            g._aggregate_raw = True
            try:
                for i in get_list:
                    if not isinstance(i, dict) or not isinstance(i.get('endpoint'), str) or 'id' not in i:
                        g._aggregate_raw = False
                        return error_return(InputError('Invalid aggregate item.'))
                    endpoint = i['endpoint']
                    request.args = ImmutableMultiDict(
                        parse_qsl(urlparse(endpoint).query, keep_blank_values=True))

                    resp_t = map_dict[urlparse(endpoint).path]()
                    if isinstance(resp_t, tuple):
                        resp_t = resp_t[0]

                    if isinstance(resp_t, dict):
                        resp = resp_t
                    else:
                        if hasattr(resp_t, "response"):
                            resp_t = resp_t.response[0].decode().rstrip('\n')
                        resp = json.loads(resp_t)

                    if hasattr(resp, 'get') and resp.get('success') is False:
                        finally_response = {'success': False, 'error_code': resp.get(
                            'error_code'), 'id': i['id']}
                        if "extra" in resp:
                            finally_response['extra'] = resp['extra']
                        g._aggregate_raw = False
                        return jsonify(finally_response)

                    finally_response['value'].append(
                        {'id': i.get('id'), 'value': resp['value'] if hasattr(resp, 'get') else resp})
            finally:
                g._aggregate_raw = False

        return jsonify(finally_response)
    except (TypeError, ValueError, KeyError):
        return error_return(InputError('Invalid aggregate request.'))
