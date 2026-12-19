import json, requests
G = "https://gamma-api.polymarket.com"
def get(url, **p):
    r = requests.get(url, params=p, timeout=30); print("\n=====", r.url, "->", r.status_code); 
    try: return r.json()
    except Exception: print(r.text[:300]); return None
def show(x, n=3000): print(json.dumps(x, ensure_ascii=False)[:n])
for slug in ("dota-2", "dota2", "esports"):
    ev = get(G + "/events", tag_slug=slug, closed="false", active="true", limit=50)
    if isinstance(ev, list): print("events:", len(ev)); print([e.get("title") for e in ev][:40])
ev = get(G + "/events", tag_slug="dota-2", closed="false", active="true", limit=50) or []
dota = [e for e in ev if isinstance(e, dict)]
if dota:
    e = dota[0]
    show({k: v for k, v in e.items() if k != "markets"}, 1500)
    for m in (e.get("markets") or [])[:8]:
        show({k: m.get(k) for k in ("question", "slug", "groupItemTitle", "outcomes", "outcomePrices", "clobTokenIds", "bestBid", "bestAsk", "lastTradePrice", "active", "closed", "acceptingOrders", "liquidity", "volume", "gameStartTime", "sportsMarketType", "startDate", "endDate")}, 900)
    games = [m for e in dota for m in (e.get("markets") or []) if "game" in (m.get("question") or "").lower()]
    print("\nрынков на отдельные игры:", len(games)); print([m.get("question") for m in games][:30])
    m = (games or dota[0]["markets"])[0]
    tok = json.loads(m["clobTokenIds"])[0]
    show(get("https://clob.polymarket.com/book", token_id=tok), 1500)
    show(get("https://clob.polymarket.com/price", token_id=tok, side="BUY"))
    show(get("https://clob.polymarket.com/price", token_id=tok, side="SELL"))
s = get(G + "/public-search", q="dota 2 game 1 winner")
show(s, 2500)
