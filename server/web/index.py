import io
import math
import os
import time
from pathlib import Path

from flask import Blueprint, abort, flash, redirect, render_template, request, send_file, session, url_for
from werkzeug.utils import secure_filename

import web.admin_ops as admin_ops
import web.system
import web.webscore
from core.account_provisioning import USERNAME_PATTERN, MIN_PASSWORD_LENGTH, MAX_PASSWORD_LENGTH
from core.config_manager import Config
from core.constant import Constant
from core.error import ArcError, NoData
from tools.create_user_cli import create_account
from core.init import FileChecker
from core.operation import (DeleteUserScore, RefreshAllScoreRating,
                            RefreshBundleCache, RefreshSongFileCache,
                            RefreshWorldMapCache, SaveUpdateScore,
                            UnlockUserItem)
from core.rank import RankList
from core.ptt_v7 import BEST_COUNT, best_potential, stored_potential
from core.score import Potential
from core.sql import Connect
from core.user import User, UserOnline
from web.i18n import tr
from web.login import enforce_web_guard, login_required

UPLOAD_FOLDER = 'database'
ALLOWED_EXTENSIONS = {'db'}

bp = Blueprint('index', __name__, url_prefix='/web')


@bp.before_request
def _guard_index_blueprint():
    return enforce_web_guard()


def is_number(s):
    try:  # 判断字符串s是有限浮点数
        return math.isfinite(float(s))
    except (TypeError, ValueError):
        return False


def _find_user_id(c, name: str, user_code: str):
    if user_code:
        row = c.execute('select user_id from user where user_code = :a', {'a': user_code}).fetchone()
    elif name:
        row = c.execute('select user_id from user where name = :a', {'a': name}).fetchone()
    else:
        return None
    return row[0] if row else None


@bp.route('/index')
@bp.route('/')
@login_required
def index():
    # 主页
    return render_template('web/index.html')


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


@bp.route('/singleplayer', methods=['POST', 'GET'])
@login_required
def single_player_score():
    # 单个玩家分数查询
    if request.method == 'POST':
        name = request.form['name']
        user_code = request.form['user_code']
        error = None
        if name or user_code:
            with Connect() as c:
                if user_code:
                    c.execute('''select user_id from user where user_code=:a''', {
                        'a': user_code})
                else:
                    c.execute(
                        '''select user_id from user where name=:a''', {'a': name})

                user_id = c.fetchone()
                posts = []
                if user_id:
                    user_id = user_id[0]
                    posts = web.webscore.get_user_score(c, user_id)
                    if not posts:
                        error = '暂无成绩。'
                else:
                    error = '玩家不存在'

        else:
            error = '请填写查询条件。'

        if error:
            flash(error)
        else:
            return render_template('web/singleplayer.html', posts=posts)

    return render_template('web/singleplayer.html')


@bp.route('/singleplayerptt', methods=['POST', 'GET'])
@login_required
def single_player_ptt():
    # 单个玩家PTT详情查询
    if request.method == 'POST':
        name = request.form['name']
        user_code = request.form['user_code']
        error = None
        if name or user_code:
            with Connect() as c:
                if user_code:
                    c.execute('''select user_id from user where user_code=:a''', {
                        'a': user_code})
                else:
                    c.execute(
                        '''select user_id from user where name=:a''', {'a': name})

                user_id = c.fetchone()
                posts = []
                if user_id:
                    user_id = user_id[0]
                    user = web.webscore.get_user(c, user_id)
                    posts = web.webscore.get_user_score(c, user_id, BEST_COUNT)
                    u = User()
                    u.user_id = user_id
                    p = Potential(c, u)
                    recent = p.recent_30_to_dict_list()
                    if not posts:
                        error = '暂无成绩。'
                    else:
                        bestptt = stored_potential(p.value) / 100
                else:
                    error = '玩家不存在'

        else:
            error = '请填写查询条件。'

        if error:
            flash(error)
        else:
            return render_template('web/singleplayerptt.html', posts=posts, user=user, recent=recent, bestptt=bestptt)

    return render_template('web/singleplayerptt.html')


@bp.route('/allplayer', methods=['GET'])
@login_required
def all_player():
    # 所有玩家数据，按照ptt排序
    error = None
    with Connect() as c:
        c.execute('''select * from user order by rating_ptt DESC''')
        x = c.fetchall()
        user_cols = {row[1]: idx for idx, row in enumerate(c.execute("pragma table_info(user)").fetchall())}
        if x:
            posts = []
            for i in x:
                join_date = None
                time_played = None
                if i[3]:
                    join_date = time.strftime('%Y-%m-%d %H:%M:%S',
                                              time.localtime(int(i[3])//1000))
                if i[20]:
                    time_played = time.strftime('%Y-%m-%d %H:%M:%S',
                                                time.localtime(int(i[20])//1000))
                ban_info = admin_ops.parse_ban_status(
                    i[2],
                    i[user_cols['ban_flag']] if 'ban_flag' in user_cols else None,
                )

                max_stam_ts = i[user_cols['max_stamina_ts']] if 'max_stamina_ts' in user_cols else 0
                raw_stam = i[user_cols['stamina']] if 'stamina' in user_cols else 12
                hide_rating = bool(i[user_cols['is_hide_rating']]) if 'is_hide_rating' in user_cols else False
                profile_public = bool(i[user_cols['is_profile_public']]) if 'is_profile_public' in user_cols and i[user_cols['is_profile_public']] is not None else True

                posts.append({'name': i[1],
                              'user_id': i[0],
                              'join_date': join_date,
                              'user_code': i[4],
                              'rating_ptt': i[5],
                              'song_id': i[11],
                              'difficulty': i[12],
                              'score': i[13],
                              'shiny_perfect_count': i[14],
                              'perfect_count': i[15],
                              'near_count': i[16],
                              'miss_count': i[17],
                              'time_played': time_played,
                              'clear_type': i[21],
                              'rating': i[22],
                              'ticket': i[26],
                              'stamina': admin_ops.compute_current_stamina(max_stam_ts, raw_stam),
                              'is_hide_rating': hide_rating,
                              'is_profile_public': profile_public,
                              'ban_flag': ban_info['is_banned'],
                              'temp_ban_active': ban_info['temp_active'],
                              })
        else:
            error = '没有玩家数据'

    if error:
        flash(error)
        return render_template('web/allplayer.html')
    else:
        return render_template('web/allplayer.html', posts=posts)


@bp.route('/allsong', methods=['GET'])
@login_required
def all_song():
    # 所有歌曲数据
    def defnum(x):
        # 定数转换
        if x is not None and x >= 0:
            return x / 10
        return None

    error = None
    with Connect() as c:
        c.execute('''select * from chart''')
        x = c.fetchall()
        if x:
            posts = []
            for i in x:
                posts.append({
                    'song_id': i[0],
                    'name_en': i[1],
                    'rating_pst': defnum(i[2]),
                    'rating_prs': defnum(i[3]),
                    'rating_ftr': defnum(i[4]),
                    'rating_byn': defnum(i[5]),
                    'rating_etr': defnum(i[6])
                })
        else:
            error = '没有谱面数据'

    if error:
        flash(error)
        return render_template('web/allsong.html')
    else:
        return render_template('web/allsong.html', posts=posts)


@bp.route('/singlecharttop', methods=['GET', 'POST'])
@login_required
def single_chart_top():
    # 歌曲排行榜
    if request.method == 'POST':
        song_name = request.form['sid']
        difficulty = request.form['difficulty']
        if difficulty.isdigit():
            difficulty = int(difficulty)
        else:
            difficulty = 0
        error = None
        x = None
        with Connect() as c:
            song_name = '%'+song_name+'%'
            c.execute('''select song_id, name from chart where song_id like :a limit 1''',
                      {'a': song_name})
            x = c.fetchone()

            if x:
                y = RankList(c)
                y.song.set_chart(x[0], difficulty)
                y.limit = -1
                y.select_top()
                posts = y.to_dict_list()
                for i in posts:
                    i['time_played'] = time.strftime('%Y-%m-%d %H:%M:%S',
                                                     time.localtime(i['time_played']))
            else:
                error = '没有找到匹配的歌曲。'

        if not error:
            return render_template('web/singlecharttop.html', posts=posts, song_name_en=x[1], song_id=x[0], difficulty=difficulty)
        else:
            flash(error)

    return render_template('web/singlecharttop.html')


def allowed_file(filename):
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


@bp.route('/updatedatabase', methods=['GET', 'POST'])
@login_required
def update_database():
    # 更新数据库
    error = None
    if request.method == 'POST':
        if 'file' not in request.files:
            flash('请选择要上传的文件。')
            return redirect(request.url)
        file = request.files['file']
        if file.filename == '':
            flash('未选择文件')
            return redirect(request.url)

        if file and allowed_file(file.filename) and file.filename in ['arcaea_database.db']:
            filename = 'old_' + secure_filename(file.filename)
            file.save(os.path.join(UPLOAD_FOLDER, filename))
            flash('上传成功')
            try:
                FileChecker.update_database(
                    os.path.join(UPLOAD_FOLDER, filename))
                flash('数据更新成功')
            except:
                flash('数据更新失败')
        else:
            error = '上传失败'

        if error:
            flash(error)

    return render_template('web/updatedatabase.html')


@bp.route('/updatedatabase/refreshsonghash', methods=['POST'])
@login_required
def update_song_hash():
    # 更新数据库内谱面文件hash值
    try:
        RefreshSongFileCache().run()
        flash('数据刷新成功')
    except:
        flash('操作失败，请检查输入。')
    return render_template('web/updatedatabase.html')


@bp.route('/updatedatabase/refreshsbundle', methods=['POST'])
@login_required
def update_content_bundle():
    # 更新 bundle
    try:
        RefreshBundleCache().run()
        flash('数据刷新成功')
    except:
        flash('操作失败，请检查输入。')
    return render_template('web/updatedatabase.html')


@bp.route('/updatedatabase/refreshsongrating', methods=['POST'])
@login_required
def update_song_rating():
    # 更新所有分数的rating
    RefreshAllScoreRating().run()
    flash('数据刷新成功')
    return render_template('web/updatedatabase.html')


@bp.route('/changesong', methods=['GET'])
@login_required
def change_song():
    # 修改歌曲数据
    return render_template('web/changesong.html')


@bp.route('/changesong/addsong', methods=['POST'])
@login_required
def add_song():
    # 添加歌曲数据
    def get_rating(x):
        # 换算定数
        if is_number(x):
            x = float(x)
            if x >= 0:
                return int(x*10)
            else:
                return -1
        else:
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

    with Connect() as c:
        c.execute(
            '''select exists(select * from chart where song_id=:a)''', {'a': song_id})
        if c.fetchone() == (0,):
            c.execute('''insert into chart values(:a,:b,:c,:d,:e,:f,:g)''', {
                'a': song_id, 'b': name_en, 'c': rating_pst, 'd': rating_prs, 'e': rating_ftr, 'f': rating_byd, 'g': rating_etr})
            flash('歌曲添加成功')
        else:
            error = '歌曲已存在'

    if error:
        flash(error)

    return redirect(url_for('index.change_song'))


@bp.route('/changesong/deletesong', methods=['POST'])
@login_required
def delete_song():
    # 删除歌曲数据

    error = None
    song_id = request.form['sid']
    with Connect() as c:
        c.execute(
            '''select exists(select * from chart where song_id=:a)''', {'a': song_id})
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
    # 所有角色数据
    error = None
    with Connect() as c:
        c.execute('''select * from character''')
        x = c.fetchall()
        if x:
            posts = []
            for i in x:
                posts.append({'character_id': i[0],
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
                              'is_uncapped': i[17] == 1
                              })
        else:
            error = '没有角色数据'

    if error:
        flash(error)
        return render_template('web/allchar.html')
    else:
        return render_template('web/allchar.html', posts=posts)


@bp.route('/changechar', methods=['GET'])
@login_required
def change_character():
    # 修改角色数据
    skill_ids = ['No_skill', 'gauge_easy', 'note_mirror', 'gauge_hard', 'frag_plus_10_pack_stellights', 'gauge_easy|frag_plus_15_pst&prs', 'gauge_hard|fail_frag_minus_100', 'frag_plus_5_side_light', 'visual_hide_hp', 'frag_plus_5_side_conflict', 'challenge_fullcombo_0gauge', 'gauge_overflow', 'gauge_easy|note_mirror', 'note_mirror', 'visual_tomato_pack_tonesphere',
                 'frag_rng_ayu', 'gaugestart_30|gaugegain_70', 'combo_100-frag_1', 'audio_gcemptyhit_pack_groovecoaster', 'gauge_saya', 'gauge_chuni', 'kantandeshou', 'gauge_haruna', 'frags_nono', 'gauge_pandora', 'gauge_regulus', 'omatsuri_daynight', 'sometimes(note_mirror|frag_plus_5)', 'scoreclear_aa|visual_scoregauge', 'gauge_tempest', 'gauge_hard', 'gauge_ilith_summer', 'frags_kou', 'visual_ink', 'shirabe_entry_fee', 'frags_yume', 'note_mirror|visual_hide_far', 'frags_ongeki', 'gauge_areus', 'gauge_seele', 'gauge_isabelle', 'gauge_exhaustion', 'skill_lagrange', 'gauge_safe_10', 'frags_nami', 'skill_elizabeth', 'skill_lily', 'skill_kanae_midsummer', 'eto_uncap', 'luna_uncap', 'frags_preferred_song', 'visual_ghost_skynotes', 'ayu_uncap', 'skill_vita', 'skill_fatalis', 'skill_reunion', 'frags_ongeki_slash', 'frags_ongeki_hard', 'skill_amane', 'skill_kou_winter', 'gauge_hard|note_mirror', 'skill_shama', 'skill_milk', 'skill_shikoku', 'skill_mika', 'ilith_awakened_skill', 'skill_mithra', 'skill_toa', 'skill_nami_twilight', 'skill_ilith_ivy', 'skill_hikari_vanessa', 'skill_maya', 'skill_luin', 'skill_luin_uncap', 'skill_kanae_uncap', 'skill_doroc_uncap', 'skill_saya_uncap', 'skill_luna_ilot', 'skill_eto_hoppe', 'skill_aichan', 'skill_nell', 'skill_chinatsu', 'skill_tsumugi', 'skill_nai', 'skill_selene', 'skill_salt', 'skill_acid', 'skill_hikari_selene', 'skill_hikari_clear', 'skill_tairitsu_fail', 'skill_nami_sui']
    return render_template('web/changechar.html', skill_ids=skill_ids)


@bp.route('/changesong/editchar', methods=['POST'])
@login_required
def edit_char():
    # 修改角色数据

    error = None

    try:
        character_id = int(request.form['id'])
        level = request.form['level']
        skill_id = request.form['skill_id'] or None
        skill_id_uncap = request.form['skill_id_uncap'] or None
        if level:
            level = int(level)
        else:
            level = None
    except:
        error = '输入的数据格式有误。'
        flash(error)
        return redirect(url_for('index.change_character'))

    with Connect() as c:
        c.execute(
            '''select exists(select * from character where character_id=:a)''', {'a': character_id})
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
                    if skill_id == 'No_skill':
                        sql_dict['skill_id'] = ''
                    else:
                        sql_dict['skill_id'] = skill_id
                if skill_id_uncap is not None:
                    sql += 'skill_id_uncap = :skill_id_uncap, '
                    if skill_id_uncap == 'No_skill':
                        sql_dict['skill_id_uncap'] = ''
                    else:
                        sql_dict['skill_id_uncap'] = skill_id_uncap

                sql = sql[:-2]
                sql += ' where character_id = :character_id'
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
    # 更新角色数据
    with Connect() as c:
        web.system.update_user_char(c)

    flash('数据更新成功')
    return redirect(url_for('index.change_character'))


@bp.route('/changeuser', methods=['GET'])
@login_required
def change_user():
    # 修改用户信息

    return render_template('web/changeuser.html')


@bp.route('/changeuser/edituser', methods=['POST'])
@login_required
def edit_user():
    # 修改用户数据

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

    with Connect() as c:
        # 全修改（仅 Memories / 残片）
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
                if user_code:
                    c.execute('select user_id from user where user_code = :a', {'a': user_code})
                else:
                    c.execute('select user_id from user where name = :a', {'a': name})
                row = c.fetchone()
                if not row:
                    error = '玩家不存在'
                else:
                    user_id = row[0]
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
    with Connect() as c:
        user_id = _find_user_id(c, name, user_code)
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
    with Connect() as c:
        user_id = _find_user_id(c, name, user_code)
        if not user_id:
            flash('玩家不存在')
            return redirect(url_for('index.change_user'))
        removed = admin_ops.kick_user_sessions(c, user_id)
    flash(f'已清除登录状态（{removed} 条会话）。')
    return redirect(url_for('index.change_user'))


@bp.route('/changeuserpurchase', methods=['GET'])
@login_required
def change_user_purchase():
    # 修改用户购买

    return render_template('web/changeuserpurchase.html')


@bp.route('/changeuserpurchase/edituser', methods=['POST'])
@login_required
def edit_user_purchase():
    # 修改用户购买

    error = None
    flag = True
    name = None
    user_code = None
    try:
        method = request.form['method']
    except:
        flash('请填写查询条件。')
        return redirect(url_for('index.change_user_purchase'))

    with Connect() as c:

        # 全修改
        if 'name' not in request.form and 'user_code' not in request.form:
            flag = False
            if method == '0':
                UnlockUserItem().run()
            else:
                c.execute(
                    '''delete from user_item where type in ('pack', 'single')''')

            flash('全部用户购买信息修改成功')

        else:
            name = request.form['name']
            user_code = request.form['user_code']

        # 指定修改
        if name or user_code:

            if user_code:
                c.execute('''select user_id from user where user_code=:a''', {
                    'a': user_code})
            else:
                c.execute(
                    '''select user_id from user where name=:a''', {'a': name})

            user_id = c.fetchone()
            if user_id:
                user_id = user_id[0]

                if method == '0':
                    x = UnlockUserItem()
                    x.set_params(user_id=user_id)
                    x.run()
                else:
                    c.execute('''delete from user_item where type in ('pack', 'single') and user_id = :user_id''', {
                        'user_id': user_id})
                flash('用户购买信息修改成功')

            else:
                error = '玩家不存在'

        else:
            if flag:
                error = '请填写查询条件。'

    if error:
        flash(error)

    return redirect(url_for('index.change_user_purchase'))


@bp.route('/allitem', methods=['GET'])
@login_required
def all_item():
    # 所有物品数据

    error = None
    posts = web.system.get_all_item()
    if not posts:
        error = '没有物品数据'

    if error:
        flash(error)
        return render_template('web/allitem.html')
    else:
        return render_template('web/allitem.html', posts=posts)


@bp.route('/changeitem', methods=['GET', 'POST'])
@login_required
def change_item():
    # 添加物品信息

    error = None
    if request.method == 'POST':
        try:
            item_id = request.form['item_id']
            item_type = request.form['type']
            try:
                is_available = request.form['is_available']
                if is_available:
                    is_available = int(is_available)
                else:
                    is_available = 0
            except:
                is_available = 0

        except:
            error = '输入的数据格式有误。'
            flash(error)
            return redirect(url_for('index.change_item'))

        with Connect() as c:
            c.execute(
                '''select exists(select * from item where item_id=:a and type=:b)''', {'a': item_id, 'b': item_type})
            if c.fetchone() == (0,):
                c.execute('''insert into item values(?,?,?)''',
                          (item_id, item_type, is_available))
                flash('物品添加成功')
            else:
                error = '物品已存在'

        if error:
            flash(error)

    return render_template('web/changeitem.html')


@bp.route('/changeitem/delete', methods=['POST'])
@login_required
def change_item_delete():
    # 删除物品信息

    error = None
    try:
        item_id = request.form['item_id']
        item_type = request.form['type']
    except:
        error = '输入的数据格式有误。'
        flash(error)
        return redirect(url_for('index.change_item'))

    with Connect() as c:
        c.execute(
            '''select exists(select * from item where item_id=:a and type=:b)''', {'a': item_id, 'b': item_type})
        if c.fetchone() == (1,):
            c.execute('''delete from item where item_id=? and type=?''',
                      (item_id, item_type))
            flash('物品删除成功')
        else:
            error = '物品不存在'

    if error:
        flash(error)

    return render_template('web/changeitem.html')


@bp.route('/allpurchase', methods=['GET'])
@login_required
def all_purchase():
    # 所有购买数据

    error = None
    posts = web.system.get_all_purchase()
    if not posts:
        error = '没有购买数据'

    if error:
        flash(error)
        return render_template('web/allpurchase.html')
    else:
        return render_template('web/allpurchase.html', posts=posts)


@bp.route('/changepurchase', methods=['GET', 'POST'])
@login_required
def change_purchase():
    # 添加购买信息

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
            if discount_from:
                discount_from = int(time.mktime(time.strptime(
                    discount_from, "%Y-%m-%dT%H:%M"))) * 1000
            else:
                discount_from = -1
            if discount_to:
                discount_to = int(time.mktime(time.strptime(
                    discount_to, "%Y-%m-%dT%H:%M"))) * 1000
            else:
                discount_to = -1

            if not discount_reason or discount_reason == '0':
                discount_reason = ''

        except:
            error = '输入的数据格式有误。'
            flash(error)
            return redirect(url_for('index.change_purchase'))

        with Connect() as c:
            c.execute(
                '''select exists(select * from purchase where purchase_name=:a)''', {'a': purchase_name})
            if c.fetchone() == (0,):
                c.execute('''insert into purchase values(?,?,?,?,?,?)''',
                          (purchase_name, price, orig_price, discount_from, discount_to, discount_reason))

                flash('购买项目添加成功')
            else:
                error = '购买项目已存在'

        if error:
            flash(error)

    return render_template('web/changepurchase.html')


@bp.route('/changepurchase/delete', methods=['POST'])
@login_required
def change_purchase_delete():
    # 删除购买信息

    error = None
    try:
        purchase_name = request.form['purchase_name']
    except:
        error = '输入的数据格式有误。'
        flash(error)
        return redirect(url_for('index.change_purchase'))

    with Connect() as c:
        c.execute(
            '''select exists(select * from purchase where purchase_name=:a)''', {'a': purchase_name})
        if c.fetchone() == (1,):
            c.execute('''delete from purchase where purchase_name=?''',
                      (purchase_name,))
            c.execute('''delete from purchase_item where purchase_name=?''',
                      (purchase_name,))
            flash('购买信息删除成功')
        else:
            error = '购买信息不存在'

    if error:
        flash(error)

    return render_template('web/changepurchase.html')


@bp.route('/changepurchaseitem', methods=['GET', 'POST'])
@login_required
def change_purchase_item():
    # 添加购买的物品信息

    error = None
    if request.method == 'POST':
        try:
            purchase_name = request.form['purchase_name']
            item_id = request.form['item_id']
            item_type = request.form['type']
            amount = int(request.form['amount'])
        except:
            error = '输入的数据格式有误。'
            flash(error)
            return redirect(url_for('index.change_purchase_item'))

        with Connect() as c:
            c.execute(
                '''select exists(select * from purchase_item where purchase_name=? and item_id=? and type=?)''', (purchase_name, item_id, item_type))
            if c.fetchone() == (0,):
                c.execute(
                    '''select exists(select * from purchase where purchase_name=?)''', (purchase_name,))
                if c.fetchone() == (1,):
                    c.execute(
                        '''select exists(select * from item where item_id=? and type=?)''', (item_id, item_type))
                    if c.fetchone() == (1,):
                        c.execute('''insert into purchase_item values(?,?,?,?)''',
                                  (purchase_name, item_id, item_type, amount))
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
    # 删除购买的物品信息

    error = None
    try:
        purchase_name = request.form['purchase_name']
        item_id = request.form['item_id']
        item_type = request.form['type']
    except:
        error = '输入的数据格式有误。'
        flash(error)
        return redirect(url_for('index.change_purchase_item'))

    with Connect() as c:
        c.execute(
            '''select exists(select * from purchase_item where purchase_name=? and item_id=? and type=?)''', (purchase_name, item_id, item_type))
        if c.fetchone() == (1,):
            c.execute('''delete from purchase_item where purchase_name=? and item_id=? and type=?''',
                      (purchase_name, item_id, item_type))

            flash('商品中的物品删除成功')
        else:
            error = '商品中的物品不存在'

    if error:
        flash(error)

    return render_template('web/changepurchaseitem.html')


@bp.route('/updateusersave', methods=['POST', 'GET'])
@login_required
def update_user_save():
    # 将用户存档覆盖到分数表中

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

    with Connect() as c:
        user_id = _find_user_id(c, name, user_code)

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


@bp.route('/allpresent', methods=['GET'])
@login_required
def all_present():
    # 所有奖励数据

    error = None
    with Connect() as c:
        c.execute('''select * from present''')
        x = c.fetchall()
        if x:
            posts = []
            for i in x:
                items = []
                c.execute(
                    '''select * from present_item where present_id=?''', (i[0],))
                y = c.fetchall()
                for j in y:
                    if j is not None:
                        items.append(
                            {'item_id': j[1], 'type': j[2], 'amount': j[3]})

                posts.append({'present_id': i[0],
                              'expire_ts': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(int(i[1])//1000)),
                              'items': items,
                              'description': i[2]
                              })
        else:
            error = '没有奖励数据'

    if error:
        flash(error)
        return render_template('web/allpresent.html')
    else:
        return render_template('web/allpresent.html', posts=posts)


@bp.route('/changepresent', methods=['GET'])
@login_required
def change_present():
    # 修改奖励数据
    return render_template('web/changepresent.html')


@bp.route('/changepresent/addpresent', methods=['POST'])
@login_required
def add_present():
    # 添加奖励数据
    present_id = request.form['present_id']
    expire_ts = request.form['expire_ts']
    description = request.form['description']
    item_id = request.form['item_id']
    item_type = request.form['type']
    item_amount = request.form['amount']

    try:
        if item_amount:
            item_amount = int(item_amount)
        else:
            item_amount = 1
        expire_ts = int(time.mktime(time.strptime(
            expire_ts, "%Y-%m-%dT%H:%M"))) * 1000
    except:
        flash('输入的数据格式有误。')
        return redirect(url_for('index.change_present'))

    if len(present_id) >= 256:
        present_id = present_id[:200]
    if len(description) >= 256:
        description = description[:200]

    message = web.system.add_one_present(
        present_id, expire_ts, description, item_id, item_type, item_amount)

    if message:
        flash(message)

    return redirect(url_for('index.change_present'))


@bp.route('/changepresent/deletepresent', methods=['POST'])
@login_required
def delete_present():
    # 删除奖励数据
    present_id = request.form['present_id']
    message = web.system.delete_one_present(present_id)

    if message:
        flash(message)

    return redirect(url_for('index.change_present'))


@bp.route('/deliverpresent', methods=['GET', 'POST'])
@login_required
def deliver_present():
    # 分发奖励

    if request.method == 'GET':
        return render_template('web/deliverpresent.html')

    error = None
    flag = True
    name = None
    user_code = None
    present_id = request.form['present_id']

    with Connect() as c:
        if not web.system.is_present_available(c, present_id):
            flash('奖励不存在')
            return render_template('web/deliverpresent.html')

        # 全修改
        if 'name' not in request.form and 'user_code' not in request.form:
            flag = False
            web.system.deliver_all_user_present(c, present_id)
            flash('全部用户奖励分发成功')
        else:
            name = request.form['name']
            user_code = request.form['user_code']

        # 指定修改f
        if name or user_code:
            if user_code:
                c.execute('''select user_id from user where user_code=:a''', {
                    'a': user_code})
            else:
                c.execute(
                    '''select user_id from user where name=:a''', {'a': name})

            user_id = c.fetchone()
            if user_id:
                user_id = user_id[0]
                web.system.deliver_one_user_present(c, present_id, user_id)
                flash('用户奖励分发成功')

            else:
                error = '玩家不存在'

        else:
            if flag:
                error = '请填写查询条件。'

    if error:
        flash(error)

    return render_template('web/deliverpresent.html')


@bp.route('/allredeem', methods=['GET'])
@login_required
def all_redeem():
    # 所有兑换码数据

    error = None
    with Connect() as c:
        c.execute('''select * from redeem''')
        x = c.fetchall()
        if x:
            posts = []
            for i in x:
                items = []
                c.execute(
                    '''select * from redeem_item where code=?''', (i[0],))
                y = c.fetchall()
                for j in y:
                    if j is not None:
                        items.append(
                            {'item_id': j[1], 'type': j[2], 'amount': j[3]})

                posts.append({'code': i[0],
                              'items': items,
                              'type': i[1]
                              })
        else:
            error = '没有兑换码数据'

    if error:
        flash(error)
        return render_template('web/allredeem.html')
    else:
        return render_template('web/allredeem.html', posts=posts)


@bp.route('/changeredeem', methods=['GET'])
@login_required
def change_redeem():
    # 修改兑换码数据
    return render_template('web/changeredeem.html')


@bp.route('/changeredeem/addredeem', methods=['POST'])
@login_required
def add_redeem():
    # 添加兑换码数据
    code = request.form['code']
    redeem_amount = request.form['redeem_amount']
    redeem_type = request.form['redeem_type']
    item_id = request.form['item_id']
    item_type = request.form['type']
    item_amount = request.form['amount']

    try:
        if item_amount:
            item_amount = int(item_amount)
        else:
            item_amount = 1
        if redeem_amount:
            redeem_amount = int(redeem_amount)
    except:
        flash('输入的数据格式有误。')
        return redirect(url_for('index.change_redeem'))

    if code and not redeem_amount:
        if len(code) > 20 or len(code) < 10:
            flash('兑换码长度应为 10 至 20 位。')
            return redirect(url_for('index.change_redeem'))

        message = web.system.add_one_redeem(
            code, redeem_type, item_id, item_type, item_amount)
    elif redeem_amount and not code:
        if redeem_amount <= 0 or redeem_amount > 1000:
            flash('生成数量应为 1 至 1000。')
            return redirect(url_for('index.change_redeem'))

        message = web.system.add_some_random_redeem(
            redeem_amount, redeem_type, item_id, item_type, item_amount)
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
    # 删除兑换码数据
    code = request.form['code']
    message = web.system.delete_one_redeem(code)

    if message:
        flash(message)

    return redirect(url_for('index.change_redeem'))


@bp.route('/redeem/<code>', methods=['GET'])
@login_required
def one_redeem(code):
    # 某个兑换码的用户使用情况数据

    error = None
    with Connect() as c:
        c.execute(
            '''select user_id, name, user_code from user where user_id in (select user_id from user_redeem where code=:a)''', {'a': code})
        x = c.fetchall()
        if x:
            posts = []
            for i in x:
                posts.append({'user_id': i[0],
                              'name': i[1],
                              'user_code': i[2]
                              })
        else:
            error = '没有数据'

    if error:
        flash(error)
        return render_template('web/redeem.html', code=code)
    else:
        return render_template('web/redeem.html', posts=posts, code=code)


@bp.route('/changeuserpwd', methods=['GET', 'POST'])
@login_required
def edit_userpwd():
    # 修改用户密码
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
    else:
        if not MIN_PASSWORD_LENGTH <= len(pwd) <= MAX_PASSWORD_LENGTH or pwd != pwd.strip():
            flash('密码限 8 至 32 位，首尾不能有空格。')
            return render_template('web/changeuserpwd.html')

    with Connect() as c:
        if name or user_code:

            if user_code:
                c.execute('''select user_id from user where user_code=:a''', {
                    'a': user_code})
            else:
                c.execute(
                    '''select user_id from user where name=:a''', {'a': name})

            user_id = c.fetchone()
            if user_id:
                user_id = user_id[0]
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
    # 封禁用户
    if request.method == 'GET':
        return render_template('web/banuser.html')

    error = None

    name = request.form['name']
    user_code = request.form['user_code']

    with Connect() as c:
        if name or user_code:
            if user_code:
                c.execute('''select user_id from user where user_code=:a''', {
                    'a': user_code})
            else:
                c.execute(
                    '''select user_id from user where name=:a''', {'a': name})

            user_id = c.fetchone()
            if user_id:
                user_id = user_id[0]
                web.system.ban_one_user(c, user_id)
                flash('用户封禁成功')

            else:
                error = '玩家不存在'

        else:
            error = '请填写查询条件。'

    if error:
        flash(error)

    return redirect(url_for('index.ban_user'))


@bp.route('/banuser/deleteuserscore', methods=['POST'])
@login_required
def delete_user_score():
    # 删除用户所有成绩
    name = request.form.get('name', '').strip()
    user_code = request.form.get('user_code', '').strip()
    if not name and not user_code:
        flash('请填写查询条件。')
        return redirect(url_for('index.ban_user'))

    with Connect() as c:
        user_id = _find_user_id(c, name, user_code)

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
    with Connect() as c:
        user_id = _find_user_id(c, name, user_code)
        if not user_id:
            flash('玩家不存在')
            return redirect(url_for('index.ban_user'))
        admin_ops.delete_user_completely(c, user_id)
    flash('已永久删除玩家账号')
    return redirect(url_for('index.ban_user'))


@bp.route('/useritems', methods=['GET'])
@login_required
def user_items():
    with Connect() as c:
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

    with Connect() as c:
        user_id = _find_user_id(c, name, user_code)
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

    with Connect() as c:
        user_id = _find_user_id(c, name, user_code)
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
    with Connect() as c:
        user_id = _find_user_id(c, name, user_code)
        if not user_id:
            flash('玩家不存在')
            return redirect(url_for('index.user_items'))
        count = admin_ops.unlock_all_user_content(c, user_id)
    flash(f'已解锁全部曲包、单曲与世界模式条目（共 {count} 项）。')
    return redirect(url_for('index.user_items'))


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
    with Connect() as c:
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
    with Connect() as c:
        user_ids = [row[0] for row in c.execute('select user_id from user').fetchall()]
        for uid in user_ids:
            c.execute(
                'update user set rating_ptt = ? where user_id = ?',
                (stored_potential(best_potential(c, uid)), uid),
            )
    flash(f'已重算全部 {len(user_ids)} 名玩家的 Potential。')
    return redirect(url_for('index.system_status'))


@bp.route('/changescore', methods=['GET'])
@login_required
def change_score():
    # 修改成绩页面
    return render_template('web/changescore.html')


@bp.route('/changescore/delete', methods=['POST'])
@login_required
def delete_score():
    # 删除成绩

    song_id = request.form.get('sid', '').strip()
    raw_diff = request.form.get('difficulty', '').strip()
    if raw_diff == '-1':
        difficulty = -1
    elif raw_diff.isdigit() and 0 <= int(raw_diff) <= 4:
        difficulty = int(raw_diff)
    else:
        flash('无效的谱面难度。')
        return redirect(url_for('index.change_score'))

    name = request.form.get('name', '').strip()
    user_code = request.form.get('user_code', '').strip()

    error = '操作失败，请检查输入。'
    flag = [False, False, False]
    if song_id:
        flag[0] = True
    if difficulty != -1:
        flag[1] = True

    with Connect() as c:
        if name or user_code:
            user_id = _find_user_id(c, name, user_code)
            if user_id:
                flag[2] = True
            else:
                flash('玩家不存在')
                return redirect(url_for('index.change_score'))

        if flag[0] or flag[1] or flag[2]:
            where_parts = []
            sql_dict = {}
            if flag[0]:
                where_parts.append('song_id=:song_id')
                sql_dict['song_id'] = song_id
            if flag[1]:
                where_parts.append('difficulty=:difficulty')
                sql_dict['difficulty'] = difficulty
            if flag[2]:
                where_parts.append('user_id=:user_id')
                sql_dict['user_id'] = user_id
            where_sql = ' and '.join(where_parts)

            affected = c.execute(f'select distinct user_id from best_score where {where_sql}', sql_dict).fetchall()
            c.execute(f'delete from best_score where {where_sql}', sql_dict)
            c.execute(f'delete from recent30 where {where_sql}', sql_dict)
            for (uid,) in affected:
                c.execute('update user set rating_ptt=? where user_id=?',
                          (stored_potential(best_potential(c, uid)), uid))
                UserOnline(c, uid).update_global_rank()
                c.execute(
                    'update user set world_rank_score=0 where user_id=? and not exists (select 1 from best_score where user_id=? and difficulty in (2,3,4))',
                    (uid, uid),
                )
            flash('成功删除成绩')
            error = None
        else:
            error = '请填写查询条件。'

    if error:
        flash(error)

    return redirect(url_for('index.change_score'))



@bp.route('/updatedatabase/refreshworldmap', methods=['POST'])
@login_required
def update_world_map():
    try:
        RefreshWorldMapCache().run()
        flash('世界地图缓存刷新成功')
    except Exception:
        flash('操作失败，请检查输入。')
    return redirect(url_for('index.update_database'))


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
                return redirect(url_for('index.change_song'))
            val = float(raw)
            ratings[key] = int(val * 10) if val >= 0 else -1
    with Connect() as c:
        ok = admin_ops.edit_song(c, song_id, name_en, ratings)
    flash('歌曲修改成功' if ok else '歌曲不存在')
    return redirect(url_for('index.change_song'))


@bp.route('/banuser/unban', methods=['POST'])
@login_required
def unban_user_route():
    name = request.form.get('name', '').strip()
    user_code = request.form.get('user_code', '').strip()
    pwd = request.form.get('pwd', '')
    pwd2 = request.form.get('pwd2', '')
    if not name and not user_code:
        flash('请填写查询条件。')
        return redirect(url_for('index.ban_user'))
    if pwd or pwd2:
        if pwd != pwd2:
            flash('两次输入的密码不一致')
            return redirect(url_for('index.ban_user'))
        if not MIN_PASSWORD_LENGTH <= len(pwd) <= MAX_PASSWORD_LENGTH or pwd != pwd.strip():
            flash('密码限 8 至 32 位，首尾不能有空格。')
            return redirect(url_for('index.ban_user'))
    with Connect() as c:
        uid = _find_user_id(c, name, user_code)
        if not uid:
            flash('玩家不存在')
            return redirect(url_for('index.ban_user'))
        try:
            msg = admin_ops.unban_user(c, uid, pwd or None)
            flash(msg)
        except ValueError as exc:
            flash(str(exc))
    return redirect(url_for('index.ban_user'))


@bp.route('/player/<int:user_id>', methods=['GET'])
@login_required
def player_detail(user_id: int):
    with Connect() as c:
        detail = admin_ops.get_player_detail(c, user_id)
    if detail is None:
        flash('玩家不存在')
        return redirect(url_for('index.all_player'))
    return render_template('web/player_detail.html', player=detail)


@bp.route('/player/<int:user_id>/kick', methods=['POST'])
@login_required
def player_kick_sessions(user_id: int):
    with Connect() as c:
        removed = admin_ops.kick_user_sessions(c, user_id)
    flash(f'已踢出该玩家的 {removed} 个在线会话。')
    return redirect(url_for('index.player_detail', user_id=user_id))


@bp.route('/player/<int:user_id>/unban-temp', methods=['POST'])
@login_required
def player_unban_temp(user_id: int):
    with Connect() as c:
        try:
            flash(admin_ops.unban_user(c, user_id, None))
        except ValueError as exc:
            flash(str(exc))
    return redirect(url_for('index.player_detail', user_id=user_id))


@bp.route('/player/<int:user_id>/unlock-world', methods=['POST'])
@login_required
def player_unlock_world(user_id: int):
    with Connect() as c:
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
    with Connect() as c:
        tid = _find_user_id(c, target, target if len(target) == 9 and target.isdigit() else '')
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
    with Connect() as c:
        admin_ops.remove_friend_link(c, user_id, tid)
    flash('已移除好友。')
    return redirect(url_for('index.player_detail', user_id=user_id))


@bp.route('/player/<int:user_id>/present/revoke', methods=['POST'])
@login_required
def player_revoke_present(user_id: int):
    present_id = request.form.get('present_id', '').strip()
    with Connect() as c:
        ok = admin_ops.revoke_user_present(c, user_id, present_id)
    flash('已撤回邮箱礼物。' if ok else '未找到对应的邮箱礼物。')
    return redirect(url_for('index.player_detail', user_id=user_id))


@bp.route('/playlog', methods=['GET'])
@login_required
def play_log():
    name = request.args.get('name', '').strip()
    user_code = request.args.get('user_code', '').strip()
    sid = request.args.get('sid', '').strip()
    try:
        page = max(1, int(request.args.get('page', '1')))
    except (TypeError, ValueError):
        page = 1
    limit = 50
    offset = (page - 1) * limit
    user_id = None
    rating_history = []
    with Connect() as c:
        if name or user_code:
            user_id = _find_user_id(c, name, user_code)
            if not user_id:
                flash('玩家不存在')
                return render_template('web/playlog.html', logs=[], rating_history=[], name=name, user_code=user_code, sid=sid, page=1, has_more=False)
            rating_history = admin_ops.query_rating_history(user_id)
        logs, has_more = admin_ops.query_play_log(c, limit=limit, offset=offset, user_id=user_id, song_id=sid)
    return render_template('web/playlog.html', logs=logs, rating_history=rating_history, name=name, user_code=user_code, sid=sid, page=page, has_more=has_more)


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


@bp.route('/status/kick-session', methods=['POST'])
@login_required
def status_kick_session():
    try:
        uid = int(request.form.get('user_id', ''))
    except (TypeError, ValueError):
        flash('无效的玩家编号。')
        return redirect(url_for('index.system_status'))
    with Connect() as c:
        removed = admin_ops.kick_user_sessions(c, uid)
    flash(f'已踢出该玩家的 {removed} 个在线会话。')
    return redirect(url_for('index.system_status'))


@bp.route('/status/kick-all-sessions', methods=['POST'])
@login_required
def status_kick_all_sessions():
    with Connect() as c:
        tables = admin_ops._existing_tables(c)
        for tbl in ('login', 'api_login', 'songplay_token'):
            if tbl in tables:
                c.execute(f'DELETE FROM {tbl}')
    flash('已强制踢出全服所有在线会话。')
    return redirect(url_for('index.system_status'))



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
    with Connect() as c:
        try:
            admin_ops.update_player_profile(c, user_id, payload)
            flash('玩家资料已更新。')
        except ValueError as exc:
            flash(str(exc))
    return redirect(url_for('index.player_detail', user_id=user_id, _anchor='profile'))


@bp.route('/player/<int:user_id>/recalc-ptt', methods=['POST'])
@login_required
def player_recalc_ptt(user_id: int):
    with Connect() as c:
        new_ptt = admin_ops.recalc_player_ptt_and_rank(c, user_id)
    flash(f'已重算 Potential 为 {new_ptt:.3f}。')
    return redirect(url_for('index.player_detail', user_id=user_id))


@bp.route('/player/<int:user_id>/reset-fragstam', methods=['POST'])
@login_required
def player_reset_fragstam(user_id: int):
    with Connect() as c:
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
    with Connect() as c:
        try:
            admin_ops.send_fragment_present(c, amount, user_id=user_id)
            flash(f'已向玩家邮箱发送 {amount} 残片礼物。')
        except ValueError as exc:
            flash(str(exc))
    return redirect(url_for('index.player_detail', user_id=user_id, _anchor='profile'))


@bp.route('/player/<int:user_id>/password', methods=['POST'])
@login_required
def player_reset_password(user_id: int):
    pwd = request.form.get('pwd', '')
    pwd2 = request.form.get('pwd2', '')
    if pwd != pwd2:
        flash('两次输入的密码不一致')
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='security'))
    if not MIN_PASSWORD_LENGTH <= len(pwd) <= MAX_PASSWORD_LENGTH or pwd != pwd.strip():
        flash('密码限 8 至 32 位，首尾不能有空格。')
        return redirect(url_for('index.player_detail', user_id=user_id, _anchor='security'))
    with Connect() as c:
        web.system.change_userpwd(c, user_id, pwd)
    flash('用户密码修改成功')
    return redirect(url_for('index.player_detail', user_id=user_id, _anchor='security'))


@bp.route('/player/<int:user_id>/ban', methods=['POST'])
@login_required
def player_ban_perm(user_id: int):
    with Connect() as c:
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
    with Connect() as c:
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
    with Connect() as c:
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
    with Connect() as c:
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
    with Connect() as c:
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
    with Connect() as c:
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
    with Connect() as c:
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
    with Connect() as c:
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
    with Connect() as c:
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
    with Connect() as c:
        ok = admin_ops.set_single_user_character(c, user_id, cid, lvl, uncap, ov)
    flash(f'已更新搭档 #{cid}。' if ok else '搭档编号不存在。')
    return redirect(url_for('index.player_detail', user_id=user_id, _anchor='chars'))


@bp.route('/player/<int:user_id>/char/unlock-all', methods=['POST'])
@login_required
def player_unlock_all_chars(user_id: int):
    with Connect() as c:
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
    with Connect() as c:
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
    with Connect() as c:
        ok = admin_ops.delete_user_item(c, user_id, item_type, item_id)
    flash('已移除该道具。' if ok else '未找到对应的道具记录。')
    return redirect(url_for('index.player_detail', user_id=user_id, _anchor='items'))


@bp.route('/player/<int:user_id>/item/unlock-all', methods=['POST'])
@login_required
def player_unlock_all_items(user_id: int):
    with Connect() as c:
        cnt = admin_ops.unlock_all_user_content(c, user_id)
    flash(f'已为该玩家解锁全部 {cnt} 项曲包/单曲/世界模式内容。')
    return redirect(url_for('index.player_detail', user_id=user_id, _anchor='items'))


@bp.route('/player/<int:user_id>/present/deliver', methods=['POST'])
@login_required
def player_deliver_present(user_id: int):
    present_id = request.form.get('present_id', '').strip()
    with Connect() as c:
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
    with Connect() as c:
        admin_ops.delete_user_completely(c, user_id)
    flash('已永久删除玩家账号')
    return redirect(url_for('index.all_player'))
