"""Generate season statistics JSON for Astro site."""

import statistics
import json
import os
import requests
from collections import defaultdict
from core_data import (
    ensure_directories, save_json, SleeperAPI,
    OUTPUT_DIR, ASTRO_DATA_DIR, load_sleeper_player_lookup
)
from nfl_week_helper import get_last_completed_nfl_week
from chopped_rules import CHART_SLOTS, starters_in_week


def _chopped_week_corrupted(matchups, week):
    """Detect Sleeper's historical-starter truncation for a completed Chopped week.

    Returns True if a majority of active teams field fewer real starters than
    the commissioner's chart mandates — the signature of Sleeper re-mapping
    old lineups against new roster positions after a mid-season flip.
    A lone short lineup (lazy manager) does not trip this; the Sleeper bug
    hits every team uniformly.
    """
    expected = len(CHART_SLOTS.get(week, []))
    if not expected:
        return False
    checked = 0
    short = 0
    for m in matchups or []:
        starters = m.get('starters') or []
        real = [s for s in starters if s and str(s) != '0']
        if not real:
            continue  # ghost team (chopped), not an active lineup
        checked += 1
        if len(real) != expected:
            short += 1
    return checked > 0 and short > checked / 2


def get_sleeper_projections(week):
    """Fetch weekly projections from Sleeper API for a given week."""
    try:
        url = f"https://api.sleeper.com/projections/nfl/2026/{week}?season_type=regular&position[]=QB&position[]=RB&position[]=WR&position[]=TE&position[]=K&position[]=DEF"
        response = requests.get(url, timeout=10)
        if response.status_code == 200:
            projections = response.json()
            proj_by_player = {}
            for proj in projections:
                player_id = proj.get('player_id')
                stats = proj.get('stats', {})
                if player_id and stats:
                    proj_by_player[player_id] = stats.get('pts_ppr', 0)
            return proj_by_player
    except Exception as e:
        print(f"    Warning: Could not fetch projections for week {week}: {e}")
    return {}

# League configurations
LEAGUES = {
    'dynasty': {
        'id': '1312064104759844864',
        'name': 'Dynasty League'
    },
    'chopped': {
        'id': '1383538112403095552',
        'name': 'Chopped League'
    }
}

def load_player_data():
    """Load the shared compact Sleeper player lookup."""
    return load_sleeper_player_lookup()

def calculate_optimal_score(matchup, roster_positions, player_data):
    """Calculate optimal score for a matchup."""
    if not player_data:
        return matchup.get('points', 0)

    # Get all available players and their points
    available_players = []
    players_points = matchup.get('players_points', {}) or {}
    
    for pid, points in players_points.items():
        player_id = str(pid)
        if player_id in player_data:
            p_info = player_data[player_id]
            available_players.append({
                'id': player_id,
                'pos': p_info.get('position'),
                'points': points
            })
    
    # Sort by points descending
    available_players.sort(key=lambda x: x['points'], reverse=True)
    
    used_players = set()
    optimal_points = 0
    
    # Filter roster positions to only starters (exclude BN)
    starter_slots = [p for p in roster_positions if p != 'BN']
    flex_types = ('FLEX', 'SUPER_FLEX', 'WRTQ', 'REC_FLEX')
    
    # Fill specific positions first (skip flex-type slots for later)
    for slot in starter_slots:
        if slot in flex_types:
            continue
            
        # Find best available player for this slot
        for player in available_players:
            if player['id'] not in used_players and player['pos'] == slot:
                optimal_points += player['points']
                used_players.add(player['id'])
                break
    
    # Fill flex spots with best remaining eligible players
    flex_eligible = {
        'FLEX': ['RB', 'WR', 'TE'],
        'SUPER_FLEX': ['QB', 'RB', 'WR', 'TE'],
        'WRTQ': ['QB', 'WR', 'RB', 'TE'],
        'REC_FLEX': ['WR', 'TE'],
    }
    for slot in starter_slots:
        if slot not in flex_types:
            continue
        eligible = flex_eligible.get(slot, ['RB', 'WR', 'TE'])
        for player in available_players:
            if player['id'] not in used_players and player['pos'] in eligible:
                optimal_points += player['points']
                used_players.add(player['id'])
                break
                
    # If optimal is less than actual (due to scoring corrections or bugs), use actual
    return max(optimal_points, matchup.get('points', 0))

_CHOPPED_SLOT_ELIGIBILITY = {
    "QB": {"QB"}, "RB": {"RB"}, "WR": {"WR"}, "TE": {"TE"},
    "WRT": {"RB", "WR", "TE"}, "WRTQ": {"QB", "RB", "WR", "TE"},
}


def _chopped_lineup(week, players_points, player_data):
    """Best possible Chopped lineup for a completed week (player ids).

    Sleeper's stored Chopped starters are truncated after every roster-
    position change, so the real lineup is lost for most past weeks. The
    best-ball lineup from the week's chart slots stands in for it (teams ran
    ~95% efficiency, so it is close). Fixed slots fill first, then WRT, then
    WRTQ; with nested flex slots that greedy order is optimal.
    """
    slots = sorted(
        CHART_SLOTS.get(week, []),
        key=lambda slot: len(_CHOPPED_SLOT_ELIGIBILITY[slot]),
    )
    ranked = sorted(
        ((str(pid), pts or 0) for pid, pts in (players_points or {}).items()),
        key=lambda item: -item[1],
    )
    used = set()
    lineup = []
    for slot in slots:
        eligible = _CHOPPED_SLOT_ELIGIBILITY[slot]
        for pid, _pts in ranked:
            if pid in used:
                continue
            if (player_data.get(pid) or {}).get('position') in eligible:
                used.add(pid)
                lineup.append(pid)
                break
    return lineup


def calculate_season_stats(league_id, league_name):
    """Calculate season statistics for a league."""
    print(f"\n  Processing {league_name}...")
    
    api = SleeperAPI(league_id)
    player_data = load_player_data()
    
    # Get league data
    league = api.get_league()
    if not league:
        print(f"    Error: Could not fetch league data")
        return None
        
    roster_positions = league.get('roster_positions', [])
    
    # For Chopped League, we need Dynasty matchups for Best Theoretical Lineup
    dynasty_matchups_by_week = {}
    if "Chopped" in league_name:
        print("    Fetching Dynasty matchups for Best Theoretical Lineup...")
        dynasty_api = SleeperAPI(LEAGUES['dynasty']['id'])
        current_week = league.get('settings', {}).get('leg', 1)
        for w in range(1, current_week + 1):
            m = dynasty_api.get_matchups(w)
            if m:
                dynasty_matchups_by_week[w] = m

    rosters = api.get_rosters()
    users = api.get_users()
    
    if not rosters or not users:
        print(f"    Error: Could not fetch rosters or users")
        return None
    
    # Create user mapping
    user_map = {user['user_id']: user for user in users}
    
    # Get current week and status
    current_week = league.get('settings', {}).get('leg', 1)
    status = league.get('status', 'in_season')
    
    # Date-based completed-week check (Tuesday 6 AM after MNF = done)
    date_completed = get_last_completed_nfl_week()
    
    # Determine which weeks to process
    # Only process COMPLETED weeks for reliable stats (luck, efficiency, eliminations).
    # The active week has partial scores that would produce garbage derived stats.
    # We use max(sleeper_based, date_based) to handle Sleeper being slow to tick
    # its 'leg' field after MNF ends (often stays on old week until Tuesday/Wednesday).
    if status == 'complete':
        last_week_to_process = current_week
    elif status == 'pre_draft' or current_week <= 0:
        last_week_to_process = 0
    else:
        sleeper_completed = max(0, current_week - 1)
        last_week_to_process = max(sleeper_completed, date_completed)
    
    print(f"    Sleeper leg={current_week}, date_completed={date_completed}, last_week_to_process={last_week_to_process}")

    # Pre-compute chopped elimination schedule (how many teams cut each week)
    # 20 teams → need 19 elims in 15 weeks → weeks 1-4 cut 2, weeks 5-15 cut 1
    total_teams = len(rosters)
    elimination_weeks = 15
    double_elim_weeks = max(0, (total_teams - 1) - elimination_weeks)
    
    def elims_for_week(w):
        """How many teams are eliminated in a given week of the chopped league."""
        return 2 if w <= double_elim_weeks else 1

    # Collect matchup data
    print(f"    Fetching matchup data for weeks 1-{last_week_to_process} (Current Week: {current_week}, Status: {status})...")
    team_stats = {}
    
    for roster in rosters:
        roster_id = roster['roster_id']
        owner_id = roster['owner_id']
        user = user_map.get(owner_id, {})
        
        team_stats[roster_id] = {
            'roster_id': roster_id,
            'owner_id': owner_id,
            'owner_name': user.get('display_name', user.get('metadata', {}).get('team_name', 'Unknown')),
            'total_points_scored': 0,
            'total_points_against': 0,
            'total_optimal_points': 0,
            'wins': roster.get('settings', {}).get('wins', 0),
            'losses': roster.get('settings', {}).get('losses', 0),
            'ties': roster.get('settings', {}).get('ties', 0),
            'weeks_played': 0,
            'weekly_scores': [],
            'points_left_on_bench': 0, # Optimal - Actual (Efficiency metric)
            'total_bench_points': 0,   # Sum of all bench players
            'faab_spent': 0,
            'waiver_moves': 0,
            'safety_margin_sum': 0,
            'close_calls': 0,
            'eliminated_week': None,
            'all_play_wins': 0,
            'all_play_losses': 0,
            'all_play_ties': 0,
            # Sleeper's season total (roster settings). The matchup API
            # truncates historical starters arrays (TE/WRT slots show as
            # '0'), so weekly points are undercounted; fpts is the ground
            # truth for Dynasty totals and averages. For Chopped it is NOT
            # — fpts inherits flip corruption — so the derived-stats block
            # below only prefers it outside Chopped.
            '_fpts_total': (roster.get('settings', {}).get('fpts', 0) or 0) + (roster.get('settings', {}).get('fpts_decimal', 0) or 0) / 100.0,
            # Ground truth for chop detection: empty roster = chopped.
            '_roster_empty': len(roster.get('players') or []) == 0,
        }
    
    # Initialize Best Theoretical Lineups list
    best_theoretical_lineups = []

    # Fetch projections for all completed weeks (for projected vs actual tracking)
    weekly_projections = {}
    if last_week_to_process > 0:
        print(f"    Fetching Sleeper projections for weeks 1-{last_week_to_process}...")
        for w in range(1, last_week_to_process + 1):
            weekly_projections[w] = get_sleeper_projections(w)
        total_proj = sum(len(p) for p in weekly_projections.values())
        print(f"    Loaded projections for {total_proj} player-weeks")

    # Verified snapshots for chopped weeks (Sleeper's matchup API truncates
    # historical starters arrays once roster positions change for a new
    # week — seen 2026-10-07 for week 4). verified_week<N>_chopped.json
    # files (written by snapshot_chopped_week.py, sanity-gated) take
    # precedence for their week when present.
    import json as _json, os as _os
    _snap_dir = _os.path.dirname(_os.path.abspath(__file__))
    _week_snaps = {}
    def _week_snap(_w):
        if _w not in _week_snaps:
            _week_snaps[_w] = {}
            if "Chopped" in league_name:
                try:
                    _p = _os.path.join(_snap_dir, f'verified_week{_w}_chopped.json')
                    with open(_p, 'r', encoding='utf-8') as _f:
                        _week_snaps[_w] = _json.load(_f).get('teams', {})
                except Exception:
                    pass
        return _week_snaps[_w]

    # Players each roster got off waivers or free agency, for the Waiver
    # Wire Wizard award: (roster_id, player_id) while still on that roster.
    pickup_owned = set()

    # Fetch weekly data
    for week in range(1, last_week_to_process + 1):
        # Calculate Best Theoretical Lineup for this week (Chopped only)
        if "Chopped" in league_name and week in dynasty_matchups_by_week:
            btl = calculate_best_theoretical_lineup(week, dynasty_matchups_by_week[week], roster_positions, player_data)
            if btl:
                best_theoretical_lineups.append(btl)

        # Temp storage for this week's stats per team
        this_week_stats = defaultdict(lambda: {
            'week': week,
            'points': 0,
            'optimal': 0,
            'bench': 0,
            'margin': 0,
            'opponent_points': 0,
            'waiver_moves': 0,
            'faab_spent': 0,
            'pickup_points': 0,
            'has_matchup': False
        })

        # Get Transactions for FAAB
        transactions = api.get_transactions(week)
        if transactions:
            # Ownership changes first, in the order they happened, so the
            # week's lineups see who came from the wire.
            for t in sorted(transactions, key=lambda t: t.get('status_updated') or 0):
                # A chop empties the roster after that week's games; it must
                # not erase the week's own pickups.
                if t.get('status') != 'complete' or t.get('type') == 'chopped':
                    continue
                for pid, rid in (t.get('drops') or {}).items():
                    pickup_owned.discard((rid, str(pid)))
                for pid, rid in (t.get('adds') or {}).items():
                    pickup_owned.discard((rid, str(pid)))
                    if t.get('type') in ('waiver', 'free_agent'):
                        pickup_owned.add((rid, str(pid)))
            for t in transactions:
                if t.get('status') == 'complete':
                    # Count waiver moves and FAAB
                    if t.get('type') == 'waiver':
                        creator = t.get('creator') # user_id
                        # Find roster_id for this user
                        rid = next((r['roster_id'] for r in rosters if r['owner_id'] == creator), None)
                        if rid:
                            this_week_stats[rid]['waiver_moves'] += 1
                            this_week_stats[rid]['faab_spent'] += t.get('settings', {}).get('waiver_bid', 0)

        # Get Matchups
        matchups = api.get_matchups(week)
        if not matchups:
            continue

        # Corruption guard (Chopped): if Sleeper truncated this completed
        # week's historical starters and no verified snapshot exists, refuse
        # to generate from bad data rather than publishing deflated scores.
        # The Tuesday 01:00 snapshot cron is the primary defense; this keeps
        # a missed snapshot from silently corrupting the site.
        if "Chopped" in league_name and _chopped_week_corrupted(matchups, week):
            _snap_path = os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                f'verified_week{week}_chopped.json')
            if not os.path.exists(_snap_path):
                raise RuntimeError(
                    f"Chopped week {week}: Sleeper matchup data shows the "
                    f"historical-starter truncation signature and no "
                    f"verified_week{week}_chopped.json snapshot exists. "
                    f"Refusing to generate deflated scores. Run "
                    f"scripts/snapshot_chopped_week.py --week {week} (it will "
                    f"refuse if data is bad) or restore from the Sleeper app.")
            
        # Verified snapshot scores replace Sleeper's undercounted Chopped
        # history everywhere scores are compared (cut line, all-play), not
        # just in each team's own total.
        _snap_points = {int(rid): t.get('points', 0) for rid, t in _week_snap(week).items()}
        for m in matchups:
            if m.get('roster_id') in _snap_points:
                m['points'] = _snap_points[m['roster_id']]

        # Calculate weekly elimination threshold for safety margin
        weekly_scores = [m.get('points', 0) for m in matchups]
        if "Chopped" in league_name:
            # In double-elim weeks, the danger line is the Nth-lowest score
            # (e.g. 2 eliminated → margin = distance above 2nd-lowest)
            active_scores = sorted([s for s in weekly_scores if s > 0])
            num_elim = elims_for_week(week)
            if len(active_scores) >= num_elim:
                min_score = active_scores[num_elim - 1]
            elif active_scores:
                min_score = active_scores[0]
            else:
                min_score = 0
        else:
            min_score = min(weekly_scores) if weekly_scores else 0
        
        # Calculate All-Play for this week
        # Create a map of roster_id -> points for this week
        week_points_map = {m['roster_id']: m.get('points', 0) for m in matchups}
        
        # Group by matchup_id
        matchup_groups = {}
        for matchup in matchups:
            mid = matchup.get('matchup_id')
            if mid not in matchup_groups:
                matchup_groups[mid] = []
            matchup_groups[mid].append(matchup)
        
        # Process each matchup
        for mid, teams in matchup_groups.items():
            for matchup in teams:
                roster_id = matchup['roster_id']
                if roster_id not in team_stats:
                    continue
                
                points = matchup.get('points', 0)
                _snap = _week_snap(week)
                if str(roster_id) in _snap:
                    points = _snap[str(roster_id)]['points']
                starters = matchup.get('starters', []) or []
                players_points = matchup.get('players_points', {}) or {}
                
                # Bench points
                bench_pts = 0
                for pid, pts in players_points.items():
                    if pid not in starters:
                        bench_pts += pts
                
                # DEBUG: Check bench points for a specific case if needed
                # if week == 1 and roster_id == 1:
                #     print(f"DEBUG: Week {week} Roster {roster_id} Bench Pts: {bench_pts} (Players: {len(players_points)}, Starters: {len(starters)})")

                # Optimal points
                optimal_points = calculate_optimal_score(matchup, roster_positions, player_data)
                
                # Missed points (Optimal - Actual)
                missed_pts = max(0, optimal_points - points)

                # Safety Margin (only if points > 0 for Chopped)
                margin = 0
                if points > 0:
                    margin = points - min_score
                
                # Calculate points against
                opponent_points = sum(m.get('points', 0) for m in teams if m['roster_id'] != roster_id)
                
                # Win/Loss margin (points - opponent_points)
                win_loss_margin = points - opponent_points if opponent_points > 0 else 0

                # Calculate projected total for starters
                week_proj = weekly_projections.get(week, {})
                projected_total = sum(week_proj.get(str(pid), 0) for pid in starters if pid and str(pid) != '0')

                # Update weekly temp stats
                w_stats = this_week_stats[roster_id]
                w_stats['points'] = points
                w_stats['optimal'] = optimal_points
                w_stats['bench'] = bench_pts
                w_stats['missed'] = missed_pts
                w_stats['margin'] = margin
                w_stats['win_loss_margin'] = win_loss_margin
                w_stats['opponent_points'] = opponent_points
                w_stats['projected'] = round(projected_total, 1)
                # Lineup points from waiver / free-agent pickups.
                if "Chopped" in league_name:
                    lineup = _chopped_lineup(week, players_points, player_data) if points > 0 else []
                else:
                    lineup = [str(pid) for pid in starters if pid and str(pid) != '0']
                w_stats['pickup_points'] = round(sum(
                    players_points.get(pid, 0) or 0
                    for pid in lineup if (roster_id, pid) in pickup_owned
                ), 2)
                if "Chopped" in league_name:
                    w_stats['n_starters'] = starters_in_week(week)
                # Verified snapshots (pre-corruption) override computed details too:
                # the API's blanked starters corrupt optimal/bench/missed, not just points.
                _snap_entry = _snap.get(str(roster_id)) if _snap else None
                if _snap_entry:
                    if _snap_entry.get('optimal') is not None:
                        w_stats['optimal'] = _snap_entry['optimal']
                        w_stats['missed'] = max(0, w_stats['optimal'] - points)
                    if _snap_entry.get('bench') is not None:
                        w_stats['bench'] = _snap_entry['bench']
                    if _snap_entry.get('projected') is not None:
                        w_stats['projected'] = _snap_entry['projected']
                w_stats['has_matchup'] = True
                w_stats['starters'] = matchup.get('starters', [])  # Save starter player IDs
                
                # Update running totals (will be corrected later for Chopped)
                stats = team_stats[roster_id]
                stats['total_points_scored'] += points
                stats['total_optimal_points'] += w_stats['optimal']
                stats['points_left_on_bench'] += w_stats['missed']
                stats['total_bench_points'] += w_stats['bench']
                stats['weeks_played'] += 1
                stats['safety_margin_sum'] += margin
                if points > 0 and margin <= 10 and margin > 0: # Close call logic
                    stats['close_calls'] = stats.get('close_calls', 0) + 1
                if opponent_points > 0:
                    stats['total_points_against'] += opponent_points
                
                # Update All-Play stats
                # Compare against all other teams this week
                if points > 0: # Only count if team played (points > 0)
                    for other_rid, other_points in week_points_map.items():
                        if other_rid != roster_id and other_points > 0:
                            if points > other_points:
                                stats['all_play_wins'] += 1
                            elif points < other_points:
                                stats['all_play_losses'] += 1
                            else:
                                stats['all_play_ties'] += 1

        # Append weekly data to team_stats and update waiver totals
        for rid, w_stats in this_week_stats.items():
            if rid in team_stats and w_stats['has_matchup']:
                team_stats[rid]['weekly_scores'].append(w_stats)
                team_stats[rid]['waiver_moves'] += w_stats['waiver_moves']
                team_stats[rid]['faab_spent'] += w_stats['faab_spent']
    
    # Calculate Eliminations for Chopped League — from ground truth, not scores.
    # A team is chopped iff their roster is empty. eliminated_week is their
    # last week with a valid (>0) score. Score-based inference breaks when
    # Sleeper's API truncates historical starters after roster-position changes.
    if "Chopped" in league_name:
        print(f"    Chopped: determining eliminations from roster emptiness")
        for rid, team in team_stats.items():
            if not team.get('_roster_empty'):
                continue
            valid_weeks = [w for w in team['weekly_scores'] if w['points'] > 0]
            if not valid_weeks:
                continue
            last_valid = max(w['week'] for w in valid_weeks)
            team['eliminated_week'] = last_valid
            print(f"      Week {last_valid}: Eliminated {team['owner_name']}")

        # Recalculate stats for eliminated teams to exclude post-elimination weeks.
        # Also exclude 0-point weeks: a 0 means the team didn't field a lineup
        # (chopped), so it must not drag down their average.
        for rid, team in team_stats.items():
            if team['eliminated_week']:
                elim_week = team['eliminated_week']
                
                # Filter weeks
                valid_weeks = [w for w in team['weekly_scores'] if w['week'] <= elim_week and w['points'] > 0]
                
                # Reset and recalculate totals
                team['total_points_scored'] = sum(w['points'] for w in valid_weeks)
                team['total_optimal_points'] = sum(w['optimal'] for w in valid_weeks)
                team['points_left_on_bench'] = sum(w['missed'] for w in valid_weeks)
                team['total_bench_points'] = sum(w['bench'] for w in valid_weeks)
                team['weeks_played'] = len(valid_weeks)
                team['safety_margin_sum'] = sum(w['margin'] for w in valid_weeks)
                team['total_points_against'] = sum(w['opponent_points'] for w in valid_weeks)
                team['close_calls'] = sum(1 for w in valid_weeks if w['margin'] > 0 and w['margin'] <= 10)
                team['waiver_moves'] = sum(w['waiver_moves'] for w in valid_weeks)
                team['faab_spent'] = sum(w['faab_spent'] for w in valid_weeks)
                
                # Update weekly_scores to only include valid weeks
                team['weekly_scores'] = valid_weeks

    # Calculate derived stats for all teams
    for team in team_stats.values():
        weeks = team['weeks_played']

        # Always set defaults so Astro pages never encounter undefined properties
        team.setdefault('average_points', 0)
        team.setdefault('avg_points_per_game', 0)
        team.setdefault('efficiency_rate', 0)
        team.setdefault('faab_efficiency', 0)
        team.setdefault('points_per_faab', 0)
        team.setdefault('expected_wins', 0)
        team.setdefault('luck_factor', 0)
        team.setdefault('trend', 0)
        team.setdefault('avg_margin_above_last', 0)
        team.setdefault('avg_safety_margin', 0)
        team.setdefault('consistency_score', 0)
        team.setdefault('total_bench_points', 0)
        team.setdefault('win_loss_margin', 0)
        team.setdefault('total_projected', 0)
        team.setdefault('avg_projection_delta', 0)
        team.setdefault('projection_beat_pct', 0)

        if weeks > 0:
            team['average_points'] = team['total_points_scored'] / weeks
            team['avg_points_per_game'] = team['average_points'] # Alias for Astro
            # Prefer Sleeper's fpts total — but only where it is actually
            # authoritative. The matchup API truncates historical starters
            # arrays, undercounting weekly points, so fpts is the ground
            # truth for Dynasty (fixed roster positions). For Chopped,
            # fpts inherits the same flip corruption (it is the sum of raw
            # matchup points — 2026-11-05: every team's fpts ran 6-51
            # points below the snapshot-corrected weekly sums), so there
            # the snapshot-corrected weekly sum stays as the total.
            _fpts = team.get('_fpts_total')
            if _fpts and "Chopped" not in league_name:
                team['total_points_scored'] = round(_fpts, 2)
                team['avg_points_per_game'] = round(_fpts / weeks, 2)
                team['average_points'] = team['avg_points_per_game']
            else:
                # Chopped (or no fpts): the snapshot-corrected weekly sum
                # is the total; round off float dust from the summation.
                team['total_points_scored'] = round(team['total_points_scored'], 2)
                team['avg_points_per_game'] = round(team['total_points_scored'] / weeks, 2)
                team['average_points'] = team['avg_points_per_game']
            
            team['efficiency_rate'] = (team['total_points_scored'] / team['total_optimal_points'] * 100) if team['total_optimal_points'] > 0 else 0
            
            # Waiver Wire Wizard: lineup points from waiver / free-agent
            # pickups (the old Pt/$ divided TOTAL season points by FAAB spent,
            # which rewarded whoever spent the least).
            ws = team['weekly_scores']
            team['pickup_points'] = round(sum(w.get('pickup_points', 0) for w in ws), 1)
            team['pickup_share'] = round(
                team['pickup_points'] / team['total_points_scored'] * 100, 1
            ) if team['total_points_scored'] > 0 else 0
            team['faab_efficiency'] = 0
            team['points_per_faab'] = round(
                team['pickup_points'] / team['faab_spent'], 2
            ) if team['faab_spent'] > 0 else 0

            # All-Play Expected Wins & Luck (replaces Pythagorean, 2026-11-03)
            # Expected record = all-play win% applied to weeks played; luck
            # is actual wins minus that. All-play compares each week's score
            # against every other team's score, so it measures schedule luck
            # directly instead of inferring it from season PF/PA totals
            # through a fitted exponent. Ties count as half a win, matching
            # the All-Play column.
            ap_w = team['all_play_wins'] + 0.5 * team['all_play_ties']
            ap_games = team['all_play_wins'] + team['all_play_losses'] + team['all_play_ties']
            if ap_games > 0:
                team['expected_wins'] = (ap_w / ap_games) * weeks
                team['luck_factor'] = team['wins'] - team['expected_wins']
            else:
                team['expected_wins'] = 0
                team['luck_factor'] = 0

            # Trend (recent form vs earlier baseline): last 2 weeks avg vs avg of all prior weeks.
            # The old formula compared the last 3 weeks against a season average that
            # *included* those same weeks, so it collapsed to ~0 whenever the last 3
            # covered most of the season. The baseline must exclude the recent weeks.
            _ws = team['weekly_scores']
            if len(_ws) >= 3:
                _recent = _ws[-2:]
                _baseline = _ws[:-2]
                _recent_avg = sum(w['points'] for w in _recent) / len(_recent)
                _base_avg = sum(w['points'] for w in _baseline) / len(_baseline)
                team['trend'] = ((_recent_avg - _base_avg) / _base_avg * 100) if _base_avg > 0 else 0
            else:
                team['trend'] = 0

            # Avg Margin (Chopped only)
            if "Chopped" in league_name:
                if team['eliminated_week']:
                    # Exclude elimination week (margin=0) from average
                    survival_weeks = max(weeks - 1, 1)
                    team['avg_margin_above_last'] = team['safety_margin_sum'] / survival_weeks
                else:
                    team['avg_margin_above_last'] = team['safety_margin_sum'] / weeks
            else:
                team['avg_margin_above_last'] = 0
            
            team['avg_safety_margin'] = team['avg_margin_above_last'] # Alias for Astro
            
            # Consistency Score (Placeholder - need std dev calculation)
            # Astro uses consistency_score
            team['consistency_score'] = 0
            if len(team['weekly_scores']) > 1:
                points = [w['points'] for w in team['weekly_scores']]
                mean = statistics.mean(points)
                stdev = statistics.stdev(points)
                if stdev > 0:
                    team['consistency_score'] = mean / stdev

            # Projected vs Actual tracking
            proj_weeks = [w for w in team['weekly_scores'] if w.get('projected', 0) > 0]
            if proj_weeks:
                team['total_projected'] = round(sum(w['projected'] for w in proj_weeks), 1)
                deltas = [w['points'] - w['projected'] for w in proj_weeks]
                team['avg_projection_delta'] = round(sum(deltas) / len(deltas), 1)
                team['projection_beat_pct'] = round(sum(1 for d in deltas if d > 0) / len(deltas) * 100, 1)
                abs_deltas = [abs(d) for d in deltas]
                team['avg_abs_projection_delta'] = round(sum(abs_deltas) / len(abs_deltas), 1)

    if "Chopped" in league_name:
        for team in team_stats.values():
            _add_chopped_per_starter_stats(team)

    # Calculate average best theoretical lineup score
    avg_best_theoretical_lineup = 0
    if best_theoretical_lineups:
        avg_best_theoretical_lineup = sum(w['points'] for w in best_theoretical_lineups) / len(best_theoretical_lineups)
    
    # Convert to list and sort by total points
    stats_list = sorted(
        team_stats.values(),
        key=lambda x: x['total_points_scored'],
        reverse=True
    )
    
    print(f"    Processed {len(stats_list)} teams")
    
    # Use the most accurate current week for display (Sleeper may lag)
    display_week = max(current_week, date_completed + 1) if date_completed < 18 else current_week

    return {
        'league_id': league_id,
        'league_name': league_name,
        'season': league.get('season', '2026'),
        'current_week': display_week,
        'generated_at': __import__('datetime').datetime.now().isoformat(),
        'teams': stats_list,
        'best_theoretical_lineups': best_theoretical_lineups,
        'avg_best_theoretical_lineup': round(avg_best_theoretical_lineup, 1)
    }


def _add_chopped_per_starter_stats(team):
    """Per-starter versions of the Chopped stats.

    The Chopped lineup grows from 5 starters (weeks 1-4) to 11 (week 15), so
    raw weekly points, margins and bench misses mostly measure how long a team
    survived. Dividing each week by that week's starter count puts every week
    on the same footing (league average stays ~14-17 pts per starter all
    season), so awards compare managers rather than calendars.
    """
    weekly = [w for w in team.get('weekly_scores', []) if w.get('points', 0) > 0]
    for w in team.get('weekly_scores', []):
        n = w.get('n_starters') or starters_in_week(w['week'])
        w['n_starters'] = n
        w['pts_per_starter'] = round(w['points'] / n, 2) if w.get('points') else 0
    defaults = {
        'avg_pts_per_starter': 0, 'consistency_per_starter': 0,
        'avg_margin_per_starter': 0, 'close_calls_per_starter': 0,
        'avg_missed_per_starter': 0, 'avg_abs_projection_delta_per_starter': 0,
        'avg_pickup_per_starter': 0, 'trend_per_starter': 0,
    }
    team.update(defaults)
    if not weekly:
        return
    pps = [w['points'] / w['n_starters'] for w in weekly]
    team['avg_pts_per_starter'] = round(statistics.mean(pps), 2)
    if len(pps) > 1 and statistics.stdev(pps) > 0:
        team['consistency_per_starter'] = round(statistics.mean(pps) / statistics.stdev(pps), 2)
    # Margin above the cut line, excluding the elimination week (margin 0).
    survived = [w for w in weekly if w.get('margin', 0) > 0]
    if survived:
        team['avg_margin_per_starter'] = round(
            statistics.mean(w['margin'] / w['n_starters'] for w in survived), 2)
    # A close call is surviving by 1 point per starter or less (5 pts in
    # week 1, 10 in week 13), not a flat 10 pts at every lineup size.
    team['close_calls_per_starter'] = sum(
        1 for w in survived if w['margin'] / w['n_starters'] <= 1.0)
    team['avg_missed_per_starter'] = round(
        statistics.mean((w.get('missed') or 0) / w['n_starters'] for w in weekly), 2)
    proj = [w for w in weekly if (w.get('projected') or 0) > 0]
    if proj:
        team['avg_abs_projection_delta_per_starter'] = round(statistics.mean(
            abs(w['points'] - w['projected']) / w['n_starters'] for w in proj), 2)
    team['avg_pickup_per_starter'] = round(statistics.mean(
        (w.get('pickup_points') or 0) / w['n_starters'] for w in weekly), 2)
    if len(pps) >= 3:
        recent, base = pps[-2:], pps[:-2]
        base_avg = statistics.mean(base)
        if base_avg > 0:
            team['trend_per_starter'] = round(
                (statistics.mean(recent) - base_avg) / base_avg * 100, 1)


def calculate_best_theoretical_lineup(week, dynasty_matchups, roster_positions, player_data):
    """Calculate the best possible lineup for a given week using Dynasty player pool."""
    if not dynasty_matchups:
        return None

    all_player_scores = {}
    for matchup in dynasty_matchups:
        if matchup.get('points', 0) > 0:
            players_points = matchup.get('players_points', {}) or {}
            for player_id, pts in players_points.items():
                if player_id and pts > 0:
                    all_player_scores[player_id] = pts

    if not all_player_scores:
        return None

    # Group players by position
    position_players = {}
    for player_id, pts in all_player_scores.items():
        player_id = str(player_id)
        player_info = player_data.get(player_id, {})
        position = player_info.get('position', 'UNKNOWN')
        if position not in position_players:
            position_players[position] = []
        
        first_name = player_info.get('first_name', '')
        last_name = player_info.get('last_name', 'Unknown')
        full_name = f"{first_name} {last_name}".strip()
        if not full_name or full_name == 'Unknown':
             full_name = player_info.get('full_name', 'Unknown Player')

        position_players[position].append({
            'player_id': player_id,
            'name': full_name,
            'position': position,
            'team': player_info.get('team', 'FA'),
            'points': pts
        })

    # Sort each position by points descending
    for pos in position_players:
        position_players[pos].sort(key=lambda x: x['points'], reverse=True)

    # Fill roster positions with best available players
    best_lineup = []
    used_players = set()

    for roster_slot in roster_positions:
        if roster_slot == 'BN':
            continue
        
        eligible_positions = []
        if roster_slot == 'FLEX':
            eligible_positions = ['RB', 'WR', 'TE']
        elif roster_slot == 'SUPER_FLEX':
            eligible_positions = ['QB', 'RB', 'WR', 'TE']
        elif roster_slot == 'REC_FLEX':
            eligible_positions = ['WR', 'TE']
        else:
            eligible_positions = [roster_slot]
        
        best_player = None
        for pos in eligible_positions:
            if pos in position_players:
                for player in position_players[pos]:
                    if player['player_id'] not in used_players:
                        if best_player is None or player['points'] > best_player['points']:
                            best_player = player
                        # Since list is sorted, the first available player for this pos is the best for this pos
                        # But we need to compare across eligible positions (e.g. RB vs WR for FLEX)
                        break 
        
        if best_player:
            used_players.add(best_player['player_id'])
            best_lineup.append({
                'slot': roster_slot,
                'player': best_player['name'],
                'team': best_player['team'],
                'position': best_player['position'],
                'points': best_player['points']
            })

    total_points = sum(p['points'] for p in best_lineup)
    return {
        "week": week,
        "points": round(total_points, 1),
        "lineup": best_lineup
    }


def generate_season_stats_json():
    """Generate season statistics for all leagues."""
    print("\nGenerating Season Statistics...")
    ensure_directories()
    
    for league_key, league_config in LEAGUES.items():
        stats = calculate_season_stats(league_config['id'], league_config['name'])
        
        if stats:
            # Save JSON files
            filename = f"season_stats_{league_key}.json"
            save_json(stats, f"{OUTPUT_DIR}/{filename}")
            save_json(stats, f"{ASTRO_DATA_DIR}/{filename}")
    
    print("\n✅ Season statistics generated successfully!")


if __name__ == "__main__":
    generate_season_stats_json()
