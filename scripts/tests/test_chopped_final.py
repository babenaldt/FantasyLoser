import os
import sys
import unittest
from unittest import mock

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import generate_bracket  # noqa: E402


class FakeAPI:
    rostered = ()

    def __init__(self, league_id):
        pass

    def get_league(self):
        return {'settings': {'waiver_budget': 150}}

    def get_users(self):
        return [{'user_id': str(i), 'display_name': f'team{i}'} for i in (1, 2, 3, 4)]

    def get_rosters(self):
        return [
            {'roster_id': i, 'owner_id': str(i), 'players': ['9'] if i in self.rostered else None}
            for i in (1, 2, 3, 4)
        ]

    def get_matchups(self, week):
        # Team 4 went out before Week 14. Sleeper undercounts team 1.
        points = {14: {1: 50, 2: 120, 3: 110, 4: 0}, 15: {1: 200, 2: 180, 3: 0, 4: 0}}[week]
        return [{'roster_id': rid, 'points': pts} for rid, pts in points.items()]


class ChoppedFinalTests(unittest.TestCase):
    def final(self, rostered, week, completed):
        verified = {14: {'1': {'points': 190}, '2': {'points': 120}, '3': {'points': 110}}}
        with mock.patch.object(FakeAPI, 'rostered', rostered), \
                mock.patch.object(generate_bracket, 'SleeperAPI', FakeAPI), \
                mock.patch.object(generate_bracket, 'load_verified_weeks', return_value=verified if completed >= 14 else {}), \
                mock.patch.object(generate_bracket, 'get_current_nfl_week', return_value=week), \
                mock.patch.object(generate_bracket, 'get_last_completed_nfl_week', return_value=completed):
            return generate_bracket.generate_chopped_final()

    def test_finalists_do_not_depend_on_rosters(self):
        for rostered in ((1, 2, 3), (1, 2), (1,), ()):
            final = self.final(rostered, 16, 15)
            self.assertEqual([t['name'] for t in final['teams']], ['team1', 'team2'])
            self.assertEqual([t['week14_score'] for t in final['teams']], [190, 120])
            self.assertEqual([t['score'] for t in final['teams']], [200, 180])
            self.assertFalse(final['pending'])

    def test_week_14_in_progress_is_pending(self):
        final = self.final((1, 2, 3), 14, 13)
        self.assertTrue(final['pending'])
        self.assertEqual(len(final['teams']), 3)

    def test_no_final_earlier_in_the_season(self):
        self.assertIsNone(self.final((1, 2, 3, 4), 12, 11))


if __name__ == '__main__':
    unittest.main()
