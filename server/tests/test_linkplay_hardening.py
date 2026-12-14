from __future__ import annotations

import hashlib
import json
import os
import socket
import sys
import threading
import time
import unittest
from base64 import b64decode, b64encode
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from linkplay_server.aes import decrypt as lp_decrypt, encrypt as lp_encrypt
try:
    from linkplay_server.config import Config as LPConfig
except ModuleNotFoundError:
    from linkplay_server.defaults import Config as LPConfig
from linkplay_server.main import (
    HardenedTCPServer,
    HardenedUDPServer,
    TCP_handler,
    UDP_handler,
    _ip_invalid_limiter,
    _token_limiter,
)
from linkplay_server.store import Store, TCPRouter, memory_clean
from linkplay_server.udp_class import Room, b, bi
from linkplay_server.udp_parser import CommandParser
from linkplay_server.udp_sender import CommandSender

import main as server_main
from core.config_manager import Config as MainConfig
from core.error import ArcError
from core.linkplay import (
    MatchStore,
    Player as MainPlayer,
    _match_rating_ptt_from_wire,
    _recv_exact,
    _wire_rating_ptt,
    get_song_unlock,
)


def _reset_store() -> None:
    with Store.lock:
        Store.link_play_data.clear()
        Store.room_id_dict.clear()
        Store.room_code_dict.clear()
        Store.player_dict.clear()
        Store.share_token_dict.clear()
    TCPRouter.clean_timer = 0
    _token_limiter.clear()
    _ip_invalid_limiter.clear()


def _make_unlock_with_bit(bit_index: int) -> bytes:
    buf = bytearray(LPConfig.LINK_PLAY_UNLOCK_LENGTH)
    buf[bit_index // 8] |= 1 << (bit_index % 8)
    return bytes(buf)


def _tcp_call(host: str, port: int, auth: str, secret: str, payload: dict, chunk_size: int = 0) -> bytes:
    aes_key = hashlib.sha256(secret.encode('utf-8')).digest()[:16]
    iv, ct, tag = lp_encrypt(aes_key, json.dumps(payload).encode('utf-8'), b'')
    wire = auth.encode('utf-8') + len(ct).to_bytes(8, 'little') + iv + tag + ct
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(3.0)
        s.connect((host, port))
        if chunk_size > 0:
            for i in range(0, len(wire), chunk_size):
                s.sendall(wire[i:i + chunk_size])
                time.sleep(0.002)
        else:
            s.sendall(wire)
        raw_len = _recv_exact(s, 8)
        if raw_len.startswith(b'No authe') or raw_len.startswith(b'Body too'):
            return raw_len
        resp_len = int.from_bytes(raw_len, 'little')
        resp_iv = _recv_exact(s, 12)
        resp_tag = _recv_exact(s, 16)
        resp_ct = _recv_exact(s, resp_len)
        return lp_decrypt(aes_key, b'', resp_iv, resp_ct, resp_tag)


class TestLinkPlayHardening(unittest.TestCase):
    def setUp(self) -> None:
        _reset_store()
        self._orig_auth = LPConfig.AUTHENTICATION
        self._orig_secret = LPConfig.TCP_SECRET_KEY
        self._orig_max_rooms = LPConfig.MAX_ROOMS
        LPConfig.AUTHENTICATION = 'a' * 64
        LPConfig.TCP_SECRET_KEY = 'b' * 64
        LPConfig.MAX_ROOMS = 256

    def tearDown(self) -> None:
        _reset_store()
        LPConfig.AUTHENTICATION = self._orig_auth
        LPConfig.TCP_SECRET_KEY = self._orig_secret
        LPConfig.MAX_ROOMS = self._orig_max_rooms

    def test_protocol_version_is_14(self) -> None:
        self.assertEqual(CommandSender.PROTOCOL_VERSION, b'\x0E')

    def test_create_and_join_mint_distinct_tokens_never_equal_room_id(self) -> None:
        unlock_b64 = b64encode(_make_unlock_with_bit(825)).decode('utf-8')
        created = TCPRouter({
            'endpoint': 'create_room',
            'data': {'name': 'HostPlayer', 'song_unlock': unlock_b64},
        }).handle()
        self.assertEqual(created['code'], 0)
        cdata = created['data']
        self.assertNotEqual(cdata['token'], cdata['room_id'])
        self.assertGreater(cdata['token'], 0)

        joined = TCPRouter({
            'endpoint': 'join_room',
            'data': {
                'name': 'Guest\u2605Player',
                'song_unlock': unlock_b64,
                'room_code': cdata['room_code'],
            },
        }).handle()
        self.assertEqual(joined['code'], 0)
        jdata = joined['data']
        self.assertNotEqual(jdata['token'], jdata['room_id'])
        self.assertNotEqual(jdata['token'], cdata['token'])

    def test_command_07_preserves_full_1024_byte_unlock_bitmap(self) -> None:
        unlock_init = _make_unlock_with_bit(10)
        created = TCPRouter({
            'endpoint': 'create_room',
            'data': {'name': 'Host', 'song_unlock': b64encode(unlock_init).decode('utf-8')},
        }).handle()['data']
        entry = Store.link_play_data[created['token']]
        room = entry['room']

        unlock_upper = bytearray(1024)
        unlock_upper[825 // 8] |= 1 << (825 % 8)
        unlock_upper[6000 // 8] |= 1 << (6000 % 8)

        # Client->server puts player token in plaintext[4:12]; room_id must be rejected when != token
        bad_pkt = b'\x06\x16\x07\x0e' + b(room.room_id, 8) + b(0, 4) + b'\x11' * 8 + bytes(unlock_upper)
        self.assertEqual(CommandParser(room, 0).get_commands(bad_pkt), [])

        pkt = b'\x06\x16\x07\x0e' + b(created['token'], 8) + b(0, 4) + b'\x11' * 8 + bytes(unlock_upper)
        cmds = CommandParser(room, 0).get_commands(pkt)
        cmd14 = [c for c in cmds if c[2] == 0x14]
        self.assertEqual(len(cmd14), 1)
        self.assertEqual(bi(cmd14[0][4:12]), room.room_id)
        returned_unlock = cmd14[0][24:24 + 1024]
        self.assertEqual(len(returned_unlock), 1024)
        self.assertTrue(returned_unlock[825 // 8] & (1 << (825 % 8)))
        self.assertTrue(returned_unlock[6000 // 8] & (1 << (6000 % 8)))
        self.assertEqual(room.song_unlock, bytes(unlock_upper))

    def test_host_authorization_enforced_on_01_02_06_22(self) -> None:
        unlock_b64 = b64encode(b'\xff' * 1024).decode('utf-8')
        host_data = TCPRouter({
            'endpoint': 'create_room',
            'data': {'name': 'Host', 'song_unlock': unlock_b64},
        }).handle()['data']
        guest_data = TCPRouter({
            'endpoint': 'join_room',
            'data': {'name': 'Guest', 'song_unlock': unlock_b64, 'room_code': host_data['room_code']},
        }).handle()['data']
        room = Store.link_play_data[host_data['token']]['room']
        room.state = 2
        room.players[0].online = 1
        room.players[1].online = 1
        host_id = room.host_id
        guest_id = guest_data['player_id']
        host_tok = host_data['token']
        guest_tok = guest_data['token']

        pkt01 = b'\x06\x16\x01\x0e' + b(guest_tok, 8) + b(0, 4) + b'\x00' * 8 + b(guest_id, 8)
        CommandParser(room, 1).get_commands(pkt01)
        self.assertEqual(room.host_id, host_id)

        pkt02_guest = b'\x06\x16\x02\x0e' + b(guest_tok, 8) + b(0, 4) + b'\xaa' * 8 + b(123, 2)
        cmds = CommandParser(room, 1).get_commands(pkt02_guest)
        cmd0d = [c for c in cmds if c[2] == 0x0d]
        self.assertEqual(len(cmd0d), 1)
        self.assertEqual(cmd0d[0][24], 3)
        self.assertEqual(room.state, 2)

        pkt06_guest = b'\x06\x16\x06\x0e' + b(guest_tok, 8) + b(0, 4) + b'\xbb' * 8
        CommandParser(room, 1).get_commands(pkt06_guest)
        self.assertEqual(room.state, 2)

        pkt22_guest = b'\x06\x16\x22\x0e' + b(guest_tok, 8) + b(0, 4) + b'\xcc' * 8 + bytes([2, 0, 1])
        cmds = CommandParser(room, 1).get_commands(pkt22_guest)
        cmd0d = [c for c in cmds if c[2] == 0x0d]
        self.assertEqual(len(cmd0d), 1)
        self.assertEqual(cmd0d[0][24], 3)
        self.assertEqual(room.round_mode, 1)

        pkt22_bad = b'\x06\x16\x22\x0e' + b(host_tok, 8) + b(0, 4) + b'\xcc' * 8 + bytes([9, 0, 0])
        cmds = CommandParser(room, 0).get_commands(pkt22_bad)
        cmd0d = [c for c in cmds if c[2] == 0x0d]
        self.assertEqual(cmd0d[0][24], 5)

        pkt22_host = b'\x06\x16\x22\x0e' + b(host_tok, 8) + b(0, 4) + b'\xcc' * 8 + bytes([2, 0, 1])
        cmds = CommandParser(room, 0).get_commands(pkt22_host)
        cmd0d = [c for c in cmds if c[2] == 0x0d]
        self.assertEqual(cmd0d[0][24], 1)
        self.assertEqual(room.round_mode, 2)
        self.assertEqual(room.timed_mode, 1)

        pkt02_host = b'\x06\x16\x02\x0e' + b(host_tok, 8) + b(0, 4) + b'\xaa' * 8 + b(123, 2)
        cmds = CommandParser(room, 0).get_commands(pkt02_host)
        cmd0d = [c for c in cmds if c[2] == 0x0d]
        self.assertEqual(cmd0d[0][24], 0)
        self.assertEqual(room.state, 3)
        self.assertEqual(room.song_idx, 123)

        pkt06_host = b'\x06\x16\x06\x0e' + b(host_tok, 8) + b(0, 4) + b'\xbb' * 8
        CommandParser(room, 0).get_commands(pkt06_host)
        self.assertEqual(room.state, 1)

    def test_command_09_seq0_cannot_abort_active_match(self) -> None:
        unlock_b64 = b64encode(b'\xff' * 1024).decode('utf-8')
        host_data = TCPRouter({
            'endpoint': 'create_room',
            'data': {'name': 'Host', 'song_unlock': unlock_b64},
        }).handle()['data']
        room = Store.link_play_data[host_data['token']]['room']

        pkt_init = b'\x06\x16\x09\x0e' + b(host_data['token'], 8) + b(0, 4) + b'\x01' * 8
        CommandParser(room, 0).get_commands(pkt_init)
        self.assertEqual(room.state, 1)

        room.state = 7
        cmds = CommandParser(room, 0).get_commands(pkt_init)
        self.assertEqual(room.state, 7)
        self.assertTrue(any(c[2] == 0x15 for c in cmds))

    def test_malformed_and_truncated_packets_never_crash(self) -> None:
        unlock_b64 = b64encode(b'\xff' * 1024).decode('utf-8')
        host_data = TCPRouter({
            'endpoint': 'create_room',
            'data': {'name': 'Host', 'song_unlock': unlock_b64},
        }).handle()['data']
        room = Store.link_play_data[host_data['token']]['room']
        host_tok = host_data['token']

        for opcode in list(CommandParser.route.keys()) + [0x99]:
            self.assertEqual(CommandParser(room, 0).get_commands(b'\x06\x16' + bytes([opcode])), [])
            self.assertEqual(CommandParser(room, 0).get_commands(b'\x00\x00' + bytes([opcode, 0x0e]) + b(host_tok, 8) + b(0, 4)), [])
            self.assertEqual(CommandParser(room, 0).get_commands(b'\x06\x16' + bytes([opcode, 0x0e]) + b(room.room_id, 8) + b(0, 4)), [])
            if opcode != 0x0a:
                pkt = b'\x06\x16' + bytes([opcode, 0x0e]) + b(host_tok, 8) + b(1, 4)
                cmds = CommandParser(room, 0).get_commands(pkt)
                self.assertIsInstance(cmds, list)

    def test_bounded_command_queue_and_per_packet_cap(self) -> None:
        room = Room()
        room.room_id = 12345
        sender = CommandSender(room)
        for _ in range(180):
            room.append_command(sender.command_12(0))

        self.assertEqual(len(room.command_queue), LPConfig.MAX_COMMAND_QUEUE)
        self.assertEqual(room.command_queue_length, 180)
        self.assertEqual(room.command_queue_offset, 180 - LPConfig.MAX_COMMAND_QUEUE)

        batch = room.get_commands_since(0, 0)
        self.assertEqual(len(batch), LPConfig.MAX_COMMANDS_PER_PACKET)
        self.assertLessEqual(len(batch), 16)

    def test_memory_clean_evicts_expired_rooms_and_players_in_microseconds(self) -> None:
        unlock_b64 = b64encode(b'\xff' * 1024).decode('utf-8')
        d1 = TCPRouter({
            'endpoint': 'create_room',
            'data': {'name': 'OldHost', 'song_unlock': unlock_b64},
        }).handle()['data']
        d2 = TCPRouter({
            'endpoint': 'create_room',
            'data': {'name': 'FreshHost', 'song_unlock': unlock_b64},
        }).handle()['data']

        now_us = round(time.time() * 1000000)
        old_room = Store.link_play_data[d1['token']]['room']
        old_room.timestamp = now_us - (LPConfig.TIME_LIMIT * 1000 + 5000)
        old_room.players[0].last_timestamp = old_room.timestamp

        memory_clean(now_us)
        self.assertNotIn(d1['room_id'], Store.room_id_dict)
        self.assertNotIn(d1['token'], Store.link_play_data)
        self.assertIn(d2['room_id'], Store.room_id_dict)
        self.assertIn(d2['token'], Store.link_play_data)

    def test_max_rooms_cap(self) -> None:
        LPConfig.MAX_ROOMS = 2
        unlock_b64 = b64encode(b'\xff' * 1024).decode('utf-8')
        for i in range(2):
            res = TCPRouter({
                'endpoint': 'create_room',
                'data': {'name': f'P{i}', 'song_unlock': unlock_b64},
            }).handle()
            self.assertEqual(res['code'], 0)
        res3 = TCPRouter({
            'endpoint': 'create_room',
            'data': {'name': 'P3', 'song_unlock': unlock_b64},
        }).handle()
        self.assertEqual(res3['code'], 1205)

    def test_live_loopback_tcp_and_udp_end_to_end_and_silent_drops(self) -> None:
        udp_srv = HardenedUDPServer(('127.0.0.1', 0), UDP_handler)
        tcp_srv = HardenedTCPServer(('127.0.0.1', 0), TCP_handler)
        udp_port = udp_srv.server_address[1]
        tcp_port = tcp_srv.server_address[1]

        t_udp = threading.Thread(target=udp_srv.serve_forever, daemon=True)
        t_tcp = threading.Thread(target=tcp_srv.serve_forever, daemon=True)
        t_udp.start()
        t_tcp.start()
        try:
            bad_auth = _tcp_call('127.0.0.1', tcp_port, 'x' * 64, LPConfig.TCP_SECRET_KEY, {
                'endpoint': 'get_rooms', 'data': {},
            })
            self.assertTrue(bad_auth.startswith(b'No authe'))

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(2.0)
                s.connect(('127.0.0.1', tcp_port))
                s.sendall(LPConfig.AUTHENTICATION.encode('utf-8') + (LPConfig.TCP_MAX_LENGTH + 1).to_bytes(8, 'little'))
                reply = s.recv(64)
                self.assertIn(b'Body too long', reply)

            unlock_raw = _make_unlock_with_bit(825)
            raw_resp = _tcp_call('127.0.0.1', tcp_port, LPConfig.AUTHENTICATION, LPConfig.TCP_SECRET_KEY, {
                'endpoint': 'create_room',
                'data': {'name': 'E2EHost', 'song_unlock': b64encode(unlock_raw).decode('utf-8')},
            }, chunk_size=19)
            resp = json.loads(raw_resp.decode('utf-8'))
            self.assertEqual(resp['code'], 0)
            info = resp['data']
            token_int = info['token']
            room_id = info['room_id']
            key = b64decode(info['key'])
            token_bytes = b(token_int, 8)

            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as usock:
                usock.settimeout(0.25)

                usock.sendto(os.urandom(64), ('127.0.0.1', udp_port))
                with self.assertRaises(socket.timeout):
                    usock.recvfrom(2048)

                usock.sendto(token_bytes + os.urandom(12) + os.urandom(16) + os.urandom(32), ('127.0.0.1', udp_port))
                with self.assertRaises(socket.timeout):
                    usock.recvfrom(2048)

                usock.settimeout(2.0)
                self.assertNotEqual(token_int, room_id)
                init_plain = b'\x06\x16\x09\x0e' + token_bytes + b(0, 4) + b'\x12' * 8 + b'\x00' * 14
                iv, ct, tag = lp_encrypt(key, init_plain, b'')
                usock.sendto(token_bytes + iv + tag + ct, ('127.0.0.1', udp_port))
                pkt, _ = usock.recvfrom(4096)
                self.assertEqual(pkt[:8], token_bytes)
                plain_reply = lp_decrypt(key, b'', pkt[8:20], pkt[36:], pkt[20:36])
                self.assertEqual(plain_reply[0:2], b'\x06\x16')
                self.assertEqual(plain_reply[2], 0x15)
                self.assertEqual(plain_reply[3], 0x0E)
                self.assertEqual(bi(plain_reply[4:12]), room_id)
                self.assertEqual(plain_reply[208:208 + 1024], unlock_raw)

                new_unlock = _make_unlock_with_bit(6001)
                upd_plain = b'\x06\x16\x07\x0e' + token_bytes + b(1, 4) + b'\x34' * 8 + new_unlock
                iv, ct, tag = lp_encrypt(key, upd_plain, b'')
                usock.sendto(token_bytes + iv + tag + ct, ('127.0.0.1', udp_port))
                pkt2, _ = usock.recvfrom(4096)
                plain_14 = lp_decrypt(key, b'', pkt2[8:20], pkt2[36:], pkt2[20:36])
                self.assertEqual(plain_14[2], 0x14)
                self.assertEqual(plain_14[3], 0x0E)
                self.assertEqual(bi(plain_14[4:12]), room_id)
                self.assertEqual(plain_14[24:24 + 1024], new_unlock)

                exit_plain = b'\x06\x16\x0a\x0e' + token_bytes + b(2, 4)
                iv, ct, tag = lp_encrypt(key, exit_plain, b'')
                usock.sendto(token_bytes + iv + tag + ct, ('127.0.0.1', udp_port))
                pkt3, _ = usock.recvfrom(4096)
                plain_12 = lp_decrypt(key, b'', pkt3[8:20], pkt3[36:], pkt3[20:36])
                self.assertEqual(plain_12[2], 0x12)
                self.assertEqual(bi(plain_12[4:12]), room_id)

            rooms_raw = _tcp_call('127.0.0.1', tcp_port, LPConfig.AUTHENTICATION, LPConfig.TCP_SECRET_KEY, {
                'endpoint': 'get_rooms', 'data': {},
            })
            rooms_resp = json.loads(rooms_raw.decode('utf-8'))
            self.assertEqual(rooms_resp['code'], 0)
            self.assertEqual(rooms_resp['data']['amount'], 0)
        finally:
            udp_srv.shutdown()
            tcp_srv.shutdown()
            udp_srv.server_close()
            tcp_srv.server_close()

    def test_matchstore_memory_clean_and_ptt_scaling(self) -> None:
        with self.assertRaises(ArcError):
            get_song_unlock('not-a-dict')
        with self.assertRaises(ArcError):
            get_song_unlock({'-1': [1, 1, 1, 1, 1]})
        with self.assertRaises(ArcError):
            get_song_unlock({'0': [1, 1]})
        valid = get_song_unlock({'165': [True, False, False, False, False]})
        self.assertEqual(len(valid), 1024)
        self.assertTrue(valid[(165 * 5) // 8] & (1 << ((165 * 5) % 8)))

        with MatchStore.lock:
            MatchStore.player_queue.clear()
            MatchStore.last_memory_clean_timestamp = 0
            p_old = MainPlayer(None, 1001)
            p_old.last_match_timestamp = time.time() - 120
            p_new = MainPlayer(None, 1002)
            p_new.last_match_timestamp = time.time()
            MatchStore.player_queue[1001] = p_old
            MatchStore.player_queue[1002] = p_new

        MatchStore().memory_clean()
        with MatchStore.lock:
            self.assertNotIn(1001, MatchStore.player_queue)
            self.assertIn(1002, MatchStore.player_queue)
            MatchStore.player_queue.clear()

        with self.assertRaises(ArcError) as ctx:
            MatchStore().match(999999)
        self.assertEqual(ctx.exception.error_code, 999)

        orig_73 = MainConfig.CLIENT_7_3_ENABLED
        try:
            MainConfig.CLIENT_7_3_ENABLED = True
            self.assertEqual(_wire_rating_ptt(923), 9230)
            self.assertEqual(_wire_rating_ptt(9999), 65535)
            self.assertEqual(_match_rating_ptt_from_wire(9230), 923)
            MainConfig.CLIENT_7_3_ENABLED = False
            self.assertEqual(_wire_rating_ptt(923), 923)
            self.assertEqual(_match_rating_ptt_from_wire(923), 923)
        finally:
            MainConfig.CLIENT_7_3_ENABLED = orig_73

    def test_validate_runtime_config_linkplay_policy(self) -> None:
        saved = {k: getattr(MainConfig, k) for k in dir(MainConfig) if k.isupper()}
        try:
            MainConfig.USERNAME = 'admin'
            MainConfig.PASSWORD = 'strong-pass'
            MainConfig.SECRET_KEY = 'secret-key'
            MainConfig.HOST = '127.0.0.1'
            MainConfig.ALLOW_APPVERSION = ['7.3.1']
            MainConfig.CLIENT_7_3_ENABLED = True
            MainConfig.INSECURE_LOCAL_OAUTH_COMPAT_ENABLED = False
            MainConfig.ALLOW_SCORE_WITH_NO_SONG = False
            MainConfig.DOWNLOAD_FORBID_WHEN_NO_ITEM = True
            MainConfig.BUNDLE_REGISTRY_PATH = ''
            MainConfig.FRESH_INSTALL_APP_BUNDLE_OVERRIDES = {'7.3.1': '7.3.1.4'}
            MainConfig.BUNDLE_MANIFEST_7_3_SHA256 = 'a' * 64
            MainConfig.SONGLIST_7_3_SHA256 = 'b' * 64
            MainConfig.SONG_METADATA_7_3_SHA256 = 'c' * 64
            MainConfig.DYNAMIC_PACKS_ENABLED = True
            MainConfig.DYNAMIC_PACKS_7_3_NATIVE_ACCEPTED = True
            MainConfig.DOWNLOAD_LINK_PREFIX_7_3_1 = 'https://cdn.example.invalid/download/'
            MainConfig.BUNDLE_DOWNLOAD_LINK_PREFIX_APP_OVERRIDES = {}

            MainConfig.SET_LINKPLAY_SERVER_AS_SUB_PROCESS = False
            MainConfig.LINKPLAY_HOST = '127.0.0.1'
            MainConfig.LINKPLAY_DISPLAY_HOST = '203.0.113.10'
            MainConfig.LINKPLAY_UDP_PORT = 43910
            MainConfig.LINKPLAY_TCP_PORT = 10901
            MainConfig.LINKPLAY_AUTHENTICATION = 'x' * 64
            MainConfig.LINKPLAY_TCP_SECRET_KEY = 'y' * 64
            server_main.validate_runtime_config()

            MainConfig.SET_LINKPLAY_SERVER_AS_SUB_PROCESS = True
            with self.assertRaises(RuntimeError):
                server_main.validate_runtime_config()
            MainConfig.SET_LINKPLAY_SERVER_AS_SUB_PROCESS = False

            MainConfig.LINKPLAY_HOST = '0.0.0.0'
            with self.assertRaises(RuntimeError):
                server_main.validate_runtime_config()
            MainConfig.LINKPLAY_HOST = '127.0.0.1'

            MainConfig.LINKPLAY_AUTHENTICATION = 'short'
            with self.assertRaises(RuntimeError):
                server_main.validate_runtime_config()
            MainConfig.LINKPLAY_AUTHENTICATION = 'x' * 64

            MainConfig.LINKPLAY_DISPLAY_HOST = ''
            with self.assertRaises(RuntimeError):
                server_main.validate_runtime_config()
        finally:
            for k, v in saved.items():
                setattr(MainConfig, k, v)

    def test_stale_token_rejected_ghost_evicted_and_admin_close_kick(self) -> None:
        unlock_b64 = b64encode(b'\xff' * 1024).decode('utf-8')
        host = TCPRouter({
            'endpoint': 'create_room',
            'data': {'name': 'HostA', 'song_unlock': unlock_b64},
        }).handle()['data']
        guest = TCPRouter({
            'endpoint': 'join_room',
            'data': {'room_code': host['room_code'], 'name': 'GuestA', 'song_unlock': unlock_b64},
        }).handle()['data']
        room = Store.room_code_dict[host['room_code']]

        # Admin kick guest
        kick_res = TCPRouter({
            'endpoint': 'kick_player',
            'data': {'room_code': host['room_code'], 'player_id': guest['player_id']},
        }).handle()
        self.assertEqual(kick_res['code'], 0)
        self.assertTrue(kick_res['data']['kicked'])
        self.assertNotIn(guest['token'], Store.link_play_data)

        # New guest takes slot 1; old guest token cannot update_room even if re-tested
        guest2 = TCPRouter({
            'endpoint': 'join_room',
            'data': {'room_code': host['room_code'], 'name': 'GuestB', 'song_unlock': unlock_b64},
        }).handle()['data']
        self.assertEqual(room.players[1].player_id, guest2['player_id'])

        upd_old = TCPRouter({
            'endpoint': 'update_room',
            'data': {'token': guest['token'], 'rating_ptt': 999},
        }).handle()
        self.assertEqual(upd_old['code'], 108)

        # Ghost TCP-only player (last_timestamp == 0) is evicted after PLAYER_TIMEOUT
        room.timestamp = round(time.time() * 1000000) - 2000000
        room.players[1].join_timestamp = round(time.time() * 1000000) - (LPConfig.PLAYER_TIMEOUT + 5000)
        self.assertEqual(room.player_num, 1)
        self.assertEqual(room.players[1].player_id, 0)

        # Admin close_room clears room and remaining tokens
        close_res = TCPRouter({
            'endpoint': 'close_room',
            'data': {'room_code': host['room_code']},
        }).handle()
        self.assertEqual(close_res['code'], 0)
        self.assertNotIn(host['room_code'], Store.room_code_dict)
        self.assertNotIn(host['token'], Store.link_play_data)


if __name__ == '__main__':
    unittest.main()
