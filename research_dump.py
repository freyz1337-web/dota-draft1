import requests,time,os,json
open("pro_dump.jsonl.gz","w").write("x")
KEY=os.environ.get("OPENDOTA_API_KEY")
print("key",bool(KEY))
def t(u,p=None):
    a=time.time()
    try:
        p=dict(p or {})
        if KEY:p["api_key"]=KEY
        r=requests.get("https://api.opendota.com/api"+u,params=p,timeout=60);print(u,str(p.get("sql"))[:110],r.status_code,len(r.content),round(time.time()-a,1),dict((k,v) for k,v in r.headers.items() if "limit" in k.lower()),r.text[:250].replace("\n"," "),flush=True)
    except Exception as e:print(u,"ERR",str(e)[:120],round(time.time()-a,1),flush=True)
    time.sleep(1.5)
t("/explorer",{"sql":"select 1 as a"})
n=int(time.time());a=n-3*86400
t("/explorer",{"sql":f"select match_id,start_time,radiant_win from matches where start_time>{a} limit 5"})
t("/explorer",{"sql":f"select match_id,start_time,radiant_win,duration,radiant_score,dire_score,leagueid,picks_bans from matches where start_time>={a} and start_time<{n}"})
t("/explorer",{"sql":f"select p.match_id,p.hero_id,p.account_id from player_matches p join matches m using(match_id) where m.start_time>={a} and m.start_time<{n}"})
t("/proMatches");t("/metadata")
