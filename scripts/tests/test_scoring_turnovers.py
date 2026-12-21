import os
import sys
import unittest

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from core_data import calculate_fantasy_points  # noqa: E402


class TurnoverScoringTests(unittest.TestCase):
    def test_nflverse_columns_are_subtracted(self):
        row = {'passing_yards': 250, 'passing_interceptions': 2, 'fumbles_lost_total': 1}
        self.assertAlmostEqual(calculate_fantasy_points(row), 10 - 4 - 2)

    def test_normalized_stats_are_subtracted(self):
        raw = {'passing_yards': 250, 'interceptions': 2, 'fumbles_lost': 1}
        self.assertAlmostEqual(calculate_fantasy_points(raw), 10 - 4 - 2)


if __name__ == '__main__':
    unittest.main()
