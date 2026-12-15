import time

from core.score import Potential
import web.admin_ops as admin_ops


def _format_score_ts(raw_ts) -> str:
    if raw_ts is None:
        return '—'
    try:
        ts = int(raw_ts)
    except (TypeError, ValueError):
        return '—'
    if ts <= 0:
        return '—'
    if ts > 10**11:
        ts //= 1000
    try:
        return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))
    except (OSError, ValueError):
        return '—'


def get_user_score(c, user_id, limit=-1, offset=0):
    # 返回用户的所有歌曲数据，带排名，返回字典列表
    if limit >= 0:
        c.execute('''select * from best_score where user_id =:a order by rating DESC limit :b offset :c''',
                  {'a': user_id, 'b': limit, 'c': offset})
    else:
        c.execute(
            '''select * from best_score where user_id =:a order by rating DESC''', {'a': user_id})
    x = c.fetchall()
    r = []
    if x:
        rank = 0
        for i in x:
            rank += 1
            r.append({
                "song_id": i[1],
                "difficulty": i[2],
                "score": i[3],
                "shiny_perfect_count": i[4],
                "perfect_count": i[5],
                "near_count": i[6],
                "miss_count": i[7],
                "health": i[8],
                "modifier": i[9],
                "time_played": _format_score_ts(i[10]),
                "best_clear_type": i[11],
                "clear_type": i[12],
                "rating": i[13],
                "rank": rank
            })

    return r


def get_user(c, user_id):
    # 得到user表部分用户信息，返回字典
    c.execute('''select * from user where user_id = :a''', {'a': user_id})
    x = c.fetchone()
    r = None
    if x:
        cols = {row[1]: idx for idx, row in enumerate(c.execute("pragma table_info(user)").fetchall())}

        def col(name, default=None):
            idx = cols.get(name)
            return x[idx] if idx is not None else default

        join_date = None
        time_played = None
        if col('join_date'):
            join_date = time.strftime('%Y-%m-%d %H:%M:%S',
                                      time.localtime(int(col('join_date')) // 1000))
        if col('time_played'):
            raw_tp = int(col('time_played'))
            sec_tp = raw_tp // 1000 if raw_tp > 100_000_000_000 else raw_tp
            time_played = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(sec_tp))

        ban_info = admin_ops.parse_ban_status(col('password'), col('ban_flag'))
        max_stam_ts = col('max_stamina_ts', 0)
        raw_stam = col('stamina', 12)
        hide_rating = bool(col('is_hide_rating', 0))
        raw_public = col('is_profile_public', 1)
        profile_public = bool(raw_public) if raw_public is not None else True

        r = {'name': col('name'),
             'user_id': user_id,
             'join_date': join_date,
             'user_code': col('user_code'),
             'rating_ptt': col('rating_ptt'),
             'song_id': col('song_id'),
             'difficulty': col('difficulty'),
             'score': col('score'),
             'shiny_perfect_count': col('shiny_perfect_count'),
             'perfect_count': col('perfect_count'),
             'near_count': col('near_count'),
             'miss_count': col('miss_count'),
             'time_played': time_played,
             'clear_type': col('clear_type'),
             'rating': col('rating'),
             'ticket': col('ticket'),
             'stamina': admin_ops.compute_current_stamina(max_stam_ts, raw_stam),
             'is_hide_rating': hide_rating,
             'is_profile_public': profile_public,
             'ban_flag': ban_info['is_banned'],
             'temp_ban_active': ban_info['temp_active'],
             'ban_info': ban_info,
             }

    return r
