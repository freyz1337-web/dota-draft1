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
save("account",call("/account"));save("markets",call("/markets",sportId=16))
f=call("/fixtures",sportId=16,**{"from":"2026-12-20","to":"2026-12-29"});save("fix_1220",f)
g=[x for x in f or [] if x.get("hasOdds") and x.get("statusName")=="Finished"];print(len(f or []),len(g))
for x in g[::max(1,len(g)//3)][:3]:
    for b in("pinnacle","1xbet,ggbet,thunderpick"):
        save(f"h_{x['fixtureId']}_{b[:4]}",call("/historical-odds",fixtureId=x["fixtureId"],bookmakers=b))
save("account2",call("/account"))
