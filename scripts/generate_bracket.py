"""Generate the dynasty playoff bracket (+ Chopped final) for the /playoffs page.

Reads Sleeper directly:
- winners_bracket for the bracket structure (slots, advancement, winners)
- weekly matchups for regular-season standings (seeds) and playoff scores
- chopped_survival_odds.json (written by chopped_week.py) for the two
  Chopped finalists, enriched with FAAB and scores from the Chopped league

Writes website/public/data/dynasty_bracket.json. Regenerated on every CI
deploy, so scores and advancement track Sleeper as the playoffs proceed.
"""

import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from chopped_rules import FINAL_WEEK, load_verified_weeks
from core_data import ASTRO_DATA_DIR, SleeperAPI, load_sleeper_player_lookup, make_request
from nfl_week_helper import get_current_nfl_week, get_last_completed_nfl_week

DYNASTY_LEAGUE_ID = "1312064104759844864"
CHOPPED_LEAGUE_ID = "1383538112403095552"

# Chopped Week 15 final prizes (commissioner's chart, see AGENTS.md).
CHOPPED_FINAL_PRIZES = {"first": 385, "second": 64}

ROUND_LABELS = {1: "Quarterfinals", 2: "Semifinals", 3: "Championship"}
PLACEMENT_LABELS = {1: "Championship", 3: "3rd Place", 5: "5th Place"}


def _owner_map(api):
    users = api.get_users() or []
    rosters = api.get_rosters() or []
    names = {u["user_id"]: u.get("display_name") for u in users}
    return {r["roster_id"]: names.get(r.get("owner_id")) for r in rosters}, rosters


def _standings(api, regular_season_weeks):
    """W-L and points-for per roster from weekly matchup results.

    Roster settings lag the current week, so compute from matchups directly.
    """
    table = {}
    for week in range(1, regular_season_weeks + 1):
        matchups = api.get_matchups(week) or []
        by_matchup = {}
        for entry in matchups:
            by_matchup.setdefault(entry.get("matchup_id"), []).append(entry)
            row = table.setdefault(
                entry["roster_id"], {"wins": 0, "losses": 0, "points_for": 0.0}
            )
            row["points_for"] += entry.get("points") or 0.0
        for pair in by_matchup.values():
            if len(pair) != 2:
                continue
            a, b = pair
            pa, pb = a.get("points") or 0.0, b.get("points") or 0.0
            if pa == pb:
                continue
            winner, loser = (a, b) if pa > pb else (b, a)
            table[winner["roster_id"]]["wins"] += 1
            table[loser["roster_id"]]["losses"] += 1
    return table


def _week_scores(api, week):
    matchups = api.get_matchups(week) or []
    return {m["roster_id"]: m.get("points") for m in matchups}


def _matchup_label(entry, round_counters):
    placement = entry.get("p")
    if placement in PLACEMENT_LABELS and entry["r"] >= 2:
        return PLACEMENT_LABELS[placement]
    rnd = entry["r"]
    round_counters[rnd] = round_counters.get(rnd, 0) + 1
    prefix = {1: "QF", 2: "SF"}.get(rnd, f"R{rnd}")
    return f"{prefix}{round_counters[rnd]}"


def generate_dynasty_bracket():
    api = SleeperAPI(DYNASTY_LEAGUE_ID)
    league = api.get_league() or {}
    settings = league.get("settings") or {}
    playoff_week_start = settings.get("playoff_week_start") or 15
    playoff_teams = settings.get("playoff_teams") or 6
    current_week = get_current_nfl_week()
    last_completed = get_last_completed_nfl_week()
    regular_season_end = playoff_week_start - 1
    records_through = min(regular_season_end, last_completed)

    owners, _ = _owner_map(api)
    # Only completed weeks count toward records: a final regular-season week
    # that is still being played must not be credited before MNF is over.
    standings = _standings(api, records_through)
    # Until the regular season is complete, Sleeper's winners_bracket is a
    # provisional fill from current standings, not the real seeding.
    provisional = last_completed < regular_season_end

    bracket = (
        make_request(f"{SleeperAPI.BASE_URL}/league/{DYNASTY_LEAGUE_ID}/winners_bracket")
        or []
    )

    # Seed labels rank the bracket teams among themselves. Ranking the whole
    # league can leave a bracket team unseeded when Sleeper's tiebreakers
    # (or seeding timing) put a non-bracket team ahead of them on points.
    bracket_roster_ids = {
        entry[slot]
        for entry in bracket
        for slot in ("t1", "t2")
        if entry.get(slot) is not None
    }
    ranked = sorted(
        bracket_roster_ids,
        key=lambda rid: (
            -standings.get(rid, {}).get("wins", 0),
            -standings.get(rid, {}).get("points_for", 0.0),
        ),
    )
    seeds = {roster_id: i + 1 for i, roster_id in enumerate(ranked[:playoff_teams])}

    # Labels first, so TBD slots can reference them ("Winner QF1").
    counters = {}
    labels = {}
    for entry in sorted(bracket, key=lambda e: (e["r"], e["m"])):
        labels[entry["m"]] = _matchup_label(entry, counters)

    scores_by_week = {}
    rounds = {}
    placement = []
    for entry in sorted(bracket, key=lambda e: (e["r"], e["m"])):
        week = playoff_week_start + entry["r"] - 1
        if week not in scores_by_week:
            scores_by_week[week] = _week_scores(api, week) if week <= current_week else {}
        week_scores = scores_by_week[week]

        def slot(roster_id, from_ref):
            if roster_id is None:
                if from_ref:
                    kind, ref = next(iter(from_ref.items()))
                    verb = "Winner" if kind == "w" else "Loser"
                    return {"tbd": f"{verb} {labels.get(ref, f'M{ref}')}"}
                return {"tbd": "TBD"}
            row = standings.get(roster_id, {})
            return {
                "roster_id": roster_id,
                "name": owners.get(roster_id),
                "seed": seeds.get(roster_id),
                "wins": row.get("wins"),
                "losses": row.get("losses"),
                "points_for": round(row.get("points_for", 0.0), 2),
                "score": week_scores.get(roster_id),
            }

        team1 = slot(entry.get("t1"), entry.get("t1_from"))
        team2 = slot(entry.get("t2"), entry.get("t2_from"))
        winner = entry.get("w")
        if winner is not None:
            status = "final"
        elif week == current_week and any(
            (t.get("score") or 0) > 0 for t in (team1, team2)
        ):
            status = "live"
        else:
            status = "scheduled"

        matchup = {
            "id": entry["m"],
            "label": labels[entry["m"]],
            "week": week,
            "status": status,
            "team1": team1,
            "team2": team2,
            "winner_roster_id": winner,
        }
        if entry.get("p") in (3, 5):
            placement.append(matchup)
        else:
            rounds.setdefault(entry["r"], []).append(matchup)

    return {
        "league_name": league.get("name") or "GM Chassis Controls Dynasty",
        "playoff_week_start": playoff_week_start,
        "current_week": current_week,
        "provisional": provisional,
        "records_through_week": records_through,
        "rounds": [
            {
                "round": rnd,
                "label": ROUND_LABELS.get(rnd, f"Round {rnd}"),
                "week": playoff_week_start + rnd - 1,
                "matchups": rounds[rnd],
            }
            for rnd in sorted(rounds)
        ],
        "placement": placement,
    }


def generate_chopped_final():
    """The two Chopped finalists, derived from the Chopped league itself.

    Once Week 14 is over the finalists are its two highest scorers. Rosters
    can't decide it: the Week 14 victim's is not emptied right away, and the
    runner-up's is emptied after the final. (The survival
    odds file cannot be used here: in CI it is written after this script.)
    """
    api = SleeperAPI(CHOPPED_LEAGUE_ID)
    league = api.get_league() or {}
    waiver_budget = (league.get("settings") or {}).get("waiver_budget") or 150
    owners, rosters = _owner_map(api)
    alive = [r for r in rosters if r.get("players")]
    final_week = FINAL_WEEK
    current_week = get_current_nfl_week()
    last_completed = get_last_completed_nfl_week()
    week14_scores = _week_scores(api, 14) if current_week >= 14 else {}
    # Sleeper undercounts past Chopped weeks after a roster-position change,
    # so the verified snapshot wins when there is one.
    for rid, team in load_verified_weeks().get(14, {}).items():
        week14_scores[int(rid)] = team.get("points")
    final_scores = _week_scores(api, final_week) if final_week <= current_week else {}

    pending = False
    if last_completed >= 14:
        played = [r for r in rosters if (week14_scores.get(r["roster_id"]) or 0) > 0]
        alive = sorted(played, key=lambda r: -week14_scores[r["roster_id"]])[:2]
    elif len(alive) == 3 and current_week == 14:
        # Week 14 still being played: show all three, finalists not set.
        pending = True
    if len(alive) != 2 and not pending:
        return None

    enriched = []
    for roster in alive:
        settings = roster.get("settings") or {}
        enriched.append(
            {
                "name": owners.get(roster["roster_id"]),
                "faab_remaining": waiver_budget
                - (settings.get("waiver_budget_used") or 0),
                "week14_score": week14_scores.get(roster["roster_id"]),
                "score": final_scores.get(roster["roster_id"]),
            }
        )
    enriched.sort(key=lambda t: -(t["week14_score"] or 0))

    return {
        "week": final_week,
        "pending": pending,
        "prizes": CHOPPED_FINAL_PRIZES,
        "teams": enriched,
    }


def build_dynasty_rosters(owners, rosters, lookup, starters_by_roster=None):
    """Each team's players, small enough for a phone widget to fetch.

    The Claude iPhone widget cannot call Sleeper, so it reads this file to know
    which ESPN headlines are about a team's players and to show injury tags.

    Starter flags come from the current week's matchups when available: the
    rosters endpoint's starters lag lineup changes (2026-12-24 it still showed
    Kyren Williams starting over Travis Etienne Jr. in semifinal week).
    """
    teams = []
    for roster in rosters:
        live = (starters_by_roster or {}).get(roster.get("roster_id"))
        starters = set(live) if live else set(roster.get("starters") or [])
        players = []
        for pid in roster.get("players") or []:
            info = lookup.get(str(pid)) or {}
            name = info.get("full_name") or " ".join(
                part for part in (info.get("first_name"), info.get("last_name")) if part
            )
            players.append({
                "id": str(pid),
                "name": name or str(pid),
                "pos": info.get("position") or "",
                "team": info.get("team") or "",
                "espn_id": str(info["espn_id"]) if info.get("espn_id") else None,
                "injury": info.get("injury_status") or None,
                "body_part": info.get("injury_body_part") or None,
                "starter": pid in starters,
            })
        teams.append({
            "roster_id": roster.get("roster_id"),
            "name": owners.get(roster.get("roster_id")),
            "players": players,
        })
    return {"generated_at": datetime.now().isoformat(timespec="seconds"), "teams": teams}


def generate_dynasty_rosters():
    api = SleeperAPI(DYNASTY_LEAGUE_ID)
    owners, rosters = _owner_map(api)
    lookup = load_sleeper_player_lookup()
    if not lookup:
        lookup = SleeperAPI.get_all_players() or {}
    starters_by_roster = {}
    for entry in api.get_matchups(get_current_nfl_week()) or []:
        starters = [pid for pid in entry.get("starters") or [] if pid and pid != "0"]
        if starters:
            starters_by_roster[entry["roster_id"]] = starters
    data = build_dynasty_rosters(owners, rosters, lookup, starters_by_roster)
    path = os.path.join(ASTRO_DATA_DIR, "dynasty_rosters.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, separators=(",", ":"))
    print(f"  Saved rosters: {path}")
    return data


def main():
    data = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "dynasty": generate_dynasty_bracket(),
        "chopped_final": generate_chopped_final(),
    }
    os.makedirs(ASTRO_DATA_DIR, exist_ok=True)
    path = os.path.join(ASTRO_DATA_DIR, "dynasty_bracket.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    print(f"  Saved bracket: {path}")
    try:
        generate_dynasty_rosters()
    except Exception as exc:  # the bracket matters more than the widget file
        print(f"  Warning: could not write dynasty_rosters.json: {exc}")
    return data


if __name__ == "__main__":
    main()
