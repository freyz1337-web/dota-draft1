"""Живые цены Polymarket на победу на конкретной карте Dota 2 (рынки «Game N Winner»).

Только чтение цен через открытый API, без ключа. Ничего не покупается.
"""
import json
import re
import time
import unicodedata

import requests

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
S = requests.Session()
_cache = {"t": 0, "events": None, "error": None}


def norm(name):
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(team|esports?|gaming|club|gg)\b", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def same_team(a, b):
    na, nb = norm(a), norm(b)
    if len(na) < 3 or len(nb) < 3:
        return na == nb and na != ""
    return na == nb or na in nb or nb in na


def events():
    """Открытые события Dota 2 (кэш на минуту)."""
    if time.time() - _cache["t"] < 60 and _cache["events"] is not None:
        return _cache["events"]
    try:
        out = []
        for offset in range(0, 1000, 200):  # постранично, чтобы не потерять свежие события
            r = S.get(GAMMA + "/events", params={"tag_slug": "dota-2", "closed": "false", "active": "true",
                                                 "limit": 200, "offset": offset}, timeout=20)
            r.raise_for_status()
            page = r.json()
            out += page
            if len(page) < 200:
                break
        _cache.update(t=time.time(), events=out, error=None)
    except Exception as e:
        _cache.update(t=time.time(), events=[], error="с этого компьютера сайт не открывается (в Польше он заблокирован)")
        print("Polymarket недоступен:", e)
    return _cache["events"]


def has_match(team_r, team_d):
    """Есть ли на Polymarket открытый рынок на матч этих двух команд.
    None — Polymarket недоступен (тогда фильтр не применяем)."""
    evs = events()
    if _cache["error"]:
        return None
    for e in evs:
        for m in e.get("markets") or []:
            if m.get("closed"):
                continue
            try:
                outs = json.loads(m["outcomes"])
            except Exception:
                continue
            if len(outs) == 2 and ((same_team(outs[0], team_r) and same_team(outs[1], team_d)) or
                                   (same_team(outs[1], team_r) and same_team(outs[0], team_d))):
                return True
    return False


def book(token):
    """Лучшая цена покупки (ask), продажи (bid) и объём на лучшей цене покупки."""
    try:
        r = S.get(CLOB + "/book", params={"token_id": token}, timeout=20)
        if r.status_code != 200:
            return None
        j = r.json()
    except Exception:
        return None
    asks = [(float(a["price"]), float(a["size"])) for a in j.get("asks") or []]
    bids = [(float(b["price"]), float(b["size"])) for b in j.get("bids") or []]
    if not asks:
        return None
    ask, size = min(asks)
    bid = max(bids)[0] if bids else None
    return {"ask": ask, "ask_size": size, "bid": bid}


def quote(team_r, team_d, map_no):
    """Цены на победу Radiant/Dire на карте map_no. Возвращает dict или {"error": причина}."""
    if not map_no:
        return {"error": "не удалось определить номер карты"}
    evs = events()
    if _cache["error"]:
        return {"error": "Polymarket недоступен: " + _cache["error"]}
    title = f"Game {map_no} Winner"
    for e in evs:
        for m in e.get("markets") or []:
            if m.get("closed") or not m.get("acceptingOrders") or m.get("groupItemTitle") != title:
                continue
            try:
                outs = json.loads(m["outcomes"])
                toks = json.loads(m["clobTokenIds"])
            except Exception:
                continue
            if len(outs) != 2:
                continue
            if same_team(outs[0], team_r) and same_team(outs[1], team_d):
                ir, idd = 0, 1
            elif same_team(outs[1], team_r) and same_team(outs[0], team_d):
                ir, idd = 1, 0
            else:
                continue
            br, bd = book(toks[ir]), book(toks[idd])
            if not br or not bd:
                return {"error": "на Polymarket нет предложений по этой карте"}
            return {"slug": m.get("slug"), "question": m.get("question"),
                    "r": br, "d": bd}
    return {"error": "на Polymarket нет рынка на эту карту"}
