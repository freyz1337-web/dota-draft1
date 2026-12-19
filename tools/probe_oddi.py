import json, requests, re, collections
for base in ("https://api.oddiwire.com", "https://oddiwire.com/api", "https://oddiwire.com"):
    for path in ("/v1/health", "/v1/fixtures"):
        try:
            r = requests.get(base + path, params={"key": "demo"}, timeout=20)
            print("\n=====", r.url, r.status_code, r.headers.get("content-type"))
            t = r.text
            if "json" not in (r.headers.get("content-type") or ""):
                print(t[:200]); continue
            j = r.json()
            print(json.dumps(j, ensure_ascii=False)[:1200])
            if path == "/v1/fixtures":
                items = j if isinstance(j, list) else (j.get("data") or j.get("fixtures") or [])
                s = json.dumps(items).lower()
                print("всего:", len(items), "| dota:", s.count("dota"))
                dota = [x for x in items if "dota" in json.dumps(x).lower()]
                if dota:
                    print("ПРИМЕР DOTA:", json.dumps(dota[0], ensure_ascii=False)[:3000])
                    names = collections.Counter(re.findall(r'"(?:name|market|market_name|description)":\s*"([^"]+)"', json.dumps(dota, ensure_ascii=False)))
                    print("названия:", [k for k, _ in names.most_common(80)])
        except Exception as e:
            print(base + path, "ERR", e)
