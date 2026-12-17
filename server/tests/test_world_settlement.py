from types import SimpleNamespace
import unittest

from core.world import BeyondWorldPlay, BreachedWorldPlay, WorldPlay


class WorldSettlementTest(unittest.TestCase):
    def test_normal_map_computes_linkplay_boost(self):
        current_map = SimpleNamespace(is_linkplay_allowed=False)
        play = WorldPlay(user=SimpleNamespace(current_map=current_map),
                         user_play=SimpleNamespace(room_total_score=18000000, room_total_players=2))
        self.assertEqual(play.linkplay_boost, 1.0)
        current_map.is_linkplay_allowed = True
        self.assertAlmostEqual(play.linkplay_boost, 1.09)

    def test_beyond_maps_have_no_linkplay_bonus(self):
        for kind in (BeyondWorldPlay, BreachedWorldPlay):
            play = kind()
            self.assertIsNone(play.linkplay_boost)
            self.assertIsNone(play.progress_before_linkplay_boost)

    def test_sealed_partner_above_level_20(self):
        character = SimpleNamespace(character_id=102, level=SimpleNamespace(level=30, max_level=30, exp=25000),
                                    select_character_info=lambda: None)
        user = SimpleNamespace(character=character, is_skill_sealed=True)
        play = WorldPlay(user=user, user_play=SimpleNamespace(prog_boost_multiply=0, clear_play_state=lambda: None))
        play.before_update()
        self.assertEqual(play.partner_adjusted_prog, 50)
