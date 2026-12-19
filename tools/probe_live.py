import json, requests, collections
r = requests.get("https://api.opendota.com/api/live", timeout=30)
print("HTTP", r.status_code)
games = r.json()
print("всего live-игр:", len(games))
lg = [g for g in games if g.get("league_id")]
print("с league_id:", len(lg))
print("ключи игры:", sorted(games[0].keys()) if games else None)
for g in lg[:6]:
    pl = g.get("players") or []
    print(json.dumps({k: g.get(k) for k in ("match_id", "league_id", "team_name_radiant", "team_name_dire", "radiant_team_id",
          "dire_team_id", "game_time", "activate_time", "deactivate_time", "radiant_score", "dire_score", "series_type",
          "average_mmr", "spectators", "radiant_series_wins", "dire_series_wins")}, ensure_ascii=False))
    print("   игроки:", [(p.get("team"), p.get("hero_id"), p.get("is_pro"), p.get("name")) for p in pl][:10])
print("типы:", collections.Counter((bool(g.get("league_id")), bool(g.get("team_name_radiant"))) for g in games))
