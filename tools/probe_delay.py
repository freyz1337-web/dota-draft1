import json, requests, datetime, time
f = lambda t: datetime.datetime.fromtimestamp(t, datetime.UTC).strftime("%H:%M:%S") if t else None
for mid in (9154614287, 9154458889, 9154567640):
    m = requests.get(f"https://api.opendota.com/api/matches/{mid}", timeout=30).json()
    print(mid, m.get("radiant_name") or (m.get("radiant_team") or {}).get("name"), "-", m.get("dire_name") or (m.get("dire_team") or {}).get("name"),
          "| start_time", f(m.get("start_time")), "| длительность", (m.get("duration") or 0) // 60, "мин", "| pre_game", m.get("pre_game_duration"))
live = requests.get("https://api.opendota.com/api/live", timeout=30).json()
now = time.time()
print("сейчас", f(now))
for g in live:
    if g.get("league_id"):
        heroes = sum(1 for p in g.get("players") or [] if p.get("hero_id"))
        print({k: g.get(k) for k in ("match_id", "team_name_radiant", "team_name_dire", "game_time", "delay", "spectators", "activate_time", "deactivate_time", "last_update_time", "lobby_id", "server_steam_id")}, "героев:", heroes,
              "| activate", f(g.get("activate_time")), "| last_update", f(g.get("last_update_time")))
