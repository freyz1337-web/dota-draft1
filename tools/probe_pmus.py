import json, requests, collections
G = "https://gateway.polymarket.us"
j = requests.get(G + "/v1/events", params={"seriesId": 64, "active": "true", "closed": "false", "limit": 100}, timeout=20).json()
ev = j["events"]
print("событий:", len(ev))
print("типы рынков:", collections.Counter(m.get("sportsMarketType") for e in ev for m in e.get("markets", [])))
for e in ev[:12]:
    print("\n#", e["title"], e.get("startTime"), "period:", e.get("period"), "elapsed:", e.get("elapsed"))
    for m in e.get("markets", []):
        print("   ", m.get("sportsMarketType"), "|", m.get("slug"), "|", (m.get("question") or "")[:90], "| closed", m.get("closed"),
              "| sides", [(s.get("description"), s.get("long"), s.get("price")) for s in m.get("marketSides", [])])
