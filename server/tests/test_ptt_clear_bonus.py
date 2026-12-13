from pathlib import Path
import sqlite3
import unittest
from unittest.mock import Mock, patch
from contextlib import nullcontext

from core.config_manager import Config
from core.score import Score, UserPlay, rating_ptt_for_app_version
from core.operation import RefreshAllScoreRating
from core.ptt_v7 import stored_potential, ensure_pass_scores


class ClearBonusTests(unittest.TestCase):
    def test_existing_scores(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        c = db.cursor()
        c.execute('create table best_score(user_id, song_id, difficulty, score, clear_type)')
        c.executemany('insert into best_score values(1, ?, ?, 9800000, ?)', [('example',0,0),('example',1,4)])
        ensure_pass_scores(c)
        ensure_pass_scores(c)
        self.assertEqual(c.execute('select difficulty,score from best_pass_score').fetchall(), [(1,9800000)])

    def test_bounds(self):
        for score, base in [(0,0),(9500000,10),(9799999,11-1/300000),
                            (9800000,11),(9950000,11.75),(10000000,12),(10001000,12)]:
            for clear in range(6):
                self.assertAlmostEqual(Score.calculate_rating(10, score, clear),
                                       base + (0.2 if clear and score else 0))
        self.assertEqual(Score.calculate_rating(-1,10000000,3),-1)
        self.assertAlmostEqual(Score.calculate_rating(1,9170000,4),.1)
        with patch.object(Config,'CLIENT_7_3_ENABLED',True), patch.object(Config,'ALLOW_APPVERSION',['7.3.1']):
            self.assertEqual(rating_ptt_for_app_version(stored_potential(13.448333),'7.3.1'),13448)

    def test_upload_refresh_delete(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        c=db.cursor()
        c.executescript((Path(__file__).resolve().parents[1] / 'database/init/tables.sql').read_text(encoding='utf8'))
        c.execute("insert into chart values('test','Test',88,-1,-1,-1,-1)")
        c.execute('insert into user(user_id,rating_ptt) values(1,0)')
        ensure_pass_scores(c)
        user=Mock(user_id=1)
        for order in [[(9800000,1),(9810000,0)],[(9810000,0),(9800000,1)]]:
            for score,clear in order:
                play=UserPlay(c,user)
                play.song.set_chart('test',0)
                play.set_score(score,990,1000,0,0,100,0,1,clear)
                play.course_play_state=-1
                with patch.object(play,'get_play_state'), patch.object(play,'record_score'), patch('core.score.BGTask'):
                    play.upload_score()
            for refresh in [False,True]:
                if refresh:
                    with patch('core.operation.Connect',return_value=nullcontext(c)):
                        RefreshAllScoreRating().run()
                self.assertEqual(c.execute('select score,clear_type,rating from best_score').fetchone(),(9810000,0,10.0))
                self.assertEqual(c.execute('select rating_ptt from user').fetchone(),(33.3,))
            c.execute('delete from best_score')
            self.assertFalse(c.execute('select * from best_pass_score').fetchall())
