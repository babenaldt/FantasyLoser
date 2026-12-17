import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from generate_bracket import build_dynasty_rosters


def test_build_dynasty_rosters_names_injuries_and_starters():
    owners = {4: "SeanRabenaldt"}
    rosters = [{"roster_id": 4, "players": ["4984", "7569", "999"], "starters": ["4984"]}]
    lookup = {
        "4984": {"full_name": "Josh Allen", "position": "QB", "team": "BUF", "espn_id": 3918298},
        "7569": {"first_name": "Nico", "last_name": "Collins", "position": "WR", "team": "HOU",
                 "injury_status": "Questionable", "injury_body_part": "Ankle"},
    }
    data = build_dynasty_rosters(owners, rosters, lookup)
    team = data["teams"][0]
    assert team["name"] == "SeanRabenaldt"
    allen, collins, unknown = team["players"]
    assert allen == {"id": "4984", "name": "Josh Allen", "pos": "QB", "team": "BUF", "espn_id": "3918298",
                     "injury": None, "body_part": None, "starter": True}
    assert collins["name"] == "Nico Collins" and collins["injury"] == "Questionable" and not collins["starter"]
    assert unknown["name"] == "999" and unknown["espn_id"] is None
