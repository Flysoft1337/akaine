from __future__ import annotations

import io
import os
from pathlib import Path

from flask import abort, flash, redirect, render_template, request, send_file, session, url_for
from werkzeug.utils import secure_filename

import web.admin_ops as admin_ops
import web.audit as audit
from core.config_manager import Config
from core.constant import Constant
from core.init import FileChecker
from core.operation import (
    RefreshAllScoreRating,
    RefreshBundleCache,
    RefreshSongFileCache,
    RefreshWorldMapCache,
)
from core.ptt_v7 import best_potential, stored_potential
from web.db import open_db
from web.login import login_required

UPLOAD_FOLDER = 'database'
ALLOWED_EXTENSIONS = {'db'}


def _allowed_file(filename: str) -> bool:
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def register(bp) -> None:
    from . import operations
    operations.register(bp)
    @bp.route('/index')
    @bp.route('/')
    @login_required
    def index():
        with open_db() as c:
            overview = admin_ops.collect_dashboard_overview(c)
        return render_template('web/index.html', overview=overview)

    @bp.route('/quick-jump', methods=['GET'])
    @login_required
    def quick_jump():
        q = request.args.get('q', '').strip()
        if not q:
            return redirect(url_for('index.all_player'))
        with open_db() as c:
            uid, count = admin_ops.quick_find_player(c, q)
        if uid is not None and count == 1:
            return redirect(url_for('index.player_detail', user_id=uid))
        return redirect(url_for('index.all_player', q=q))

    @bp.route('/updatedatabase', methods=['GET', 'POST'])
    @login_required
    def update_database():
        error = None
        if request.method == 'POST':
            if 'file' not in request.files:
                flash('请选择要上传的文件。')
                return redirect(request.url)
            file = request.files['file']
            if file.filename == '':
                flash('未选择文件')
                return redirect(request.url)

            if file and _allowed_file(file.filename) and file.filename in ['arcaea_database.db']:
                filename = 'old_' + secure_filename(file.filename)
                file.save(os.path.join(UPLOAD_FOLDER, filename))
                flash('上传成功')
                try:
                    FileChecker.update_database(os.path.join(UPLOAD_FOLDER, filename))
                    flash('数据更新成功')
                except Exception:
                    flash('数据更新失败')
            else:
                error = '上传失败'

            if error:
                flash(error)

        return render_template('web/updatedatabase.html')

    @bp.route('/updatedatabase/refreshsonghash', methods=['POST'])
    @login_required
    def update_song_hash():
        try:
            RefreshSongFileCache().run()
            flash('数据刷新成功')
        except Exception:
            flash('操作失败，请检查输入。')
        return render_template('web/updatedatabase.html')

    @bp.route('/updatedatabase/refreshsbundle', methods=['POST'])
    @login_required
    def update_content_bundle():
        try:
            RefreshBundleCache().run()
            flash('数据刷新成功')
        except Exception:
            flash('操作失败，请检查输入。')
        return render_template('web/updatedatabase.html')

    @bp.route('/updatedatabase/refreshsongrating', methods=['POST'])
    @login_required
    def update_song_rating():
        RefreshAllScoreRating().run()
        flash('数据刷新成功')
        return render_template('web/updatedatabase.html')

    @bp.route('/updatedatabase/refreshworldmap', methods=['POST'])
    @login_required
    def update_world_map():
        try:
            RefreshWorldMapCache().run()
            flash('世界地图缓存刷新成功')
        except Exception:
            flash('操作失败，请检查输入。')
        return redirect(url_for('index.update_database'))

    @bp.route('/apikeys', methods=['GET'])
    @login_required
    def api_keys():
        new_token = session.pop('_new_api_token', None)
        keys = admin_ops.list_external_api_keys()
        return render_template('web/apikeys.html', keys=keys, new_token=new_token)

    @bp.route('/apikeys/create', methods=['POST'])
    @login_required
    def create_api_key_route():
        scope = request.form.get('scope', 'admin').strip()
        label = request.form.get('label', '').strip()
        try:
            token = admin_ops.create_external_api_key(scope=scope, label=label, created_by='web-admin')
        except ValueError as exc:
            flash(str(exc))
            return redirect(url_for('index.api_keys'))
        session['_new_api_token'] = token
        flash('已生成新的 API Key，请立即复制保存（页面刷新后不再显示明文）。')
        return redirect(url_for('index.api_keys'))

    @bp.route('/apikeys/revoke', methods=['POST'])
    @login_required
    def revoke_api_key_route():
        key_hash = request.form.get('key_hash', '').strip()
        if admin_ops.revoke_external_api_key(key_hash):
            flash('已吊销该 API Key。')
        else:
            flash('未找到对应的 API Key。')
        return redirect(url_for('index.api_keys'))

    @bp.route('/status', methods=['GET'])
    @login_required
    def system_status():
        with open_db() as c:
            status = admin_ops.collect_system_status(c)
        return render_template('web/status.html', status=status)

    @bp.route('/status/backup', methods=['POST'])
    @login_required
    def run_backup_route():
        game_db = Path(Constant.SQLITE_DATABASE_PATH).resolve()
        log_db = Path(Constant.SQLITE_LOG_DATABASE_PATH).resolve()
        bot_db = admin_ops.get_api_key_db_path()
        backup_dir = game_db.parent / 'backup'
        created = []
        try:
            for db_path in (game_db, log_db, bot_db):
                if db_path.is_file():
                    out_path = admin_ops.create_online_backup(db_path, backup_dir)
                    created.append(out_path.name)
            flash(f'热备份完成：{", ".join(created)}' if created else '未找到可备份的数据库文件。')
        except Exception as exc:
            flash(f'热备份失败：{exc}')
        return redirect(url_for('index.system_status'))

    @bp.route('/status/download/<target>', methods=['GET'])
    @login_required
    def download_backup_route(target: str):
        target_map = {
            'game': Path(Constant.SQLITE_DATABASE_PATH).resolve(),
            'log': Path(Constant.SQLITE_LOG_DATABASE_PATH).resolve(),
            'bot': admin_ops.get_api_key_db_path(),
        }
        db_path = target_map.get(target)
        if db_path is None or not db_path.is_file():
            abort(404)
        try:
            data, filename = admin_ops.export_db_gzip_bytes(db_path)
        except Exception as exc:
            flash(f'导出备份失败：{exc}')
            return redirect(url_for('index.system_status'))
        return send_file(
            io.BytesIO(data),
            mimetype='application/gzip',
            as_attachment=True,
            download_name=filename,
        )

    @bp.route('/status/recalcptt-all', methods=['POST'])
    @login_required
    def recalc_all_ptt_route():
        with open_db() as c:
            user_ids = [row[0] for row in c.execute('select user_id from user').fetchall()]
            for uid in user_ids:
                c.execute(
                    'update user set rating_ptt = ? where user_id = ?',
                    (stored_potential(best_potential(c, uid)), uid),
                )
        flash(f'已重算全部 {len(user_ids)} 名玩家的 Potential。')
        return redirect(url_for('index.system_status'))

    @bp.route('/status/clean-expired-bans', methods=['POST'])
    @login_required
    def clean_expired_bans_route():
        with open_db() as c:
            cleaned = admin_ops.clean_expired_temp_bans(c)
        flash(f'已清理 {cleaned} 个过期临时封禁标记。')
        return redirect(url_for('index.system_status'))

    @bp.route('/status/repair-entitlements', methods=['POST'])
    @login_required
    def repair_entitlements_route():
        with open_db() as c:
            res = admin_ops.repair_all_user_entitlements(c)
        flash(
            f"已检查 {res['users_checked']} 名玩家：补齐内容 {res['content_granted']} 项，满级搭档 {res['chars_granted']} 项。"
        )
        return redirect(url_for('index.system_status'))

    @bp.route('/status/kick-session', methods=['POST'])
    @login_required
    def status_kick_session():
        try:
            uid = int(request.form.get('user_id', ''))
        except (TypeError, ValueError):
            flash('无效的玩家编号。')
            return redirect(url_for('index.system_status'))
        with open_db() as c:
            removed = admin_ops.kick_user_sessions(c, uid)
        flash(f'已踢出该玩家的 {removed} 个在线会话。')
        return redirect(url_for('index.system_status'))

    @bp.route('/status/kick-all-sessions', methods=['POST'])
    @login_required
    def status_kick_all_sessions():
        with open_db() as c:
            tables = admin_ops._existing_tables(c)
            for tbl in ('login', 'api_login', 'songplay_token'):
                if tbl in tables:
                    c.execute(f'DELETE FROM {tbl}')
        flash('已强制踢出全服所有在线会话。')
        return redirect(url_for('index.system_status'))

    @bp.route('/status/maintenance', methods=['POST'])
    @login_required
    def toggle_maintenance_route():
        from core import maintenance

        enabled = request.form.get('enabled') == '1'
        message = request.form.get('message', '').strip()
        with open_db() as c:
            state = maintenance.set_state(c, enabled=enabled, message=message)
        flash('已开启服务器维护模式（客户端游戏请求已拦截）。' if state['enabled'] else '已关闭服务器维护模式（恢复正常服务）。')
        return redirect(url_for('index.system_status'))

    @bp.route('/sessions', methods=['GET'])
    @login_required
    def active_sessions():
        q = request.args.get('q', '').strip()
        with open_db() as c:
            data = admin_ops.list_active_sessions(c, q=q)
        return render_template('web/sessions.html', data=data, q=q)

    @bp.route('/sessions/kick-game', methods=['POST'])
    @login_required
    def kick_game_session_route():
        token_id = request.form.get('token_id', '').strip()
        try:
            uid = int(request.form.get('user_id', ''))
        except (TypeError, ValueError):
            flash('无效的玩家编号。')
            return redirect(url_for('index.active_sessions'))
        with open_db() as c:
            ok = admin_ops.kick_single_game_session(c, uid, token_id)
        flash('已踢出该游戏登录会话。' if ok else '未找到对应的游戏登录会话。')
        return redirect(url_for('index.active_sessions'))

    @bp.route('/broadcast-present', methods=['GET', 'POST'])
    @login_required
    def broadcast_present():
        if request.method == 'GET':
            return render_template('web/broadcast_present.html')
        description = request.form.get('description', '').strip()
        item_type = request.form.get('item_type', '').strip()
        item_id = request.form.get('item_id', '').strip()
        if item_type in ('fragment', 'memory') and not item_id:
            item_id = item_type
        include_banned = request.form.get('include_banned') == '1'
        try:
            amount = int(request.form.get('amount', '1'))
            expire_days = int(request.form.get('expire_days', '30'))
            with open_db() as c:
                pid, cnt = admin_ops.broadcast_present(
                    c,
                    description=description,
                    item_type=item_type,
                    item_id=item_id,
                    amount=amount,
                    expire_days=expire_days,
                    include_banned=include_banned,
                )
            flash(f'已向 {cnt} 名玩家发送全服邮箱礼物（{pid}）。')
        except (TypeError, ValueError) as exc:
            flash(str(exc))
        return redirect(url_for('index.broadcast_present'))

    @bp.route('/linkplay', methods=['GET'])
    @login_required
    def linkplay_monitor():
        host = str(getattr(Config, 'LINKPLAY_HOST', '') or '').strip()
        port = int(getattr(Config, 'LINKPLAY_TCP_PORT', 0) or 0)
        rooms = []
        lp_status = 'disabled'
        if host and port > 0:
            try:
                from core.linkplay import RemoteMultiPlayer

                data = RemoteMultiPlayer().get_rooms(offset=0, limit=50)
                rooms = data.get('rooms', []) if isinstance(data, dict) else []
                lp_status = 'online'
            except Exception:
                lp_status = 'offline'
        return render_template('web/linkplay.html', lp_status=lp_status, rooms=rooms)

    @bp.route('/linkplay/close', methods=['POST'])
    @login_required
    def linkplay_close_room():
        room_code = request.form.get('room_code', '').strip().upper()
        if room_code:
            try:
                from core.linkplay import RemoteMultiPlayer

                RemoteMultiPlayer().close_room(room_code)
                flash(f'已强制关闭房间 {room_code}。')
            except Exception as exc:
                flash(f'关闭房间失败：{exc}')
        return redirect(url_for('index.linkplay_monitor'))

    @bp.route('/linkplay/kick', methods=['POST'])
    @login_required
    def linkplay_kick_player():
        room_code = request.form.get('room_code', '').strip().upper()
        try:
            player_id = int(request.form.get('player_id', ''))
        except (TypeError, ValueError):
            flash('无效的玩家编号。')
            return redirect(url_for('index.linkplay_monitor'))
        if room_code and player_id > 0:
            try:
                from core.linkplay import RemoteMultiPlayer

                RemoteMultiPlayer().kick_player(room_code, player_id)
                flash(f'已从房间 {room_code} 踢出玩家 #{player_id}。')
            except Exception as exc:
                flash(f'踢出玩家失败：{exc}')
        return redirect(url_for('index.linkplay_monitor'))

    @bp.route('/portal-ops', methods=['GET'])
    @login_required
    def portal_ops():
        with open_db() as c:
            info = admin_ops.collect_portal_ops_status(c)
        return render_template('web/portal_ops.html', info=info)

    @bp.route('/portal-ops/kick', methods=['POST'])
    @login_required
    def portal_ops_kick():
        sid = request.form.get('sid', '').strip()
        if sid:
            from portal.auth import revoke_listed_session

            revoke_listed_session(sid)
            flash('已踢出该门户网页会话。')
        return redirect(url_for('index.portal_ops'))

    @bp.route('/portal-ops/kick-all', methods=['POST'])
    @login_required
    def portal_ops_kick_all():
        from portal.auth import clear_all_sessions

        clear_all_sessions()
        flash('已清空所有玩家门户网页会话。')
        return redirect(url_for('index.portal_ops'))

    @bp.route('/portal-ops/clear-cache', methods=['POST'])
    @login_required
    def portal_ops_clear_cache():
        removed = admin_ops.clear_portal_render_cache()
        flash(f'已清理 {removed} 张门户渲染缓存图片。')
        return redirect(url_for('index.portal_ops'))

    @bp.route('/audit', methods=['GET'])
    @login_required
    def audit_log():
        q = request.args.get('q', '').strip()
        action = request.args.get('action', '').strip()
        try:
            page = max(1, int(request.args.get('page', '1')))
        except (TypeError, ValueError):
            page = 1
        logs, has_more = audit.query_audit_logs(q=q, action=action, page=page, per_page=50)
        return render_template(
            'web/audit.html',
            logs=logs,
            q=q,
            action=action,
            page=page,
            has_more=has_more,
        )
