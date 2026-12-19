import json, requests, collections
j = requests.get("https://oddiwire.com/v1/fixtures", params={"key": "demo"}, timeout=30).json()
ev = j["events"]
print("видов спорта:", collections.Counter(e["sport"] for e in ev))
dota = [e for e in ev if "DOTA" in e["sport"].upper()]
print("dota событий:", len(dota))
for e in dota[:12]:
    print("\n#", e["sport"], "|", e["league"], "|", e["name"], "|", e["status"], e.get("event_type"), "| score:", json.dumps(e.get("score"))[:200])
    for m in e.get("markets", []):
        sel = [(s["name"], s.get("price"), s.get("status")) for s in m.get("selections", [])]
        print("    ", m["market"], "|", m.get("canonical"), "| in_play", m.get("in_play"), "|", m["status"], "|", sel[:4])
