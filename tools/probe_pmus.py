import json, requests
G = "https://gateway.polymarket.us"
def get(path, **p):
    try:
        r = requests.get(G + path, params=p, timeout=20)
    except Exception as e:
        print("\n=====", path, p, "-> ERR", e); return None
    print("\n=====", r.url, "->", r.status_code)
    try: j = r.json()
    except Exception: print(r.text[:200]); return None
    return j
def show(x, n=2500): print(json.dumps(x, ensure_ascii=False)[:n])
show(get("/v1/health"), 300)
for path, p in [("/v1/events", {"limit": 5}), ("/v1/markets", {"limit": 5}), ("/v1/events", {"category": "esports", "limit": 50}),
                ("/v1/markets", {"category": "esports", "limit": 50}), ("/v1/search", {"q": "dota"}), ("/v1/search/events", {"q": "dota 2"}),
                ("/v1/events", {"q": "dota", "limit": 50}), ("/v1/sports", {}), ("/v1/categories", {})]:
    show(get(path, **p), 2500)
