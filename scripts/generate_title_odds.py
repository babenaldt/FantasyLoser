"""Championship odds across the season, retro-simulated week by week.

No odds history was ever stored (the predictions JSON is an overwritten
snapshot), so each point on the graph is reconstructed: given actual results
through Week N, simulate the remaining schedule and playoffs many times and
record each team's title probability.

Team strength is the team's own scoring distribution through Week N
(mean/std of weekly scores), shrunk toward the league average with a
pseudo-count prior so early-season points stay sane. Playoff points
(Week 15+) condition on the actual bracket state from Sleeper.

Writes website/public/data/dynasty_title_odds.json for the /playoffs chart.
Deterministic seeds keep the graph stable between CI runs.
"""

import json
import os
import sys
from datetime import datetime

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core_data import ASTRO_DATA_DIR, SleeperAPI, make_request
from nfl_week_helper import get_current_nfl_week, get_last_completed_nfl_week

DYNASTY_LEAGUE_ID = "1312064104759844864"
N_SIMS = 20000
PRIOR_GAMES = 4.0  # pseudo-games at league average for strength shrinkage
STD_FLOOR, STD_CAP = 14.0, 42.0


def _load_league():
    api = SleeperAPI(DYNASTY_LEAGUE_ID)
    league = api.get_league() or {}
    settings = league.get("settings") or {}
    playoff_week_start = settings.get("playoff_week_start") or 15
    playoff_teams = settings.get("playoff_teams") or 6

    users = api.get_users() or []
    rosters = api.get_rosters() or []
    names_by_user = {u["user_id"]: u.get("display_name") for u in users}
    roster_ids = sorted(r["roster_id"] for r in rosters)
    names = {
        r["roster_id"]: names_by_user.get(r.get("owner_id")) for r in rosters
    }

    # scores[week][roster_id], pairings[week] = [(roster_a, roster_b), ...]
    final_week = playoff_week_start + 2
    scores, pairings = {}, {}
    for week in range(1, final_week + 1):
        matchups = api.get_matchups(week) or []
        scores[week] = {m["roster_id"]: m.get("points") or 0.0 for m in matchups}
        by_matchup = {}
        for m in matchups:
            by_matchup.setdefault(m.get("matchup_id"), []).append(m["roster_id"])
        pairings[week] = [tuple(p) for p in by_matchup.values() if len(p) == 2]

    bracket = (
        make_request(f"{SleeperAPI.BASE_URL}/league/{DYNASTY_LEAGUE_ID}/winners_bracket")
        or []
    )
    return {
        "league_name": league.get("name") or "GM Chassis Controls Dynasty",
        "playoff_week_start": playoff_week_start,
        "playoff_teams": playoff_teams,
        "roster_ids": roster_ids,
        "names": names,
        "scores": scores,
        "pairings": pairings,
        "bracket": bracket,
    }


def _strength(league, through_week):
    """Shrunk (mean, std) per roster index from scores through a week."""
    roster_ids = league["roster_ids"]
    history = {rid: [] for rid in roster_ids}
    for week in range(1, through_week + 1):
        for rid, pts in league["scores"].get(week, {}).items():
            if rid in history:
                history[rid].append(pts)
    all_scores = [p for pts in history.values() for p in pts]
    if all_scores:
        league_mean = float(np.mean(all_scores))
        league_std = float(np.std(all_scores)) or 25.0
    else:
        league_mean, league_std = 130.0, 25.0

    means, stds = [], []
    for rid in roster_ids:
        pts = history[rid]
        n = len(pts)
        mean = (sum(pts) + PRIOR_GAMES * league_mean) / (n + PRIOR_GAMES)
        var = (
            sum((p - mean) ** 2 for p in pts) + PRIOR_GAMES * league_std**2
        ) / (n + PRIOR_GAMES)
        means.append(mean)
        stds.append(min(STD_CAP, max(STD_FLOOR, float(np.sqrt(var)))))
    return np.array(means), np.array(stds)


def _actual_standings(league, through_week):
    """Wins and points-for per roster index through a week (regular season)."""
    index = {rid: i for i, rid in enumerate(league["roster_ids"])}
    wins = np.zeros(len(index))
    points_for = np.zeros(len(index))
    for week in range(1, through_week + 1):
        week_scores = league["scores"].get(week, {})
        for rid, pts in week_scores.items():
            if rid in index:
                points_for[index[rid]] += pts
        for a, b in league["pairings"].get(week, []):
            pa, pb = week_scores.get(a, 0.0), week_scores.get(b, 0.0)
            if pa != pb:
                wins[index[a if pa > pb else b]] += 1
    return wins, points_for


def _simulate_from_regular_season(league, through_week, rng):
    """Title odds given results through a regular-season week."""
    roster_ids = league["roster_ids"]
    index = {rid: i for i, rid in enumerate(roster_ids)}
    n_teams = len(roster_ids)
    playoff_week_start = league["playoff_week_start"]
    means, stds = _strength(league, through_week)
    wins, points_for = _actual_standings(league, through_week)

    remaining_weeks = list(range(through_week + 1, playoff_week_start))
    # Draw every remaining regular-season score plus 3 playoff rounds.
    draws = rng.normal(
        loc=means[None, :, None],
        scale=stds[None, :, None],
        size=(N_SIMS, n_teams, len(remaining_weeks) + 3),
    )

    sim_wins = np.tile(wins, (N_SIMS, 1))
    sim_pf = np.tile(points_for, (N_SIMS, 1))
    for w, week in enumerate(remaining_weeks):
        sim_pf += draws[:, :, w]
        for a, b in league["pairings"].get(week, []):
            ia, ib = index[a], index[b]
            sim_wins[:, ia] += draws[:, ia, w] > draws[:, ib, w]
            sim_wins[:, ib] += draws[:, ib, w] > draws[:, ia, w]

    # Rank by wins, then points-for (PF always < 10000).
    rank_key = sim_wins * 10000 + sim_pf
    seeds = np.argsort(-rank_key, axis=1)[:, : league["playoff_teams"]]
    # seeds[:, 0] is the 1-seed's team index, etc.
    playoff_draws = draws[:, :, len(remaining_weeks):]

    def play(round_idx, team_a, team_b):
        """Winner team-index array for a playoff matchup."""
        score_a = np.take_along_axis(
            playoff_draws[:, :, round_idx], team_a[:, None], axis=1
        )[:, 0]
        score_b = np.take_along_axis(
            playoff_draws[:, :, round_idx], team_b[:, None], axis=1
        )[:, 0]
        return np.where(score_a > score_b, team_a, team_b)

    qf1 = play(0, seeds[:, 2], seeds[:, 5])  # 3 vs 6
    qf2 = play(0, seeds[:, 3], seeds[:, 4])  # 4 vs 5
    sf1 = play(1, seeds[:, 0], qf2)          # 1 vs winner 4/5
    sf2 = play(1, seeds[:, 1], qf1)          # 2 vs winner 3/6
    champion = play(2, sf1, sf2)

    counts = np.bincount(champion, minlength=n_teams)
    return counts / N_SIMS


def _simulate_from_bracket(league, through_week, rng, live_win_probs=None):
    """Title odds given actual playoff results through a playoff week.

    live_win_probs optionally maps a bracket matchup id to team1's live
    win probability for the in-progress round (banked points plus remaining
    projections); those matchups are decided by that probability instead of
    a fresh score draw, so the live point moves as games are played.
    """
    roster_ids = league["roster_ids"]
    index = {rid: i for i, rid in enumerate(roster_ids)}
    n_teams = len(roster_ids)
    means, stds = _strength(league, through_week)
    bracket = {entry["m"]: entry for entry in league["bracket"]}

    # Championship-path matchups only (skip 3rd/5th place games).
    path = [e for e in league["bracket"] if e.get("p") in (None, 1)]
    if not path:
        return np.full(n_teams, 1.0 / n_teams)

    draws = rng.normal(
        loc=means[None, :, None], scale=stds[None, :, None],
        size=(N_SIMS, n_teams, 3),
    )
    winners = {}
    champion = None
    for entry in sorted(path, key=lambda e: (e["r"], e["m"])):
        round_idx = min(entry["r"] - 1, 2)

        def resolve(roster_id, from_ref):
            # A slot fed by an earlier matchup takes that matchup's (possibly
            # simulated) winner, even if Sleeper has since filled in the real
            # team: using the filled-in team would leak later results.
            if from_ref:
                kind, ref = next(iter(from_ref.items()))
                if kind == "w" and ref in winners:
                    return winners[ref]
                if kind != "w":
                    raise ValueError("loser-fed matchup on championship path")
            if roster_id is not None:
                return np.full(N_SIMS, index[roster_id])
            raise ValueError("unresolvable bracket slot")

        team_a = resolve(entry.get("t1"), entry.get("t1_from"))
        team_b = resolve(entry.get("t2"), entry.get("t2_from"))
        # Only results from weeks up to this point are known. Later rounds
        # are simulated even if Sleeper already has a winner, so the Week 15
        # point never "knows" how the semifinals turned out.
        decided_by = league["playoff_week_start"] + entry["r"] - 1
        if entry.get("w") is not None and decided_by <= through_week:
            winner = np.full(N_SIMS, index[entry["w"]])
        elif live_win_probs and entry["m"] in live_win_probs:
            winner = np.where(
                rng.random(N_SIMS) < live_win_probs[entry["m"]], team_a, team_b
            )
        else:
            score_a = np.take_along_axis(
                draws[:, :, round_idx], team_a[:, None], axis=1
            )[:, 0]
            score_b = np.take_along_axis(
                draws[:, :, round_idx], team_b[:, None], axis=1
            )[:, 0]
            winner = np.where(score_a > score_b, team_a, team_b)
        winners[entry["m"]] = winner
        champion = winner

    counts = np.bincount(champion, minlength=n_teams)
    return counts / N_SIMS


def _live_odds(league, last_completed):
    """In-progress-week title odds, or None outside a live playoff week.

    Current-round matchups use the win-probability model (banked points plus
    remaining projections prorated by quarters left); later rounds simulate
    from team strength as usual. Sean asked for this 2026-12-26 so the odds
    graph moves mid-week instead of only on Tuesdays.
    """
    current = get_current_nfl_week()
    playoff_week_start = league["playoff_week_start"]
    if not playoff_week_start <= current <= playoff_week_start + 2:
        return None
    if current <= last_completed:
        return None  # week already has a completed point
    path = [e for e in league["bracket"] if e.get("p") in (None, 1)]
    current_round = current - playoff_week_start + 1
    live_entries = [
        e for e in path
        if e["r"] == current_round and e.get("t1") is not None and e.get("t2") is not None
    ]
    if not live_entries:
        return None

    from snapshot_winprob import (
        ET,
        _dynasty_matchups,
        _kickoffs,
        _player_teams,
        _projections,
    )

    ctx = {
        "projections": _projections(current),
        "player_teams": _player_teams(),
        "kickoffs": _kickoffs(current),
        "now": datetime.now(ET),
    }
    snapshots = _dynasty_matchups(current, ctx)
    by_pair = {
        (m["team1"], m["team2"]): m["win_prob_team1"] for m in snapshots.values()
    }
    live_win_probs = {}
    for entry in live_entries:
        pair = (league["names"].get(entry["t1"]), league["names"].get(entry["t2"]))
        if pair in by_pair:
            live_win_probs[entry["m"]] = by_pair[pair]
    if not live_win_probs:
        return None

    rng = np.random.default_rng(seed=20261226)
    odds = _simulate_from_bracket(
        league, last_completed, rng, live_win_probs=live_win_probs
    )
    return {
        "week": current,
        "odds": {
            league["names"][rid]: round(float(odds[i]), 4)
            for i, rid in enumerate(league["roster_ids"])
        },
    }


def main():
    league = _load_league()
    playoff_week_start = league["playoff_week_start"]
    last_completed = get_last_completed_nfl_week()
    last_point = min(last_completed, playoff_week_start + 2)

    series = []
    for week in range(0, last_point + 1):
        rng = np.random.default_rng(seed=20261214 + week)
        if week < playoff_week_start:
            odds = _simulate_from_regular_season(league, week, rng)
        else:
            odds = _simulate_from_bracket(league, week, rng)
        series.append(
            {
                "week": week,
                "odds": {
                    league["names"][rid]: round(float(odds[i]), 4)
                    for i, rid in enumerate(league["roster_ids"])
                },
            }
        )
        print(f"  Week {week}: " + ", ".join(
            f"{name} {p:.1%}"
            for name, p in sorted(series[-1]["odds"].items(), key=lambda kv: -kv[1])[:3]
        ))

    try:
        live = _live_odds(league, last_completed)
    except Exception as exc:  # the weekly series matters more than the live point
        print(f"  Warning: live title odds skipped: {exc}")
        live = None
    if live:
        print(f"  Live Week {live['week']}: " + ", ".join(
            f"{name} {p:.1%}"
            for name, p in sorted(live["odds"].items(), key=lambda kv: -kv[1])[:4]
        ))

    latest = series[-1]["odds"] if series else {}
    data = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "league_name": league["league_name"],
        "n_sims": N_SIMS,
        "model": (
            "Retro-simulation: actual results through each week, remaining "
            "schedule and playoffs simulated from each team's scoring "
            "distribution to that point (shrunk toward league average)."
        ),
        "teams": sorted(latest, key=lambda name: -latest[name]),
        "series": series,
        "live": live,
    }
    os.makedirs(ASTRO_DATA_DIR, exist_ok=True)
    path = os.path.join(ASTRO_DATA_DIR, "dynasty_title_odds.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    print(f"  Saved title odds: {path}")
    return data


if __name__ == "__main__":
    main()
