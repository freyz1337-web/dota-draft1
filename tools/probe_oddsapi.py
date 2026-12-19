import json, requests
for base in ("https://api.odds-api.io/v3", "https://api.odds-api.io/v2"):
    for path, p in (("/sports", {}), ("/bookmakers", {}), ("/markets", {}), ("/markets", {"sport": "esports"})):
        try:
            r = requests.get(base + path, params=p, timeout=20)
            print("\n=====", r.url, r.status_code)
            t = r.text
            low = t.lower()
            print(t[:600])
            if "/markets" in path:
                for kw in ("kill", "total", "map"):
                    import re
                    hits = sorted(set(re.findall(r'"[^"]*' + kw + r'[^"]*"', low)))[:40]
                    print(kw, "->", hits)
            if "/bookmakers" in path:
                print("parik" in low, "ggbet" in low or "gg.bet" in low, "pinnacle" in low, "1xbet" in low, "betboom" in low)
        except Exception as e:
            print(base + path, "ERR", e)
