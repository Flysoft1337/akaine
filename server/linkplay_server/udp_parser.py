from __future__ import annotations

import logging

try:
    from .config import Config
except ModuleNotFoundError:
    from .defaults import Config
from .store import clear_player
from .udp_class import Room, bi
from .udp_sender import CommandSender


class CommandParser:

    route = {
        0x01: 'command_01',
        0x02: 'command_02',
        0x03: 'command_03',
        0x04: 'command_04',
        0x06: 'command_06',
        0x07: 'command_07',
        0x08: 'command_08',
        0x09: 'command_09',
        0x0a: 'command_0a',
        0x0b: 'command_0b',
        0x20: 'command_20',
        0x22: 'command_22',
        0x23: 'command_23',
    }

    def __init__(self, room: Room, player_index: int = 0) -> None:
        self.room = room
        self.player_index = player_index
        self.s = CommandSender(self.room)
        self.command: bytes = b''

    def _is_host(self) -> bool:
        player = self.room.players[self.player_index]
        return player.player_id != 0 and player.player_id == self.room.host_id

    def get_commands(self, command: bytes):
        if not isinstance(command, (bytes, bytearray)) or len(command) < 16:
            return []
        if command[0:2] != CommandSender.PROTOCOL_NAME:
            return []
        player = self.room.players[self.player_index]
        if player.token != 0 and bi(command[4:12]) != player.token:
            logging.warning(
                f'UDP header token mismatch in room `{self.room.room_code}` for player `{player.name}`'
            )
            return []
        opcode = command[2]
        if opcode not in self.route:
            return []

        self.command = bytes(command)
        r = getattr(self, self.route[opcode])()

        player = self.room.players[self.player_index]
        re = self.room.get_commands_since(
            bi(self.command[12:16]),
            player.start_command_num,
        )

        if player.extra_command_queue:
            re += player.extra_command_queue[-12:]
            player.extra_command_queue = []

        if r:
            re += r

        return re

    def command_01(self):
        # Transfer host (host only)
        if len(self.command) < 32 or not self._is_host():
            return None
        player_id = bi(self.command[24:32])
        for i in self.room.players:
            if i.player_id == player_id and i.online == 1:
                self.room.host_id = player_id
                logging.info(
                    f'Player `{i.name}` becomes the host of room `{self.room.room_code}`')

        self.s.random_code = self.command[16:24]
        self.room.append_command(self.s.command_10())

    def command_02(self):
        # Host selects song (host only)
        if len(self.command) < 26:
            return None
        self.s.random_code = self.command[16:24]
        if not self._is_host():
            return [self.s.command_0d(3)]
        if self.room.round_mode == 3:
            logging.warning('Error: round_mode == 3 in command 02')
            return None
        song_idx = bi(self.command[24:26])

        flag = 5
        if self.room.state == 2:
            flag = 0
            self.room.state = 3
            self.room.song_idx = song_idx
            self.room.append_command(self.s.command_11())
            self.room.append_command(self.s.command_13())

        return [self.s.command_0d(flag)]

    def command_03(self):
        # Submit song result
        if len(self.command) < 47:
            return None
        self.s.random_code = self.command[16:24]
        player = self.room.players[self.player_index]
        player.score.score = bi(self.command[24:28])
        player.score.cleartype = self.command[28]
        player.score.difficulty = self.command[29]
        player.score.best_score_flag = self.command[30]
        player.score.shiny_perfect_count = bi(self.command[31:33])
        player.score.perfect_count = bi(self.command[33:35])
        player.score.near_count = bi(self.command[35:37])
        player.score.miss_count = bi(self.command[37:39])
        player.score.early_count = bi(self.command[39:41])
        player.score.late_count = bi(self.command[41:43])
        player.score.healthy = bi(self.command[43:47])
        player.finish_flag = 1
        player.last_timestamp -= Config.COMMAND_INTERVAL
        self.room.last_song_idx = self.room.song_idx

        self.room.append_command(self.s.command_12(self.player_index))

        if self.room.is_finish():
            self.room.make_finish()
            self.room.append_command(self.s.command_13())

    def command_04(self):
        # Kick player (host only)
        if len(self.command) < 32:
            return None
        self.s.random_code = self.command[16:24]
        player_id = bi(self.command[24:32])
        flag = 2
        if self._is_host() and player_id != self.room.host_id:
            for i in range(4):
                if self.room.players[i].player_id == player_id:
                    flag = 1
                    kicked_token = self.room.players[i].token
                    self.room.delete_player(i)
                    clear_player(kicked_token)
                    self.room.append_command(self.s.command_12(i))
                    self.room.append_command(self.s.command_14())
                    break

        return [self.s.command_0d(flag)]

    def command_06(self):
        # Return room to lobby (host only)
        if len(self.command) < 24 or not self._is_host():
            return None
        self.s.random_code = self.command[16:24]
        self.room.state = 1
        self.room.song_idx = 0xffff
        self.room.voting_clear()

        self.room.append_command(self.s.command_13())

    def command_07(self):
        # Update full 1024-byte song unlock bitmap
        unlock_end = 24 + Config.LINK_PLAY_UNLOCK_LENGTH
        if len(self.command) < unlock_end:
            return None
        self.s.random_code = self.command[16:24]
        self.room.players[self.player_index].song_unlock = self.command[24:unlock_end]
        self.room.update_song_unlock()

        self.room.append_command(self.s.command_14())

    def command_08(self):
        logging.warning('Command 08 is outdated')
        return None

    def command_09(self):
        player = self.room.players[self.player_index]

        if bi(self.command[12:16]) == 0:
            if len(self.command) < 24:
                return None
            self.s.random_code = self.command[16:24]
            was_offline = player.online == 0
            player.online = 1
            if self.room.state == 0 or (player.last_timestamp == 0 and self.room.state in (1, 2)):
                self.room.state = 1
            player.last_timestamp = self.s.timestamp
            self.room.update_song_unlock()
            player.start_command_num = self.room.command_queue_length
            self.room.append_command(self.s.command_15())
            if was_offline:
                logging.info(
                    f'UDP-Player `{player.name}` connected to room `{self.room.room_code}`'
                )
            return None

        if len(self.command) < 38:
            return None
        self.s.random_code = self.command[16:24]

        flag_0c = False

        if self.s.timestamp - player.last_timestamp >= Config.COMMAND_INTERVAL:
            flag_0c = True
            player.last_timestamp = self.s.timestamp

        flag_13, player_index_list = self.room.check_player_online(
            self.s.timestamp)
        for i in player_index_list:
            self.room.append_command(self.s.command_12(i))

        flag_11 = False
        flag_12 = False

        if player.online == 0:
            flag_12 = True
            player.online = 1

        if self.room.timed_mode and self.room.state in (1, 2) and player.player_state == 8:
            kicked_token = player.token
            self.room.delete_player(self.player_index)
            clear_player(kicked_token)
            self.room.append_command(
                self.s.command_12(self.player_index))
            self.room.append_command(self.s.command_14())
            return None

        if self.room.is_ready(1, 1) and ((self.room.player_num > 1 and not self.room.is_public) or (self.room.is_public and self.room.player_num == 4)):
            flag_13 = True
            self.room.state = 2

        if self.room.state == 1 and self.room.is_public and self.room.player_num > 1 and self.room.should_next_state:
            flag_0c = True
            flag_13 = True
            self.room.state = 2

        if self.room.state in (2, 3) and self.room.player_num < 2:
            flag_13 = True
            self.room.state = 1

        if self.room.state == 2 and self.room.should_next_state:
            flag_0c = True
            self.room.state = 3
            flag_13 = True
            if self.room.round_mode == 3:
                self.room.make_voting()
            else:
                self.room.random_song()

        if player.player_state != self.command[32]:
            flag_12 = True
            player.player_state = self.command[32]

        if player.score.difficulty != self.command[33] and player.player_state not in (5, 6, 7, 8):
            flag_12 = True
            player.score.difficulty = self.command[33]

        if player.score.cleartype != self.command[34] and player.player_state != 7 and player.player_state != 8:
            flag_12 = True
            player.score.cleartype = self.command[34]

        if player.download_percent != self.command[35]:
            flag_12 = True
            player.download_percent = self.command[35]

        if player.character_id != self.command[36]:
            flag_12 = True
            player.character_id = self.command[36]

        if player.is_uncapped != self.command[37]:
            flag_12 = True
            player.is_uncapped = self.command[37]

        if self.room.state == 3 and player.score.score != bi(self.command[24:28]):
            flag_12 = True
            player.score.score = bi(self.command[24:28])

        if self.room.is_ready(3, 4) or (self.room.state == 3 and self.room.should_next_state):
            flag_13 = True
            flag_0c = True
            self.room.state = 4

            if self.room.round_mode == 2:
                self.room.make_round()
            logging.info(f'Room `{self.room.room_code}` starts playing')

            for p in self.room.players:
                p.finish_flag = 0

        if self.room.state == 4:
            if self.room.should_next_state:
                self.room.state = 5
                flag_11 = True
                flag_13 = True

        if self.room.state == 5:
            flag_13 = True
            if self.room.is_ready(5, 6):
                self.room.state = 6
            if self.room.is_ready(5, 7):
                self.room.state = 7

        if self.room.state in (5, 6) and self.room.should_next_state:
            self.room.state = 7
            flag_13 = True

        if self.room.state in (7, 8):
            player_now_timer = bi(self.command[28:32])
            if player.score.timer < player_now_timer or player_now_timer == 0 and player.score.timer != 0:
                player.last_score.timer = player.score.timer
                player.last_score.score = player.score.score
                player.score.timer = player_now_timer
                player.score.score = bi(self.command[24:28])

            if player.score.timer != 0 or self.room.state != 8:
                for i in self.room.players:
                    i.append_extra_command(
                        self.s.command_0e(self.player_index))

            if self.room.is_ready(8, 1):
                flag_13 = True
                self.room.state = 1
                self.room.song_idx = 0xffff

            if self.room.state == 8 and self.room.should_next_state:
                flag_0c = True
                flag_13 = True
                self.room.state = 1
                self.room.song_idx = 0xffff

            if self.room.timed_mode and self.room.state in (1, 2) and player.player_state == 8:
                self.room.delete_player(self.player_index)
                self.room.append_command(
                    self.s.command_12(self.player_index))
                self.room.append_command(self.s.command_14())

            if self.room.is_finish():
                self.room.make_finish()
                flag_13 = True

        if flag_11:
            self.room.append_command(self.s.command_11())
        if flag_12:
            self.room.append_command(
                self.s.command_12(self.player_index))
        if flag_13:
            self.room.append_command(self.s.command_13())

        if flag_0c:
            return [self.s.command_0c()]

    def command_0a(self):
        # Leave room
        if len(self.command) < 16:
            return None
        self.room.delete_player(self.player_index)

        self.room.append_command(self.s.command_12(self.player_index))
        self.room.append_command(self.s.command_13())
        self.room.append_command(self.s.command_14())

    def command_0b(self):
        # Recommend song
        if len(self.command) < 18:
            return None
        song_idx = bi(self.command[16:18])
        for i in range(4):
            if self.player_index != i and self.room.players[i].online == 1:
                self.room.players[i].append_extra_command(
                    self.s.command_0f(self.player_index, song_idx))

    def command_20(self):
        # Sticker
        if len(self.command) < 18:
            return None
        sticker_id = bi(self.command[16:18])
        for i in range(4):
            if self.player_index != i and self.room.players[i].online == 1:
                self.room.players[i].append_extra_command(
                    self.s.command_21(self.player_index, sticker_id))

    def command_22(self):
        # Room settings (host only)
        if len(self.command) < 27:
            return None
        self.s.random_code = self.command[16:24]
        if not self._is_host():
            return [self.s.command_0d(3)]

        round_mode = self.command[24]
        is_public = self.command[25]
        timed_mode = self.command[26]

        if is_public not in (0, 1):
            return [self.s.command_0d(5)]
        if is_public == 0 and (round_mode not in (1, 2, 3) or timed_mode not in (0, 1)):
            return [self.s.command_0d(5)]

        self.room.is_public = is_public
        if self.room.is_public == 0:
            self.room.round_mode = round_mode
            self.room.timed_mode = timed_mode
        else:
            self.room.round_mode = 3
            self.room.timed_mode = 1
            self.room.state = 1
        self.room.append_command(self.s.command_11())
        self.room.append_command(self.s.command_13())
        return [self.s.command_0d(1)]

    def command_23(self):
        # Song vote
        if len(self.command) < 26:
            return None
        self.s.random_code = self.command[16:24]
        if self.room.player_num < 2:
            return [self.s.command_0d(6)]
        if self.room.state != 2:
            return [self.s.command_0d(5)]
        player = self.room.players[self.player_index]
        vote = bi(self.command[24:26])
        max_unlock_bits = min(0x10000, Config.LINK_PLAY_UNLOCK_LENGTH * 8)
        if vote != 0xffff and vote * 5 >= max_unlock_bits:
            return [self.s.command_0d(5)]
        player.voting = vote
        logging.info(
            f'Player `{player.name}` votes for song `{player.voting}`')
        self.room.append_command(self.s.command_12(self.player_index))

        if self.room.is_all_player_voted:
            self.room.make_voting()
            self.room.append_command(self.s.command_13())

        return [self.s.command_0d(1)]
