from __future__ import annotations

import time

from flask import flash, redirect, render_template, request, url_for

import web.admin_ops as admin_ops
import web.webscore
from core.ptt_v7 import BEST_COUNT, best_potential, stored_potential
from core.rank import RankList
from core.score import Potential
from core.user import User, UserOnline
from web.db import find_user_id, open_db
from web.login import login_required


def register(bp) -> None:
    @bp.route('/leaderboard', methods=['GET'])
    @login_required
    def leaderboard():
        try:
            page = max(1, int(request.args.get('page', '1')))
        except (TypeError, ValueError):
            page = 1
        include_hidden = request.args.get('hidden', '1') != '0'
        include_banned = request.args.get('banned', '0') == '1'
        with open_db() as c:
            rows, total, has_more = admin_ops.query_leaderboard(
                c,
                page=page,
                per_page=50,
                include_hidden=include_hidden,
                include_banned=include_banned,
            )
        return render_template(
            'web/leaderboard.html',
            rows=rows,
            total=total,
            page=page,
            has_more=has_more,
            include_hidden=include_hidden,
            include_banned=include_banned,
        )

    @bp.route('/singleplayer', methods=['POST', 'GET'])
    @login_required
    def single_player_score():
        if request.method == 'POST':
            name = request.form['name']
            user_code = request.form['user_code']
            error = None
            if name or user_code:
                with open_db() as c:
                    user_id = find_user_id(c, name, user_code)
                    posts = []
                    if user_id:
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
        if request.method == 'POST':
            name = request.form['name']
            user_code = request.form['user_code']
            error = None
            if name or user_code:
                with open_db() as c:
                    user_id = find_user_id(c, name, user_code)
                    posts = []
                    if user_id:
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

    @bp.route('/singlecharttop', methods=['GET', 'POST'])
    @login_required
    def single_chart_top():
        sid_arg = request.args.get('sid', '').strip()
        if request.method == 'POST' or sid_arg:
            song_name = request.form['sid'] if request.method == 'POST' else sid_arg
            raw_diff = request.form['difficulty'] if request.method == 'POST' else request.args.get('difficulty', '2')
            difficulty = int(raw_diff) if str(raw_diff).isdigit() else 0
            error = None
            x = None
            posts = []
            with open_db() as c:
                c.execute('''select song_id, name from chart where song_id like :a limit 1''', {'a': f'%{song_name}%'})
                x = c.fetchone()
                if x:
                    y = RankList(c)
                    y.song.set_chart(x[0], difficulty)
                    y.limit = -1
                    y.select_top()
                    posts = y.to_dict_list()
                    for i in posts:
                        i['time_played'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(i['time_played']))
                else:
                    error = '没有找到匹配的歌曲。'

            if not error:
                return render_template(
                    'web/singlecharttop.html',
                    posts=posts,
                    song_name_en=x[1],
                    song_id=x[0],
                    difficulty=difficulty,
                )
            flash(error)
        return render_template('web/singlecharttop.html')

    @bp.route('/changescore', methods=['GET'])
    @login_required
    def change_score():
        return render_template('web/changescore.html')

    @bp.route('/changescore/delete', methods=['POST'])
    @login_required
    def delete_score():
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

        with open_db() as c:
            if name or user_code:
                user_id = find_user_id(c, name, user_code)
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
                    c.execute(
                        'update user set rating_ptt=? where user_id=?',
                        (stored_potential(best_potential(c, uid)), uid),
                    )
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
        with open_db() as c:
            if name or user_code:
                user_id = find_user_id(c, name, user_code)
                if not user_id:
                    flash('玩家不存在')
                    return render_template(
                        'web/playlog.html',
                        logs=[],
                        rating_history=[],
                        name=name,
                        user_code=user_code,
                        sid=sid,
                        page=1,
                        has_more=False,
                    )
                rating_history = admin_ops.query_rating_history(user_id)
            logs, has_more = admin_ops.query_play_log(c, limit=limit, offset=offset, user_id=user_id, song_id=sid)
        return render_template(
            'web/playlog.html',
            logs=logs,
            rating_history=rating_history,
            name=name,
            user_code=user_code,
            sid=sid,
            page=page,
            has_more=has_more,
        )
