"""Chopped league rules shared by the brief, the season stats and the odds models.

The commissioner's chart (see AGENTS.md and the league's tracker sheet) grows
the lineup from 5 starters to 11 over the season, so raw weekly scores are not
comparable across weeks. Anything that compares scores between weeks should
divide by starters_in_week(), and anything that needs score uncertainty should
use calibrated_score_cv() rather than the spread of raw scores pooled across
weeks (that spread is mostly lineup growth, not luck).
"""

import glob
import json
import os

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))

# Starting slots per week, transcribed from the commissioner's chart.
CHART_SLOTS = {
    1:  ["QB", "RB", "WR", "TE", "WRT"],
    2:  ["QB", "RB", "WR", "TE", "WRT"],
    3:  ["QB", "RB", "WR", "TE", "WRT"],
    4:  ["QB", "RB", "WR", "TE", "WRT"],
    5:  ["QB", "RB", "WR", "WR", "TE", "WRT"],
    6:  ["QB", "RB", "WR", "WR", "TE", "WRT"],
    7:  ["QB", "RB", "WR", "WR", "TE", "WRT", "WRT"],
    8:  ["QB", "RB", "WR", "WR", "TE", "WRT", "WRT"],
    9:  ["QB", "RB", "RB", "WR", "WR", "TE", "WRT", "WRT"],
    10: ["QB", "RB", "RB", "WR", "WR", "TE", "WRT", "WRT"],
    11: ["QB", "RB", "RB", "WR", "WR", "TE", "WRT", "WRT", "WRTQ"],
    12: ["QB", "RB", "RB", "WR", "WR", "TE", "WRT", "WRT", "WRTQ"],
    13: ["QB", "RB", "RB", "WR", "WR", "WR", "TE", "WRT", "WRT", "WRTQ"],
    14: ["QB", "RB", "RB", "WR", "WR", "WR", "TE", "WRT", "WRT", "WRTQ"],
    15: ["QB", "RB", "RB", "RB", "WR", "WR", "WR", "TE", "WRT", "WRT", "WRTQ"],
}

# Chops per week: 2 in weeks 1-4, 1 in weeks 5-14; week 15 is the 2-team final.
FINAL_WEEK = 15


def starters_in_week(week: int) -> int:
    """Number of starting slots in a Chopped week (5 in week 1 ... 11 in week 15)."""
    if week in CHART_SLOTS:
        return len(CHART_SLOTS[week])
    return len(CHART_SLOTS[max(CHART_SLOTS)]) if week > max(CHART_SLOTS) else 5


def chops_in_week(week: int) -> int:
    if week <= 4:
        return 2
    if week < FINAL_WEEK:
        return 1
    return 0


def load_verified_weeks() -> dict:
    """{week: {roster_id: {owner_name, points, projected, ...}}} from the
    sanity-gated weekly snapshots (Sleeper's own history for past Chopped
    weeks is undercounted after each roster-position change)."""
    weeks = {}
    for path in glob.glob(os.path.join(SCRIPTS_DIR, "verified_week*_chopped.json")):
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        week = data.get("week")
        if isinstance(week, int):
            weeks[week] = data.get("teams") or {}
    return weeks


DEFAULT_SCORE_CV = 0.22


def calibrated_score_cv(weeks: dict | None = None) -> float:
    """Typical miss between a team's projection and its actual score, as a
    fraction of the projection, from the verified snapshots.

    This is the right width for a team-score distribution: it already scales
    with lineup size (a 10-starter lineup projects twice the points of a
    5-starter one and misses by about twice as much). The old approach took the
    standard deviation of every team score across all weeks, which mixed the
    5-to-10 starter growth into the "luck" and came out ~50% too wide.
    """
    weeks = load_verified_weeks() if weeks is None else weeks
    ratios = []
    for teams in weeks.values():
        for team in teams.values():
            points = team.get("points") or 0
            projected = team.get("projected") or 0
            if points > 0 and projected > 0:
                ratios.append((points - projected) / projected)
    if len(ratios) < 20:
        return DEFAULT_SCORE_CV
    mean = sum(ratios) / len(ratios)
    var = sum((r - mean) ** 2 for r in ratios) / (len(ratios) - 1)
    return round(var ** 0.5, 3)
