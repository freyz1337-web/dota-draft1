import collect,kills_model,json
r=kills_model.run(collect.get);print(r and r["matches"])
L=[g for g in collect.get("/live") if g.get("league_id")]
print(len(L))
for g in L[:8]:
    print({k:g.get(k) for k in("match_id","league_id","team_id_radiant","team_id_dire","team_name_radiant","series_id","game_time")},type(g["match_id"]).__name__,[(p.get("account_id"),p.get("hero_id"),p.get("team")) for p in g.get("players",[])][:3],sum(bool(p.get("account_id")) for p in g.get("players",[])))
