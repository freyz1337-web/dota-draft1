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
keep=set(map(str,json.load(open("market_ids.json"))))
fail=0
for n,i in enumerate(json.load(open("fixture_ids.json"))):
    r=None
    for k in range(3):
        try: r=S.get(A+"/historical-odds",params=dict(fixtureId=i,bookmakers="bcgame,unibet,1xbet",apiKey=K),timeout=90)
        except Exception as e: print("net",str(e)[:60]);time.sleep(5);continue
        if r.status_code!=429 or "LIMIT_EXCEEDED" in r.text: break
        try:w=r.json().get("error",r.json()).get("retryMs",8000)/1000
        except Exception:w=8
        time.sleep(min(w+1,60))
    if r is None: continue
    print(n,i,r.status_code,len(r.content),r.text[:150] if r.status_code!=200 else "",flush=True)
    if "REQUEST_LIMIT" in r.text[:400]: break
    if r.status_code==200:
        d=r.json();o={}
        for b,v in d["bookmakers"].items():
            o[b]={m:{oc:[[q["createdAt"],q["price"],int(bool(q["active"]))] for q in y["players"].get("0",[])] for oc,y in x["outcomes"].items()} for m,x in v["markets"].items() if m in keep}
        save("o_"+i,o)
    time.sleep(5.1)
