"""Пробный запрос к OddsPapi: печатает структуру ответов (без ключа)."""
import json, os, time, datetime
import requests
KEY = os.environ["ODDSPAPI_KEY"]
B = "https://api.oddspapi.io/v4"
def call(path, **p):
    p["apiKey"] = KEY
    r = requests.get(B + path, params=p, timeout=30)
    print(f"\n===== {path} {dict((k, v) for k, v in p.items() if k != 'apiKey')} -> HTTP {r.status_code}")
    time.sleep(1.5)
    try:
        return r.json()
    except Exception:
        print(r.text[:500]); return None
def show(x, n=2500):
    print(json.dumps(x, ensure_ascii=False)[:n])
show(call("/account"))
sp = call("/sports"); show([s for s in (sp or []) if "dota" in json.dumps(s).lower()] if isinstance(sp, list) else sp)
tr = call("/tournaments", sportId=16)
show(tr, 4000)
now = datetime.datetime.now(datetime.UTC)
fx = call("/fixtures", sportId=16, **{"from": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "to": (now + datetime.timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")})
show(fx, 5000)
items = fx if isinstance(fx, list) else (fx or {}).get("data") or []
withodds = [f for f in items if isinstance(f, dict) and f.get("hasOdds")]
print("fixtures:", len(items), "with odds:", len(withodds))
if withodds:
    od = call("/odds", fixtureId=withodds[0]["fixtureId"])
    show(od, 6000)
past = call("/fixtures", sportId=16, **{"from": (now - datetime.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"), "to": (now - datetime.timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")})
pitems = past if isinstance(past, list) else (past or {}).get("data") or []
print("past fixtures:", len(pitems)); show(pitems[:2], 3000)
if pitems:
    show(call("/settlements", fixtureId=pitems[0]["fixtureId"]), 3000)
    show(call("/scores", fixtureId=pitems[0]["fixtureId"]), 3000)
mk = call("/markets", sportId=16)
show([m for m in (mk if isinstance(mk, list) else []) if m.get("marketId") in (161, 167601, 171, 162)] or mk, 3000)
show(call("/bookmakers"), 1500)
