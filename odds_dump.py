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
import datetime as D
d=D.date(2026,10,1)
while d<D.date(2026,12,31):
    e=min(d+D.timedelta(9),D.date(2026,12,31));save(f"fix_{d}",call("/fixtures",sportId=16,**{"from":str(d),"to":str(e)}));d=e
