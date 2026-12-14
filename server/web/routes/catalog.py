from __future__ import annotations

import time

from flask import flash, redirect, render_template, request, url_for

import web.admin_ops as admin_ops
import web.system
from web.db import find_user_id, is_number, open_db
from web.login import login_required


def register(bp) -> None:
    @bp.route('/allsong', methods=['GET'])
    @login_required
    def all_song():
        def defnum(x):
            if x is not None and x >= 0:
                return x / 10
            return None

        error = None
        posts = []
        with open_db() as c:
            c.execute('''select * from chart''')
            x = c.fetchall()
            if x:
                for i in x:
                    posts.append({
                        'song_id': i[0],
                        'name_en': i[1],
                        'rating_pst': defnum(i[2]),
                        'rating_prs': defnum(i[3]),
                        'rating_ftr': defnum(i[4]),
                        'rating_byn': defnum(i[5]),
                        'rating_etr': defnum(i[6]),
                    })
            else:
                error = '没有谱面数据'

        if error:
            flash(error)
            return render_template('web/allsong.html')
        return render_template('web/allsong.html', posts=posts)

    @bp.route('/changesong', methods=['GET'])
    @login_required
    def change_song():
        sid = request.args.get('sid', '').strip()
        edit_song = None
        if sid:
            with open_db() as c:
                edit_song = admin_ops.get_song_for_edit(c, sid)
        return render_template('web/changesong.html', edit_song=edit_song, sid=sid)

    @bp.route('/changesong/addsong', methods=['POST'])
    @login_required
    def add_song():
        def get_rating(x):
            if is_number(x):
                val = float(x)
                return int(val * 10) if val >= 0 else -1
            return -1

        error = None
        song_id = request.form['sid']
        name_en = request.form['name_en']
        rating_pst = get_rating(request.form['rating_pst'])
        rating_prs = get_rating(request.form['rating_prs'])
        rating_ftr = get_rating(request.form['rating_ftr'])
        rating_byd = get_rating(request.form['rating_byd'])
        rating_etr = get_rating(request.form['rating_etr'])
        if len(song_id) >= 256:
            song_id = song_id[:200]
        if len(name_en) >= 256:
            name_en = name_en[:200]

        with open_db() as c:
            c.execute('''select exists(select * from chart where song_id=:a)''', {'a': song_id})
            if c.fetchone() == (0,):
                c.execute(
                    '''insert into chart values(:a,:b,:c,:d,:e,:f,:g)''',
                    {
                        'a': song_id,
                        'b': name_en,
                        'c': rating_pst,
                        'd': rating_prs,
                        'e': rating_ftr,
                        'f': rating_byd,
                        'g': rating_etr,
                    },
                )
                flash('歌曲添加成功')
            else:
                error = '歌曲已存在'

        if error:
            flash(error)
        return redirect(url_for('index.change_song'))

    @bp.route('/changesong/editsong', methods=['POST'])
    @login_required
    def edit_song_route():
        song_id = request.form.get('sid', '').strip()
        if not song_id:
            flash('请输入歌曲编号。')
            return redirect(url_for('index.change_song'))
        name_en = request.form.get('name_en', '').strip() or None
        ratings = {}
        for key in ('rating_pst', 'rating_prs', 'rating_ftr', 'rating_byd', 'rating_etr'):
            raw = request.form.get(key, '').strip()
            if raw != '':
                if not is_number(raw):
                    flash('定数格式无效。')
                    return redirect(url_for('index.change_song', sid=song_id))
                val = float(raw)
                col_key = 'rating_byn' if key == 'rating_byd' else key
                ratings[col_key] = int(val * 10) if val >= 0 else -1
        with open_db() as c:
            ok = admin_ops.edit_song(c, song_id, name_en, ratings)
        flash('歌曲修改成功' if ok else '歌曲不存在')
        return redirect(url_for('index.change_song', sid=song_id if ok else None))

    @bp.route('/changesong/deletesong', methods=['POST'])
    @login_required
    def delete_song():
        error = None
        song_id = request.form['sid']
        with open_db() as c:
            c.execute('''select exists(select * from chart where song_id=:a)''', {'a': song_id})
            if c.fetchone() == (1,):
                c.execute('''delete from chart where song_id=:a''', {'a': song_id})
                flash('歌曲删除成功')
            else:
                error = '歌曲不存在'
        if error:
            flash(error)
        return redirect(url_for('index.change_song'))

    @bp.route('/allchar', methods=['GET'])
    @login_required
    def all_character():
        error = None
        posts = []
        with open_db() as c:
            c.execute('''select * from character''')
            x = c.fetchall()
            if x:
                for i in x:
                    posts.append({
                        'character_id': i[0],
                        'name': i[1],
                        'max_level': i[2],
                        'frag1': i[3],
                        'prog1': i[4],
                        'overdrive1': i[5],
                        'frag20': i[6],
                        'prog20': i[7],
                        'overdrive20': i[8],
                        'frag30': i[9],
                        'prog30': i[10],
                        'overdrive30': i[11],
                        'skill_id': i[12],
                        'skill_unlock_level': i[13],
                        'skill_id_uncap': i[15],
                        'char_type': i[16],
                        'is_uncapped': i[17] == 1,
                    })
            else:
                error = '没有角色数据'

        if error:
            flash(error)
            return render_template('web/allchar.html')
        return render_template('web/allchar.html', posts=posts)

    @bp.route('/changechar', methods=['GET'])
    @login_required
    def change_character():
        skill_ids = [
            'No_skill', 'gauge_easy', 'note_mirror', 'gauge_hard', 'frag_plus_10_pack_stellights',
            'gauge_easy|frag_plus_15_pst&prs', 'gauge_hard|fail_frag_minus_100', 'frag_plus_5_side_light',
            'visual_hide_hp', 'frag_plus_5_side_conflict', 'challenge_fullcombo_0gauge', 'gauge_overflow',
            'gauge_easy|note_mirror', 'note_mirror', 'visual_tomato_pack_tonesphere', 'frag_rng_ayu',
            'gaugestart_30|gaugegain_70', 'combo_100-frag_1', 'audio_gcemptyhit_pack_groovecoaster',
            'gauge_saya', 'gauge_chuni', 'kantandeshou', 'gauge_haruna', 'frags_nono', 'gauge_pandora',
            'gauge_regulus', 'omatsuri_daynight', 'sometimes(note_mirror|frag_plus_5)',
            'scoreclear_aa|visual_scoregauge', 'gauge_tempest', 'gauge_hard', 'gauge_ilith_summer',
            'frags_kou', 'visual_ink', 'shirabe_entry_fee', 'frags_yume', 'note_mirror|visual_hide_far',
            'frags_ongeki', 'gauge_areus', 'gauge_seele', 'gauge_isabelle', 'gauge_exhaustion',
            'skill_lagrange', 'gauge_safe_10', 'frags_nami', 'skill_elizabeth', 'skill_lily',
            'skill_kanae_midsummer', 'eto_uncap', 'luna_uncap', 'frags_preferred_song',
            'visual_ghost_skynotes', 'ayu_uncap', 'skill_vita', 'skill_fatalis', 'skill_reunion',
            'frags_ongeki_slash', 'frags_ongeki_hard', 'skill_amane', 'skill_kou_winter',
            'gauge_hard|note_mirror', 'skill_shama', 'skill_milk', 'skill_shikoku', 'skill_mika',
            'ilith_awakened_skill', 'skill_mithra', 'skill_toa', 'skill_nami_twilight', 'skill_ilith_ivy',
            'skill_hikari_vanessa', 'skill_maya', 'skill_luin', 'skill_luin_uncap', 'skill_kanae_uncap',
            'skill_doroc_uncap', 'skill_saya_uncap', 'skill_luna_ilot', 'skill_eto_hoppe', 'skill_aichan',
            'skill_nell', 'skill_chinatsu', 'skill_tsumugi', 'skill_nai', 'skill_selene', 'skill_salt',
            'skill_acid', 'skill_hikari_selene', 'skill_hikari_clear', 'skill_tairitsu_fail',
            'skill_nami_sui',
        ]
        return render_template('web/changechar.html', skill_ids=skill_ids)

    @bp.route('/changesong/editchar', methods=['POST'])
    @login_required
    def edit_char():
        error = None
        try:
            character_id = int(request.form['id'])
            level = request.form['level']
            skill_id = request.form['skill_id'] or None
            skill_id_uncap = request.form['skill_id_uncap'] or None
            level = int(level) if level else None
        except Exception:
            flash('输入的数据格式有误。')
            return redirect(url_for('index.change_character'))

        with open_db() as c:
            c.execute('''select exists(select * from character where character_id=:a)''', {'a': character_id})
            if c.fetchone() == (1,):
                if level is None and skill_id is None and skill_id_uncap is None:
                    error = '没有需要修改的内容。'
                else:
                    sql = '''update character set '''
                    sql_dict = {'character_id': character_id}
                    if level is not None:
                        sql += 'max_level = :level, '
                        sql_dict['level'] = level
                    if skill_id is not None:
                        sql += 'skill_id = :skill_id, '
                        sql_dict['skill_id'] = '' if skill_id == 'No_skill' else skill_id
                    if skill_id_uncap is not None:
                        sql += 'skill_id_uncap = :skill_id_uncap, '
                        sql_dict['skill_id_uncap'] = '' if skill_id_uncap == 'No_skill' else skill_id_uncap

                    sql = sql[:-2] + ' where character_id = :character_id'
                    c.execute(sql, sql_dict)
                    flash('角色修改成功')
            else:
                error = '角色不存在'

        if error:
            flash(error)
        return redirect(url_for('index.change_character'))

    @bp.route('/changesong/updatechar', methods=['POST'])
    @login_required
    def update_character():
        with open_db() as c:
            web.system.update_user_char(c)
        flash('数据更新成功')
        return redirect(url_for('index.change_character'))

    @bp.route('/allitem', methods=['GET'])
    @login_required
    def all_item():
        posts = web.system.get_all_item()
        if not posts:
            flash('没有物品数据')
            return render_template('web/allitem.html')
        return render_template('web/allitem.html', posts=posts)

    @bp.route('/changeitem', methods=['GET', 'POST'])
    @login_required
    def change_item():
        error = None
        if request.method == 'POST':
            try:
                item_id = request.form['item_id']
                item_type = request.form['type']
                raw_avail = request.form.get('is_available', '')
                is_available = int(raw_avail) if raw_avail else 0
            except Exception:
                flash('输入的数据格式有误。')
                return redirect(url_for('index.change_item'))

            with open_db() as c:
                c.execute('''select exists(select * from item where item_id=:a and type=:b)''', {'a': item_id, 'b': item_type})
                if c.fetchone() == (0,):
                    c.execute('''insert into item values(?,?,?)''', (item_id, item_type, is_available))
                    flash('物品添加成功')
                else:
                    error = '物品已存在'
            if error:
                flash(error)
        return render_template('web/changeitem.html')

    @bp.route('/changeitem/delete', methods=['POST'])
    @login_required
    def change_item_delete():
        error = None
        try:
            item_id = request.form['item_id']
            item_type = request.form['type']
        except Exception:
            flash('输入的数据格式有误。')
            return redirect(url_for('index.change_item'))

        with open_db() as c:
            c.execute('''select exists(select * from item where item_id=:a and type=:b)''', {'a': item_id, 'b': item_type})
            if c.fetchone() == (1,):
                c.execute('''delete from item where item_id=? and type=?''', (item_id, item_type))
                flash('物品删除成功')
            else:
                error = '物品不存在'
        if error:
            flash(error)
        return render_template('web/changeitem.html')

    @bp.route('/allpurchase', methods=['GET'])
    @login_required
    def all_purchase():
        posts = web.system.get_all_purchase()
        if not posts:
            flash('没有购买数据')
            return render_template('web/allpurchase.html')
        return render_template('web/allpurchase.html', posts=posts)

    @bp.route('/changepurchase', methods=['GET', 'POST'])
    @login_required
    def change_purchase():
        error = None
        if request.method == 'POST':
            try:
                purchase_name = request.form['purchase_name']
                price = request.form['price']
                orig_price = request.form['orig_price']
                discount_from = request.form['discount_from']
                discount_to = request.form['discount_to']
                discount_reason = request.form['discount_reason']

                if price:
                    price = int(price)
                    if price < 0:
                        raise ValueError
                else:
                    price = None
                if orig_price:
                    orig_price = int(orig_price)
                    if orig_price < 0:
                        raise ValueError
                else:
                    orig_price = None
                discount_from = (
                    int(time.mktime(time.strptime(discount_from, "%Y-%m-%dT%H:%M"))) * 1000
                    if discount_from
                    else -1
                )
                discount_to = (
                    int(time.mktime(time.strptime(discount_to, "%Y-%m-%dT%H:%M"))) * 1000
                    if discount_to
                    else -1
                )
                if not discount_reason or discount_reason == '0':
                    discount_reason = ''
            except Exception:
                flash('输入的数据格式有误。')
                return redirect(url_for('index.change_purchase'))

            with open_db() as c:
                c.execute('''select exists(select * from purchase where purchase_name=:a)''', {'a': purchase_name})
                if c.fetchone() == (0,):
                    c.execute(
                        '''insert into purchase values(?,?,?,?,?,?)''',
                        (purchase_name, price, orig_price, discount_from, discount_to, discount_reason),
                    )
                    flash('购买项目添加成功')
                else:
                    error = '购买项目已存在'
            if error:
                flash(error)
        return render_template('web/changepurchase.html')

    @bp.route('/changepurchase/delete', methods=['POST'])
    @login_required
    def change_purchase_delete():
        error = None
        try:
            purchase_name = request.form['purchase_name']
        except Exception:
            flash('输入的数据格式有误。')
            return redirect(url_for('index.change_purchase'))

        with open_db() as c:
            c.execute('''select exists(select * from purchase where purchase_name=:a)''', {'a': purchase_name})
            if c.fetchone() == (1,):
                c.execute('''delete from purchase where purchase_name=?''', (purchase_name,))
                c.execute('''delete from purchase_item where purchase_name=?''', (purchase_name,))
                flash('购买信息删除成功')
            else:
                error = '购买信息不存在'
        if error:
            flash(error)
        return render_template('web/changepurchase.html')

    @bp.route('/changepurchaseitem', methods=['GET', 'POST'])
    @login_required
    def change_purchase_item():
        error = None
        if request.method == 'POST':
            try:
                purchase_name = request.form['purchase_name']
                item_id = request.form['item_id']
                item_type = request.form['type']
                amount = int(request.form['amount'])
            except Exception:
                flash('输入的数据格式有误。')
                return redirect(url_for('index.change_purchase_item'))

            with open_db() as c:
                c.execute(
                    '''select exists(select * from purchase_item where purchase_name=? and item_id=? and type=?)''',
                    (purchase_name, item_id, item_type),
                )
                if c.fetchone() == (0,):
                    c.execute('''select exists(select * from purchase where purchase_name=?)''', (purchase_name,))
                    if c.fetchone() == (1,):
                        c.execute('''select exists(select * from item where item_id=? and type=?)''', (item_id, item_type))
                        if c.fetchone() == (1,):
                            c.execute(
                                '''insert into purchase_item values(?,?,?,?)''',
                                (purchase_name, item_id, item_type, amount),
                            )
                            flash('商品中的物品添加成功')
                        else:
                            error = '物品不存在'
                    else:
                        error = '购买项目不存在'
                else:
                    error = '商品中的物品已存在'
            if error:
                flash(error)
        return render_template('web/changepurchaseitem.html')

    @bp.route('/changepurchaseitem/delete', methods=['POST'])
    @login_required
    def change_purchase_item_delete():
        error = None
        try:
            purchase_name = request.form['purchase_name']
            item_id = request.form['item_id']
            item_type = request.form['type']
        except Exception:
            flash('输入的数据格式有误。')
            return redirect(url_for('index.change_purchase_item'))

        with open_db() as c:
            c.execute(
                '''select exists(select * from purchase_item where purchase_name=? and item_id=? and type=?)''',
                (purchase_name, item_id, item_type),
            )
            if c.fetchone() == (1,):
                c.execute(
                    '''delete from purchase_item where purchase_name=? and item_id=? and type=?''',
                    (purchase_name, item_id, item_type),
                )
                flash('商品中的物品删除成功')
            else:
                error = '商品中的物品不存在'
        if error:
            flash(error)
        return render_template('web/changepurchaseitem.html')

    @bp.route('/allpresent', methods=['GET'])
    @login_required
    def all_present():
        error = None
        posts = []
        with open_db() as c:
            c.execute('''select * from present''')
            x = c.fetchall()
            if x:
                for i in x:
                    items = []
                    c.execute('''select * from present_item where present_id=?''', (i[0],))
                    for j in c.fetchall():
                        if j is not None:
                            items.append({'item_id': j[1], 'type': j[2], 'amount': j[3]})
                    posts.append({
                        'present_id': i[0],
                        'expire_ts': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(int(i[1]) // 1000)),
                        'items': items,
                        'description': i[2],
                    })
            else:
                error = '没有奖励数据'
        if error:
            flash(error)
            return render_template('web/allpresent.html')
        return render_template('web/allpresent.html', posts=posts)

    @bp.route('/changepresent', methods=['GET'])
    @login_required
    def change_present():
        return render_template('web/changepresent.html')

    @bp.route('/changepresent/addpresent', methods=['POST'])
    @login_required
    def add_present():
        present_id = request.form['present_id']
        expire_ts = request.form['expire_ts']
        description = request.form['description']
        item_id = request.form['item_id']
        item_type = request.form['type']
        item_amount = request.form['amount']
        try:
            item_amount = int(item_amount) if item_amount else 1
            expire_ts = int(time.mktime(time.strptime(expire_ts, "%Y-%m-%dT%H:%M"))) * 1000
        except Exception:
            flash('输入的数据格式有误。')
            return redirect(url_for('index.change_present'))

        if len(present_id) >= 256:
            present_id = present_id[:200]
        if len(description) >= 256:
            description = description[:200]

        message = web.system.add_one_present(present_id, expire_ts, description, item_id, item_type, item_amount)
        if message:
            flash(message)
        return redirect(url_for('index.change_present'))

    @bp.route('/changepresent/deletepresent', methods=['POST'])
    @login_required
    def delete_present():
        present_id = request.form['present_id']
        message = web.system.delete_one_present(present_id)
        if message:
            flash(message)
        return redirect(url_for('index.change_present'))

    @bp.route('/deliverpresent', methods=['GET', 'POST'])
    @login_required
    def deliver_present():
        if request.method == 'GET':
            return render_template('web/deliverpresent.html')

        error = None
        flag = True
        name = None
        user_code = None
        present_id = request.form['present_id']

        with open_db() as c:
            if not web.system.is_present_available(c, present_id):
                flash('奖励不存在')
                return render_template('web/deliverpresent.html')

            if 'name' not in request.form and 'user_code' not in request.form:
                flag = False
                web.system.deliver_all_user_present(c, present_id)
                flash('全部用户奖励分发成功')
            else:
                name = request.form['name']
                user_code = request.form['user_code']

            if name or user_code:
                user_id = find_user_id(c, name, user_code)
                if user_id:
                    web.system.deliver_one_user_present(c, present_id, user_id)
                    flash('用户奖励分发成功')
                else:
                    error = '玩家不存在'
            elif flag:
                error = '请填写查询条件。'

        if error:
            flash(error)
        return render_template('web/deliverpresent.html')

    @bp.route('/allredeem', methods=['GET'])
    @login_required
    def all_redeem():
        error = None
        posts = []
        with open_db() as c:
            c.execute('''select * from redeem''')
            x = c.fetchall()
            if x:
                for i in x:
                    items = []
                    c.execute('''select * from redeem_item where code=?''', (i[0],))
                    for j in c.fetchall():
                        if j is not None:
                            items.append({'item_id': j[1], 'type': j[2], 'amount': j[3]})
                    posts.append({'code': i[0], 'items': items, 'type': i[1]})
            else:
                error = '没有兑换码数据'

        if error:
            flash(error)
            return render_template('web/allredeem.html')
        return render_template('web/allredeem.html', posts=posts)

    @bp.route('/changeredeem', methods=['GET'])
    @login_required
    def change_redeem():
        return render_template('web/changeredeem.html')

    @bp.route('/changeredeem/addredeem', methods=['POST'])
    @login_required
    def add_redeem():
        code = request.form['code']
        redeem_amount = request.form['redeem_amount']
        redeem_type = request.form['redeem_type']
        item_id = request.form['item_id']
        item_type = request.form['type']
        item_amount = request.form['amount']
        try:
            item_amount = int(item_amount) if item_amount else 1
            if redeem_amount:
                redeem_amount = int(redeem_amount)
        except Exception:
            flash('输入的数据格式有误。')
            return redirect(url_for('index.change_redeem'))

        if code and not redeem_amount:
            if len(code) > 20 or len(code) < 10:
                flash('兑换码长度应为 10 至 20 位。')
                return redirect(url_for('index.change_redeem'))
            message = web.system.add_one_redeem(code, redeem_type, item_id, item_type, item_amount)
        elif redeem_amount and not code:
            if redeem_amount <= 0 or redeem_amount > 1000:
                flash('生成数量应为 1 至 1000。')
                return redirect(url_for('index.change_redeem'))
            message = web.system.add_some_random_redeem(redeem_amount, redeem_type, item_id, item_type, item_amount)
        elif redeem_amount and code:
            flash('请在指定兑换码和随机生成之间选择一种。')
            return redirect(url_for('index.change_redeem'))
        else:
            flash('请填写必要信息。')
            return redirect(url_for('index.change_redeem'))

        if message:
            flash(message)
        return redirect(url_for('index.change_redeem'))

    @bp.route('/changeredeem/deleteredeem', methods=['POST'])
    @login_required
    def delete_redeem():
        code = request.form['code']
        message = web.system.delete_one_redeem(code)
        if message:
            flash(message)
        return redirect(url_for('index.change_redeem'))

    @bp.route('/redeem/<code>', methods=['GET'])
    @login_required
    def one_redeem(code):
        error = None
        posts = []
        with open_db() as c:
            c.execute(
                '''select user_id, name, user_code from user where user_id in (select user_id from user_redeem where code=:a)''',
                {'a': code},
            )
            x = c.fetchall()
            if x:
                for i in x:
                    posts.append({'user_id': i[0], 'name': i[1], 'user_code': i[2]})
            else:
                error = '没有数据'

        if error:
            flash(error)
            return render_template('web/redeem.html', code=code)
        return render_template('web/redeem.html', posts=posts, code=code)
