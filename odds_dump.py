import os,json,time,requests
os.makedirs("raw",exist_ok=True)
K=os.environ.get("ODDSPAPI_KEY");print("key",bool(K));S=requests.Session();A="https://api.oddspapi.io/v4"
def call(p,**q):
    for i in range(4):
        r=S.get(A+p,params=dict(q,apiKey=K),timeout=60)
        print(p,q,r.status_code,len(r.content),r.text[:160].replace("\n"," ") if r.status_code!=200 else "",flush=True)
        if r.status_code==429:
            try:w=r.json().get("error",r.json()).get("retryMs",8000)/1000
            except Exception:w=8
            time.sleep(min(w+1,60));continue
        time.sleep(5.2 if "hist" in p else 1.5)
        return r.json() if r.status_code==200 else None
def save(n,d):json.dump(d,open(f"raw/{n}.json","w"))
save("bookmakers",call("/bookmakers"))
f=call("/fixtures",sportId=16,**{"from":"2026-12-22","to":"2026-12-30"});save("fix_1222",f)
def pick(t,k=0):
    g=[x for x in f if t in (x["tournamentName"] or "") and x["statusName"]=="Finished" and x["externalProviders"].get("oddinId")];return g[len(g)//2+k] if g else None
for t,bs in(("EPL Masters",("pinnacle","1xbet","ggbet,thunderpick","stake,betway","bet365,unibet","parimatch","rivalry,vave","cloudbet,bcgame")),("ESL Challenger",("pinnacle","1xbet","ggbet,thunderpick"))):
    x=pick(t)
    if not x: continue
    print(x["fixtureId"],x["participant1Name"],x["participant2Name"],x["startTime"])
    for b in bs: save(f"h_{x['fixtureId']}_{b.replace(',','-')}",call("/historical-odds",fixtureId=x["fixtureId"],bookmakers=b))
