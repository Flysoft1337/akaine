from __future__ import annotations

import logging
import re
import secrets
from base64 import b64decode, b64encode
from os import urandom
from threading import RLock
from time import monotonic, time

try:
    from .config import Config
except ModuleNotFoundError:
    from .defaults import Config
from .udp_class import Player, Room, normalize_song_unlock
from .udp_sender import CommandSender

_UPPER = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
_DIGITS = '0123456789'
_SHARE_CHARSET = 'abcdefghijklmnopqrstuvwxyz0123456789'
_CHAT_MAX_LEN = 80
_CHAT_MAX_MESSAGES = 32
_CHAT_POLL_LIMIT = 20
_CHAT_COOLDOWN_SEC = 0.6
_SPACES_RE = re.compile(r' +')


def sanitize_chat_text(raw) -> str:
    if not isinstance(raw, str):
        return ''
    chars = []
    for ch in raw:
        if ch in ('\r', '\n', '\t'):
            chars.append(' ')
        else:
            code = ord(ch)
            if code < 32 or (0x7f <= code <= 0x9f):
                continue
            chars.append(ch)
    cleaned = _SPACES_RE.sub(' ', ''.join(chars)).strip()
    if not (1 <= len(cleaned) <= _CHAT_MAX_LEN):
        return ''
    return cleaned


class Store:
    # token: {'key': key, 'room': Room, 'player_index': player_index, 'player_id': player_id}
    link_play_data = {}
    room_id_dict: 'dict[int, Room]' = {}  # room_id: Room
    room_code_dict = {}  # room_code: Room
    player_dict = {}  # player_id: Player

    share_token_dict = {}  # share_token: Room

    lock = RLock()


def random_room_code() -> str:
    return ''.join(secrets.choice(_UPPER) for _ in range(4)) + ''.join(
        secrets.choice(_DIGITS) for _ in range(2)
    )


def random_share_token() -> str:
    return ''.join(secrets.choice(_SHARE_CHARSET) for _ in range(10))


def unique_random(dataset, length=8, random_func=None, max_attempts=1024):
    '''Collision-free CSPRNG generator with bounded retries.'''
    if random_func is None:
        max_value = (1 << min(length * 8, 31)) - 1
        for _ in range(max_attempts):
            x = secrets.randbelow(max_value) + 1
            if x not in dataset:
                return x
    else:
        for _ in range(max_attempts):
            x = random_func()
            if x not in dataset:
                return x
    raise RuntimeError('Failed to allocate unique Link Play identifier')


def unique_random_token(dataset, forbidden=None, max_attempts=1024) -> int:
    '''63-bit cryptographically strong UDP session token distinct from room_id.'''
    max_value = (1 << 63) - 1
    for _ in range(max_attempts):
        x = secrets.randbelow(max_value) + 1
        if x not in dataset and (forbidden is None or x != forbidden):
            return x
    raise RuntimeError('Failed to allocate unique Link Play token')


def clear_player(token: int) -> None:
    with Store.lock:
        entry = Store.link_play_data.pop(token, None)
        if entry is None:
            return
        player_id = entry.get('player_id')
        player = Store.player_dict.pop(player_id, None)
        name = player.name if player is not None else str(player_id)
        logging.info(f'Clean player `{name}`')


def clear_room(room: Room) -> None:
    with Store.lock:
        room_id = room.room_id
        room_code = room.room_code
        share_token = room.share_token
        logging.info(f'Clean room `{room_code}`')
        if Store.room_id_dict.get(room_id) is room:
            del Store.room_id_dict[room_id]
        if Store.room_code_dict.get(room_code) is room:
            del Store.room_code_dict[room_code]
        if Store.share_token_dict.get(share_token) is room:
            del Store.share_token_dict[share_token]

        room.chat_messages.clear()
        room.chat_last_send.clear()

        stale_tokens = [
            tok for tok, entry in Store.link_play_data.items()
            if entry.get('room') is room
        ]
        for tok in stale_tokens:
            clear_player(tok)


def memory_clean(now_us: int = None) -> None:
    '''Evict expired rooms and disconnected/orphaned players (all timestamps in microseconds).'''
    now_us = round(time() * 1000000) if now_us is None else int(now_us)
    limit_us = Config.TIME_LIMIT * 1000

    with Store.lock:
        clean_room_ids = set()
        clean_tokens = set()

        for room_id, room in list(Store.room_id_dict.items()):
            age_us = now_us - room.timestamp
            if age_us >= limit_us:
                clean_room_ids.add(room_id)
                continue
            if room.player_num == 0 and age_us >= Config.PLAYER_TIMEOUT:
                clean_room_ids.add(room_id)

        for token, entry in list(Store.link_play_data.items()):
            room = entry['room']
            if room.room_id in clean_room_ids or room.room_id not in Store.room_id_dict:
                clean_tokens.add(token)
                continue
            if now_us - room.timestamp >= limit_us:
                clean_room_ids.add(room.room_id)
                clean_tokens.add(token)
                continue

            player = room.players[entry['player_index']]
            if player.player_id == 0 or player.player_id != entry.get('player_id'):
                clean_tokens.add(token)
            elif player.last_timestamp > 0 and now_us - player.last_timestamp >= limit_us:
                clean_tokens.add(token)
            elif player.last_timestamp == 0:
                join_ts = getattr(player, 'join_timestamp', 0)
                if (join_ts > 0 and now_us - join_ts >= Config.PLAYER_TIMEOUT) or (now_us - room.timestamp >= limit_us):
                    clean_tokens.add(token)

        for room_id in clean_room_ids:
            room = Store.room_id_dict.get(room_id)
            if room is not None:
                clear_room(room)

        for token in clean_tokens:
            clear_player(token)


class TCPRouter:
    clean_timer = 0
    router = {
        'create_room',
        'join_room',
        'update_room',
        'get_rooms',
        'select_room',
        'get_match_rooms',
        'chat_send',
        'chat_poll',
        'close_room',
        'kick_player',
    }

    def __init__(self, raw_data: 'dict | list'):
        self.raw_data = raw_data
        if isinstance(raw_data, dict):
            self.endpoint = raw_data.get('endpoint')
            self.data = raw_data.get('data')
        else:
            self.endpoint = None
            self.data = None

    @staticmethod
    def clean_check():
        now_us = round(time() * 1000000)
        interval_us = getattr(Config, 'CLEAN_INTERVAL', 60) * 1000000
        if now_us - TCPRouter.clean_timer >= interval_us:
            TCPRouter.clean_timer = now_us
            memory_clean(now_us)

    def handle(self) -> dict:
        self.clean_check()
        if self.endpoint not in self.router or not isinstance(self.data, dict):
            return {'code': 999}
        try:
            r = getattr(self, self.endpoint)()
        except Exception as e:
            logging.error(e)
            return {'code': 999}
        if isinstance(r, int):
            return {'code': r}
        return {
            'code': 0,
            'data': r
        }

    @staticmethod
    def generate_player(name: str) -> Player:
        player_id = unique_random(Store.player_dict, 3)
        player = Player()
        player.player_id = player_id
        player.set_player_name(name)

        Store.player_dict[player_id] = player

        return player

    @staticmethod
    def generate_room() -> Room:
        room_id = unique_random(Store.room_id_dict)
        room = Room()
        room.room_id = room_id
        room.timestamp = round(time() * 1000000)
        Store.room_id_dict[room_id] = room

        room_code = unique_random(
            Store.room_code_dict, random_func=random_room_code)
        room.room_code = room_code
        Store.room_code_dict[room_code] = room

        share_token = unique_random(
            Store.share_token_dict, random_func=random_share_token)
        room.share_token = share_token
        Store.share_token_dict[share_token] = room

        return room

    def create_room(self) -> 'dict | int':
        name = self.data['name']
        song_unlock = normalize_song_unlock(b64decode(self.data['song_unlock']))
        rating_ptt = int(self.data.get('rating_ptt', 0))
        is_hide_rating = 1 if self.data.get('is_hide_rating', False) else 0
        match_times = self.data.get('match_times', None)

        key = urandom(16)
        with Store.lock:
            if len(Store.room_id_dict) >= getattr(Config, 'MAX_ROOMS', 256):
                return 1205
            if len(Store.link_play_data) >= getattr(Config, 'MAX_TOKENS', 1024):
                return 1201

            room = self.generate_room()
            player = self.generate_player(name)

            player.song_unlock = song_unlock
            player.rating_ptt = rating_ptt
            player.is_hide_rating = is_hide_rating
            player.player_index = 0
            player.join_timestamp = round(time() * 1000000)
            room.song_unlock = song_unlock
            room.host_id = player.player_id
            room.players[0] = player

            # Independent 63-bit secret token (never equal to room_id)
            token = unique_random_token(Store.link_play_data, forbidden=room.room_id)
            player.token = token

            if match_times is not None:
                room.is_public = 1
                room.round_mode = 3
                room.timed_mode = 1

            Store.link_play_data[token] = {
                'key': key,
                'room': room,
                'player_index': 0,
                'player_id': player.player_id
            }

        logging.info(f'TCP-Create room `{room.room_code}` by player `{player.name}`')
        return {
            'room_code': room.room_code,
            'room_id': room.room_id,
            'share_token': room.share_token,
            'token': token,
            'key': b64encode(key).decode('utf-8'),
            'player_id': player.player_id
        }

    def join_room(self) -> 'dict | int':
        room_code = str(self.data['room_code']).upper()
        key = urandom(16)
        name = self.data['name']
        song_unlock = normalize_song_unlock(b64decode(self.data['song_unlock']))
        rating_ptt = int(self.data.get('rating_ptt', 0))
        is_hide_rating = 1 if self.data.get('is_hide_rating', False) else 0
        match_times = self.data.get('match_times', None)

        with Store.lock:
            if len(Store.link_play_data) >= getattr(Config, 'MAX_TOKENS', 1024):
                return 1201
            if room_code not in Store.room_code_dict:
                return 1202
            room: Room = Store.room_code_dict[room_code]

            player_num = room.player_num
            if player_num == 4:
                return 1201
            if player_num == 0:
                return 1202
            if room.state not in (0, 1, 2) or (room.is_public and match_times is None):
                return 1205

            token = unique_random_token(Store.link_play_data, forbidden=room.room_id)

            player = self.generate_player(name)
            player.token = token
            player.song_unlock = song_unlock
            player.rating_ptt = rating_ptt
            player.is_hide_rating = is_hide_rating
            player.join_timestamp = round(time() * 1000000)
            for i in range(4):
                if room.players[i].player_id == 0:
                    room.players[i] = player
                    player.player_index = i
                    break
            room.update_song_unlock()
            Store.link_play_data[token] = {
                'key': key,
                'room': room,
                'player_index': player.player_index,
                'player_id': player.player_id
            }

        logging.info(f'TCP-Player `{player.name}` joins room `{room_code}`')
        return {
            'room_code': room_code,
            'room_id': room.room_id,
            'share_token': room.share_token,
            'token': token,
            'key': b64encode(key).decode('utf-8'),
            'player_id': player.player_id,
            'song_unlock': b64encode(room.song_unlock).decode('utf-8')
        }

    def update_room(self) -> 'dict | int':
        token = int(self.data['token'])
        rating_ptt = int(self.data.get('rating_ptt', 0))
        is_hide_rating = 1 if self.data.get('is_hide_rating', False) else 0

        with Store.lock:
            if token not in Store.link_play_data:
                return 108
            r = Store.link_play_data[token]
            room = r['room']
            if room.room_id not in Store.room_id_dict:
                clear_player(token)
                return 108

            player_index = r['player_index']
            player = room.players[player_index]
            if player.player_id != r['player_id']:
                clear_player(token)
                return 108
            player.rating_ptt = rating_ptt
            player.is_hide_rating = is_hide_rating
            cs = CommandSender(room)
            room.append_command(cs.command_12(player_index))

            logging.info(f'TCP-Room `{room.room_code}` info update')
            return {
                'room_code': room.room_code,
                'room_id': room.room_id,
                'share_token': room.share_token,
                'key': b64encode(r['key']).decode('utf-8'),
                'player_id': r['player_id'],
                'song_unlock': b64encode(room.song_unlock).decode('utf-8')
            }

    def get_rooms(self) -> dict:
        offset = int(self.data.get('offset', 0))
        if offset < 0:
            offset = 0
        limit = min(int(self.data.get('limit', 100)), 100)
        if limit < 0:
            limit = 100

        n = 0
        m = 0
        rooms = []
        f = False
        f2 = False
        with Store.lock:
            for room in list(Store.room_id_dict.values()):
                if room.player_num == 0:
                    continue
                if m < offset:
                    m += 1
                    continue
                if f:
                    f2 = True
                    break
                n += 1
                rooms.append(room.to_dict())
                if n >= limit:
                    f = True

        return {
            'amount': n,
            'offset': offset,
            'limit': limit,
            'has_more': f2,
            'rooms': rooms
        }

    def close_room(self) -> 'dict | int':
        room_code = str(self.data.get('room_code') or '').strip().upper()
        if not room_code:
            return 108
        with Store.lock:
            room = Store.room_code_dict.get(room_code)
            if room is None:
                return 108
            clear_room(room)
        logging.info(f'TCP-Admin closed room `{room_code}`')
        return {'closed': True, 'room_code': room_code}

    def kick_player(self) -> 'dict | int':
        room_code = str(self.data.get('room_code') or '').strip().upper()
        try:
            player_id = int(self.data.get('player_id') or 0)
        except (TypeError, ValueError):
            return 108
        if not room_code or player_id <= 0:
            return 108
        with Store.lock:
            room = Store.room_code_dict.get(room_code)
            if room is None:
                return 108
            for i in range(4):
                p = room.players[i]
                if p.player_id == player_id:
                    kicked_token = p.token
                    room.delete_player(i)
                    clear_player(kicked_token)
                    if room.player_num == 0:
                        clear_room(room)
                    else:
                        cs = CommandSender(room)
                        room.append_command(cs.command_12(i))
                        room.append_command(cs.command_14())
                    logging.info(f'TCP-Admin kicked player `{player_id}` from room `{room_code}`')
                    return {'kicked': True, 'room_code': room_code, 'player_id': player_id}
        return 108

    def select_room(self) -> 'dict | int':
        room_code = self.data.get('room_code', None)
        share_token = self.data.get('share_token', None)
        room = None

        with Store.lock:
            if room_code is not None:
                room = Store.room_code_dict.get(str(room_code).upper(), None)
            elif share_token is not None:
                room = Store.share_token_dict.get(str(share_token), None)
            if room is None:
                return 108

            return {
                'room_id': room.room_id,
                'room_code': room.room_code,
                'share_token': room.share_token,
                'is_enterable': room.is_enterable,
                'is_matchable': room.is_matchable,
                'is_playing': room.is_playing,
                'is_public': room.is_public == 1,
                'timed_mode': room.timed_mode == 1,
            }

    def get_match_rooms(self) -> dict:
        n = 0
        rooms = []

        with Store.lock:
            for room in list(Store.room_id_dict.values()):
                if not room.is_matchable:
                    continue

                rooms.append({
                    'room_id': room.room_id,
                    'room_code': room.room_code,
                    'share_token': room.share_token,
                    'is_matchable': room.is_matchable,
                    'next_state_timestamp': room.next_state_timestamp,
                    'song_unlock': b64encode(room.song_unlock).decode('utf-8'),
                    'players': [{
                        'player_id': i.player_id,
                        'name': i.name,
                        'rating_ptt': i.rating_ptt
                    } for i in room.players]
                })
                n += 1
                if n >= 100:
                    break
        return {
            'amount': n,
            'rooms': rooms
        }

    def chat_send(self) -> 'dict | int':
        try:
            token = int(self.data['token'])
        except (KeyError, TypeError, ValueError):
            return 108
        try:
            since = max(0, int(self.data.get('since', 0)))
        except (TypeError, ValueError):
            since = 0

        with Store.lock:
            entry = Store.link_play_data.get(token)
            if entry is None:
                return 108
            room: Room = entry['room']
            idx: int = entry['player_index']
            player = room.players[idx]
            if player.player_id == 0 or player.player_id != entry.get('player_id'):
                return 108

            clean_text = sanitize_chat_text(self.data.get('text'))
            if not clean_text:
                return 1298

            now_mono = monotonic()
            last_send = room.chat_last_send.get(player.player_id)
            if last_send is not None and (now_mono - last_send) < _CHAT_COOLDOWN_SEC:
                return 1299
            room.chat_last_send[player.player_id] = now_mono

            room.chat_seq += 1
            room.chat_messages.append({
                'seq': room.chat_seq,
                'playerIndex': idx,
                'playerId': str(player.player_id),
                'name': player.name,
                'text': clean_text,
                'ts': int(time() * 1000),
            })
            if len(room.chat_messages) > _CHAT_MAX_MESSAGES:
                del room.chat_messages[:-_CHAT_MAX_MESSAGES]

            return {
                'roomCode': room.room_code,
                'roomState': room.state,
                'seq': room.chat_seq,
                'messages': [m for m in room.chat_messages if m['seq'] > since][-_CHAT_POLL_LIMIT:],
            }

    def chat_poll(self) -> 'dict | int':
        try:
            token = int(self.data['token'])
        except (KeyError, TypeError, ValueError):
            return 108
        try:
            since = max(0, int(self.data.get('since', 0)))
        except (TypeError, ValueError):
            since = 0

        with Store.lock:
            entry = Store.link_play_data.get(token)
            if entry is None:
                return 108
            room: Room = entry['room']
            idx: int = entry['player_index']
            player = room.players[idx]
            if player.player_id == 0 or player.player_id != entry.get('player_id'):
                return 108

            return {
                'roomCode': room.room_code,
                'roomState': room.state,
                'seq': room.chat_seq,
                'messages': [m for m in room.chat_messages if m['seq'] > since][-_CHAT_POLL_LIMIT:],
            }
