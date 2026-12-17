import sqlite3
import unittest
from unittest.mock import patch
from core.config_manager import Config
from core.content_grants import expected_content
from core.progression import SCHEMA, reward_clear, save_reward_settings, reward_settings


class ProgressionTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.c = self.db.cursor()
        self.c.executescript("""
            CREATE TABLE user(user_id INTEGER PRIMARY KEY,ticket INTEGER);
            INSERT INTO user VALUES (1,0),(2,0);
            CREATE TABLE item(item_id TEXT,type TEXT,is_available INTEGER);
            INSERT INTO item VALUES('a','character',1),('b','pack',1),('c','single',1);
        """)
        self.c.execute(SCHEMA)

    def test_same_chart_and_retry(self):
        self.assertEqual(reward_clear(self.c,1,'a',2,1,'x'),150)
        self.assertIsNone(reward_clear(self.c,1,'a',2,1,'y'))
        self.assertIsNone(reward_clear(self.c,1,'a',2,30,'x'))
        self.assertEqual(reward_clear(self.c,1,'a',2,101,'x'),200)
        self.assertEqual(reward_clear(self.c,1,'a',3,210,'y'),350)
        self.assertEqual(reward_clear(self.c,2,'a',3,210,'y'),150)

    def test_settings(self):
        save_reward_settings(self.c, 25, 80)
        self.assertEqual(reward_clear(self.c, 1, "a", 2, 1), 105)
        save_reward_settings(self.c, 0, 0)
        self.assertEqual(reward_clear(self.c, 1, "b", 2, 2), 105)
        save_reward_settings(self.c, 10, 60)
        self.assertEqual(reward_clear(self.c, 1, "b", 2, 3), 115)
        for bad in [-1, 1.5, None, 100000]:
            with self.assertRaises(ValueError):
                save_reward_settings(self.c, bad, 1)
        self.assertEqual(reward_settings(self.c), (10, 60))

    @patch.object(Config, "PROGRESSION_ENABLED", True)
    def test_score_response(self):
        from pathlib import Path
        from unittest.mock import Mock
        from core.score import UserPlay
        c = self.c
        c.executescript("DROP TABLE user; DROP TABLE item;")
        c.executescript((Path(__file__).resolve().parents[1] / "database/init/tables.sql").read_text(encoding="utf8"))
        c.execute("INSERT INTO chart VALUES('test','Test',88,-1,-1,-1,-1)")
        c.execute("INSERT INTO user(user_id,rating_ptt,ticket) VALUES(1,0,300)")
        save_reward_settings(c, 25, 80)
        for ts, clear, expected in [(1, 1, (405, 105)), (1, 1, (None, None)),
                                    (90, 0, (None, None)), (200, 1, (430, 25))]:
            play = UserPlay(c, Mock(user_id=1, global_rank=1))
            play.song.set_chart("test", 0)
            play.set_score(9800000, 990, 1000, 0, 0, 100, 0, 1, clear)
            play.course_play_state = -1
            play.is_world_mode = False
            play.submission_hash = "sample"
            with patch.object(play, "get_play_state"), patch.object(play, "record_score"), patch("core.score.BGTask"), patch("core.score.time", return_value=ts):
                play.upload_score()
                result = play.to_dict()
            self.assertEqual((result.get("ticket"), result.get("memory_award")), expected)

    def test_rollback(self):
        reward_clear(self.c,1,'b',0,24)
        self.db.rollback()
        self.assertEqual(self.c.execute('select count(*) from play_memory_reward').fetchone()[0],0)
        self.assertEqual(self.c.execute('select ticket from user where user_id=1').fetchone()[0],0)

    @patch.object(Config,'PROGRESSION_ENABLED',True)
    def test_grants(self):
        self.assertEqual(expected_content(self.c), [('a','character')])
