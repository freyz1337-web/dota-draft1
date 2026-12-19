#!/usr/bin/env python3
"""Собирает матчи OpenDota в SQLite (data.sqlite) и выгружает статистику по патчам в docs/data.json."""
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timezone

import requests

API = "https://api.opendota.com/api"
KEY = os.environ.get("OPENDOTA_API_KEY") or None
PAUSE = 1.1  # лимит бесплатного доступа около 60 запросов в минуту
MAX_PRO = int(os.environ.get("MAX_PRO", "500"))            # новых про-матчей за запуск
MAX_PUB_PAGES = int(os.environ.get("MAX_PUB_PAGES", "120"))  # страниц публичных матчей за запуск
MIN_RANK = int(os.environ.get("MIN_RANK", "70"))           # 70 = Divine 0 и выше
SINCE_PATCH = os.environ.get("SINCE_PATCH", "7.42")        # с какого патча собирать
SINCE_DATE = os.environ.get("SINCE_DATE", "2026-11-19")    # запасная дата, если патча нет в списке
DEADLINE = time.time() + 100 * 60
OUT = "docs/data.json"
S = requests.Session()


def get(path, params=None):
    params = dict(params or {})
    if KEY:
        params["api_key"] = KEY
    for i in range(6):
        if time.time() > DEADLINE:
            return None
        try:
            r = S.get(API + path, params=params, timeout=30)
        except requests.RequestException as e:
            print("сеть:", e)
            time.sleep(5)
            continue
        if r.status_code == 200:
            time.sleep(PAUSE)
            return r.json()
        if r.status_code == 429:
            time.sleep(20 * (i + 1))
            continue
        print("HTTP", r.status_code, path)
        time.sleep(5)
    return None


def hero_ids(v):
    """Герои приходят то списком, то строкой вида '[119,12]' или '119,12'."""
    if isinstance(v, list):
        return [int(x) for x in v]
    return [int(x) for x in re.findall(r"\d+", str(v))]


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def load_patches():
    raw = get("/constants/patch") or []
    pl = []
    for p in raw:
        try:
            pl.append({"name": str(p["name"]), "ts": ts(p["date"])})
        except Exception:
            pass
    return sorted(pl, key=lambda p: p["ts"])


def patch_of(pl, t):
    name = None
    for p in pl:
        if p["ts"] <= t:
            name = p["name"]
        else:
            break
    return name


def db():
    con = sqlite3.connect("data.sqlite")
    con.execute("create table if not exists matches(match_id integer primary key, start_time integer,"
                " radiant_win integer, radiant text, dire text, source text, rank_tier integer)")
    return con


def collect_pro(con, since):
    have = {r[0] for r in con.execute("select match_id from matches")}
    cursor, added = None, 0
    while added < MAX_PRO:
        page = get("/proMatches", {"less_than_match_id": cursor} if cursor else None)
        if not page:
            break
        cursor = min(m["match_id"] for m in page)
        old = False
        for m in page:
            if m["start_time"] < since:
                old = True
                continue
            if m["match_id"] in have:
                continue
            d = get(f"/matches/{m['match_id']}")
            if not d or not d.get("players") or d.get("radiant_win") is None:
                continue
            rad = [p["hero_id"] for p in d["players"] if p.get("isRadiant")]
            dire = [p["hero_id"] for p in d["players"] if not p.get("isRadiant")]
            if len(rad) != 5 or len(dire) != 5 or 0 in rad + dire:
                continue
            con.execute("insert or ignore into matches values(?,?,?,?,?,?,?)",
                        (m["match_id"], m["start_time"], int(d["radiant_win"]),
                         json.dumps(rad), json.dumps(dire), "pro", None))
            have.add(m["match_id"])
            added += 1
            if added >= MAX_PRO:
                break
        con.commit()
        if old:
            break
    print("про-матчей добавлено:", added)


def collect_public(con, since):
    cursor, added = None, 0
    for _ in range(MAX_PUB_PAGES):
        params = {"min_rank": MIN_RANK}
        if cursor:
            params["less_than_match_id"] = cursor
        page = get("/publicMatches", params)
        if not page:
            break
        cursor = min(m["match_id"] for m in page)
        for m in page:
            if m["start_time"] < since or m.get("lobby_type") != 7 or m.get("game_mode") != 22:
                continue
            rad = hero_ids(m["radiant_team"])
            dire = hero_ids(m["dire_team"])
            if len(rad) != 5 or len(dire) != 5:
                continue
            cur = con.execute("insert or ignore into matches values(?,?,?,?,?,?,?)",
                              (m["match_id"], m["start_time"], int(m["radiant_win"]),
                               json.dumps(rad), json.dumps(dire), "public", m.get("avg_rank_tier")))
            added += cur.rowcount
        con.commit()
        if min(m["start_time"] for m in page) < since:
            break
    print("публичных матчей добавлено:", added)


def model_check(rows):
    """Насколько драфт сам по себе предсказывает победу (обучение на старых 80%, проверка на новых 20%)."""
    out = {}
    try:
        import numpy as np
        from sklearn.linear_model import LogisticRegression
    except ImportError:
        return out
    for src in ("pro", "public"):
        sub = [r for r in rows if r[4] == src]
        if len(sub) < 500:
            continue
        ids = sorted({h for r in sub for h in json.loads(r[2]) + json.loads(r[3])})
        ix = {h: i for i, h in enumerate(ids)}
        X = np.zeros((len(sub), len(ids)))
        y = np.array([r[1] for r in sub])
        for i, r in enumerate(sub):
            for h in json.loads(r[2]):
                X[i, ix[h]] += 1
            for h in json.loads(r[3]):
                X[i, ix[h]] -= 1
        cut = int(len(sub) * 0.8)
        m = LogisticRegression(C=0.3, max_iter=2000).fit(X[:cut], y[:cut])
        p = m.predict_proba(X[cut:])[:, 1]
        acc = float(((p > 0.5) == y[cut:]).mean())
        base = float(((y[:cut].mean() > 0.5) == y[cut:]).mean())
        out[src] = {"n": len(sub), "test": len(sub) - cut, "accuracy": round(acc, 4), "baseline": round(base, 4)}
    return out


def export(con, pl, names, since):
    rows = con.execute("select start_time, radiant_win, radiant, dire, source from matches"
                       " where start_time>=? order by start_time", (since,)).fetchall()
    stats = {}
    for t, rw, r, d, src in rows:
        s = stats.setdefault(patch_of(pl, t), {}).setdefault(src, {"matches": 0, "radiant_wins": 0, "heroes": {}})
        s["matches"] += 1
        s["radiant_wins"] += rw
        for h in json.loads(r):
            x = s["heroes"].setdefault(str(h), [0, 0])
            x[0] += 1
            x[1] += rw
        for h in json.loads(d):
            x = s["heroes"].setdefault(str(h), [0, 0])
            x[0] += 1
            x[1] += 1 - rw
    rows_m = [(t, rw, r, d, src) for t, rw, r, d, src in rows]
    return {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "patches": [p["name"] for p in reversed(pl) if p["name"] in stats],
        "heroes": names,
        "stats": stats,
        "model": model_check(rows_m),
    }


def main():
    con = db()
    pl = load_patches()
    since = next((p["ts"] for p in pl if p["name"] == SINCE_PATCH), ts(SINCE_DATE + "T00:00:00+00:00"))
    if not any(p["name"] == SINCE_PATCH for p in pl):
        pl.append({"name": SINCE_PATCH, "ts": since})
        pl.sort(key=lambda p: p["ts"])
    for fn in (collect_pro, collect_public):
        try:
            fn(con, since)
        except Exception as e:  # сбой в одном источнике не должен терять остальное
            import traceback
            traceback.print_exc()
            print("ошибка в", fn.__name__, "- продолжаю:", e)
        con.commit()
    names = {str(h["id"]): h["localized_name"] for h in (get("/heroes") or [])}
    os.makedirs("docs", exist_ok=True)
    if not names and os.path.exists(OUT):
        names = json.load(open(OUT, encoding="utf-8")).get("heroes", {})
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(export(con, pl, names, since), f, ensure_ascii=False)
    print("готово:", OUT)


if __name__ == "__main__":
    main()
