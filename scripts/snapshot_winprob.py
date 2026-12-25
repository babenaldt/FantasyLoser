"""Append a win-probability snapshot for this week's playoff matchups.

Runs on every CI deploy during playoff weeks (the live game-window schedule
ticks roughly every half hour, near quarter ends). Each tick records, per
matchup, the percent of starter-quarters elapsed ("game time") and the
win probability from points banked plus remaining projections prorated by
quarters left in each starter's game.

History accumulates in website/public/data/dynasty_winprob_timeseries.json;
CI restores the last deployed copy before generating so ticks survive
across runs.
"""

import json
import math
import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core_data import ASTRO_DATA_DIR, SleeperAPI, make_request
from nfl_week_helper import get_current_nfl_week

DYNASTY_LEAGUE_ID = "1312064104759844864"
CHOPPED_LEAGUE_ID = "1383538112403095552"
PLAYOFF_WEEKS = (15, 16, 17)
MINUTES_PER_QUARTER = 47.0  # ~3h10m game / 4, breaks included
PLAYER_CV = 0.62  # remaining-score std as a fraction of remaining mean
ET = ZoneInfo("America/Detroit")

# nflverse schedule abbr -> Sleeper player team abbr
TEAM_ALIASES = {"LA": "LAR", "JAC": "JAX", "WSH": "WAS", "OAK": "LV", "SD": "LAC", "STL": "LAR"}


def _kickoffs(week):
    """Sleeper team abbr -> kickoff datetime (ET) for one week."""
    try:
        import nflreadpy as nfl
    except ImportError:
        print("  nflreadpy unavailable; game-time estimates disabled")
        return {}
    kickoffs = {}
    schedules = nfl.load_schedules([2026])
    for game in schedules.iter_rows(named=True):
        if game.get("week") != week:
            continue
        gameday, gametime = game.get("gameday"), game.get("gametime")
        if not gameday or not gametime:
            continue
        kickoff = datetime.fromisoformat(f"{gameday}T{gametime}").replace(tzinfo=ET)
        for abbr in (game.get("home_team"), game.get("away_team")):
            if abbr:
                kickoffs[TEAM_ALIASES.get(abbr, abbr)] = kickoff
                kickoffs[abbr] = kickoff
    return kickoffs


def _game_kickoffs(week):
    """One kickoff datetime (ET) per game in the week."""
    try:
        import nflreadpy as nfl
    except ImportError:
        return []
    games = []
    for game in nfl.load_schedules([2026]).iter_rows(named=True):
        if game.get("week") != week or game.get("game_type") not in (None, "REG"):
            continue
        gameday, gametime = game.get("gameday"), game.get("gametime")
        if gameday and gametime:
            games.append(datetime.fromisoformat(f"{gameday}T{gametime}").replace(tzinfo=ET))
    return games


def _quarters_elapsed(kickoff, now):
    if kickoff is None:
        return 0.0
    minutes = (now - kickoff).total_seconds() / 60.0
    return min(4.0, max(0.0, minutes / MINUTES_PER_QUARTER))


def _player_teams():
    """player_id -> NFL team abbr, from the cached lookup when available."""
    lookup_path = os.path.join("output", "players_lookup.json")
    try:
        with open(lookup_path, encoding="utf-8") as handle:
            lookup = json.load(handle)
        return {pid: p.get("team") for pid, p in lookup.items()}
    except (OSError, ValueError):
        players = SleeperAPI.get_all_players() or {}
        return {str(pid): p.get("team") for pid, p in players.items()}


def _projections(week):
    rows = make_request(
        "https://api.sleeper.com/projections/nfl/2026/"
        f"{week}?season_type=regular&position[]=QB&position[]=RB"
        "&position[]=WR&position[]=TE&position[]=K&position[]=DEF"
    ) or []
    return {
        str(row.get("player_id")): (row.get("stats") or {}).get("pts_ppr") or 0.0
        for row in rows
    }


def _team_remaining(starters, projections, player_teams, kickoffs, now):
    """(remaining mean, remaining variance, quarters elapsed, starter count)."""
    mean = var = quarters = 0.0
    count = 0
    for pid in starters or []:
        if not pid or str(pid) == "0":
            continue
        count += 1
        q = _quarters_elapsed(kickoffs.get(player_teams.get(str(pid))), now)
        quarters += q
        remaining = (projections.get(str(pid), 0.0)) * (4.0 - q) / 4.0
        mean += remaining
        var += (PLAYER_CV * remaining) ** 2
    return mean, var, quarters, count


def _win_probability(banked_a, mean_a, var_a, banked_b, mean_b, var_b):
    diff = (banked_a + mean_a) - (banked_b + mean_b)
    sd = math.sqrt(var_a + var_b)
    if sd < 1e-9:
        return 1.0 if diff > 0 else 0.0 if diff < 0 else 0.5
    return 0.5 * (1 + math.erf(diff / (sd * math.sqrt(2))))


def _matchup_snapshot(label, team_a, team_b, ctx):
    """team_x: {name, starters, points}. Returns the tick entry for a matchup."""
    mean_a, var_a, q_a, n_a = _team_remaining(team_a["starters"], **ctx)
    mean_b, var_b, q_b, n_b = _team_remaining(team_b["starters"], **ctx)
    total_quarters = 4.0 * (n_a + n_b)
    game_time_pct = (q_a + q_b) / total_quarters if total_quarters else 0.0
    return label, {
        "team1": team_a["name"],
        "team2": team_b["name"],
        "score1": round(team_a["points"], 2),
        "score2": round(team_b["points"], 2),
        "game_time_pct": round(game_time_pct, 4),
        "win_prob_team1": round(
            _win_probability(
                team_a["points"], mean_a, var_a, team_b["points"], mean_b, var_b
            ),
            4,
        ),
    }


def _dynasty_matchups(week, ctx):
    api = SleeperAPI(DYNASTY_LEAGUE_ID)
    bracket = (
        make_request(f"{SleeperAPI.BASE_URL}/league/{DYNASTY_LEAGUE_ID}/winners_bracket")
        or []
    )
    users = {u["user_id"]: u.get("display_name") for u in api.get_users() or []}
    owners = {
        r["roster_id"]: users.get(r.get("owner_id")) for r in api.get_rosters() or []
    }
    week_matchups = {m["roster_id"]: m for m in api.get_matchups(week) or []}

    from generate_bracket import PLACEMENT_LABELS

    snapshots = {}
    counters = {}
    for entry in sorted(bracket, key=lambda e: (e["r"], e["m"])):
        placement = entry.get("p")
        if placement == 5:
            # 5th-place game is not tracked for win probability (Sean, 2026-12-25)
            continue
        if placement in PLACEMENT_LABELS and entry["r"] >= 2:
            label = PLACEMENT_LABELS[placement]
        else:
            counters[entry["r"]] = counters.get(entry["r"], 0) + 1
            prefix = {1: "QF", 2: "SF"}.get(entry["r"], f"R{entry['r']}")
            label = f"{prefix}{counters[entry['r']]}"
        if entry["r"] != week - 14:
            continue
        if entry.get("t1") is None or entry.get("t2") is None:
            continue
        teams = []
        for roster_id in (entry["t1"], entry["t2"]):
            m = week_matchups.get(roster_id) or {}
            teams.append(
                {
                    "name": owners.get(roster_id),
                    "starters": m.get("starters") or [],
                    "points": m.get("points") or 0.0,
                }
            )
        snapshots.update([_matchup_snapshot(label, teams[0], teams[1], ctx)])
    return snapshots


def _chopped_final_matchup(week, ctx):
    if week != 15:
        return {}
    from generate_bracket import generate_chopped_final

    final = generate_chopped_final()
    if not final or final.get("pending"):
        return {}
    api = SleeperAPI(CHOPPED_LEAGUE_ID)
    users = {u["user_id"]: u.get("display_name") for u in api.get_users() or []}
    roster_by_name = {
        users.get(r.get("owner_id")): r["roster_id"] for r in api.get_rosters() or []
    }
    week_matchups = {m["roster_id"]: m for m in api.get_matchups(week) or []}
    teams = []
    for team in final["teams"]:
        m = week_matchups.get(roster_by_name.get(team["name"])) or {}
        teams.append(
            {
                "name": team["name"],
                "starters": m.get("starters") or [],
                "points": m.get("points") or 0.0,
            }
        )
    if len(teams) != 2:
        return {}
    return dict([_matchup_snapshot("Chopped Final", teams[0], teams[1], ctx)])


def snapshot_label(now):
    wd, h = now.weekday(), now.hour + now.minute / 60.0
    if wd == 3 and h >= 20.0:
        return "TNF"
    if wd == 4:
        return "Fri early" if h < 16.0 else "Fri late" if h < 20.0 else "Fri night"
    if wd == 5:
        return "Sat early" if h < 19.5 else "Sat night"
    if wd == 6:
        return "Sun morning" if h < 13.0 else "Sun 1pm" if h < 16.5 else "Sun 4pm" if h < 20.0 else "SNF"
    if wd == 0:
        return "Mon morning" if h < 18.0 else "MNF"
    return "Pregame"


def _write_kickoffs(week, kickoffs):
    """Save the week's kickoff times so the chart's x axis can show how much
    of the week's NFL slate has been played, with day-of-week ticks."""
    if not kickoffs:
        return
    path = os.path.join(ASTRO_DATA_DIR, "winprob_kickoffs.json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    # one entry per game: home and away share a kickoff, so count by matchup
    data[str(week)] = sorted(k.isoformat(timespec="minutes") for k in kickoffs)
    os.makedirs(ASTRO_DATA_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)


def main(week=None, now=None):
    week = week or get_current_nfl_week()
    if week not in PLAYOFF_WEEKS:
        print(f"  Win-prob snapshot skipped (Week {week} is not a playoff week)")
        return None
    now = now or datetime.now(ET)
    ctx = {
        "projections": _projections(week),
        "player_teams": _player_teams(),
        "kickoffs": _kickoffs(week),
        "now": now,
    }
    _write_kickoffs(week, _game_kickoffs(week))
    matchups = {}
    matchups.update(_dynasty_matchups(week, ctx))
    matchups.update(_chopped_final_matchup(week, ctx))
    if not matchups:
        print("  Win-prob snapshot skipped (no known playoff matchups)")
        return None

    path = os.path.join(ASTRO_DATA_DIR, "dynasty_winprob_timeseries.json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    series = data.get(str(week)) or []
    if series:
        last_t = datetime.fromisoformat(series[-1]["t"])
        if now - last_t < timedelta(minutes=5):
            print("  Win-prob snapshot skipped (tick <5 min old)")
            return None
    label = snapshot_label(now)
    if series and series[-1].get("label", "").split(" · ")[0] == label:
        label = f"{label} · {now.strftime('%I:%M%p').lstrip('0').lower()}"
    series.append(
        {"t": now.isoformat(timespec="minutes"), "label": label, "matchups": matchups}
    )
    data[str(week)] = series
    os.makedirs(ASTRO_DATA_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    print(f"  Win-prob snapshot: Week {week} '{label}' ({len(series)} ticks)")
    for name, m in matchups.items():
        print(
            f"    {name}: {m['team1']} {m['win_prob_team1']:.1%} "
            f"({m['score1']}-{m['score2']}, {m['game_time_pct']:.0%} game time)"
        )
    return data


if __name__ == "__main__":
    main()
