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
ELO_SINCE_DATE = os.environ.get("ELO_SINCE_DATE", "2026-06-01")  # с какой даты считать рейтинг команд
MAX_RESULT_PAGES = int(os.environ.get("MAX_RESULT_PAGES", "200"))  # страниц результатов про-матчей за запуск
MIN_GAMES = 10  # прогноз учитывается в метриках, только если у обеих команд есть столько матчей истории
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


PATCH_FILE = "patches.json"
PATCH_RE = re.compile(r"\b(7\.\d{2}[a-z]?)\b")


def steam_patches():
    """Буквенные патчи из официальных новостей Dota 2 в Steam (заголовки вида '7.42a Gameplay Patch')."""
    found = {}
    try:
        r = S.get("https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/",
                  params={"appid": 570, "count": 100, "feeds": "steam_community_announcements"}, timeout=30)
        for item in r.json()["appnews"]["newsitems"]:
            title = item.get("title", "")
            m = PATCH_RE.search(title)
            if m and re.search(r"patch|gameplay", title, re.I):
                name = m.group(1)
                found[name] = min(found.get(name, item["date"]), item["date"])
    except Exception as e:
        print("новости Steam недоступны:", e)
    print("патчи из новостей Steam:", sorted(found))
    return found


def load_patches():
    """Основные патчи из OpenDota + буквенные из patches.json и новостей Steam."""
    known = {}
    if os.path.exists(PATCH_FILE):
        known = {k: float(v) for k, v in json.load(open(PATCH_FILE, encoding="utf-8")).items()}
    for p in get("/constants/patch") or []:
        try:
            known.setdefault(str(p["name"]), ts(p["date"]))
        except Exception:
            pass
    for name, t in steam_patches().items():
        known.setdefault(name, float(t))
    with open(PATCH_FILE, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(known.items(), key=lambda x: x[1])), f, ensure_ascii=False, indent=1)
    return sorted(({"name": k, "ts": v} for k, v in known.items()), key=lambda p: p["ts"])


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
    con.execute("create table if not exists pro_results(match_id integer primary key, start_time integer,"
                " radiant_win integer, radiant_team_id integer, dire_team_id integer, radiant_name text,"
                " dire_name text, league text, series_type integer)")
    for table, col in (("pro_results", "duration"), ("pro_results", "kills_r"), ("pro_results", "kills_d"),
                       ("pro_results", "series_id"), ("matches", "duration"), ("matches", "kills")):
        cols = [r[1] for r in con.execute(f"pragma table_info({table})")]
        if col not in cols:
            con.execute(f"alter table {table} add column {col} integer")
    return con


RESULT_SQL = ("insert into pro_results(match_id, start_time, radiant_win, radiant_team_id, dire_team_id, radiant_name,"
              " dire_name, league, series_type, duration, kills_r, kills_d, series_id) values(?,?,?,?,?,?,?,?,?,?,?,?,?)"
              " on conflict(match_id) do update set duration=excluded.duration, kills_r=excluded.kills_r,"
              " kills_d=excluded.kills_d, series_id=excluded.series_id where pro_results.duration is null")


def result_row(m):
    return (m["match_id"], m["start_time"], int(m["radiant_win"]), m.get("radiant_team_id"), m.get("dire_team_id"),
            m.get("radiant_name"), m.get("dire_name"), m.get("league_name"), m.get("series_type"), m.get("duration"),
            m.get("radiant_score"), m.get("dire_score"), m.get("series_id"))


def backfill_totals(con, since):
    """Докачать длительность и фраги для уже сохранённых про-матчей текущего патча (один раз)."""
    missing = con.execute("select count(*) from pro_results where start_time>=? and duration is null", (since,)).fetchone()[0]
    if missing:
        cursor = None
        for _ in range(60):
            page = get("/proMatches", {"less_than_match_id": cursor} if cursor else None)
            if not page:
                break
            for m in page:
                if m.get("radiant_win") is not None:
                    con.execute(RESULT_SQL, result_row(m))
            con.commit()
            cursor = min(m["match_id"] for m in page)
            if min(m["start_time"] for m in page) < since:
                break
    # перенести длительность и фраги в таблицу матчей с героями
    con.execute("update matches set duration=(select duration from pro_results p where p.match_id=matches.match_id),"
                " kills=(select kills_r+kills_d from pro_results p where p.match_id=matches.match_id)"
                " where source='pro' and duration is null")
    con.commit()
    left = con.execute("select count(*) from pro_results where start_time>=? and duration is null", (since,)).fetchone()[0]
    print("длительность и фраги: не хватало", missing, "осталось", left)


def collect_results(con, since=None):
    """Результаты про-матчей (без героев) для рейтинга команд. Дёшево: до 100 матчей за запрос."""
    since = ts(ELO_SINCE_DATE + "T00:00:00+00:00")
    oldest = con.execute("select min(match_id), min(start_time) from pro_results").fetchone()
    cursor, jumped, added = None, False, 0
    for _ in range(MAX_RESULT_PAGES):
        page = get("/proMatches", {"less_than_match_id": cursor} if cursor else None)
        if not page:
            break
        new = 0
        for m in page:
            if m.get("radiant_win") is None:
                continue
            known = con.execute("select 1 from pro_results where match_id=?", (m["match_id"],)).fetchone()
            con.execute(RESULT_SQL, result_row(m))
            new += 0 if known else 1
        con.commit()
        added += new
        cursor = min(m["match_id"] for m in page)
        if min(m["start_time"] for m in page) < since:
            break
        if new == 0 and not jumped and oldest[0] is not None:
            if oldest[1] <= since:
                break  # история уже собрана, новых матчей больше нет
            cursor, jumped = oldest[0], True  # прыгаем к самому старому и докачиваем историю
    print("результатов про-матчей добавлено:", added)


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
            kills = (d.get("radiant_score") or 0) + (d.get("dire_score") or 0) if d.get("radiant_score") is not None else None
            con.execute("insert or ignore into matches(match_id, start_time, radiant_win, radiant, dire, source, rank_tier,"
                        " duration, kills) values(?,?,?,?,?,?,?,?,?)",
                        (m["match_id"], m["start_time"], int(d["radiant_win"]),
                         json.dumps(rad), json.dumps(dire), "pro", None, d.get("duration"), kills))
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
            cur = con.execute("insert or ignore into matches(match_id, start_time, radiant_win, radiant, dire, source,"
                              " rank_tier, duration, kills) values(?,?,?,?,?,?,?,?,?)",
                              (m["match_id"], m["start_time"], int(m["radiant_win"]),
                               json.dumps(rad), json.dumps(dire), "public", m.get("avg_rank_tier"), m.get("duration"), None))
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


def metrics(entries):
    import math
    e = [x for x in entries if min(x["ga"], x["gb"]) >= MIN_GAMES]
    if not e:
        return {"n": 0}
    brier = sum((x["p"] - x["w"]) ** 2 for x in e) / len(e)
    ll = -sum(math.log(max(x["p"] if x["w"] else 1 - x["p"], 1e-6)) for x in e) / len(e)
    acc = sum((x["p"] > 0.5) == bool(x["w"]) for x in e) / len(e)
    edges = [0.5, 0.55, 0.6, 0.65, 0.7, 0.8, 1.01]
    cal = []
    for lo, hi in zip(edges, edges[1:]):
        b = [(max(x["p"], 1 - x["p"]), (x["p"] >= 0.5) == bool(x["w"])) for x in e
             if lo <= max(x["p"], 1 - x["p"]) < hi]
        if b:
            cal.append({"lo": lo, "hi": min(hi, 1.0), "n": len(b),
                        "pred": round(sum(f for f, _ in b) / len(b), 4),
                        "real": round(sum(w for _, w in b) / len(b), 4)})
    return {"n": len(e), "acc": round(acc, 4), "brier": round(brier, 4), "logloss": round(ll, 4), "cal": cal}


def elo(con, pl, journal_since):
    """Рейтинг Elo по картам. Прогноз каждого матча считается ДО обновления рейтинга, то есть только по прошлым матчам."""
    rows = con.execute("select match_id, start_time, radiant_win, radiant_team_id, dire_team_id, radiant_name,"
                       " dire_name, league from pro_results where radiant_team_id is not null"
                       " and dire_team_id is not null order by start_time, match_id").fetchall()
    R, G, N, L, NS = {}, {}, {}, {}, {}
    journal = []
    for mid, t, rw, a, b, an, bn, lg in rows:
        ra, rb = R.get(a, 1500.0), R.get(b, 1500.0)
        p = 1 / (1 + 10 ** ((rb - ra) / 400))
        if t >= journal_since:
            journal.append({"id": mid, "t": t, "r": an or str(a), "d": bn or str(b), "p": round(p, 4),
                            "w": rw, "ga": G.get(a, 0), "gb": G.get(b, 0), "patch": patch_of(pl, t),
                            "league": lg or ""})
        ka = 40 if G.get(a, 0) < MIN_GAMES else 24
        kb = 40 if G.get(b, 0) < MIN_GAMES else 24
        R[a] = ra + ka * (rw - p)
        R[b] = rb + kb * ((1 - rw) - (1 - p))
        G[a] = G.get(a, 0) + 1
        G[b] = G.get(b, 0) + 1
        if an:
            N[a] = an
            NS.setdefault(a, set()).add(an)
        if bn:
            N[b] = bn
            NS.setdefault(b, set()).add(bn)
        L[a] = L[b] = t
    recent = time.time() - 60 * 86400
    teams = sorted(({"name": N.get(k, str(k)), "rating": round(v), "games": G[k], "last": L[k]}
                    for k, v in R.items() if G[k] >= MIN_GAMES and L[k] >= recent),
                   key=lambda x: -x["rating"])[:150]
    by_patch = {}
    for x in journal:
        by_patch.setdefault(x["patch"], []).append(x)
    return {
        "min_games": MIN_GAMES,
        "metrics": {"all": metrics(journal), "patches": {k: metrics(v) for k, v in by_patch.items()}},
        "teams": teams,
        "journal": journal[-2000:][::-1],
        "_ratings": [{"name": N.get(k, str(k)), "names": sorted(NS.get(k, {str(k)})), "rating": v, "games": G[k]}
                     for k, v in R.items() if G[k] >= MIN_GAMES and L[k] >= time.time() - 120 * 86400],
    }


K_SMOOTH = 30  # то же сглаживание, что на сайте и в боте (draft_model.py)


def draft_fit(stats, rows):
    """Калибровка оценки драфта и тоталов по про-матчам. Каждый матч оценивается без него самого (leave-one-out)."""
    import math
    K = K_SMOOTH
    win_x, win_y = [], []
    tot = {"dur": ([], []), "kills": ([], [])}
    for patch, rw, rad, dire, src, dur, kills in rows:
        if src != "pro":
            continue
        st = stats.get(patch, {})
        pro, pub = st.get("pro"), st.get("public")
        heroes = rad + dire

        def winrate(h, on_rad):
            g, w = (pro["heroes"].get(str(h)) or [0, 0])[:2]
            won = rw if on_rad else 1 - rw
            g, w = g - 1, w - won
            q = (pub or {}).get("heroes", {}).get(str(h)) if pub else None
            prior = (q[1] + K / 2) / (q[0] + K) if q and q[0] else 0.5
            return (w + K * prior) / (g + K)
        side = lambda hs, r: sum(math.log(p / (1 - p)) for p in (winrate(h, r) for h in hs))
        win_x.append(side(rad, True) - side(dire, False))
        win_y.append(rw)
        for key, val, i_sum, i_n in (("dur", dur, 2, 3), ("kills", kills, 4, 5)):
            if val is None or not pro.get(key + "_n"):
                continue
            n = pro[key + "_n"]
            if n < 30:
                continue
            mean = (pro[key + "_sum"] - val) / (n - 1)
            mq = pub.get(key + "_mean") if pub else None
            eff = 0.0
            for h in heroes:
                row = pro["heroes"].get(str(h)) or [0] * 6
                d_, n_ = row[i_sum] - val, row[i_n] - 1
                prior = 0.0
                q = pub["heroes"].get(str(h)) if pub and mq is not None else None
                if q and q[i_n]:
                    prior = (q[i_sum] - q[i_n] * mq) / (q[i_n] + K)
                eff += (d_ - n_ * mean + K * prior) / (n_ + K)
            tot[key][0].append((eff, val - mean))
    out = {"k": 1.0, "n": len(win_y)}
    if len(win_y) >= 100:
        def ll(k):
            return -sum(math.log(max(1e-9, (1 / (1 + math.exp(-k * x))) if y else 1 - 1 / (1 + math.exp(-k * x))))
                        for x, y in zip(win_x, win_y)) / len(win_y)
        k = min((i / 100 for i in range(0, 201)), key=ll)
        acc = sum((x > 0) == bool(y) for x, y in zip(win_x, win_y) if x) / max(1, sum(1 for x in win_x if x))
        out.update({"k": k, "logloss": round(ll(k), 4), "logloss_coin": round(math.log(2), 4), "acc": round(acc, 4)})
        fav = [(abs(1 / (1 + math.exp(-k * x)) - 0.5) + 0.5, (x > 0) == bool(y)) for x, y in zip(win_x, win_y) if x]
        out["buckets"] = []
        for lo, hi in ((0.5, 0.52), (0.52, 0.54), (0.54, 0.56), (0.56, 1.01)):
            b = [h for f, h in fav if lo <= f < hi]
            out["buckets"].append({"lo": lo, "hi": min(hi, 1.0), "n": len(b), "hit": round(sum(b) / len(b), 4) if b else None})
    totals = {}
    for key, (pairs, _) in tot.items():
        if len(pairs) < 100:
            continue
        sxx = sum(e * e for e, _ in pairs)
        scale = max(0.0, min(2.0, sum(e * y for e, y in pairs) / sxx)) if sxx else 0.0
        mae_mean = sum(abs(y) for _, y in pairs) / len(pairs)
        mae_model = sum(abs(y - scale * e) for e, y in pairs) / len(pairs)
        hit = sum((e > 0) == (y > 0) for e, y in pairs if e and y) / max(1, sum(1 for e, y in pairs if e and y))
        steps = (2, 4, 6, 8) if key == "kills" else (60, 120, 180, 240)
        buckets = []
        for lo, hi in zip((0,) + steps, steps + (10 ** 9,)):
            b = [(scale * e > 0) == (y > 0) for e, y in pairs if lo <= abs(scale * e) < hi and e and y]
            buckets.append({"lo": lo, "hi": hi if hi < 10 ** 9 else None, "n": len(b),
                            "hit": round(sum(b) / len(b), 4) if b else None})
        totals[key] = {"scale": round(scale, 4), "n": len(pairs), "mae_mean": round(mae_mean, 2),
                       "mae_model": round(mae_model, 2), "side_hit": round(hit, 4), "buckets": buckets,
                       "useful": mae_model < 0.98 * mae_mean and hit > 0.53}
    out["totals"] = totals
    return out


def export(con, pl, names, since, elo_state=None, bets=None):
    rows = con.execute("select start_time, radiant_win, radiant, dire, source, duration, kills from matches"
                       " where start_time>=? order by start_time", (since,)).fetchall()
    stats, fit_rows = {}, []
    for t, rw, r, d, src, dur, kills in rows:
        patch = patch_of(pl, t)
        s = stats.setdefault(patch, {}).setdefault(src, {"matches": 0, "radiant_wins": 0, "heroes": {},
                                                          "dur_sum": 0, "dur_n": 0, "kills_sum": 0, "kills_n": 0})
        s["matches"] += 1
        s["radiant_wins"] += rw
        rad, dire = json.loads(r), json.loads(d)
        fit_rows.append((patch, rw, rad, dire, src, dur, kills))
        if dur:
            s["dur_sum"] += dur
            s["dur_n"] += 1
        if kills is not None:
            s["kills_sum"] += kills
            s["kills_n"] += 1
        for h, won in [(h, rw) for h in rad] + [(h, 1 - rw) for h in dire]:
            x = s["heroes"].setdefault(str(h), [0, 0, 0, 0, 0, 0])
            x[0] += 1
            x[1] += won
            if dur:
                x[2] += dur
                x[3] += 1
            if kills is not None:
                x[4] += kills
                x[5] += 1
    for st in stats.values():
        for s in st.values():
            s["dur_mean"] = s["dur_sum"] / s["dur_n"] if s["dur_n"] >= 30 else None
            s["kills_mean"] = s["kills_sum"] / s["kills_n"] if s["kills_n"] >= 30 else None
    rows_m = [(t, rw, r, d, src) for t, rw, r, d, src, _, _ in rows]
    return {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "patches": [p["name"] for p in reversed(pl) if p["name"] in stats],
        "heroes": names,
        "stats": stats,
        "model": model_check(rows_m),
        "draft": draft_fit(stats, fit_rows),
        "elo": {k: v for k, v in (elo_state or elo(con, pl, since)).items() if not k.startswith("_")},
    }


def main():
    con = db()
    pl = load_patches()
    since = next((p["ts"] for p in pl if p["name"] == SINCE_PATCH), ts(SINCE_DATE + "T00:00:00+00:00"))
    if not any(p["name"] == SINCE_PATCH for p in pl):
        pl.append({"name": SINCE_PATCH, "ts": since})
        pl.sort(key=lambda p: p["ts"])
    for fn in (collect_results, backfill_totals, collect_pro, collect_public):
        try:
            fn(con, since)
        except Exception as e:  # сбой в одном источнике не должен терять остальное
            import traceback
            traceback.print_exc()
            print("ошибка в", fn.__name__, "- продолжаю:", e)
        con.commit()
    names = {str(h["id"]): h["localized_name"] for h in (get("/heroes") or [])}
    elo_state = elo(con, pl, since)
    bets = None
    con.execute("drop table if exists bets")  # прематч-ставки убраны: ставим только по готовым пикам (live.py)
    con.commit()
    os.makedirs("docs", exist_ok=True)
    try:
        import kills_model
        kills = kills_model.run(get)
    except Exception as e:  # модель фрагов не обновилась — остаётся прошлая
        import traceback
        traceback.print_exc()
        print("ошибка в модели фрагов:", e)
        kills = None
    if not kills and os.path.exists(OUT):
        kills = json.load(open(OUT, encoding="utf-8")).get("kills")
    if not names and os.path.exists(OUT):
        names = json.load(open(OUT, encoding="utf-8")).get("heroes", {})
    data = export(con, pl, names, since, elo_state, bets)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(dict(data, kills=kills), f, ensure_ascii=False)
    print("готово:", OUT)


if __name__ == "__main__":
    main()
