from __future__ import annotations

import sqlite3
from contextlib import closing

from flask import flash, redirect, render_template, request, url_for

import web.admin_ops as admin_ops
import web.system
from core.account_provisioning import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, USERNAME_PATTERN
from core.constant import Constant
from core.error import ArcError, NoData
from core.operation import DeleteUserScore, SaveUpdateScore, UnlockUserItem
from core.ptt_v7 import best_potential, stored_potential
from core.user import User
from tools.create_user_cli import create_account
from web.db import find_user_id, open_db
from web.i18n import tr
from web.login import login_required


def register(bp) -> None:
    @bp.route('/create-player', methods=['GET', 'POST'])
    @login_required
    def create_player():
        name = request.form.get('username', '').strip()
        if request.method == 'POST':
            password = request.form.get('password', '')
            if not USERNAME_PATTERN.fullmatch(name):
                flash('用户名限 3 至 16 位英文字母或数字。')
            elif not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH or password != password.strip():
                flash('密码限 8 至 32 位，首尾不能有空格。')
            elif password != request.form.get('confirm'):
                flash('两次输入的密码不一致。')
            else:
                try:
                    player = create_account(Constant.SQLITE_DATABASE_PATH, name, password)
                except ValueError as error:
                    if str(error) != 'username already exists':
                        raise
                    flash('用户名已被使用，请换一个。')
                else:
                    flash(tr('已创建玩家 {name}，好友码 {code}。').format(name=name, code=player['user_code']))
                    return redirect(url_for('index.create_player'), code=303)
        return render_template('web/create_player.html', name=name)

    @bp.route('/allplayer', methods=['GET'])
    @login_required
    def all_player():
        q = request.args.get('q', '').strip()
        status = request.args.get('status', 'all').strip()
        sort = request.args.get('sort', 'ptt_desc').strip()
        if status not in {'all', 'active', 'banned', 'hidden_ptt', 'private'}:
            status = 'all'
        if sort not in {'ptt_desc', 'join_desc', 'id_asc', 'name_asc'}:
            sort = 'ptt_desc'
        with open_db() as c:
            posts = admin_ops.query_players_filtered(c, q=q, status=status, sort=sort)
        return render_template(
            'web/allplayer.html',
            posts=posts,
            q=q,
            status=status,
            sort=sort,
        )

    @bp.route('/changeuser', methods=['GET'])
    @login_required
    def change_user():
        return render_template('web/changeuser.html')

    @bp.route('/changeuser/edituser', methods=['POST'])
    @login_required
    def edit_user():
        error = None
        try:
            raw_ticket = request.form.get('ticket', '').strip()
            ticket = int(raw_ticket) if raw_ticket != '' else None
            if ticket is not None and ticket < 0:
                raise ValueError('negative ticket')

            raw_fragment = request.form.get('fragment', '').strip()
            fragment = int(raw_fragment) if raw_fragment != '' else None
            if fragment is not None and fragment <= 0:
                raise ValueError('non-positive fragment')

            raw_ptt = request.form.get('rating_ptt', '').strip()
            if raw_ptt != '':
                ptt_val = float(raw_ptt)
                if not 0.0 <= ptt_val <= 20.0:
                    raise ValueError('ptt out of range')
                rating_ptt = stored_potential(ptt_val)
            else:
                rating_ptt = None

            raw_stamina = request.form.get('stamina', '').strip()
            stamina = int(raw_stamina) if raw_stamina != '' else None
            if stamina is not None and not (0 <= stamina <= 999):
                raise ValueError('stamina out of range')

            raw_hide_rating = request.form.get('is_hide_rating', '').strip()
            if raw_hide_rating not in {'', '0', '1'}:
                raise ValueError('invalid is_hide_rating')
            is_hide_rating = int(raw_hide_rating) if raw_hide_rating != '' else None

            raw_profile_public = request.form.get('is_profile_public', '').strip()
            if raw_profile_public not in {'', '0', '1'}:
                raise ValueError('invalid is_profile_public')
            is_profile_public = int(raw_profile_public) if raw_profile_public != '' else None
        except ValueError:
            flash('输入的数据格式有误。')
            return redirect(url_for('index.change_user'))

        new_name = request.form.get('new_name', '').strip()
        new_user_code = request.form.get('new_user_code', '').strip()

        with open_db() as c:
            if 'name' not in request.form and 'user_code' not in request.form:
                if ticket is None and fragment is None:
                    error = '没有需要修改的内容。'
                else:
                    if ticket is not None:
                        c.execute('update user set ticket = :ticket', {'ticket': ticket})
                    if fragment is not None:
                        _, sent_cnt = admin_ops.send_fragment_present(c, fragment, user_id=None)
                        flash(f'已向全部 {sent_cnt} 名玩家邮箱发送 {fragment} 残片礼物（进游戏领取生效）')
                    if ticket is not None:
                        flash('全部用户信息修改成功')
            else:
                name = request.form.get('name', '').strip()
                user_code = request.form.get('user_code', '').strip()
                if not name and not user_code:
                    error = '请填写查询条件。'
                else:
                    user_id = find_user_id(c, name, user_code)
                    if not user_id:
                        error = '玩家不存在'
                    else:
                        if new_name and not USERNAME_PATTERN.fullmatch(new_name):
                            error = '用户名限 3 至 16 位英文字母或数字。'
                        elif new_name and c.execute(
                            'select 1 from user where name = ? and user_id != ?',
                            (new_name, user_id),
                        ).fetchone():
                            error = '用户名已存在。'
                        elif new_user_code and not (len(new_user_code) == 9 and new_user_code.isdigit()):
                            error = '好友码必须为 9 位数字。'
                        elif new_user_code and c.execute(
                            'select 1 from user where user_code = ? and user_id != ?',
                            (new_user_code, user_id),
                        ).fetchone():
                            error = '好友码已存在。'
                        else:
                            user_updates = {}
                            if new_name:
                                user_updates['name'] = new_name
                            if new_user_code:
                                user_updates['user_code'] = new_user_code
                            if rating_ptt is not None:
                                user_updates['rating_ptt'] = rating_ptt
                            if ticket is not None:
                                user_updates['ticket'] = ticket
                            if is_hide_rating is not None:
                                user_updates['is_hide_rating'] = is_hide_rating
                            if is_profile_public is not None:
                                user_updates['is_profile_public'] = is_profile_public

                            if not user_updates and fragment is None and stamina is None:
                                error = '没有需要修改的内容。'
                            else:
                                if user_updates:
                                    set_clause = ', '.join(f'{col} = :{col}' for col in user_updates)
                                    params = dict(user_updates, user_id=user_id)
                                    c.execute(f'update user set {set_clause} where user_id = :user_id', params)
                                if stamina is not None:
                                    admin_ops.set_user_stamina(c, user_id, stamina)
                                if fragment is not None:
                                    admin_ops.send_fragment_present(c, fragment, user_id=user_id)
                                    flash(f'已向玩家游戏内邮箱发送 {fragment} 残片礼物（进游戏领取生效）')
                                if user_updates or stamina is not None:
                                    flash('用户信息修改成功')

        if error:
            flash(error)
        return redirect(url_for('index.change_user'))

    @bp.route('/changeuser/recalcptt', methods=['POST'])
    @login_required
    def recalc_user_ptt():
        name = request.form.get('name', '').strip()
        user_code = request.form.get('user_code', '').strip()
        if not name and not user_code:
            flash('请填写查询条件。')
            return redirect(url_for('index.change_user'))
        with open_db() as c:
            user_id = find_user_id(c, name, user_code)
            if not user_id:
                flash('玩家不存在')
                return redirect(url_for('index.change_user'))
            new_ptt = stored_potential(best_potential(c, user_id))
            c.execute('update user set rating_ptt = ? where user_id = ?', (new_ptt, user_id))
        flash(f'已重算 Potential：{new_ptt / 100:.3f}')
        return redirect(url_for('index.change_user'))

    @bp.route('/changeuser/kick', methods=['POST'])
    @login_required
    def kick_user():
        name = request.form.get('name', '').strip()
        user_code = request.form.get('user_code', '').strip()
        if not name and not user_code:
            flash('请填写查询条件。')
            return redirect(url_for('index.change_user'))
        with open_db() as c:
            user_id = find_user_id(c, name, user_code)
            if not user_id:
                flash('玩家不存在')
                return redirect(url_for('index.change_user'))
            removed = admin_ops.kick_user_sessions(c, user_id)
        flash(f'已清除登录状态（{removed} 条会话）。')
        return redirect(url_for('index.change_user'))

    @bp.route('/changeuserpurchase', methods=['GET'])
    @login_required
    def change_user_purchase():
        return render_template('web/changeuserpurchase.html')

    @bp.route('/changeuserpurchase/edituser', methods=['POST'])
    @login_required
    def edit_user_purchase():
        error = None
        flag = True
        name = None
        user_code = None
        try:
            method = request.form['method']
        except Exception:
            flash('请填写查询条件。')
            return redirect(url_for('index.change_user_purchase'))

        with open_db() as c:
            if 'name' not in request.form and 'user_code' not in request.form:
                flag = False
                if method == '0':
                    UnlockUserItem().run()
                else:
                    c.execute('''delete from user_item where type in ('pack', 'single')''')
                flash('全部用户购买信息修改成功')
            else:
                name = request.form['name']
                user_code = request.form['user_code']

            if name or user_code:
                user_id = find_user_id(c, name, user_code)
                if user_id:
                    if method == '0':
                        x = UnlockUserItem()
                        x.set_params(user_id=user_id)
                        x.run()
                    else:
                        c.execute(
                            '''delete from user_item where type in ('pack', 'single') and user_id = :user_id''',
                            {'user_id': user_id},
                        )
                    flash('用户购买信息修改成功')
                else:
                    error = '玩家不存在'
            elif flag:
                error = '请填写查询条件。'

        if error:
            flash(error)
        return redirect(url_for('index.change_user_purchase'))

    @bp.post('/sync-best-to-cloud')
    @login_required
    def sync_best_to_cloud():
        from web.cloud_scores import prepare

        def back(message, category="error"):
            flash(message, category)
            return redirect(url_for("index.update_user_save"), code=303)

        name = request.form.get("name", "").strip()
        code = request.form.get("user_code", "").strip()
        apply = request.form.get("action") == "apply"
        try:
            with closing(sqlite3.connect(Constant.SQLITE_DATABASE_PATH)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
                if not name and not code:
                    return back("请填写查询条件。")
                uid = find_user_id(db, name, code)
                if not uid:
                    return back("玩家不存在")
                player = db.execute("SELECT name,user_code FROM user WHERE user_id=?", (uid,)).fetchone()
                result = prepare(db, uid)
                if result is None:
                    return back("请先在游戏内上传一次云存档。")
                preview, payload = result
                if not preview["changes"] and not preview["grades"]:
                    return back("没有需要写入的成绩。", "info")
                if not apply:
                    return render_template("web/updateusersave.html", preview=preview, player=player), 200, {"Cache-Control":"no-store"}
                if request.form.get("digest") != preview["digest"]:
                    return back("成绩或存档已变化，请重新预览。")
                db.execute("UPDATE user_save SET scores_data=?,clearlamps_data=?,clearedsongs_data=?,createdAt=? WHERE user_id=?", (*payload, uid))
        except ValueError:
            return back("成绩或存档格式异常，未写入。")
        except sqlite3.Error:
            return back("数据库写入失败，请稍后重试。")
        return back("已写入云存档，请在游戏内下载存档。", "success")

    @bp.route('/updateusersave', methods=['POST', 'GET'])
    @login_required
    def update_user_save():
        if request.method == 'GET':
            return render_template('web/updateusersave.html')

        if 'name' not in request.form and 'user_code' not in request.form:
            try:
                SaveUpdateScore().run()
                flash('全部用户存档同步成功')
            except ArcError:
                flash('部分或全部玩家暂无云存档。')
            return redirect(url_for('index.update_user_save'))

        name = request.form.get('name', '').strip()
        user_code = request.form.get('user_code', '').strip()
        if not name and not user_code:
            flash('请填写查询条件。')
            return redirect(url_for('index.update_user_save'))

        with open_db() as c:
            user_id = find_user_id(c, name, user_code)

        if not user_id:
            flash('玩家不存在')
            return redirect(url_for('index.update_user_save'))

        user = User()
        user.user_id = user_id
        try:
            SaveUpdateScore(user).run()
            flash('用户存档同步成功')
        except NoData:
            flash('该玩家暂无云存档。')
        except ArcError:
            flash('操作失败，请检查输入。')
        return redirect(url_for('index.update_user_save'))

    @bp.route('/changeuserpwd', methods=['GET', 'POST'])
    @login_required
    def edit_userpwd():
        if request.method == 'GET':
            return render_template('web/changeuserpwd.html')

        error = None
        name = request.form['name']
        user_code = request.form['user_code']
        pwd = request.form['pwd']
        pwd2 = request.form['pwd2']
        if pwd != pwd2:
            flash('两次输入的密码不一致')
            return render_template('web/changeuserpwd.html')
        if not MIN_PASSWORD_LENGTH <= len(pwd) <= MAX_PASSWORD_LENGTH or pwd != pwd.strip():
            flash('密码限 8 至 32 位，首尾不能有空格。')
            return render_template('web/changeuserpwd.html')

        with open_db() as c:
            if name or user_code:
                user_id = find_user_id(c, name, user_code)
                if user_id:
                    web.system.change_userpwd(c, user_id, pwd)
                    flash('用户密码修改成功')
                else:
                    error = '玩家不存在'
            else:
                error = '请填写查询条件。'

        if error:
            flash(error)
        return redirect(url_for('index.edit_userpwd'))

    @bp.route('/banuser', methods=['POST', 'GET'])
    @login_required
    def ban_user():
        if request.method == 'GET':
            with open_db() as c:
                banned_users = admin_ops.list_banned_users(c)
            return render_template('web/banuser.html', banned_users=banned_users)

        error = None
        name = request.form.get('name', '').strip()
        user_code = request.form.get('user_code', '').strip()

        with open_db() as c:
            if name or user_code:
                user_id = find_user_id(c, name, user_code)
                if user_id:
                    web.system.ban_one_user(c, user_id)
                    flash('用户封禁成功')
                else:
                    error = '玩家不存在'
            else:
                error = '请填写查询条件。'

        if error:
            flash(error)
        return redirect(url_for('index.ban_user'))

    @bp.route('/banuser/tempban', methods=['POST'])
    @login_required
    def tempban_user_route():
        name = request.form.get('name', '').strip()
        user_code = request.form.get('user_code', '').strip()
        raw_hours = request.form.get('duration_hours', '24').strip()
        try:
            hours = float(raw_hours)
        except ValueError:
            flash('封禁时长格式无效。')
            return redirect(url_for('index.ban_user'))
        if not name and not user_code:
            flash('请填写查询条件。')
            return redirect(url_for('index.ban_user'))
        with open_db() as c:
            uid = find_user_id(c, name, user_code)
            if not uid:
                flash('玩家不存在')
                return redirect(url_for('index.ban_user'))
            try:
                until_str = admin_ops.temp_ban_user(c, uid, hours)
                flash(f'已临时封禁玩家（到期时间：{until_str}）。')
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.ban_user'))

    @bp.route('/banuser/unban', methods=['POST'])
    @login_required
    def unban_user_route():
        raw_uid = request.form.get('user_id', '').strip()
        name = request.form.get('name', '').strip()
        user_code = request.form.get('user_code', '').strip()
        gen_random = request.form.get('gen_random') == '1'
        pwd = request.form.get('pwd', '')
        pwd2 = request.form.get('pwd2', '')
        if gen_random:
            import secrets as _sec
            pwd = _sec.token_urlsafe(9)[:12]
            pwd2 = pwd
        if not raw_uid and not name and not user_code:
            flash('请填写查询条件。')
            return redirect(url_for('index.ban_user'))
        if pwd or pwd2:
            if pwd != pwd2:
                flash('两次输入的密码不一致')
                return redirect(url_for('index.ban_user'))
            if not MIN_PASSWORD_LENGTH <= len(pwd) <= MAX_PASSWORD_LENGTH or pwd != pwd.strip():
                flash('密码限 8 至 32 位，首尾不能有空格。')
                return redirect(url_for('index.ban_user'))
        with open_db() as c:
            if raw_uid.isdigit():
                uid = int(raw_uid)
                if not c.execute('SELECT 1 FROM user WHERE user_id = ?', (uid,)).fetchone():
                    uid = None
            else:
                uid = find_user_id(c, name, user_code)
            if not uid:
                flash('玩家不存在')
                return redirect(url_for('index.ban_user'))
            try:
                msg = admin_ops.unban_user(c, uid, pwd or None)
                if gen_random:
                    msg = f'{msg} 随机新密码：{pwd}'
                flash(msg)
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.ban_user'))

    @bp.route('/banuser/deleteuserscore', methods=['POST'])
    @login_required
    def delete_user_score():
        name = request.form.get('name', '').strip()
        user_code = request.form.get('user_code', '').strip()
        if not name and not user_code:
            flash('请填写查询条件。')
            return redirect(url_for('index.ban_user'))
        with open_db() as c:
            user_id = find_user_id(c, name, user_code)
        if not user_id:
            flash('玩家不存在')
            return redirect(url_for('index.ban_user'))
        DeleteUserScore().set_params(user_id=user_id).run()
        flash('用户成绩删除成功')
        return redirect(url_for('index.ban_user'))

    @bp.route('/banuser/deleteuser', methods=['POST'])
    @login_required
    def delete_user_account():
        name = request.form.get('name', '').strip()
        user_code = request.form.get('user_code', '').strip()
        if not name and not user_code:
            flash('请填写查询条件。')
            return redirect(url_for('index.ban_user'))
        with open_db() as c:
            user_id = find_user_id(c, name, user_code)
            if not user_id:
                flash('玩家不存在')
                return redirect(url_for('index.ban_user'))
            admin_ops.delete_user_completely(c, user_id)
        flash('已永久删除玩家账号')
        return redirect(url_for('index.ban_user'))

    @bp.route('/useritems', methods=['GET'])
    @login_required
    def user_items():
        with open_db() as c:
            items = c.execute(
                "select item_id, type from item where type in ('core', 'pick_ticket', 'anni5tix', 'pack', 'single', 'world_song', 'world_unlock', 'course_banner') "
                "order by type, item_id"
            ).fetchall()
            chars = c.execute(
                "select character_id, name from character order by character_id"
            ).fetchall()
        return render_template('web/useritems.html', item_options=items, char_options=chars)

    @bp.route('/useritems/grant', methods=['POST'])
    @login_required
    def grant_user_item_route():
        name = request.form.get('name', '').strip()
        user_code = request.form.get('user_code', '').strip()
        item_type = request.form.get('item_type', '').strip()
        item_id = request.form.get('item_id', '').strip()
        mode = request.form.get('mode', 'add').strip()
        try:
            amount = int(request.form.get('amount', '').strip())
            if amount < 0:
                raise ValueError('negative amount')
        except ValueError:
            flash('输入的数据格式有误。')
            return redirect(url_for('index.user_items'))

        if not name and not user_code:
            flash('请填写查询条件。')
            return redirect(url_for('index.user_items'))

        with open_db() as c:
            user_id = find_user_id(c, name, user_code)
            if not user_id:
                flash('玩家不存在')
                return redirect(url_for('index.user_items'))
            try:
                if item_type == 'fragment':
                    admin_ops.send_fragment_present(c, amount, user_id=user_id)
                    flash(f'已向该玩家邮箱发送 {amount} 残片礼物（进游戏领取生效）。')
                    return redirect(url_for('index.user_items'))
                new_amount = admin_ops.grant_user_item(c, user_id, item_type, item_id, amount, mode)
            except ValueError as exc:
                flash(str(exc))
                return redirect(url_for('index.user_items'))
        flash(f'已更新物品 {item_type}:{item_id}，当前数量 {new_amount}')
        return redirect(url_for('index.user_items'))

    @bp.route('/useritems/chars', methods=['POST'])
    @login_required
    def edit_user_chars_route():
        name = request.form.get('name', '').strip()
        user_code = request.form.get('user_code', '').strip()
        action = request.form.get('action', 'unlock_all_max').strip()
        if not name and not user_code:
            flash('请填写查询条件。')
            return redirect(url_for('index.user_items'))

        with open_db() as c:
            user_id = find_user_id(c, name, user_code)
            if not user_id:
                flash('玩家不存在')
                return redirect(url_for('index.user_items'))

            if action == 'unlock_all_max':
                count = admin_ops.unlock_all_user_characters(c, user_id)
                flash(f'已为该玩家解锁并满级觉醒全部 {count} 个搭档。')
            elif action == 'single':
                try:
                    cid = int(request.form.get('character_id', '').strip())
                    raw_lvl = request.form.get('char_level', '').strip()
                    lvl = int(raw_lvl) if raw_lvl != '' else None
                    if lvl is not None and not (1 <= lvl <= 30):
                        raise ValueError('level range')
                    raw_uncap = request.form.get('is_uncapped', '').strip()
                    if raw_uncap not in {'', '0', '1'}:
                        raise ValueError('uncap range')
                    uncap = int(raw_uncap) if raw_uncap != '' else None
                except ValueError:
                    flash('输入的数据格式有误。')
                    return redirect(url_for('index.user_items'))
                if not admin_ops.set_single_user_character(c, user_id, cid, lvl, uncap):
                    flash('角色不存在')
                    return redirect(url_for('index.user_items'))
                flash(f'已更新搭档 #{cid} 属性。')
            else:
                flash('无效的操作。')
        return redirect(url_for('index.user_items'))

    @bp.route('/useritems/unlockall', methods=['POST'])
    @login_required
    def unlock_all_content_route():
        name = request.form.get('name', '').strip()
        user_code = request.form.get('user_code', '').strip()
        if not name and not user_code:
            flash('请填写查询条件。')
            return redirect(url_for('index.user_items'))
        with open_db() as c:
            user_id = find_user_id(c, name, user_code)
            if not user_id:
                flash('玩家不存在')
                return redirect(url_for('index.user_items'))
            count = admin_ops.unlock_all_user_content(c, user_id)
        flash(f'已解锁全部曲包、单曲与世界模式条目（共 {count} 项）。')
        return redirect(url_for('index.user_items'))

    @bp.route('/player/<int:user_id>', methods=['GET'])
    @login_required
    def player_detail(user_id: int):
        with open_db() as c:
            detail = admin_ops.get_player_detail(c, user_id)
        if detail is None:
            flash('玩家不存在')
            return redirect(url_for('index.all_player'))
        from core.world import MapParser
        detail["maps"] = MapParser().world_info
        detail["progress"] = {w["map_id"]:w for w in detail["worlds"]}
        detail["levels"] = {ch["character_id"]:ch for ch in detail["chars"]}
        detail["packs"] = {i["item_id"] for i in detail["items"] if i["type"]=="pack" and i["amount"]>0}
        return render_template('web/player_detail.html', player=detail)

    @bp.route('/player/<int:user_id>/kick', methods=['POST'])
    @login_required
    def player_kick_sessions(user_id: int):
        with open_db() as c:
            removed = admin_ops.kick_user_sessions(c, user_id)
        flash(f'已踢出该玩家的 {removed} 个在线会话。')
        return redirect(url_for('index.player_detail', user_id=user_id))

    @bp.route('/player/<int:user_id>/unban-temp', methods=['POST'])
    @login_required
    def player_unban_temp(user_id: int):
        with open_db() as c:
            try:
                flash(admin_ops.unban_user(c, user_id, None))
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.player_detail', user_id=user_id))

    @bp.route('/player/<int:user_id>/unlock-world', methods=['POST'])
    @login_required
    def player_unlock_world(user_id: int):
        with open_db() as c:
            admin_ops.clear_world_lock(c, user_id)
        flash('已解除世界模式锁定。')
        return redirect(url_for('index.player_detail', user_id=user_id))

    @bp.route('/player/<int:user_id>/friend/add', methods=['POST'])
    @login_required
    def player_add_friend(user_id: int):
        target = request.form.get('target', '').strip()
        mutual = request.form.get('mutual') == '1'
        if not target:
            flash('请输入目标好友码或用户名。')
            return redirect(url_for('index.player_detail', user_id=user_id))
        with open_db() as c:
            tid = find_user_id(c, target, target if len(target) == 9 and target.isdigit() else '')
            if not tid:
                flash('目标玩家不存在')
                return redirect(url_for('index.player_detail', user_id=user_id))
            try:
                admin_ops.add_friend_pair(c, user_id, tid, mutual=mutual)
                flash('添加好友成功')
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.player_detail', user_id=user_id))

    @bp.route('/player/<int:user_id>/friend/remove', methods=['POST'])
    @login_required
    def player_remove_friend(user_id: int):
        try:
            tid = int(request.form.get('target_user_id', ''))
        except (TypeError, ValueError):
            flash('无效的好友编号。')
            return redirect(url_for('index.player_detail', user_id=user_id))
        with open_db() as c:
            admin_ops.remove_friend_link(c, user_id, tid)
        flash('已移除好友。')
        return redirect(url_for('index.player_detail', user_id=user_id))

    @bp.route('/player/<int:user_id>/present/revoke', methods=['POST'])
    @login_required
    def player_revoke_present(user_id: int):
        present_id = request.form.get('present_id', '').strip()
        with open_db() as c:
            ok = admin_ops.revoke_user_present(c, user_id, present_id)
        flash('已撤回邮箱礼物。' if ok else '未找到对应的邮箱礼物。')
        return redirect(url_for('index.player_detail', user_id=user_id))

    @bp.route('/player/<int:user_id>/profile', methods=['POST'])
    @login_required
    def player_edit_profile(user_id: int):
        payload = {
            'name': request.form.get('name', ''),
            'user_code': request.form.get('user_code', ''),
            'email': request.form.get('email', ''),
            'rating_ptt': request.form.get('rating_ptt', ''),
            'ticket': request.form.get('ticket', ''),
            'stamina': request.form.get('stamina', ''),
            'character_id': request.form.get('character_id', ''),
            'favorite_character': request.form.get('favorite_character', ''),
            'is_skill_sealed': '1' if request.form.get('is_skill_sealed') == '1' else '0',
            'is_hide_rating': '1' if request.form.get('is_hide_rating') == '1' else '0',
            'is_profile_public': '1' if request.form.get('is_profile_public') == '1' else '0',
            'max_stamina_notification_enabled': '1' if request.form.get('max_stamina_notification_enabled') == '1' else '0',
            'mp_notification_enabled': '1' if request.form.get('mp_notification_enabled') == '1' else '0',
            'hide_global_rank': '1' if request.form.get('hide_global_rank') == '1' else '0',
            'current_map': request.form.get('current_map', ''),
            'prog_boost': request.form.get('prog_boost', ''),
            'beyond_boost_gauge': request.form.get('beyond_boost_gauge', ''),
            'kanae_stored_prog': request.form.get('kanae_stored_prog', ''),
            'insight_state': request.form.get('insight_state', ''),
            'custom_banner': request.form.get('custom_banner', ''),
            'role_id': request.form.get('role_id', ''),
        }
        with open_db() as c:
            try:
                admin_ops.update_player_profile(c, user_id, payload)
                flash('玩家资料已更新。')
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='profile'))

    @bp.route('/player/<int:user_id>/recalc-ptt', methods=['POST'])
    @login_required
    def player_recalc_ptt(user_id: int):
        with open_db() as c:
            new_ptt = admin_ops.recalc_player_ptt_and_rank(c, user_id)
        flash(f'已重算 Potential 为 {new_ptt:.3f}。')
        return redirect(url_for('index.player_detail', user_id=user_id))

    @bp.route('/player/<int:user_id>/reset-fragstam', methods=['POST'])
    @login_required
    def player_reset_fragstam(user_id: int):
        with open_db() as c:
            admin_ops.reset_fragstam_cooldown(c, user_id)
        flash('已清除碎片买体力冷却。')
        return redirect(url_for('index.player_detail', user_id=user_id))

    @bp.route('/player/<int:user_id>/send-fragments', methods=['POST'])
    @login_required
    def player_send_fragments(user_id: int):
        try:
            amount = int(request.form.get('amount', '0'))
        except (TypeError, ValueError):
            flash('残片数量必须为整数。')
            return redirect(url_for('index.player_detail', user_id=user_id, _anchor='profile'))
        with open_db() as c:
            try:
                admin_ops.send_fragment_present(c, amount, user_id=user_id)
                flash(f'已向玩家邮箱发送 {amount} 残片礼物。')
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='profile'))

    @bp.route('/player/<int:user_id>/password', methods=['POST'])
    @login_required
    def player_reset_password(user_id: int):
        gen_random = request.form.get('gen_random') == '1'
        if gen_random:
            import secrets as _sec
            pwd = _sec.token_urlsafe(9)[:12]
            pwd2 = pwd
        else:
            pwd = request.form.get('pwd', '')
            pwd2 = request.form.get('pwd2', '')
        if pwd != pwd2:
            flash('两次输入的密码不一致')
            return redirect(url_for('index.player_detail', user_id=user_id, _anchor='security'))
        if not MIN_PASSWORD_LENGTH <= len(pwd) <= MAX_PASSWORD_LENGTH or pwd != pwd.strip():
            flash('密码限 8 至 32 位，首尾不能有空格。')
            return redirect(url_for('index.player_detail', user_id=user_id, _anchor='security'))
        with open_db() as c:
            web.system.change_userpwd(c, user_id, pwd)
        if gen_random:
            flash(f'已生成并重置为随机密码：{pwd}（所有旧会话已注销）。')
        else:
            flash('用户密码修改成功')
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='security'))

    @bp.route('/player/<int:user_id>/tempban', methods=['POST'])
    @login_required
    def player_temp_ban(user_id: int):
        raw_hours = request.form.get('duration_hours', '24').strip()
        try:
            hours = float(raw_hours)
        except ValueError:
            flash('封禁时长格式无效。')
            return redirect(url_for('index.player_detail', user_id=user_id))
        with open_db() as c:
            try:
                until_str = admin_ops.temp_ban_user(c, user_id, hours)
                flash(f'已临时封禁该玩家（到期时间：{until_str}）。')
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.player_detail', user_id=user_id))

    @bp.route('/player/<int:user_id>/ban', methods=['POST'])
    @login_required
    def player_ban_perm(user_id: int):
        with open_db() as c:
            web.system.ban_one_user(c, user_id)
        flash('封禁成功')
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='security'))

    @bp.route('/player/<int:user_id>/unban', methods=['POST'])
    @login_required
    def player_unban_full(user_id: int):
        pwd = request.form.get('pwd', '')
        pwd2 = request.form.get('pwd2', '')
        if pwd or pwd2:
            if pwd != pwd2:
                flash('两次输入的密码不一致')
                return redirect(url_for('index.player_detail', user_id=user_id, _anchor='security'))
            if not MIN_PASSWORD_LENGTH <= len(pwd) <= MAX_PASSWORD_LENGTH or pwd != pwd.strip():
                flash('密码限 8 至 32 位，首尾不能有空格。')
                return redirect(url_for('index.player_detail', user_id=user_id, _anchor='security'))
        with open_db() as c:
            try:
                flash(admin_ops.unban_user(c, user_id, pwd or None))
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='security'))

    @bp.route('/player/<int:user_id>/score/save', methods=['POST'])
    @login_required
    def player_save_score(user_id: int):
        try:
            song_id = request.form.get('song_id', '').strip()
            difficulty = int(request.form.get('difficulty', '2'))
            score = int(request.form.get('score', '0'))
            shiny = int(request.form.get('shiny_perfect_count', '0'))
            perfect = int(request.form.get('perfect_count', '0'))
            near = int(request.form.get('near_count', '0'))
            miss = int(request.form.get('miss_count', '0'))
            clear_type = int(request.form.get('clear_type', '1'))
            raw_best_ct = request.form.get('best_clear_type', '').strip()
            best_ct = int(raw_best_ct) if raw_best_ct != '' else clear_type
        except (TypeError, ValueError):
            flash('成绩参数格式无效。')
            return redirect(url_for('index.player_detail', user_id=user_id, _anchor='scores'))
        with open_db() as c:
            try:
                rating = admin_ops.upsert_user_score(
                    c, user_id, song_id, difficulty, score, shiny, perfect, near, miss, clear_type, best_ct
                )
                flash(f'已保存成绩 {song_id}（Rating: {rating:.3f}），并同步重算 PTT。')
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='scores'))

    @bp.route('/player/<int:user_id>/score/delete', methods=['POST'])
    @login_required
    def player_delete_score(user_id: int):
        song_id = request.form.get('song_id', '').strip()
        try:
            difficulty = int(request.form.get('difficulty', '-1'))
        except (TypeError, ValueError):
            flash('无效的谱面难度。')
            return redirect(url_for('index.player_detail', user_id=user_id, _anchor='scores'))
        with open_db() as c:
            ok = admin_ops.delete_user_single_score(c, user_id, song_id, difficulty)
        flash('已删除该条成绩并重算 PTT。' if ok else '未找到对应的成绩记录。')
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='scores'))

    @bp.route('/player/<int:user_id>/world/save', methods=['POST'])
    @login_required
    def player_save_world(user_id: int):
        map_id = request.form.get('map_id', '').strip()
        try:
            curr_position = int(request.form.get('curr_position', '0'))
            curr_capture = float(request.form.get('curr_capture', '0'))
            is_locked = request.form.get('is_locked') == '1'
        except (TypeError, ValueError):
            flash('世界模式参数格式无效。')
            return redirect(url_for('index.player_detail', user_id=user_id, _anchor='world'))
        with open_db() as c:
            try:
                admin_ops.upsert_user_world(c, user_id, map_id, curr_position, curr_capture, is_locked)
                flash(f'已保存地图 {map_id} 进度。')
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='world'))

    @bp.route('/player/<int:user_id>/world/delete', methods=['POST'])
    @login_required
    def player_delete_world(user_id: int):
        map_id = request.form.get('map_id', '').strip()
        with open_db() as c:
            ok = admin_ops.delete_user_world(c, user_id, map_id)
        flash('已删除该地图进度。' if ok else '未找到该地图进度。')
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='world'))

    @bp.route('/player/<int:user_id>/course/save', methods=['POST'])
    @login_required
    def player_save_course(user_id: int):
        course_id = request.form.get('course_id', '').strip()
        try:
            high_score = int(request.form.get('high_score', '0'))
            best_clear_type = int(request.form.get('best_clear_type', '1'))
        except (TypeError, ValueError):
            flash('段位参数格式无效。')
            return redirect(url_for('index.player_detail', user_id=user_id, _anchor='course-mission'))
        with open_db() as c:
            try:
                admin_ops.upsert_user_course(c, user_id, course_id, high_score, best_clear_type)
                flash(f'已保存段位 {course_id} 记录。')
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='course-mission'))

    @bp.route('/player/<int:user_id>/course/delete', methods=['POST'])
    @login_required
    def player_delete_course(user_id: int):
        course_id = request.form.get('course_id', '').strip()
        with open_db() as c:
            ok = admin_ops.delete_user_course(c, user_id, course_id)
        flash('已删除该段位记录。' if ok else '未找到该段位记录。')
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='course-mission'))

    @bp.route('/player/<int:user_id>/mission/save', methods=['POST'])
    @login_required
    def player_save_mission(user_id: int):
        mission_id = request.form.get('mission_id', '').strip()
        try:
            status = int(request.form.get('status', '0'))
        except (TypeError, ValueError):
            flash('任务状态无效。')
            return redirect(url_for('index.player_detail', user_id=user_id, _anchor='course-mission'))
        with open_db() as c:
            try:
                admin_ops.set_user_mission_status(c, user_id, mission_id, status)
                flash('已更新任务状态。')
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='course-mission'))

    @bp.route('/player/<int:user_id>/char/save', methods=['POST'])
    @login_required
    def player_save_char(user_id: int):
        try:
            cid = int(request.form.get('character_id', ''))
            raw_lvl = request.form.get('level', '').strip()
            lvl = int(raw_lvl) if raw_lvl != '' else None
            raw_uncap = request.form.get('is_uncapped', '').strip()
            uncap = int(raw_uncap) if raw_uncap in ('0', '1') else None
            raw_ov = request.form.get('is_uncapped_override', '').strip()
            ov = int(raw_ov) if raw_ov in ('0', '1') else None
        except (TypeError, ValueError):
            flash('搭档参数格式无效。')
            return redirect(url_for('index.player_detail', user_id=user_id, _anchor='chars'))
        with open_db() as c:
            ok = admin_ops.set_single_user_character(c, user_id, cid, lvl, uncap, ov)
        flash(f'已更新搭档 #{cid}。' if ok else '搭档编号不存在。')
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='chars'))

    @bp.route('/player/<int:user_id>/char/unlock-all', methods=['POST'])
    @login_required
    def player_unlock_all_chars(user_id: int):
        with open_db() as c:
            cnt = admin_ops.unlock_all_user_characters(c, user_id)
        flash(f'已为该玩家解锁并满级觉醒全部 {cnt} 个搭档。')
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='chars'))

    @bp.route('/player/<int:user_id>/item/save', methods=['POST'])
    @login_required
    def player_save_item(user_id: int):
        item_type = request.form.get('item_type', '').strip()
        item_id = request.form.get('item_id', '').strip()
        mode = request.form.get('mode', 'set').strip()
        try:
            amount = int(request.form.get('amount', '0'))
        except (TypeError, ValueError):
            flash('物品数量必须为整数。')
            return redirect(url_for('index.player_detail', user_id=user_id, _anchor='items'))
        with open_db() as c:
            try:
                new_amt = admin_ops.grant_user_item(c, user_id, item_type, item_id, amount, mode)
                flash(f'已更新 {item_type}:{item_id} 数量为 {new_amt}。')
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='items'))

    @bp.route('/player/<int:user_id>/item/delete', methods=['POST'])
    @login_required
    def player_delete_item(user_id: int):
        item_type = request.form.get('item_type', '').strip()
        item_id = request.form.get('item_id', '').strip()
        with open_db() as c:
            ok = admin_ops.delete_user_item(c, user_id, item_type, item_id)
        flash('已移除该道具。' if ok else '未找到对应的道具记录。')
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='items'))

    @bp.route('/player/<int:user_id>/item/unlock-all', methods=['POST'])
    @login_required
    def player_unlock_all_items(user_id: int):
        with open_db() as c:
            cnt = admin_ops.unlock_all_user_content(c, user_id)
        flash(f'已为该玩家解锁全部 {cnt} 项曲包/单曲/世界模式内容。')
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='items'))

    @bp.route('/player/<int:user_id>/present/deliver', methods=['POST'])
    @login_required
    def player_deliver_present(user_id: int):
        present_id = request.form.get('present_id', '').strip()
        with open_db() as c:
            try:
                admin_ops.deliver_present_to_user(c, user_id, present_id)
                flash(f'已向玩家邮箱发放礼物 {present_id}。')
            except ValueError as exc:
                flash(str(exc))
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='social'))

    @bp.route('/player/<int:user_id>/clear-scores', methods=['POST'])
    @login_required
    def player_clear_scores(user_id: int):
        DeleteUserScore().set_params(user_id=user_id).run()
        flash('用户成绩删除成功')
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='security'))

    @bp.route('/player/<int:user_id>/delete', methods=['POST'])
    @login_required
    def player_delete_account(user_id: int):
        with open_db() as c:
            admin_ops.delete_user_completely(c, user_id)
        flash('已永久删除玩家账号')
        return redirect(url_for('index.all_player'))
