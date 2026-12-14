import os
import json
import hashlib
import hmac
import re
import secrets
from functools import lru_cache
from json import loads
from time import time
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

from flask import url_for, has_request_context, request

from .config_manager import Config
from .client_compat import song_download_prefix
from .constant import Constant
from .error import NoAccess
from .limiter import ArcLimiter
from .pack_contract import expand_pack_unlocks
from .client_packs import reload_dynamic_pack_catalog
from .user import User
from .util import get_file_md5, md5


def read_pinned_73_json(path, expected):
    if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected):
        raise ValueError('Missing reviewed 7.3.1 song delivery pin')
    with open(path, 'rb') as stream:
        raw = stream.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError('7.3.1 song delivery bytes differ from their reviewed pin')
    return loads(raw)


# Load metadata JSON if exists
SONG_METADATA_PATH = os.path.join(os.path.dirname(Constant.SONG_FILE_FOLDER_PATH.rstrip('/\\')), 'song_metadata.json')
song_metadata = {}
for metadata_path in (() if Config.CLIENT_7_3_ENABLED is True else
                      (SONG_METADATA_PATH,)):
    if not os.path.isfile(metadata_path):
        continue
    try:
        with open(metadata_path, 'r', encoding='utf-8') as f:
            song_metadata.update(json.load(f))
    except Exception:
        pass


@lru_cache(maxsize=8192)
def get_song_file_md5(song_id: str, file_name: str) -> str:
    if song_id in song_metadata and file_name in song_metadata[song_id].get("hashes", {}):
        return song_metadata[song_id]["hashes"][file_name]
    path = os.path.join(Constant.SONG_FILE_FOLDER_PATH, song_id, file_name)
    if not os.path.isfile(path):
        return None
    return get_file_md5(path)


def _asset_signing_secret() -> str:
    return (
        Constant.ASSET_SIGNING_SECRET
        or os.environ.get('ASSET_SIGNING_SECRET')
        or os.environ.get('PROTECTED_ASSET_SIGNING_SECRET', '')
    )


def is_asset_signing_enabled(song_id: str) -> bool:
    if not Constant.ASSET_SIGNING_ENABLED:
        return False
    if not Constant.ASSET_SIGNED_PREFIX:
        return False
    if not _asset_signing_secret():
        return False
    if Constant.ASSET_SIGNING_PROTECT_ALL_SONGS:
        return True
    return song_id in set(Constant.ASSET_SIGNING_SONG_IDS or [])


def get_asset_signed_ttl(file_name: str) -> int:
    audio_files = ('base.ogg', '3.ogg', '4.ogg', 'video.mp4',
                   'video_audio.ogg', 'video_720.mp4', 'video_1080.mp4')
    if file_name in audio_files:
        return int(Constant.ASSET_SIGNED_TTL_AUDIO)
    return int(Constant.ASSET_SIGNED_TTL_CHART)


def build_signed_asset_url(song_id: str, file_name: str, user_id: int, now: int = None, nonce: str = None) -> str:
    created_at = int(time()) if now is None else int(now)
    expires_at = created_at + get_asset_signed_ttl(file_name)
    nonce = nonce or secrets.token_urlsafe(16)

    parsed = urlsplit(Constant.ASSET_SIGNED_PREFIX)
    path_prefix = parsed.path.rstrip('/')
    aliases = getattr(Config, 'ASSET_SIGNING_SONG_ALIASES', {})
    asset_song_id = aliases.get(song_id, song_id) if isinstance(aliases, dict) else song_id
    if not isinstance(asset_song_id, str) or not asset_song_id:
        raise ValueError('Invalid signed asset song alias')
    path = f'{path_prefix}/{quote(asset_song_id, safe="")}/{quote(file_name, safe="")}'
    user_id = str(user_id)
    payload = '\n'.join([
        'GET',
        path,
        user_id,
        asset_song_id,
        file_name,
        str(expires_at),
        nonce,
    ])
    signature = hmac.new(
        _asset_signing_secret().encode('utf-8'),
        payload.encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()
    query = urlencode({
        'uid': user_id,
        'exp': expires_at,
        'nonce': nonce,
        'sig': signature,
    })
    return urlunsplit((parsed.scheme, parsed.netloc, path, query, ''))


class SonglistParser:
    '''songlist文件解析器'''

    FILE_NAMES = ['0.aff', '1.aff', '2.aff', '3.aff', '4.aff',
                  'base.ogg', '3.ogg', 'video.mp4', 'video_audio.ogg', 'video_720.mp4', 'video_1080.mp4', '4.ogg']

    has_songlist = False
    songs: dict = {}  # {song_id: value, ...}
    # value: bitmap

    pack_info: 'dict[str, set]' = {}  # {pack_id: {song_id, ...}, ...}
    free_songs: set = set()  # {song_id, ...}
    world_songs: set = set()  # {world_song_id, ...}
    qa73_waves: dict = {}

    def __init__(self, path=Constant.SONGLIST_FILE_PATH) -> None:
        self.path = path
        self.data: list = []
        self.parse()

    @staticmethod
    def is_available_file(song_id: str, file_name: str) -> bool:
        '''判断文件是否允许被下载'''
        if song_id not in SonglistParser.songs:
            # songlist没有，则只限制文件名
            return Config.CLIENT_7_3_ENABLED is not True and file_name in SonglistParser.FILE_NAMES
        if Config.CLIENT_7_3_ENABLED is True and file_name.endswith('.wav'):
            return file_name in SonglistParser.qa73_waves.get(song_id, ())
        rule = SonglistParser.songs[song_id]
        for i, v in enumerate(SonglistParser.FILE_NAMES):
            if file_name == v and rule & (1 << i) != 0:
                return True
        return False

    @staticmethod
    def get_user_unlocks(user) -> set:
        '''user: UserInfo类或子类的实例'''
        x = SonglistParser
        if user is None:
            return set()

        if has_request_context():
            pack_ids = user.owned_pack_ids_for_client_profile(request.headers)
        else:
            pack_ids = user.owned_pack_ids
        r = expand_pack_unlocks(
            client_pack_ids=pack_ids,
            pack_songs=x.pack_info,
            umbrella_pack_id=Config.CUSTOM_PACK_UMBRELLA,
            custom_pack_ids=Config.CUSTOM_PACK_IDS,
        )

        if Constant.SINGLE_PACK_NAME in x.pack_info:
            r.update(x.pack_info[Constant.SINGLE_PACK_NAME]
                     & set(user.singles))
        for i in (x.world_songs & set(user.world_songs)):
            if i in x.songs:
                r.add(i)
            elif len(i) > 1 and i[-1] in ('3', '4') and i[:-1] in x.songs:
                r.add(i[:-1])
            else:
                r.add(i if i[-1] != '3' else i[:-1])
        r.update(x.free_songs)

        return r


    def parse_one(self, song: dict) -> dict:
        '''解析单个歌曲'''
        # TODO: byd_local_unlock ???
        if not 'id' in song:
            return {}
        r = 0
        if 'remote_dl' in song and song['remote_dl']:
            r |= 32
            for i in song.get('difficulties', []):
                if i['ratingClass'] == 3 and i.get('audioOverride', False):
                    r |= 64
                elif i['ratingClass'] == 4 and i.get('audioOverride', False):
                    r |= 2048
                r |= 1 << i['ratingClass']
        else:
            if any(i['ratingClass'] == 3 for i in song.get('difficulties', [])):
                r |= 8

        for extra_file in song.get('additional_files', []):
            x = extra_file['file_name']
            if x == SonglistParser.FILE_NAMES[7]:
                r |= 128
            elif x == SonglistParser.FILE_NAMES[8]:
                r |= 256
            elif x == SonglistParser.FILE_NAMES[9]:
                r |= 512
            elif x == SonglistParser.FILE_NAMES[10]:
                r |= 1024

        return {song['id']: r}

    def parse_one_unlock(self, song: dict) -> None:
        '''解析单个歌曲解锁方式'''
        if not 'id' in song or not 'set' in song or not 'purchase' in song:
            return {}
        x = SonglistParser
        if Constant.FREE_PACK_NAME == song['set']:
            if Config.CLIENT_7_3_ENABLED is True and song.get('world_unlock') is True:
                x.world_songs.add(song['id'])
                if any(i['ratingClass'] == 3 for i in song.get('difficulties', [])):
                    x.world_songs.add(song['id'] + '3')
                return None
            if any(i['ratingClass'] == 3 for i in song.get('difficulties', [])):
                x.world_songs.add(song['id'] + '3')
            x.free_songs.add(song['id'])
            return None

        if song.get('world_unlock', False):
            x.world_songs.add(song['id'])

        if song['purchase'] == '' and (
                Config.CLIENT_7_3_ENABLED is not True or song.get('world_unlock', False)):
            return None

        x.pack_info.setdefault(song['set'], set()).add(song['id'])

    def parse(self) -> None:
        '''解析songlist文件'''
        if Config.CLIENT_7_3_ENABLED is True:
            self.data = read_pinned_73_json(self.path, Config.SONGLIST_7_3_SHA256)['songs']
            waves = {}
            for song in self.data:
                for row in song.get('additional_files', []):
                    name = row['file_name']
                    if name.endswith('.wav'):
                        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,250}\.wav', name) or '..' in name:
                            raise ValueError('Invalid 7.3.1 WAV delivery filename')
                        waves.setdefault(song['id'],set()).add(name)
            SonglistParser.qa73_waves = waves
        else:
            if not os.path.isfile(self.path):
                return
            with open(self.path, 'rb') as f:
                self.data = loads(f.read()).get('songs', [])
        self.has_songlist = True
        for x in self.data:
            self.songs.update(self.parse_one(x))
            self.parse_one_unlock(x)


class UserDownload:
    '''
        用户下载类

        properties: `user` - `UserInfo`类或子类的实例
    '''

    limiter = ArcLimiter(
        str(Constant.DOWNLOAD_TIMES_LIMIT) + '/day', 'download')

    def __init__(self, c_m=None, user=None, download_link_prefix=None) -> None:
        self.c_m = c_m
        self.user = user
        self.download_link_prefix = (Constant.DOWNLOAD_LINK_PREFIX
                                     if download_link_prefix is None
                                     else download_link_prefix)

        self.song_id: str = None
        self.file_name: str = None

        self.token: str = None
        self.token_time: int = None

    @property
    def is_limited(self) -> bool:
        '''是否达到用户最大下载量'''
        if self.user is None:
            self.select_for_check()

        return not self.limiter.test(str(self.user.user_id))

    @property
    def is_valid(self) -> bool:
        '''链接是否有效且未过期'''
        if self.token_time is None:
            self.select_for_check()
        return int(time()) - self.token_time <= Constant.DOWNLOAD_TIME_GAP_LIMIT

    def download_hit(self) -> bool:
        '''下载次数+1，返回成功与否bool值'''
        return self.limiter.hit(str(self.user.user_id))

    def select_for_check(self) -> None:
        '''利用token、song_id、file_name查询其它信息'''
        self.c_m.execute('''select user_id, time from download_token where song_id=? and file_name=? and token = ? limit 1;''',
                         (self.song_id, self.file_name, self.token))

        x = self.c_m.fetchone()
        if not x:
            raise NoAccess('The token `%s` is not valid.' %
                           self.token, status=403)
        self.user = User()
        self.user.user_id = x[0]
        self.token_time = x[1]

    def generate_token(self) -> None:
        self.token_time = int(time())
        self.token = md5(str(self.user.user_id) + self.song_id +
                         self.file_name + str(self.token_time) + str(os.urandom(8)))

    def insert_download_token(self) -> None:
        '''将数据插入数据库，让这个下载链接可用'''
        self.c_m.execute('''insert or replace into download_token values(:a,:b,:c,:d,:e)''', {
            'a': self.user.user_id, 'b': self.song_id, 'c': self.file_name, 'd': self.token, 'e': self.token_time})

    @property
    def url(self) -> str:
        '''生成下载链接'''
        if self.token is None:
            self.generate_token()
            # self.insert_download_token() # 循环插入速度慢，改为executemany
        if is_asset_signing_enabled(self.song_id):
            return build_signed_asset_url(self.song_id, self.file_name, self.user.user_id)
        if self.download_link_prefix:
            prefix = self.download_link_prefix
            if prefix[-1] != '/':
                prefix += '/'
            return f'{prefix}{self.song_id}/{self.file_name}?t={self.token}'
        return url_for('download', file_path=f'{self.song_id}/{self.file_name}', t=self.token, _external=True)

    @property
    def hash(self) -> str:
        return get_song_file_md5(self.song_id, self.file_name)


class DownloadList(UserDownload):
    '''
        下载列表类
        properties: `user` - `User`类或子类的实例
    '''

    def __init__(self, c_m=None, user=None, app_version=None) -> None:
        download_link_prefix = song_download_prefix(
            app_version, Constant.DOWNLOAD_LINK_PREFIX)
        super().__init__(c_m, user, download_link_prefix)

        self.song_ids: list = None
        self.url_flag: bool = None

        self.downloads: list = []
        self.urls: dict = {}

    @classmethod
    def initialize_cache(cls) -> None:
        '''初始化歌曲数据缓存，包括md5、文件目录遍历、解析songlist'''
        if Config.CLIENT_7_3_ENABLED is True:
            SonglistParser.has_songlist = False
        SonglistParser()
        if Config.CLIENT_7_3_ENABLED is True:
            reviewed = read_pinned_73_json(SONG_METADATA_PATH, Config.SONG_METADATA_7_3_SHA256)
            if not isinstance(reviewed, dict) or not reviewed or set(reviewed) != set(SonglistParser.songs):
                raise ValueError('7.3.1 songlist and delivery metadata membership differ')
            for song_id, entry in reviewed.items():
                files, hashes = entry['files'], entry['hashes']
                if (not isinstance(files, list) or not files or len(files) != len(set(files))
                        or set(files) != set(hashes)
                        or any(not SonglistParser.is_available_file(song_id, f)
                               or not re.fullmatch(r'[0-9a-f]{32}', hashes[f]) for f in files)):
                    raise ValueError('7.3.1 song delivery file list differs from its catalogue')
            song_metadata.clear()
            song_metadata.update(reviewed)
        reload_dynamic_pack_catalog()
        if Config.CLIENT_7_3_ENABLED is True:
            SonglistParser.has_songlist = True
        if Config.SONG_FILE_HASH_PRE_CALCULATE:
            x = cls()
            x.url_flag = False
            x.add_songs()
            del x

    @staticmethod
    def clear_all_cache() -> None:
        '''清除所有歌曲文件有关缓存'''
        get_song_file_md5.cache_clear()
        DownloadList.get_one_song_file_names.cache_clear()
        DownloadList.get_one_song_checksum_entry.cache_clear()
        DownloadList.get_all_song_ids.cache_clear()
        SonglistParser.songs = {}
        SonglistParser.pack_info = {}
        SonglistParser.free_songs = set()
        SonglistParser.world_songs = set()
        SonglistParser.qa73_waves = {}
        SonglistParser.has_songlist = False

    def clear_download_token(self) -> None:
        '''清除过期下载链接'''
        self.c_m.execute('''delete from download_token where time<?''',
                         (int(time()) - Constant.DOWNLOAD_TIME_GAP_LIMIT,))

    def insert_download_tokens(self) -> None:
        '''插入所有下载链接'''
        rows = [
            x if isinstance(x, tuple) else (self.user.user_id, x.song_id, x.file_name, x.token, x.token_time)
            for x in self.downloads
        ]
        self.c_m.executemany('''insert or replace into download_token values(?,?,?,?,?)''', rows)

    @staticmethod
    @lru_cache(maxsize=2048)
    def get_one_song_file_names(song_id: str) -> list:
        '''获取一个歌曲文件夹下的所有合法文件名，有lru缓存'''
        if song_id in song_metadata:
            return song_metadata[song_id].get("files", [])
        r = []
        path = os.path.join(Constant.SONG_FILE_FOLDER_PATH, song_id)
        if os.path.isdir(path):
            for i in os.scandir(path):
                file_name = i.name
                if i.is_file() and SonglistParser.is_available_file(song_id, file_name):
                    r.append(file_name)
        return r

    @staticmethod
    @lru_cache(maxsize=2048)
    def get_one_song_checksum_entry(song_id: str) -> dict:
        re_entry: dict = {}
        for i in DownloadList.get_one_song_file_names(song_id):
            checksum = get_song_file_md5(song_id, i)
            if i == 'base.ogg':
                if 'audio' not in re_entry:
                    re_entry['audio'] = {}
                re_entry['audio']['checksum'] = checksum
            elif len(i) == 5 and i[0] in '01234' and i[1:] == '.ogg':
                if 'audio' not in re_entry:
                    re_entry['audio'] = {}
                re_entry['audio'][i[0]] = {'checksum': checksum}
            elif i.lower().endswith('.wav') or i in ('video.mp4', 'video_audio.ogg', 'video_720.mp4', 'video_1080.mp4'):
                if 'additional_files' not in re_entry:
                    re_entry['additional_files'] = []
                re_entry['additional_files'].append({'checksum': checksum, 'file_name': i})
            else:
                if 'chart' not in re_entry:
                    re_entry['chart'] = {}
                re_entry['chart'][i[0]] = {'checksum': checksum}
        return re_entry

    def add_one_song(self, song_id: str, now_ts: int = None) -> None:
        if not self.url_flag:
            self.urls[song_id] = self.get_one_song_checksum_entry(song_id)
            return

        uid = self.user.user_id
        ts = int(time()) if now_ts is None else now_ts
        signed = is_asset_signing_enabled(song_id)
        prefix = self.download_link_prefix
        if prefix and prefix[-1] != '/':
            prefix += '/'

        re_entry = {}
        for i in self.get_one_song_file_names(song_id):
            checksum = get_song_file_md5(song_id, i)
            token = secrets.token_hex(16)
            self.downloads.append((uid, song_id, i, token, ts))
            if signed:
                file_url = build_signed_asset_url(song_id, i, uid, now=ts)
            elif prefix:
                file_url = f'{prefix}{song_id}/{i}?t={token}'
            else:
                file_url = url_for('download', file_path=f'{song_id}/{i}', t=token, _external=True)

            if i == 'base.ogg':
                if 'audio' not in re_entry:
                    re_entry['audio'] = {}
                re_entry['audio']["checksum"] = checksum
                re_entry['audio']["url"] = file_url
            elif len(i) == 5 and i[0] in '01234' and i[1:] == '.ogg':
                if 'audio' not in re_entry:
                    re_entry['audio'] = {}
                re_entry['audio'][i[0]] = {"checksum": checksum, "url": file_url}
            elif i.lower().endswith('.wav') or i in ('video.mp4', 'video_audio.ogg', 'video_720.mp4', 'video_1080.mp4'):
                if 'additional_files' not in re_entry:
                    re_entry['additional_files'] = []
                re_entry['additional_files'].append(
                    {"checksum": checksum, "url": file_url, 'file_name': i})
            else:
                if 'chart' not in re_entry:
                    re_entry['chart'] = {}
                re_entry['chart'][i[0]] = {"checksum": checksum, "url": file_url}

        self.urls[song_id] = re_entry

    @staticmethod
    @lru_cache()
    def get_all_song_ids() -> list:
        '''获取全歌曲文件夹列表，有lru缓存'''
        if song_metadata:
            song_ids = list(song_metadata.keys())
            if SonglistParser.songs:
                return [song_id for song_id in song_ids if song_id in SonglistParser.songs]
            return song_ids
        if os.path.isdir(Constant.SONG_FILE_FOLDER_PATH):
            return [i.name for i in os.scandir(Constant.SONG_FILE_FOLDER_PATH) if i.is_dir()]
        return []


    def add_songs(self, song_ids: list = None) -> None:
        '''添加一个或多个歌曲到下载列表，若`song_ids`为空，则添加所有歌曲'''
        if Config.CLIENT_7_3_ENABLED is True and (
                not SonglistParser.has_songlist or Config.DOWNLOAD_FORBID_WHEN_NO_ITEM is not True):
            raise NoAccess('The reviewed 7.3.1 song delivery policy is unavailable.', status=503)
        if song_ids is not None:
            self.song_ids = song_ids

        now_ts = int(time()) if self.url_flag else None
        if not self.song_ids:
            self.song_ids = self.get_all_song_ids()
            if Config.DOWNLOAD_FORBID_WHEN_NO_ITEM and SonglistParser.has_songlist:
                # 没有歌曲时不允许下载
                self.song_ids = list(SonglistParser.get_user_unlocks(
                    self.user) & set(self.song_ids))

            for i in self.song_ids:
                self.add_one_song(i, now_ts=now_ts)
        else:
            anomaly_targets = {
                'axiumcrisis': ('grievouslady',),
                'etherstrike': ('fractureray',),
            }
            expanded_song_ids = list(self.song_ids)
            for sid in list(self.song_ids):
                for target in anomaly_targets.get(sid, ()):
                    if target not in expanded_song_ids:
                        expanded_song_ids.append(target)
            self.song_ids = expanded_song_ids
            if Config.DOWNLOAD_FORBID_WHEN_NO_ITEM and SonglistParser.has_songlist:
                # 没有歌曲时不允许下载
                self.song_ids = list(SonglistParser.get_user_unlocks(
                    self.user) & set(self.song_ids))

            for i in self.song_ids:
                if i in song_metadata or os.path.isdir(os.path.join(Constant.SONG_FILE_FOLDER_PATH, i)):
                    self.add_one_song(i, now_ts=now_ts)

        if self.url_flag:
            self.clear_download_token()
            self.insert_download_tokens()
