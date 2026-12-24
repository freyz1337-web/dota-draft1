import gzip,json,os,time,requests
KEY=os.environ.get("OPENDOTA_API_KEY") or None
S=requests.Session()
def sql(q):
    for i in range(4):
        try:
            p={"sql":q}
            if KEY:p["api_key"]=KEY
            r=S.get("https://api.opendota.com/api/explorer",params=p,timeout=90)
            if r.status_code==200 and not r.json().get("err"): time.sleep(1.2); return r.json()["rows"]
            print(r.status_code,r.text[:200],flush=True)
        except Exception as e: print("err",str(e)[:150],flush=True)
        time.sleep(8*(i+1))
    return None
f=gzip.open("pro_dump.jsonl.gz","wt")
end=int(time.time());lo=1748736000 # 2025-06-01
T0=time.time();tot=0
def chunk(a,b):
    global tot
    ms=sql(f"select m.match_id,m.start_time,m.radiant_win,m.duration,m.radiant_score,m.dire_score,m.radiant_team_id,m.dire_team_id,m.leagueid,l.tier,m.series_id,m.series_type,m.first_blood_time,m.picks_bans from matches m left join leagues l using(leagueid) where m.start_time>={a} and m.start_time<{b}")
    ps=sql(f"select p.match_id,p.player_slot,p.hero_id,p.account_id,p.kills,p.deaths,p.lane_role,p.net_worth from player_matches p join matches m using(match_id) where m.start_time>={a} and m.start_time<{b}")
    if ms is None or ps is None:
        if b-a>86400*1.5:
            c=(a+b)//2;chunk(a,c);chunk(c,b)
        else: print("skip",a,b)
        return
    by={}
    for p in ps: by.setdefault(p["match_id"],[]).append([p["player_slot"],p["hero_id"],p["account_id"],p["kills"],p["deaths"],p["lane_role"],p["net_worth"]])
    for m in ms:
        m["pl"]=sorted(by.get(m["match_id"],[]),key=lambda x:x[0])
        pb=m.pop("picks_bans") or []
        m["pb"]=[[int(bool(x.get("is_pick"))),x.get("hero_id"),x.get("team"),x.get("order")] for x in pb] if isinstance(pb,list) else []
        f.write(json.dumps(m,separators=(",",":"))+"\n");tot+=1
    print(time.strftime("%F",time.gmtime(a)),len(ms),len(ps),tot,int(time.time()-T0),flush=True)
b=end
while b>lo and time.time()-T0<48*60:
    a=max(lo,b-7*86400);chunk(a,b);b=a
f.close()
