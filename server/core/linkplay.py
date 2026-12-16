from __future__ import annotations

import hashlib
import socket
from base64 import b64decode, b64encode
from json import dumps, loads
from threading import RLock
from time import monotonic, time

from core.config_manager import Config
from core.error import ArcError, Timeout

from .constant import Constant
from .user import UserInfo
from .util import aes_gcm_128_decrypt, aes_gcm_128_encrypt

_MAX_CLIENT_SONG_MAP_ENTRIES = 2048


def _linkplay_host() -> str:
    if Config.SET_LINKPLAY_SERVER_AS_SUB_PROCESS:
        return '127.0.0.1'
    return Config.LINKPLAY_HOST or Constant.LINKPLAY_HOST


def _linkplay_tcp_port() -> int:
    return int(Config.LINKPLAY_TCP_PORT or Constant.LINKPLAY_TCP_PORT)


def _linkplay_auth() -> str:
    return Config.LINKPLAY_AUTHENTICATION or Constant.LINKPLAY_AUTHENTICATION


def _tcp_aes_key() -> bytes:
    secret = Config.LINKPLAY_TCP_SECRET_KEY or Constant.LINKPLAY_TCP_SECRET_KEY
    return hashlib.sha256(secret.encode('utf-8')).digest()[:16]


def _wire_rating_ptt(rating_ptt: float) -> int:
    '''Scale canonical 100x SQLite rating_ptt to 1000x for Arcaea 7.3.1 Link Play UI.'''
    val = max(0, rating_ptt or 0)
    if getattr(Config, 'CLIENT_7_3_ENABLED', False):
        val = round(val * 10)
    return min(int(val), 0xffff)


def _match_rating_ptt_from_wire(wire_ptt: int) -> float:
    '''Normalize wire rating_ptt back to canonical 100x scale for MatchStore comparisons.'''
    val = max(0, int(wire_ptt or 0))
    if getattr(Config, 'CLIENT_7_3_ENABLED', False):
        return val / 10
    return val


def _recv_exact(sock: socket.socket, length: int, deadline=None) -> bytes:
    if length == 0:
        return b''
    chunks = []
    remaining = length
    while remaining > 0:
        if deadline is not None:
            left = deadline - monotonic()
            if left <= 0:
                raise socket.timeout()
            sock.settimeout(left)
        chunk = sock.recv(remaining)
        if not chunk:
            raise ArcError('Unexpected EOF from link play server.', status=400)
        chunks.append(chunk)
        remaining -= len(chunk)
    return b''.join(chunks)


def get_song_unlock(client_song_map: 'dict[str, list]') -> bytes:
    '''Validate clientSongMap and pack into a 1024-byte song unlock bitmap.'''
    if not isinstance(client_song_map, dict) or len(client_song_map) > _MAX_CLIENT_SONG_MAP_ENTRIES:
        raise ArcError('Invalid clientSongMap', status=400)

    user_song_unlock = [0] * Constant.LINKPLAY_UNLOCK_LENGTH
    max_bits = Constant.LINKPLAY_UNLOCK_LENGTH * 8

    for k, v in client_song_map.items():
        if not isinstance(v, (list, tuple)) or len(v) < 5:
            raise ArcError('Invalid clientSongMap entry', status=400)
        try:
            song_idx = int(k)
        except (TypeError, ValueError) as e:
            raise ArcError('Invalid clientSongMap key', status=400) from e
        if song_idx < 0:
            raise ArcError('Invalid clientSongMap key', status=400)

        for i in range(5):
            if not v[i]:
                continue
            index = song_idx * 5 + i
            if index >= max_bits:
                continue
            user_song_unlock[index // 8] |= 1 << (index % 8)

    return bytes(user_song_unlock)


class Player(UserInfo):
    def __init__(self, c=None, user_id=None) -> None:
        super().__init__(c, user_id)
        self.player_id: int = 0
        self.token: int = 0
        self.key: bytes = None

        self.__song_unlock: bytes = None
        self.client_song_map: dict = None

        self.last_match_timestamp: int = 0
        self.match_times: int = None
        self.match_room: Room = None

    def to_dict(self) -> dict:
        return {
            'userId': self.user_id,
            'playerId': str(self.player_id),
            'token': str(self.token),
            'key': (b64encode(self.key)).decode()
        }

    @property
    def song_unlock(self) -> bytes:
        if self.__song_unlock is None:
            self.get_song_unlock()
        return self.__song_unlock

    def get_song_unlock(self, client_song_map: dict = None) -> bytes:
        if client_song_map is not None:
            self.client_song_map = client_song_map
        self.__song_unlock = get_song_unlock(self.client_song_map)

    def calc_available_chart_num(self, song_unlock: bytes) -> int:
        new_unlock = [i & j for i, j in zip(self.song_unlock, song_unlock)]
        s = 0
        for i in range(len(new_unlock)):
            for j in range(8):
                if new_unlock[i] & (1 << j):
                    s += 1
        return s


class Room:
    def __init__(self) -> None:
        self.room_id: int = 0
        self.room_code: str = 'AAAA00'

        self.song_unlock: bytes = None

        self.share_token: str = 'abcde12345'

    def to_dict(self) -> dict:
        return {
            'roomId': str(self.room_id),
            'roomCode': self.room_code,
            'orderedAllowedSongs': (b64encode(self.song_unlock)).decode(),
            'shareToken': self.share_token
        }


class RemoteMultiPlayer:
    timeout = None

    def __init__(self) -> None:
        self.user: 'Player' = None
        self.room: 'Room' = None

        self.data_recv: 'dict | list' = None

    def to_dict(self) -> dict:
        return dict(self.room.to_dict(), **self.user.to_dict())

    @staticmethod
    def tcp(data: bytes, timeout=None) -> bytes:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            deadline = monotonic() + timeout if timeout else None
            sock.settimeout(timeout or Constant.LINKPLAY_TIMEOUT)
            try:
                sock.connect((_linkplay_host(), _linkplay_tcp_port()))
                sock.sendall(data)
                cipher_len = int.from_bytes(_recv_exact(sock, 8, deadline), byteorder='little')
                if cipher_len < 0 or cipher_len > Constant.LINKPLAY_TCP_MAX_LENGTH:
                    raise ArcError(
                        'Too long body from link play server', status=400)
                iv = _recv_exact(sock, 12, deadline)
                tag = _recv_exact(sock, 16, deadline)
                ciphertext = _recv_exact(sock, cipher_len, deadline)
                received = aes_gcm_128_decrypt(
                    _tcp_aes_key(), b'', iv, ciphertext, tag)
            except socket.timeout as e:
                raise Timeout(
                    'Timeout when waiting for data from link play server.', status=400) from e
            except OSError as e:
                raise ArcError(
                    'The link play server is unavailable.', 151, status=503) from e
            return received

    def data_swap(self, data: dict) -> dict:
        iv, ciphertext, tag = aes_gcm_128_encrypt(
            _tcp_aes_key(), dumps(data).encode('utf-8'), b'')
        send_data = _linkplay_auth().encode(
            'utf-8') + len(ciphertext).to_bytes(8, byteorder='little') + iv + tag + ciphertext
        recv_data = self.tcp(send_data, self.timeout) if self.timeout else self.tcp(send_data)
        self.data_recv = loads(recv_data)

        code = self.data_recv['code']
        if code != 0:
            raise ArcError(f'Link Play error code: {code}', code, status=400)

        return self.data_recv

    def create_room(self, user: 'Player' = None) -> None:
        if user is not None:
            self.user = user
        self.user.select_user_about_link_play()
        self.data_swap({
            'endpoint': 'create_room',
            'data': {
                'name': self.user.name,
                'song_unlock': b64encode(self.user.song_unlock).decode('utf-8'),
                'rating_ptt': _wire_rating_ptt(self.user.rating_ptt),
                'is_hide_rating': self.user.is_hide_rating,
                'match_times': self.user.match_times
            }
        })

        self.room = Room()
        x = self.data_recv['data']
        self.room.room_code = x['room_code']
        self.room.room_id = int(x['room_id'])
        self.room.share_token = x.get('share_token', self.room.share_token)
        self.room.song_unlock = self.user.song_unlock
        self.user.token = int(x['token'])
        self.user.key = b64decode(x['key'])
        self.user.player_id = int(x['player_id'])

    def join_room(self, room: 'Room' = None, user: 'Player' = None) -> None:
        if user is not None:
            self.user = user
        if room is not None:
            self.room = room

        self.user.select_user_about_link_play()
        self.data_swap({
            'endpoint': 'join_room',
            'data': {
                'name': self.user.name,
                'song_unlock': b64encode(self.user.song_unlock).decode('utf-8'),
                'room_code': self.room.room_code,
                'rating_ptt': _wire_rating_ptt(self.user.rating_ptt),
                'is_hide_rating': self.user.is_hide_rating,
                'match_times': self.user.match_times
            }
        })
        x = self.data_recv['data']
        self.room.room_code = x['room_code']
        self.room.room_id = int(x['room_id'])
        self.room.share_token = x.get('share_token', self.room.share_token)
        self.room.song_unlock = b64decode(x['song_unlock'])
        self.user.token = int(x['token'])
        self.user.key = b64decode(x['key'])
        self.user.player_id = int(x['player_id'])

    def update_room(self, user: 'Player' = None) -> None:
        if user is not None:
            self.user = user

        self.user.select_user_about_link_play()
        self.data_swap({
            'endpoint': 'update_room',
            'data': {
                'token': self.user.token,
                'rating_ptt': _wire_rating_ptt(self.user.rating_ptt),
                'is_hide_rating': self.user.is_hide_rating
            }
        })

        self.room = Room()
        x = self.data_recv['data']
        self.room.room_code = x['room_code']
        self.room.room_id = int(x['room_id'])
        self.room.share_token = x.get('share_token', self.room.share_token)
        self.room.song_unlock = b64decode(x['song_unlock'])
        self.user.key = b64decode(x['key'])
        self.user.player_id = int(x['player_id'])

    def get_rooms(self, offset=0, limit=50) -> dict:
        self.data_swap({
            'endpoint': 'get_rooms',
            'data': {
                'offset': offset,
                'limit': limit
            }
        })

        return self.data_recv['data']

    def select_room(self, room_code: str = None, share_token: str = None) -> dict:
        self.data_swap({
            'endpoint': 'select_room',
            'data': {
                'room_code': room_code,
                'share_token': share_token
            }
        })

        return self.data_recv['data']

    def get_match_rooms(self) -> dict:
        self.data_swap({
            'endpoint': 'get_match_rooms',
            'data': {
                'limit': 100
            }
        })

        return self.data_recv['data']

    def close_room(self, room_code: str) -> dict:
        self.data_swap({
            'endpoint': 'close_room',
            'data': {'room_code': str(room_code).strip().upper()}
        })
        return self.data_recv['data']

    def kick_player(self, room_code: str, player_id: int) -> dict:
        self.data_swap({
            'endpoint': 'kick_player',
            'data': {
                'room_code': str(room_code).strip().upper(),
                'player_id': int(player_id)
            }
        })
        return self.data_recv['data']

    def chat_send(self, token: int, text: str, since: int = 0) -> dict:
        self.data_swap({
            'endpoint': 'chat_send',
            'data': {
                'token': int(token),
                'text': text,
                'since': max(0, int(since)),
            }
        })
        return self.data_recv['data']

    def chat_poll(self, token: int, since: int = 0) -> dict:
        self.data_swap({
            'endpoint': 'chat_poll',
            'data': {
                'token': int(token),
                'since': max(0, int(since)),
            }
        })
        return self.data_recv['data']


class MatchStore:

    last_get_rooms_timestamp = 0
    room_cache: 'list[dict]' = []

    player_queue: 'dict[int, Player]' = {}

    lock = RLock()

    last_memory_clean_timestamp = 0

    def __init__(self, c=None) -> None:
        self.c = c
        self.remote = RemoteMultiPlayer()

    def refresh_rooms(self):
        now = time()
        with MatchStore.lock:
            if now - MatchStore.last_get_rooms_timestamp < Constant.LINKPLAY_MATCH_GET_ROOMS_INTERVAL:
                return
        rooms = self.remote.get_match_rooms()['rooms']
        with MatchStore.lock:
            MatchStore.room_cache = rooms
            MatchStore.last_get_rooms_timestamp = now

    def init_player(self, user: 'Player'):
        self.memory_clean()
        user.match_times = 0
        user.last_match_timestamp = time()
        user.c = self.c
        user.select_user_about_link_play()
        user.c = None
        with MatchStore.lock:
            MatchStore.player_queue[user.user_id] = user

    def clear_player(self, user_id: int):
        with MatchStore.lock:
            MatchStore.player_queue.pop(user_id, None)

    def clean_room_cache(self):
        with MatchStore.lock:
            MatchStore.room_cache = []
            MatchStore.last_get_rooms_timestamp = 0

    def memory_clean(self):
        now = time()
        with MatchStore.lock:
            if now - MatchStore.last_memory_clean_timestamp < Constant.LINKPLAY_MATCH_MEMORY_CLEAN_INTERVAL:
                return
            MatchStore.last_memory_clean_timestamp = now
            expired_ids = [
                uid for uid, player in list(MatchStore.player_queue.items())
                if now - player.last_match_timestamp > Constant.LINKPLAY_MATCH_TIMEOUT
            ]
            for uid in expired_ids:
                MatchStore.player_queue.pop(uid, None)

    def match(self, user_id: int):
        self.memory_clean()
        with MatchStore.lock:
            user = MatchStore.player_queue.get(user_id)
            if user is None:
                raise ArcError(
                    f'User `{user_id}` not found in match queue.', error_code=999)
            assigned_room = user.match_room

        if assigned_room is not None:
            user.c = self.c
            try:
                self.remote.join_room(assigned_room, user)
            except Exception:
                with MatchStore.lock:
                    user.match_room = None
                self.clear_player(user_id)
                raise
            self.clear_player(user_id)
            return self.remote.to_dict()

        self.refresh_rooms()

        rule = min(user.match_times, len(Constant.LINKPLAY_MATCH_PTT_ABS) -
                   1, len(Constant.LINKPLAY_MATCH_UNLOCK_MIN) - 1)
        ptt_abs = Constant.LINKPLAY_MATCH_PTT_ABS[rule]
        unlock_min = Constant.LINKPLAY_MATCH_UNLOCK_MIN[rule]

        with MatchStore.lock:
            cached_rooms = list(MatchStore.room_cache)

        for i in cached_rooms:
            f = True
            num = 0
            for j in i['players']:
                if j['player_id'] != 0:
                    num += 1
                    if abs(user.rating_ptt - _match_rating_ptt_from_wire(j['rating_ptt'])) >= ptt_abs:
                        f = False
                        break

            if f and user.calc_available_chart_num(b64decode(i['song_unlock'])) >= unlock_min and ((time() + 2) * 1000000 < i['next_state_timestamp'] or i['next_state_timestamp'] <= 0 or num == 1):
                room = Room()
                room.room_code = i['room_code']
                user.c = self.c
                self.remote.join_room(room, user)
                self.clean_room_cache()
                self.clear_player(user_id)
                return self.remote.to_dict()

        now = time()

        with MatchStore.lock:
            candidates = list(MatchStore.player_queue.values())

        for p in candidates:
            if p.user_id == user_id or p.match_room is not None or now - p.last_match_timestamp > Constant.LINKPLAY_MATCH_TIMEOUT:
                continue
            new_rule = min(rule, p.match_times)
            if abs(user.rating_ptt - p.rating_ptt) < Constant.LINKPLAY_MATCH_PTT_ABS[new_rule] and user.calc_available_chart_num(p.song_unlock) >= Constant.LINKPLAY_MATCH_UNLOCK_MIN[new_rule]:
                user.c = self.c
                self.remote.create_room(user)
                self.clear_player(user_id)
                with MatchStore.lock:
                    p.match_room = self.remote.room
                return self.remote.to_dict()

        with MatchStore.lock:
            user.match_times += 1
            user.last_match_timestamp = now

        return None
