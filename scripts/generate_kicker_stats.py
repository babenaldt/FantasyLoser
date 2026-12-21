#!/usr/bin/env python3
"""
Generate kicker statistics from nflverse weekly player stats.
"""

import json
import os
from datetime import datetime
import nflreadpy as nfl
import pandas as pd
from core_data import calculate_fantasy_points, SCORING_PRESETS
# from player_detail_generator import generate_player_detail_page

SEASON = 2026

PLAYOFF_ROUND_NAMES = {
    19: 'Wild Card', 20: 'Divisional', 21: 'Conference', 22: 'Super Bowl'
}


def generate_kicker_stats():
    """Generate comprehensive kicker statistics."""
    print("Loading data from nflverse...")
    
    current_season = SEASON
    print(f"Using season: {current_season}")
    
    try:
        player_stats = nfl.load_player_stats([current_season]).to_pandas()
        rosters = nfl.load_rosters([current_season]).to_pandas()
    except Exception as e:
        print(f"Warning: No data for {current_season}: {e}")
        output = {'season': current_season, 'generated_at': datetime.now().isoformat(), 'players': []}
        output_path = 'website/public/data/kicker_stats.json'
        with open(output_path, 'w') as f:
            json.dump(output, f, indent=2)
        print(f"Created empty kicker_stats.json (preseason)")
        return
    
    # Use each kicker's own rows. Team totals would credit every kicker on a
    # roster with the whole team's kicks, whoever took them.
    kickers = player_stats[player_stats['position'] == 'K'].sort_values('week').copy()
    kickers['player_name'] = kickers['player_display_name']
    kick_cols = [c for c in kickers.columns if c.startswith(('fg_made', 'pat_'))]
    kick_cols = [c for c in kick_cols if pd.api.types.is_numeric_dtype(kickers[c])]
    kick_cols += ['fg_att', 'fg_missed']
    kickers[kick_cols] = kickers[kick_cols].fillna(0)
    birth_dates = {
        pid: bd for pid, bd in zip(rosters['gsis_id'], rosters['birth_date'])
        if pid and pd.notna(bd)
    }
    
    print(f"Found {kickers['player_id'].nunique()} kickers")
    
    kicker_stats = kickers[kickers['season_type'] == 'REG']
    post_kicker_stats = kickers[kickers['season_type'] == 'POST']
    
    # Build player data structure
    players_dict = {}
    
    for _, row in kicker_stats.iterrows():
        player_id = row['player_id']
        
        if player_id not in players_dict:
            players_dict[player_id] = {
                'player_name': row['player_name'],
                'player_id': player_id,
                'position': 'K',
                'team': row['team'],
                'birth_date': str(birth_dates[player_id]) if player_id in birth_dates else None,
                'games_played': 0,
                'total_points': 0,
                'weekly_stats': []
            }
        
        player = players_dict[player_id]
        player['team'] = row['team']  # rows run in week order: latest team wins
        
        # Calculate fantasy points using distance-based FG scoring
        raw_stats = {
            'fg_0_19': row['fg_made_0_19'],
            'fg_20_29': row['fg_made_20_29'],
            'fg_30_39': row['fg_made_30_39'],
            'fg_40_49': row['fg_made_40_49'],
            'fg_50_59': row['fg_made_50_59'],
            'fg_60_plus': row['fg_made_60_'],
            'fg_missed': row['fg_missed'],
            'pat_made': row['pat_made'],
            'pat_missed': row['pat_missed']
        }
        
        weekly_points = calculate_fantasy_points(raw_stats, SCORING_PRESETS['ppr'])
        
        player['weekly_stats'].append({
            'week': int(row['week']),
            'opponent': row['opponent_team'],
            'points': round(weekly_points, 2),
            'raw_stats': {
                'fg_0_19': int(row['fg_made_0_19']),
                'fg_20_29': int(row['fg_made_20_29']),
                'fg_30_39': int(row['fg_made_30_39']),
                'fg_40_49': int(row['fg_made_40_49']),
                'fg_50_59': int(row['fg_made_50_59']),
                'fg_60_plus': int(row['fg_made_60_']),
                'fg_missed': int(row['fg_missed']),
                'fg_att': int(row['fg_att']),
                'pat_made': int(row['pat_made']),
                'pat_missed': int(row['pat_missed']),
                'pat_att': int(row['pat_att'])
            }
        })
        
        player['games_played'] += 1
        player['total_points'] += weekly_points
    
    # Process postseason data
    if post_kicker_stats is not None and len(post_kicker_stats) > 0:
        print("Processing postseason kicker stats...")
        for _, row in post_kicker_stats.iterrows():
            pid = row['player_id']
            if pid not in players_dict:
                continue
            raw = {
                'fg_0_19': int(row.get('fg_made_0_19', 0) or 0),
                'fg_20_29': int(row.get('fg_made_20_29', 0) or 0),
                'fg_30_39': int(row.get('fg_made_30_39', 0) or 0),
                'fg_40_49': int(row.get('fg_made_40_49', 0) or 0),
                'fg_50_59': int(row.get('fg_made_50_59', 0) or 0),
                'fg_60_plus': int(row.get('fg_made_60_', 0) or 0),
                'fg_missed': int(row.get('fg_missed', 0) or 0),
                'fg_att': int(row.get('fg_att', 0) or 0),
                'pat_made': int(row.get('pat_made', 0) or 0),
                'pat_missed': int(row.get('pat_missed', 0) or 0),
                'pat_att': int(row.get('pat_att', 0) or 0),
            }
            pts = calculate_fantasy_points(raw, SCORING_PRESETS['ppr'])
            if 'postseason' not in players_dict[pid]:
                players_dict[pid]['postseason'] = {'games_played': 0, 'total_points': 0, 'weekly_stats': []}
            players_dict[pid]['postseason']['weekly_stats'].append({
                'week': int(row['week']),
                'opponent': row.get('opponent_team', 'N/A'),
                'points': round(pts, 2),
                'round': PLAYOFF_ROUND_NAMES.get(int(row['week']), f"Week {int(row['week'])}"),
                'raw_stats': raw
            })
            players_dict[pid]['postseason']['total_points'] += pts
            players_dict[pid]['postseason']['games_played'] += 1

    # Convert to list and calculate aggregate stats
    players = []
    for player_id, player_data in players_dict.items():
        # Sort weekly stats by week
        player_data['weekly_stats'].sort(key=lambda x: x['week'])
        
        # Calculate aggregate stats
        total_fg_made = sum(
            w['raw_stats']['fg_0_19'] + w['raw_stats']['fg_20_29'] + 
            w['raw_stats']['fg_30_39'] + w['raw_stats']['fg_40_49'] + 
            w['raw_stats']['fg_50_59'] + w['raw_stats']['fg_60_plus']
            for w in player_data['weekly_stats']
        )
        total_fg_att = sum(w['raw_stats']['fg_att'] for w in player_data['weekly_stats'])
        total_pat_made = sum(w['raw_stats']['pat_made'] for w in player_data['weekly_stats'])
        total_pat_att = sum(w['raw_stats']['pat_att'] for w in player_data['weekly_stats'])
        
        player_data['aggregate_stats'] = {
            'fg_0_19': sum(w['raw_stats']['fg_0_19'] for w in player_data['weekly_stats']),
            'fg_20_29': sum(w['raw_stats']['fg_20_29'] for w in player_data['weekly_stats']),
            'fg_30_39': sum(w['raw_stats']['fg_30_39'] for w in player_data['weekly_stats']),
            'fg_40_49': sum(w['raw_stats']['fg_40_49'] for w in player_data['weekly_stats']),
            'fg_50_59': sum(w['raw_stats']['fg_50_59'] for w in player_data['weekly_stats']),
            'fg_60_plus': sum(w['raw_stats']['fg_60_plus'] for w in player_data['weekly_stats']),
            'total_fg_made': total_fg_made,
            'total_fg_att': total_fg_att,
            'total_fg_missed': sum(w['raw_stats']['fg_missed'] for w in player_data['weekly_stats']),
            'fg_pct': round(total_fg_made / total_fg_att * 100, 1) if total_fg_att > 0 else 0,
            'total_pat_made': total_pat_made,
            'total_pat_att': total_pat_att,
            'total_pat_missed': sum(w['raw_stats']['pat_missed'] for w in player_data['weekly_stats']),
            'pat_pct': round(total_pat_made / total_pat_att * 100, 1) if total_pat_att > 0 else 0
        }
        
        # Calculate Age
        age = '-'
        if player_data.get('birth_date'):
            try:
                bd_str = str(player_data['birth_date']).split(' ')[0]
                birth_date = datetime.strptime(bd_str, '%Y-%m-%d')
                today = datetime.today()
                age = today.year - birth_date.year - ((today.month, today.day) < (birth_date.month, birth_date.day))
            except (ValueError, TypeError):
                pass
        
        player_data['nfl_stats'] = {
            'age': age
        }

        player_data['avg_points'] = round(player_data['total_points'] / player_data['games_played'], 2) if player_data['games_played'] > 0 else 0
        player_data['total_points'] = round(player_data['total_points'], 2)
        
        # Finalize postseason
        ps = player_data.get('postseason')
        if ps and ps['games_played'] > 0:
            ps['avg_points_per_game'] = round(ps['total_points'] / ps['games_played'], 2)
            ps['total_points'] = round(ps['total_points'], 2)
            ps['weekly_stats'].sort(key=lambda x: x['week'])
        else:
            player_data['postseason'] = None

        players.append(player_data)
    
    # Sort by total points
    players.sort(key=lambda x: x['total_points'], reverse=True)
    
    print(f"Calculated stats for {len(players)} kickers")
    
    # Create output structure
    output = {
        'season': current_season,
        'generated_at': datetime.now().isoformat(),
        'players': players
    }
    
    # Write to JSON file
    output_path = 'website/public/data/kicker_stats.json'
    with open(output_path, 'w') as f:
        json.dump(output, f, indent=2)
    
    print(f"Kicker stats written to {output_path}")
    
    # Generate individual player pages (DEPRECATED - Now handled by Astro)
    # print("Generating individual kicker pages...")
    # website_public_dir = "website/public"
    # if not os.path.exists(website_public_dir):
    #     os.makedirs(website_public_dir)

    # for player in players:
    #     # Calculate age
    #     age = '-'
    #     if player.get('birth_date'):
    #         try:
    #             # Handle both "YYYY-MM-DD" and "YYYY-MM-DD HH:MM:SS" formats
    #             bd_str = str(player['birth_date']).split(' ')[0]
    #             birth_date = datetime.strptime(bd_str, '%Y-%m-%d')
    #             today = datetime.today()
    #             age = today.year - birth_date.year - ((today.month, today.day) < (birth_date.month, birth_date.day))
    #         except (ValueError, TypeError):
    #             pass

    #     # Prepare data for detail page
    #     player_data = {
    #         'position': 'K',
    #         'team': player['team'],
    #         'total_points': player['total_points'],
    #         'avg_ppg': player['avg_points'],
    #         'games': player['games_played'],
    #         'consistency': 0,
    #         'nfl_stats': {'age': age}
    #     }
    #     weekly_performances = {wp['week']: wp['points'] for wp in player['weekly_stats']}
    #     
    #     generate_player_detail_page(
    #         player['player_name'], 
    #         player_data, 
    #         weekly_performances, 
    #         output_dir=website_public_dir
    #     )
    
    # Print top 10 kickers
    print("\nTop 10 Kickers:")
    for i, player in enumerate(players[:10], 1):
        print(f"{i}. {player['player_name']} ({player['team']}) - {player['total_points']} pts, {player['avg_points']} PPG")

if __name__ == '__main__':
    generate_kicker_stats()
