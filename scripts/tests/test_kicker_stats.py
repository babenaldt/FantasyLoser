import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import pandas as pd

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import generate_kicker_stats as gks  # noqa: E402


def _row(pid, team, week, fg):
    row = {
        'player_id': pid, 'player_display_name': pid, 'position': 'K', 'team': team,
        'season_type': 'REG', 'week': week, 'opponent_team': 'BUF',
        'fg_made_40_49': fg, 'fg_att': fg, 'fg_missed': 0,
        'pat_made': 1, 'pat_att': 1, 'pat_missed': 0,
    }
    for col in ('fg_made_0_19', 'fg_made_20_29', 'fg_made_30_39', 'fg_made_50_59', 'fg_made_60_'):
        row[col] = 0
    return row


class KickerStatsTests(unittest.TestCase):
    def test_kickers_only_get_their_own_kicks(self):
        stats = pd.DataFrame([_row('a', 'NO', 1, 2), _row('b', 'MIA', 1, 3), _row('a', 'MIA', 2, 1)])
        rosters = pd.DataFrame([
            {'gsis_id': pid, 'birth_date': '1995-01-01', 'team': 'MIA', 'position': 'K'}
            for pid in ('a', 'b', 'practice-squad')
        ])
        frame = lambda df: mock.Mock(to_pandas=mock.Mock(return_value=df))  # noqa: E731
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as temp_dir:
            os.makedirs(os.path.join(temp_dir, 'website/public/data'))
            os.chdir(temp_dir)
            try:
                with mock.patch.object(gks.nfl, 'load_player_stats', return_value=frame(stats)), \
                        mock.patch.object(gks.nfl, 'load_rosters', return_value=frame(rosters)):
                    gks.generate_kicker_stats()
                with open('website/public/data/kicker_stats.json', encoding='utf-8') as handle:
                    players = {p['player_id']: p for p in json.load(handle)['players']}
            finally:
                os.chdir(cwd)
        self.assertEqual(set(players), {'a', 'b'})
        self.assertEqual(players['a']['aggregate_stats']['total_fg_made'], 3)
        self.assertEqual(players['a']['team'], 'MIA')
        self.assertEqual(players['b']['games_played'], 1)


if __name__ == '__main__':
    unittest.main()
