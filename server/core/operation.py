from typing import Optional

from .bundle import BundleParser
from .constant import Constant
from .download import DownloadList
from .error import NoData
from .ptt_v7 import best_potential, stored_potential
from .save import SaveData
from .score import Score
from .sql import Connect, Sql
from .user import User
from .util import normalize_time_played
from .world import MapParser


class BaseOperation:
    _name: Optional[str] = None

    def __init__(self, *args, **kwargs):
        pass

    def __call__(self, *args, **kwargs) -> None:
        return self.run(*args, **kwargs)

    def set_params(self, *args, **kwargs) -> "BaseOperation":
        # Subclasses use the builder form `X().set_params(...).run()`, so the base
        # contract returns self as well.
        return self

    def run(self, *args, **kwargs) -> None:
        raise NotImplementedError


class RefreshAllScoreRating(BaseOperation):
    '''
        刷新所有成绩的评分
        包括 score_v2
    '''
    _name = 'refresh_all_score_rating'

    def run(self):
        # 追求效率，不用Song类，尽量不用对象
        # 但其实还是很慢
        with Connect() as c:
            c.execute(
                '''select song_id, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr from chart''')
            x = c.fetchall()

            songs = [i[0] for i in x]
            if songs:
                c.execute(
                    f'''update best_score set rating=0 where song_id not in ({','.join(['?']*len(songs))})''', songs)
            else:
                c.execute('''update best_score set rating=0''')

            for i in x:
                for j in range(0, 5):
                    defnum = -10  # 没在库里的全部当做定数 -10
                    if i[j+1] is not None and i[j+1] > 0:
                        defnum = float(i[j+1]) / 10

                    c.execute('''select user_id, score, shiny_perfect_count, perfect_count, near_count, miss_count, clear_type,
                        (select score from best_pass_score p where p.user_id=best_score.user_id
                         and p.song_id=best_score.song_id and p.difficulty=best_score.difficulty)
                        from best_score where song_id=:a and difficulty=:b''', {
                              'a': i[0], 'b': j})
                    y = c.fetchall()
                    values = []
                    where_values = []
                    for k in y:
                        ptt = Score.calculate_rating(defnum, k[1], k[6])
                        if k[7] is not None:
                            ptt = max(ptt, Score.calculate_rating(defnum, k[7], 1))
                        ptt = max(ptt, 0)
                        score_v2 = Score.calculate_score_v2(
                            defnum, k[2], k[3], k[4], k[5])
                        values.append((ptt, score_v2,))
                        where_values.append((k[0], i[0], j))
                    if values:
                        Sql(c).update_many('best_score', ['rating', 'score_v2'], values, [
                            'user_id', 'song_id', 'difficulty'], where_values)

            # 更新 recent30
            song_defum: 'dict[str, list[float]]' = {}
            for i in x:
                song_defum[i[0]] = []
                for j in range(0, 5):
                    defnum = -10
                    if i[j+1] is not None and i[j+1] > 0:
                        defnum = float(i[j+1]) / 10
                    song_defum[i[0]].append(defnum)

            users = c.execute('''select user_id from user''').fetchall()
            for i in users:
                values = []
                where_values = []
                user_id = i[0]
                c.execute(
                    '''select r_index, song_id, difficulty, score, clear_type from recent30 where user_id = ?''', (user_id,))
                for j in c.fetchall():
                    if j[1] in song_defum:
                        defnum = song_defum[j[1]][j[2]]
                    else:
                        defnum = -10
                    ptt = Score.calculate_rating(defnum, j[3], j[4])
                    ptt = max(ptt, 0)

                    values.append((ptt,))
                    where_values.append((user_id, j[0]))

                if values:
                    Sql(c).update_many('recent30', ['rating'], values, [
                        'user_id', 'r_index'], where_values)
                new_ptt = stored_potential(best_potential(c, user_id))
                c.execute('''update user set rating_ptt = ? where user_id = ?''', (new_ptt, user_id))


class RefreshSongFileCache(BaseOperation):
    '''
        刷新歌曲文件缓存，包括文件hash缓存重建、文件目录重遍历、songlist重解析
        注意在设置里预先计算关闭的情况下，文件hash不会计算
    '''
    _name = 'refresh_song_file_cache'

    def run(self):
        DownloadList.clear_all_cache()
        DownloadList.initialize_cache()


class RefreshBundleCache(BaseOperation):
    '''
        刷新 bundle 缓存
    '''
    _name = 'refresh_content_bundle_cache'

    def run(self):
        BundleParser().re_init()


class RefreshWorldMapCache(BaseOperation):
    '''
        刷新 map 缓存
    '''
    _name = 'refresh_world_map_cache'

    def run(self):
        MapParser().re_init()


class SaveUpdateScore(BaseOperation):
    '''
        云存档更新成绩，是覆盖式更新
        提供user参数时，只更新该用户的成绩，否则更新所有用户的成绩
    '''
    _name = 'save_update_score'

    def __init__(self, user=None):
        self.user: Optional[User] = user

    def set_params(self, user_id: Optional[int] = None, *args, **kwargs) -> "SaveUpdateScore":
        if user_id is not None:
            self.user = User()
            self.user.user_id = int(user_id)
        return self

    def run(self, user=None):
        '''
        parameter:
            `user` - `User`类或子类的实例
        '''
        if user is not None:
            self.user = user
        if self.user is not None and self.user.user_id is not None:
            self._one_user_update()
        else:
            self._all_update()

    @staticmethod
    def _normalize_save_time_played(raw) -> int:
        # Kept as a thin delegate so the thresholds live in exactly one place.
        return normalize_time_played(raw)

    def _one_user_update(self):
        user = self.user
        assert user is not None  # narrowed by run() before this is called
        with Connect() as c:
            save = SaveData(c)
            save.select_scores(self.user)

            clear_state = {f'{i["song_id"]}{i["difficulty"]}': i['clear_type']
                           for i in save.clearlamps_data}

            song_id_1 = [i['song_id'] for i in save.scores_data]
            song_id_2 = [i['song_id'] for i in save.clearlamps_data]
            song_id = list(set(song_id_1 + song_id_2))

            if song_id:
                c.execute(
                    f'''select song_id, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr from chart where song_id in ({','.join(['?']*len(song_id))})''', song_id)
                x = c.fetchall()
            else:
                x = []
            song_chart_const = {i[0]: [i[1], i[2], i[3], i[4], i[5]]
                                for i in x}  # chart const * 10

            new_scores = []
            for i in save.scores_data:
                rating = 0
                score_v2 = 0
                clear_type = i.get('clear_type', 0)
                lamp = clear_state.get(f'{i["song_id"]}{i["difficulty"]}', clear_type)
                if i['song_id'] in song_chart_const:
                    raw_const = song_chart_const[i['song_id']][i['difficulty']]
                    if raw_const is not None and raw_const >= 0:
                        defnum = raw_const / 10
                        rating = Score.calculate_rating(defnum, i['score'], lamp)
                        rating = max(rating, 0)

                        score_v2 = Score.calculate_score_v2(
                            defnum, i['shiny_perfect_count'], i['perfect_count'], i['near_count'], i['miss_count'])

                new_scores.append((user.user_id, i['song_id'], i['difficulty'], i['score'], i['shiny_perfect_count'], i['perfect_count'],
                                   i['near_count'], i['miss_count'], i['health'], i['modifier'], self._normalize_save_time_played(i.get('time_played')), lamp, clear_type, rating, score_v2))

            c.executemany(
                '''insert or replace into best_score values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', new_scores)
            new_ptt = stored_potential(best_potential(c, user.user_id))
            c.execute('''update user set rating_ptt = ? where user_id = ?''', (new_ptt, user.user_id))

    def _all_update(self):
        with Connect() as c:
            c.execute(
                '''select song_id, rating_pst, rating_prs, rating_ftr, rating_byn, rating_etr from chart''')
            song_chart_const = {i[0]: [i[1], i[2], i[3], i[4], i[5]]
                                for i in c.fetchall()}  # chart const * 10
            c.execute('''select user_id from user_save''')
            for y in c.fetchall():
                user = User()
                user.user_id = y[0]
                save = SaveData(c)
                save.select_scores(user)

                clear_state = {f'{i["song_id"]}{i["difficulty"]}': i['clear_type']
                               for i in save.clearlamps_data}

                new_scores = []
                for i in save.scores_data:
                    rating = 0
                    score_v2 = 0
                    clear_type = i.get('clear_type', 0)
                    lamp = clear_state.get(f'{i["song_id"]}{i["difficulty"]}', clear_type)
                    if i['song_id'] in song_chart_const:
                        raw_const = song_chart_const[i['song_id']][i['difficulty']]
                        if raw_const is not None and raw_const >= 0:
                            defnum = raw_const / 10
                            rating = Score.calculate_rating(defnum, i['score'], lamp)
                            rating = max(rating, 0)

                            score_v2 = Score.calculate_score_v2(
                                defnum, i['shiny_perfect_count'], i['perfect_count'], i['near_count'], i['miss_count'])

                    new_scores.append((user.user_id, i['song_id'], i['difficulty'], i['score'], i['shiny_perfect_count'], i['perfect_count'],
                                       i['near_count'], i['miss_count'], i['health'], i['modifier'], self._normalize_save_time_played(i.get('time_played')), lamp, clear_type, rating, score_v2))

                c.executemany(
                    '''insert or replace into best_score values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', new_scores)
                new_ptt = stored_potential(best_potential(c, user.user_id))
                c.execute('''update user set rating_ptt = ? where user_id = ?''', (new_ptt, user.user_id))


class UnlockUserItem(BaseOperation):
    '''
        全解锁/锁定用户物品
        提供user参数时，只更新该用户的，否则更新所有用户的
    '''
    _name = 'unlock_user_item'

    ALLOW_TYPES = ['single', 'pack', 'world_song',
                   'course_banner', 'world_unlock']

    def __init__(self, user=None, method: str = 'unlock', item_types: list = ['single', 'pack']):
        self.user: Optional[User] = user
        self.set_params(method=method, item_types=item_types)

    def set_params(self, user_id: Optional[int] = None, method: str = 'unlock', item_types: list = ['single', 'pack'], *args, **kwargs) -> "UnlockUserItem":
        if user_id is not None:
            self.user = User()
            self.user.user_id = int(user_id)
        if method in ['unlock', 'lock']:
            self.method = method
        if isinstance(item_types, list) and all(i in self.ALLOW_TYPES for i in item_types):
            self.item_types = item_types
        return self

    def run(self):
        if self.user is not None and self.user.user_id is not None:
            if self.method == 'unlock':
                self._one_user_insert()
            else:
                self._one_user_delete()
        else:
            if self.method == 'unlock':
                self._all_insert()
            else:
                self._all_delete()

    def _one_user_insert(self):
        user = self.user
        assert user is not None  # narrowed by run() before this is called
        with Connect() as c:
            c.execute(
                '''select exists(select * from user where user_id = ?)''', (user.user_id,))
            if not c.fetchone()[0]:
                raise NoData(
                    f'No such user: `{user.user_id}`', api_error_code=-110)
            c.execute(
                f'''select item_id, type from item where type in ({','.join(['?'] * len(self.item_types))})''', self.item_types)
            sql_list = [(user.user_id, i[0], i[1])
                        for i in c.fetchall()]
            c.executemany(
                '''insert or ignore into user_item values (?, ?, ?, 1)''', sql_list)

    def _all_insert(self):
        with Connect() as c:
            c.execute('''select user_id from user''')
            x = c.fetchall()
            c.execute(
                f'''select item_id, type from item where type in ({','.join(['?'] * len(self.item_types))})''', self.item_types)
            y = c.fetchall()
            sql_list = [(i[0], j[0], j[1])
                        for i in x for j in y]
            c.executemany(
                '''insert or ignore into user_item values (?, ?, ?, 1)''', sql_list)

    def _one_user_delete(self):
        user = self.user
        assert user is not None  # narrowed by run() before this is called
        with Connect() as c:
            c.execute(
                f'''delete from user_item where user_id = ? and type in ({','.join(['?'] * len(self.item_types))})''', (user.user_id, *self.item_types))

    def _all_delete(self):
        with Connect() as c:
            c.execute(
                f'''delete from user_item where type in ({','.join(['?'] * len(self.item_types))})''', self.item_types)


def _delete_one_table(c, table_name, user_id, deleted_tables=None):
    if deleted_tables is None or table_name in deleted_tables:
        c.execute(
            f'''insert or replace into db_deleted.{table_name} select * from {table_name} where user_id = ?''', (user_id,))
    c.execute(f'''delete from {table_name} where user_id = ?''', (user_id,))


class DeleteUserScore(BaseOperation):
    '''
        删除单用户成绩，不包含 recent 数据
    '''
    _name = 'delete_user_score'

    def __init__(self, user=None):
        self.user = user

    def set_params(self, user_id: Optional[int] = None, *args, **kwargs) -> "DeleteUserScore":
        if user_id is not None:
            self.user = User()
            self.user.user_id = int(user_id)
        return self

    def run(self):
        assert self.user is not None
        with Connect() as c:
            c.execute('''attach database ? as db_deleted''',
                      (Constant.SQLITE_DATABASE_DELETED_PATH,))
            deleted_tables = {
                r[0] for r in c.execute("select name from db_deleted.sqlite_master where type='table'").fetchall()
            }
            _delete_one_table(c, 'best_score', self.user.user_id, deleted_tables)
            _delete_one_table(c, 'recent30', self.user.user_id, deleted_tables)
            c.execute(
                '''update user set rating_ptt=0, song_id='', difficulty=0, score=0, shiny_perfect_count=0, perfect_count=0, near_count=0, miss_count=0, health=0, clear_type=0, time_played=0, rating=0, world_rank_score=0 where user_id=?''',
                (self.user.user_id,),
            )


class DeleteOneUser(BaseOperation):
    '''
        删除单用户
    '''
    _name = 'delete_one_user'
    TABLES = ['songplay_token', 'best_pass_score', 'best_score', 'recent30', 'user_char',
              'user_char_full', 'user_course', 'user_item', 'user_mission', 'user_kvdata',
              'user_present', 'user_redeem', 'user_role', 'user_save', 'user_world', 'user']

    def __init__(self, user=None):
        self.user = user

    def set_params(self, user_id: Optional[int] = None, *args, **kwargs) -> "DeleteOneUser":
        if user_id is not None:
            self.user = User()
            self.user.user_id = int(user_id)
        return self

    def run(self):
        assert self.user is not None
        with Connect() as c:
            c.execute('''attach database ? as db_deleted''',
                      (Constant.SQLITE_DATABASE_DELETED_PATH,))

            self._clear_login(c)
            self._data_save(c)

    def _data_save(self, c):
        user = self.user
        assert user is not None  # narrowed by run() before this is called
        deleted_tables = {
            r[0] for r in c.execute("select name from db_deleted.sqlite_master where type='table'").fetchall()
        }
        main_tables = {
            r[0] for r in c.execute("select name from sqlite_master where type='table'").fetchall()
        }
        if 'friend' in deleted_tables:
            c.execute(
                '''insert or replace into db_deleted.friend select * from friend where user_id_me = ? or user_id_other = ?''',
                (user.user_id, user.user_id))
        c.execute('''delete from friend where user_id_me = ? or user_id_other = ?''',
                  (user.user_id, user.user_id))

        for x in self.TABLES:
            if x in main_tables:
                _delete_one_table(c, x, user.user_id, deleted_tables)

    def _clear_login(self, c):
        user = self.user
        assert user is not None  # narrowed by run() before this is called
        c.execute('''delete from login where user_id = ?''',
                  (user.user_id,))
        c.execute('''delete from api_login where user_id = ?''',
                  (user.user_id,))
        c.execute('''delete from songplay_token where user_id = ?''',
                  (user.user_id,))
        try:
            from .user import UserAuth
            UserAuth.invalidate_user_tokens(user.user_id)
        except ImportError:
            pass
