import os
import sys
import unittest

import numpy as np

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import generate_title_odds as title_odds  # noqa: E402


def _finished_league():
    """6-team league whose whole bracket is already decided (roster 1 champion)."""
    roster_ids = [1, 2, 3, 4, 5, 6]
    scores = {w: {rid: 120.0 for rid in roster_ids} for w in range(1, 18)}
    bracket = [
        {'m': 1, 'r': 1, 't1': 3, 't2': 6, 'w': 3, 'l': 6},
        {'m': 2, 'r': 1, 't1': 4, 't2': 5, 'w': 4, 'l': 5},
        {'m': 3, 'r': 2, 't1': 1, 't2': 4, 't2_from': {'w': 2}, 'w': 1, 'l': 4},
        {'m': 4, 'r': 2, 't1': 2, 't2': 3, 't2_from': {'w': 1}, 'w': 3, 'l': 2},
        {'m': 5, 'r': 3, 't1': 1, 't2': 3, 't1_from': {'w': 3},
         't2_from': {'w': 4}, 'w': 1, 'l': 3, 'p': 1},
    ]
    return {
        'playoff_week_start': 15,
        'playoff_teams': 6,
        'roster_ids': roster_ids,
        'names': {rid: f'T{rid}' for rid in roster_ids},
        'scores': scores,
        'pairings': {},
        'bracket': bracket,
    }


class TitleOddsTests(unittest.TestCase):
    def test_quarterfinal_week_does_not_know_later_rounds(self):
        league = _finished_league()
        odds = title_odds._simulate_from_bracket(
            league, 15, np.random.default_rng(1))
        # After the quarterfinals, four teams can still win; nobody is certain.
        self.assertLess(odds.max(), 0.9)
        self.assertEqual(int((odds > 0).sum()), 4)
        self.assertAlmostEqual(float(odds.sum()), 1.0, places=6)

    def test_final_week_uses_the_real_champion(self):
        league = _finished_league()
        odds = title_odds._simulate_from_bracket(
            league, 17, np.random.default_rng(1))
        self.assertEqual(float(odds[0]), 1.0)


if __name__ == '__main__':
    unittest.main()
