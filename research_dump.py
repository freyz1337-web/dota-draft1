import os;os.makedirs("docs",exist_ok=True)
import collect,kills_model as k,json,time
r=k.run(collect.get);print(r and r["matches"]);R=k.load();f=lambda t:time.strftime("%F %H:%M",time.gmtime(t));print("без полей",sum(len(x)<14 for x in R.values()),"последний",f(max(x[1] for x in R.values())),len(json.load(open("docs/win.json"))["players"]))
p=collect.get("/proMatches");print("proMatches",[(f(x["start_time"]),x["radiant_name"],x["dire_name"],x["league_name"]) for x in p[:5]])
L=collect.get("/live");print("live лиги",[(g.get("team_name_radiant"),g.get("team_name_dire"),g.get("league_id"),g.get("game_time"),len([1 for q in g.get("players",[]) if q.get("hero_id")])) for g in L if g.get("league_id")])
e=collect.get("/explorer",{"sql":"select max(start_time) a,count(*) n from matches where start_time>%d"%(time.time()-5*86400)});print(e and e.get("rows"))
