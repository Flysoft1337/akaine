"""Regression guards for the audit fixes: shared timestamp normalization, canonical
PTT conversion on the admin edit path, and descriptive cloud-save parse errors.
"""
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

import web.cloud_scores as cloud_scores
from core.init import DatabaseInit
from core.ptt_v7 import stored_potential
from core.util import normalize_time_played
from tools.create_user_cli import create_account
from web import admin_ops


class NormalizeTimePlayedTests(unittest.TestCase):
    def test_seconds_pass_through(self):
        for value in (1797327045, 1700000000, 0):
            self.assertEqual(normalize_time_played(value), value)

    def test_milliseconds_become_seconds(self):
        self.assertEqual(normalize_time_played(1797327045000), 1797327045)
        # boundary used to differ between callers (1e11 vs 1e12); now one rule
        self.assertEqual(normalize_time_played(500_000_000_000), 500_000_000)

    def test_over_divided_values_are_restored(self):
        self.assertEqual(normalize_time_played(1_797_204), 1_797_204_000)

    def test_unparseable_input_is_zero(self):
        for value in (None, "", "abc", {}):
            self.assertEqual(normalize_time_played(value), 0)


class CloudSaveErrorMessagesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "g.db"
        DatabaseInit(str(self.db), str(SERVER_ROOT / "database" / "init")).init()
        self.uid = create_account(self.db, "CloudMsg", "test-only-pw")["user_id"]
        self.conn = sqlite3.connect(self.db)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)

    def _save(self, scores, lamps, cleared):
        self.conn.execute("DELETE FROM user_save WHERE user_id=?", (self.uid,))
        self.conn.execute(
            "INSERT INTO user_save VALUES (?,?,?,?,?,?,?,?,?,?)",
            (self.uid, scores, lamps, cleared, '{"":[]}', '{"val":""}', '{"val":""}',
             '{"":[]}', int(time.time() * 1000), None),
        )
        self.conn.commit()

    def test_malformed_section_names_the_column(self):
        self._save('{"unexpected": []}', '{"":[]}', '{"":[]}')
        with self.assertRaises(ValueError) as ctx:
            cloud_scores.prepare(self.conn, self.uid)
        self.assertIn("scores_data", str(ctx.exception))

    def test_duplicate_chart_names_the_column(self):
        dup = '{"": [{"song_id": "a", "difficulty": 2}, {"song_id": "a", "difficulty": 2}]}'
        self._save(dup, '{"":[]}', '{"":[]}')
        with self.assertRaises(ValueError) as ctx:
            cloud_scores.prepare(self.conn, self.uid)
        self.assertIn("scores_data", str(ctx.exception))
        self.assertIn("重复谱面", str(ctx.exception))

    def test_bad_grade_row_names_clearedsongs(self):
        self._save('{"":[]}', '{"":[]}', '{"": [{"song_id": 5, "difficulty": 2}]}')
        with self.assertRaises(ValueError) as ctx:
            cloud_scores.prepare(self.conn, self.uid)
        self.assertIn("clearedsongs_data", str(ctx.exception))


class AdminPotentialConversionTests(unittest.TestCase):
    """The admin edit path must use the canonical stored_potential(), not a local
    round(), which disagreed by 0.1 for inputs such as 12.6549."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "g.db"
        DatabaseInit(str(self.db), str(SERVER_ROOT / "database" / "init")).init()
        self.uid = create_account(self.db, "PttConv", "test-only-pw")["user_id"]
        self.conn = sqlite3.connect(self.db)
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)

    def test_update_player_profile_matches_stored_potential(self):
        for typed in ("12.6549", "11.1149", "12.65", "0.916"):
            admin_ops.update_player_profile(self.conn, self.uid, {"rating_ptt": typed})
            self.conn.commit()
            stored = self.conn.execute(
                "SELECT rating_ptt FROM user WHERE user_id=?", (self.uid,)
            ).fetchone()[0]
            self.assertEqual(stored, stored_potential(float(typed)), f"typed {typed}")


if __name__ == "__main__":
    unittest.main()
