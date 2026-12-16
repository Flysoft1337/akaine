"""Cloud story state must never come back shorter than the client's own.

The 7.3.1 client replaces its local story/异象 progress with whatever GET /me/save
returns. apply_full_unlock() used to only flip `c`/`r` on rows that already existed in
the database, so a player without a user_save row got ~18 projected rows instead of the
full 200 - silently wiping anomaly progression ("cleared it but nothing unlocked").
"""

import sys
import unittest
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from core.constant import Constant  # noqa: E402
from core.save import SaveData  # noqa: E402


class StoryMatrixTests(unittest.TestCase):
    def setUp(self) -> None:
        self.expected = {
            (ma, mi)
            for ma, count in Constant.STORY_MATRIX
            for mi in range(1, count + 1)
        }

    def test_matrix_is_the_observed_complete_set(self):
        self.assertEqual(len(self.expected), 200, "7.3.1 complete saves hold exactly 200 rows")
        self.assertEqual(len(Constant.STORY_MATRIX), 30)
        for _ma, count in Constant.STORY_MATRIX:
            self.assertGreater(count, 0)
        keys = [ma for ma, _ in Constant.STORY_MATRIX]
        self.assertEqual(len(keys), len(set(keys)), "duplicate ma entry")

    def test_full_unlock_materialises_every_row_for_an_empty_save(self):
        save = SaveData()
        self.assertEqual(save.story_data, [])

        save.apply_full_unlock()

        got = {(row["ma"], row["mi"]) for row in save.story_data}
        self.assertEqual(got, self.expected)
        self.assertEqual(len(save.story_data), 200)
        self.assertTrue(all(row["c"] is True and row["r"] is True for row in save.story_data))

    def test_full_unlock_keeps_foreign_rows_and_does_not_duplicate(self):
        save = SaveData()
        save.story_data = [
            {"ma": 1, "mi": 1, "c": False, "r": False},
            {"ma": 999, "mi": 1, "c": False, "r": False},   # unknown to the matrix
        ]

        save.apply_full_unlock()

        pairs = [(row["ma"], row["mi"]) for row in save.story_data]
        self.assertEqual(len(pairs), len(set(pairs)), "duplicate (ma, mi) emitted")
        self.assertIn((999, 1), pairs)
        self.assertEqual({p for p in pairs if p != (999, 1)}, self.expected)
        self.assertTrue(all(row["c"] is True for row in save.story_data))

    def test_apply_full_unlock_still_covers_unlocklist_and_finalestate(self):
        save = SaveData()
        save.unlocklist_data = [{"unlock_key": "some|0|104", "complete": 1}]

        save.apply_full_unlock()

        self.assertEqual(save.unlocklist_data[0]["complete"], 999)
        self.assertTrue(save.finalestate_data)
        self.assertTrue(save.installid_data)

    def test_ensure_story_matrix_fills_shape_without_inventing_unlocks(self):
        """The download path calls this regardless of Config.SAVE_FULL_UNLOCK, so a
        never-synced account never receives a short story list (which the client would
        adopt and lose local anomaly progress), while an account that HAS uploaded only
        gets its untouched rows added as not-completed."""
        synced = SaveData()
        synced.has_cloud_row = True
        synced.story_data = [{"ma": 1, "mi": 1, "c": True, "r": True}]
        synced.ensure_story_matrix(complete=not synced.has_cloud_row)

        pairs = {(row["ma"], row["mi"]) for row in synced.story_data}
        self.assertEqual(pairs, self.expected)
        self.assertEqual(len(synced.story_data), 200)
        self.assertTrue(all(row["c"] is False for row in synced.story_data
                            if (row["ma"], row["mi"]) != (1, 1)))
        self.assertTrue(next(r for r in synced.story_data
                             if (r["ma"], r["mi"]) == (1, 1))["c"])

        fresh = SaveData()
        fresh.has_cloud_row = False
        fresh.ensure_story_matrix(complete=not fresh.has_cloud_row)
        self.assertEqual({(r["ma"], r["mi"]) for r in fresh.story_data}, self.expected)
        self.assertTrue(all(r["c"] is True for r in fresh.story_data))

    def test_ensure_story_matrix_is_idempotent(self):
        save = SaveData()
        save.has_cloud_row = True
        save.ensure_story_matrix()
        first = [dict(r) for r in save.story_data]
        save.ensure_story_matrix()
        save.ensure_story_matrix()
        self.assertEqual(save.story_data, first)
        self.assertEqual(len(save.story_data), 200)


if __name__ == "__main__":
    unittest.main()
