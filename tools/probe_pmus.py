import json, requests
G = "https://gateway.polymarket.us"
def get(path, **p):
    r = requests.get(G + path, params=p, timeout=20); print("\n=====", r.url, "->", r.status_code)
    try: return r.json()
    except Exception: print(r.text[:200]); return None
sp = get("/v1/sports") or {}
print("sports:", [(s["sport"], s.get("series"), s.get("tags")) for s in sp.get("sports", [])])
cat = get("/v1/categories") or {}
print("tabs:", [(t["slug"], t["type"]) for t in cat.get("tabs", [])])
dota = [s for s in sp.get("sports", []) if "dota" in s["sport"].lower() or s["sport"].lower() in ("dota2", "dota-2", "d2")]
print("dota sport:", dota)
tries = [("/v1/events", {"active": "true", "closed": "false", "limit": 100})]
for s in dota:
    tries += [("/v1/events", {"seriesId": s.get("series"), "active": "true", "closed": "false", "limit": 100}),
              ("/v1/events", {"tagId": s.get("tags"), "active": "true", "closed": "false", "limit": 100}),
              ("/v1/events", {"sport": s["sport"], "active": "true", "closed": "false", "limit": 100}),
              ("/v1/events", {"league": s["sport"], "active": "true", "closed": "false", "limit": 100}),
              ("/v1/events", {"seriesSlug": s["sport"], "active": "true", "closed": "false", "limit": 100})]
for path, p in tries:
    j = get(path, **p) or {}
    ev = j.get("events", [])
    print("events:", len(ev), "dota-like:", [e["title"] for e in ev if "dota" in json.dumps(e).lower()][:15])
    print("series:", sorted({str(e.get("seriesSlug")) for e in ev})[:30])
    d = [e for e in ev if "dota" in (e.get("seriesSlug") or "").lower() or "dota" in (e.get("ticker") or "").lower()]
    if d:
        e = d[0]
        print(json.dumps({k: e.get(k) for k in ("title", "slug", "seriesSlug", "startTime", "active", "closed", "period", "elapsed")}, ensure_ascii=False))
        for m in e.get("markets", [])[:8]:
            print(json.dumps({k: m.get(k) for k in ("question", "slug", "sportsMarketType", "marketType", "active", "closed", "outcomes", "outcomePrices")}, ensure_ascii=False)[:500])
            print("   sides:", [(x.get("description"), x.get("price"), (x.get("team") or {}).get("name")) for x in m.get("marketSides", [])])
        sl = e["markets"][0]["slug"]
        for pp in (f"/v1/markets/{sl}/book", f"/v1/markets/{sl}/bbo", f"/v1/markets/book", f"/v1/markets/bbo"):
            jj = get(pp, slug=sl) if pp.endswith(("book", "bbo")) and "/markets/" + sl not in pp else get(pp)
            print(json.dumps(jj, ensure_ascii=False)[:700])
        break
