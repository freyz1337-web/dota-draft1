"""Список матчей Dota 2, которые есть на Polymarket.

Бот присылает только такие матчи. Источники:
  • Polymarket US (gateway.polymarket.us) — открывается из Польши;
  • Polymarket (gamma-api.polymarket.com) — если доступен (в Польше обычно заблокирован).
Только чтение публичных данных, ничего не покупается.
"""
import json
import re
import time
import unicodedata

import requests

US = "https://gateway.polymarket.us"
COM = "https://gamma-api.polymarket.com"
DOTA_SERIES_US = 64  # серия «dota-2» в Polymarket US
S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
_cache = {"t": 0, "pairs": None, "sources": [], "errors": {}, "down_until": {}}


def norm(name):
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(team|esports?|gaming|club|gg)\b", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def same_team(a, b):
    na, nb = norm(a), norm(b)
    if len(na) < 3 or len(nb) < 3:
        return na == nb and na != ""
    return na == nb or na in nb or nb in na


def _us_pairs():
    for attempt in range(3):  # сайт иногда отвечает с ошибкой — пробуем ещё пару раз
        try:
            r = S.get(US + "/v1/events", params={"seriesId": DOTA_SERIES_US, "active": "true", "closed": "false",
                                                 "limit": 200}, timeout=20)
            r.raise_for_status()
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(3)
    pairs = []
    for e in r.json().get("events", []):
        for m in e.get("markets") or []:
            if m.get("closed"):
                continue
            sides = [s.get("description") or (s.get("team") or {}).get("name") for s in m.get("marketSides") or []]
            if len(sides) == 2 and all(sides):
                pairs.append((sides[0], sides[1], e.get("title")))
    return pairs


def _com_pairs():
    pairs = []
    for offset in range(0, 1000, 200):
        r = S.get(COM + "/events", params={"tag_slug": "dota-2", "closed": "false", "active": "true",
                                           "limit": 200, "offset": offset}, timeout=8)
        r.raise_for_status()
        page = r.json()
        for e in page:
            for m in e.get("markets") or []:
                if m.get("closed"):
                    continue
                try:
                    outs = json.loads(m["outcomes"])
                except Exception:
                    continue
                if len(outs) == 2:
                    pairs.append((outs[0], outs[1], e.get("title")))
        if len(page) < 200:
            break
    return pairs


def pairs():
    """Пары команд из открытых рынков Dota 2 (кэш на 2 минуты). None — ни один источник не ответил."""
    now = time.time()
    if now - _cache["t"] < 120 and _cache["pairs"] is not None:
        return _cache["pairs"]
    out, ok = [], []
    for name, fn in (("Polymarket US", _us_pairs), ("Polymarket", _com_pairs)):
        if _cache["down_until"].get(name, 0) > now:
            continue
        try:
            out += fn()
            ok.append(name)
            _cache["errors"].pop(name, None)
        except Exception as e:
            _cache["errors"][name] = str(e)[:100]
            # Polymarket US обычно доступен — повторяем через 2 минуты; .com в Польше заблокирован — раз в полчаса
            _cache["down_until"][name] = now + (60 if name == "Polymarket US" else 30 * 60)
            print(f"{name} недоступен:", e)
    if ok:
        _cache.update(t=now, pairs=out, sources=ok, good=out, good_t=now)
    elif _cache.get("good") is not None and now - _cache.get("good_t", 0) < 30 * 60:
        # сайт на минуту не ответил — берём последний удачный список (матчи на рынке висят часами)
        _cache.update(t=now, pairs=_cache["good"], sources=["последний список"])
    else:
        _cache.update(t=now, pairs=None, sources=[])
    return _cache["pairs"]


def has_match(team_r, team_d):
    """True/False — есть ли матч на Polymarket; None — Polymarket недоступен."""
    ps = pairs()
    if ps is None:
        return None
    return any((same_team(a, team_r) and same_team(b, team_d)) or (same_team(b, team_r) and same_team(a, team_d))
               for a, b, _ in ps)


def status():
    if _cache["pairs"] is None:
        return "недоступен (" + "; ".join(f"{k}: {v}" for k, v in _cache["errors"].items()) + ")"
    return f"доступен ({', '.join(_cache['sources'])}), матчей Dota 2 на рынке: {len({(a, b) for a, b, _ in _cache['pairs']})}"
