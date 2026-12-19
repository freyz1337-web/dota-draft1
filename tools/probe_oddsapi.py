import json, requests
m = requests.get("https://api.odds-api.io/v3/markets", params={"sport": "esports"}, timeout=20).json()["markets"]
for x in m:
    n = x["name"].lower()
    if "kill" in n or n.endswith(" ml") or n == "ml":
        print(x)
b = requests.get("https://api.odds-api.io/v3/bookmakers", timeout=20).json()
print("всего букмекеров:", len(b))
print([x["name"] for x in b if x.get("active") and any(k in x["name"].lower() for k in ("gg", "1x", "pinn", "bet365", "parik", "betboom", "fonbet", "thunder", "stake", "ps3838", "sts", "fortuna", "betclic", "superbet", "parimatch", "marathon", "melbet", "22bet", "1win", "vulkan", "polymarket"))])
