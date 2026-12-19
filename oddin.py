"""Кэфы Oddin.gg через OddiWire (бесплатно: 100 запросов в день, 20 в минуту).

Берём только то, что нужно для решения по одной карте: победа на карте и основная линия тотала фрагов.
По правилам сервиса кэфы только для личного использования и не хранятся: сохраняется лишь кэф сделанной ставки.
"""
import os
import re
import time

import requests

from polymarket import same_team

URL = "https://oddiwire.com/v1/fixtures"
KEY_FILE = "oddiwire_key.txt"
DAILY_LIMIT = 90          # оставляем запас от бесплатных 100 в день
S = requests.Session()
_cache = {"t": 0, "events": None, "error": None, "day": "", "calls": 0}


def key():
    k = os.environ.get("ODDIWIRE_KEY")
    if not k and os.path.exists(KEY_FILE):
        k = open(KEY_FILE, encoding="utf-8-sig", errors="ignore").read().strip().strip('"')
    return k or None


def events():
    """Все события (кэш 60 секунд, не больше 90 запросов в день)."""
    now = time.time()
    if now - _cache["t"] < 60 and _cache["events"] is not None:
        return _cache["events"]
    k = key()
    if not k:
        _cache["error"] = "нет ключа OddiWire"
        return None
    day = time.strftime("%Y-%m-%d")
    if _cache["day"] != day:
        _cache.update(day=day, calls=0)
    if _cache["calls"] >= DAILY_LIMIT:
        _cache["error"] = "дневной лимит запросов OddiWire исчерпан"
        return _cache["events"]
    try:
        _cache["calls"] += 1
        r = S.get(URL, headers={"x-api-key": k}, timeout=20)
        if r.status_code == 429:
            _cache["error"] = "OddiWire: слишком много запросов, попробую позже"
            return _cache["events"]
        r.raise_for_status()
        _cache.update(t=now, events=r.json().get("events", []), error=None)
    except Exception as e:
        _cache["error"] = "OddiWire недоступен: " + str(e)[:80]
        print(_cache["error"])
    return _cache["events"]


def _price(sel):
    try:
        return float(sel["price"]) if sel.get("status", "TRADING") == "TRADING" else None
    except (TypeError, ValueError, KeyError):
        return None


def map_odds(team_r, team_d, map_no):
    """Кэфы на карту map_no: {"win": (кэф Radiant, кэф Dire), "kills": (линия, ТБ, ТМ), "live": bool} или {"error": ...}."""
    if not map_no:
        return {"error": "номер карты неизвестен"}
    evs = events()
    if evs is None:
        return {"error": _cache["error"] or "OddiWire недоступен"}
    ev = None
    for e in evs:
        if "DOTA2" != (e.get("sport") or "").upper():
            continue
        h, a = e.get("home"), e.get("away")
        if (same_team(h, team_r) and same_team(a, team_d)) or (same_team(a, team_r) and same_team(h, team_d)):
            ev = e
            break
    if not ev:
        return {"error": "этого матча нет в линии Oddin"}
    out = {"live": any(m.get("in_play") for m in ev.get("markets", []))}
    best = None
    for m in ev.get("markets", []):
        if m.get("status") != "OPEN":
            continue
        name = m.get("market") or ""
        sels = m.get("selections") or []
        if name.startswith(f"Map {map_no} Winner") and len(sels) == 2:
            pr = {s["name"]: _price(s) for s in sels}
            r = next((p for n, p in pr.items() if same_team(n, team_r)), None)
            d = next((p for n, p in pr.items() if same_team(n, team_d)), None)
            if r and d:
                out["win"] = (r, d)
        elif name == f"Total Kills - Map {map_no}" and len(sels) == 2:
            over = next((s for s in sels if s["name"].lower().startswith("over")), None)
            under = next((s for s in sels if s["name"].lower().startswith("under")), None)
            if over and under and _price(over) and _price(under):
                line = float(re.findall(r"\d+(?:\.\d+)?", over["name"])[0])
                po, pu = _price(over), _price(under)
                if best is None or abs(po - pu) < abs(best[1] - best[2]):  # основная линия — где кэфы ближе всего
                    best = (line, po, pu)
    if best:
        out["kills"] = best
    if "win" not in out and "kills" not in out:
        out["error"] = "на эту карту сейчас нет открытых кэфов"
    return out


def status():
    if not key():
        return "нет ключа"
    return (_cache["error"] or "работает") + f", запросов сегодня: {_cache['calls']} из {DAILY_LIMIT}"
