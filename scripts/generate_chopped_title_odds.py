"""Chance of winning the Chopped league, week by week across the season.

No odds history was stored, so each point is a retro-simulation, like the
Dynasty title odds: take the teams actually still alive after Week N, then
play out the rest of the season many times (2 chops a week through Week 4,
1 a week through Week 14, then the 2-team Week 15 final) and count how often
each team wins.

The lineup grows from 5 starters to 11 over the season, so raw points can't
be compared across weeks. Team strength is instead each team's score divided
by that week's average score among teams still alive (1.0 = an average week,
whatever the lineup size). Only the ordering inside a week decides a chop, so
simulating those ratios is all the model needs. Each team's average ratio
through Week N is shrunk toward 1.0 (a few early weeks prove little), and the
week-to-week spread is the within-team spread of ratios in the verified
snapshots (~0.18-0.20).

Scores come from the verified weekly snapshots (Sleeper's own history for
past Chopped weeks is undercounted after each roster-position change), with
Sleeper's matchups as the fallback for a completed week with no snapshot yet.
Writes website/public/data/chopped_title_odds.json for the /playoffs chart.
Deterministic seeds keep the graph stable between CI runs.
"""

import json
import os
import sys
from datetime import datetime

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core_data import ASTRO_DATA_DIR, SleeperAPI
from nfl_week_helper import get_last_completed_nfl_week
from chopped_rules import FINAL_WEEK, chops_in_week, load_verified_weeks

CHOPPED_LEAGUE_ID = "1383538112403095552"
N_SIMS = 20000
PRIOR_WEEKS = 3.0  # pseudo-weeks at an average ratio of 1.0
RATIO_SD = 0.20  # within-team week-to-week spread of score / weekly average
T_DF = 6.0


def _load_season(last_completed):
    """Per-week scores by owner and each owner's elimination week."""
    api = SleeperAPI(CHOPPED_LEAGUE_ID)
    users = {u["user_id"]: u.get("display_name") for u in api.get_users() or []}
    rosters = api.get_rosters() or []
    owner_by_roster = {r["roster_id"]: users.get(r.get("owner_id")) for r in rosters}
    alive_now = {owner_by_roster[r["roster_id"]] for r in rosters if r.get("players")}

    verified = load_verified_weeks()
    scores = {}  # week -> {owner: points}, only teams that played
    for week in range(1, min(last_completed, FINAL_WEEK) + 1):
        if week in verified:
            week_scores = {
                team.get("owner_name") or owner_by_roster.get(int(rid)): team.get("points") or 0
                for rid, team in verified[week].items()
            }
        else:
            week_scores = {
                owner_by_roster.get(m["roster_id"]): m.get("points") or 0
                for m in api.get_matchups(week) or []
            }
        scores[week] = {o: p for o, p in week_scores.items() if o and p > 0}

    owners = sorted(owner_by_roster.values(), key=lambda name: (name or "").lower())
    eliminated = {}
    # Ground truth: a chopped team's roster is emptied; it went out in the
    # last week it scored.
    for owner in owners:
        if owner in alive_now:
            continue
        played = [w for w, wk in scores.items() if owner in wk]
        if played:
            eliminated[owner] = max(played)
    # The commissioner empties the roster after the chop, so the most recent
    # completed week's victims may still have players. Chop them by score.
    for week in sorted(scores):
        alive = [o for o in scores[week] if eliminated.get(o, 99) >= week]
        already = [o for o in alive if eliminated.get(o) == week]
        need = chops_in_week(week) - len(already)
        if week == FINAL_WEEK or need <= 0:
            continue
        candidates = sorted(
            (o for o in alive if o not in eliminated), key=lambda o: scores[week][o]
        )
        for owner in candidates[:need]:
            eliminated[owner] = week
    return owners, scores, eliminated


def _alive_after(owners, eliminated, week):
    return [o for o in owners if eliminated.get(o, 99) > week]


def _strength(owners, scores, eliminated, through_week):
    """Shrunk mean score ratio per owner from weeks 1..through_week."""
    ratios = {o: [] for o in owners}
    for week in range(1, through_week + 1):
        week_scores = scores.get(week) or {}
        live = [p for o, p in week_scores.items() if eliminated.get(o, 99) >= week]
        if not live:
            continue
        mean = float(np.mean(live))
        for owner, points in week_scores.items():
            if owner in ratios and eliminated.get(owner, 99) >= week:
                ratios[owner].append(points / mean)
    return {
        o: (sum(r) + PRIOR_WEEKS * 1.0) / (len(r) + PRIOR_WEEKS)
        for o, r in ratios.items()
    }


def _simulate(alive, strength, from_week, rng):
    """P(win) for each alive owner, playing weeks from_week..FINAL_WEEK."""
    n = len(alive)
    if n == 1:
        return {alive[0]: 1.0}
    mu = np.array([strength[o] for o in alive])
    living = np.ones((N_SIMS, n), dtype=bool)
    rows = np.arange(N_SIMS)[:, None]
    for week in range(from_week, FINAL_WEEK + 1):
        draws = rng.standard_t(T_DF, size=(N_SIMS, n)) / np.sqrt(T_DF / (T_DF - 2))
        ratio = mu[None, :] + RATIO_SD * draws
        if week == FINAL_WEEK:
            ratio = np.where(living, ratio, -np.inf)
            winners = np.argmax(ratio, axis=1)
            counts = np.bincount(winners, minlength=n)
            return {o: float(counts[i]) / N_SIMS for i, o in enumerate(alive)}
        chops = chops_in_week(week)
        ratio = np.where(living, ratio, np.inf)
        lowest = np.argsort(ratio, axis=1)[:, :chops]
        living[rows, lowest] = False
    return {o: 0.0 for o in alive}


def main():
    last_completed = min(get_last_completed_nfl_week(), FINAL_WEEK)
    owners, scores, eliminated = _load_season(last_completed)

    series = []
    for week in range(0, last_completed + 1):
        rng = np.random.default_rng(seed=20261215 + week)
        alive = _alive_after(owners, eliminated, week)
        if week >= FINAL_WEEK:
            final = scores.get(FINAL_WEEK) or {}
            finalists = [o for o in owners if eliminated.get(o, 99) >= FINAL_WEEK]
            winner = max(finalists, key=lambda o: final.get(o, 0)) if final else None
            odds = {o: (1.0 if o == winner else 0.0) for o in finalists}
        else:
            strength = _strength(owners, scores, eliminated, week)
            odds = _simulate(alive, strength, week + 1, rng)
        # Teams chopped this week drop to 0 on this point, then their line ends.
        for owner, elim_week in eliminated.items():
            if elim_week == week:
                odds[owner] = 0.0
        series.append({
            "week": week,
            "odds": {o: round(p, 4) for o, p in odds.items()},
        })
        top = sorted(odds.items(), key=lambda kv: -kv[1])[:3]
        print(f"  Week {week}: " + ", ".join(f"{o} {p:.1%}" for o, p in top))

    latest = series[-1]["odds"] if series else {}
    teams = sorted(
        owners,
        key=lambda o: (-latest.get(o, -1), -eliminated.get(o, 99), o.lower()),
    )
    data = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "n_sims": N_SIMS,
        "through_week": last_completed,
        "final_week": FINAL_WEEK,
        "model": (
            "Retro-simulation: the real survivors after each week, with the "
            "rest of the chops and the Week 15 final simulated from each "
            "team's score relative to the weekly league average."
        ),
        "teams": teams,
        "eliminated_week": eliminated,
        "series": series,
    }
    os.makedirs(ASTRO_DATA_DIR, exist_ok=True)
    path = os.path.join(ASTRO_DATA_DIR, "chopped_title_odds.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    print(f"  Saved Chopped title odds: {path}")
    return data


if __name__ == "__main__":
    main()
