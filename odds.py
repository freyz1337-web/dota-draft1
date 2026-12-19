"""Виртуальные ставки: модель (рейтинг Elo) против коэффициентов букмекеров из OddsPapi.

Ничего не ставится по-настоящему. Ставка «делается» в базе, если ожидание по модели
выше порога, а после матча рассчитывается по официальному результату.
"""
import json
import os
import re
import statistics
import time
import unicodedata
from datetime import datetime, timedelta, timezone

import requests

API = "https://api.oddspapi.io/v4"
KEY = os.environ.get("ODDSPAPI_KEY") or None
SPORT = 16                      # ESport Dota
EDGE = float(os.environ.get("BET_EDGE", "0.05"))       # минимальное ожидание, +5%
MIN_BOOKS = 3                   # минимум букмекеров с ценой, чтобы верить линии
DECIDE_HOURS = 6.5              # решаем по матчам, которые начнутся до следующего запуска
SHOW_HOURS = 48                 # показываем на сайте предстоящие матчи на 2 суток вперёд
ALIAS_FILE = "team_aliases.json"
# рынки OddsPapi: 161 победа в матче (161 = команда 1, 162 = команда 2), 163 победа на 1-й карте (163 / 164)
MARKETS = {"match": ("161", "161", "162"), "map1": ("163", "163", "164")}
# До матча ставим только на победу в матче: это ставка на силу команд (рейтинг). Ставка на карту без пиков
# смысла не имеет, поэтому рынок 1-й карты используется только для определения формата Bo1/Bo3.
DECIDE = ("match",)
S = requests.Session()
STATE = {"exhausted": False, "calls": 0, "budget": 60}


def call(path, **params):
    if STATE["exhausted"] or (path != "/account" and STATE["calls"] >= STATE["budget"]):
        return None
    params["apiKey"] = KEY
    STATE["calls"] += path != "/account"
    for i in range(4):
        try:
            r = S.get(API + path, params=params, timeout=30)
        except requests.RequestException as e:
            print("OddsPapi сеть:", e)
            time.sleep(5)
            continue
        time.sleep(1.2)
        if r.status_code == 200:
            return r.json()
        if r.status_code == 429:
            if "REQUEST_LIMIT_EXCEEDED" in r.text:
                print("OddsPapi: месячный лимит запросов исчерпан")
                STATE["exhausted"] = True
                return None
            try:
                wait = r.json().get("retryMs", 10000) / 1000
            except Exception:
                wait = 10
            time.sleep(min(wait + 1, 60))
            continue
        if r.status_code == 404:
            return None
        print("OddsPapi HTTP", r.status_code, path, r.text[:200])
        return None
    return None


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_t(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def norm(name):
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(team|esports?|gaming|club|gg)\b", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def series_p(p, best_of):
    """Шанс выиграть серию при шансе p на каждую карту."""
    if best_of == 3:
        return p * p * (3 - 2 * p)
    if best_of == 5:
        return p ** 3 * (10 - 15 * p + 6 * p * p)
    return p


def db_init(con):
    con.execute("""create table if not exists bets(
        fixture_id text, market text, start_time integer, tournament text, t1 text, t2 text,
        best_of integer, p1 real, med1 real, med2 real, best1 real, best2 real, books integer,
        pick integer, price real, ev real, decided_at integer, result text, profit real,
        primary key (fixture_id, market))""")


def build_index(ratings):
    aliases = {}
    if os.path.exists(ALIAS_FILE):
        aliases = {norm(k): norm(v) for k, v in json.load(open(ALIAS_FILE, encoding="utf-8")).items()}
    idx = {}
    for t in sorted(ratings, key=lambda x: x["games"]):  # при совпадении побеждает команда с большим числом карт
        for n in t["names"]:
            k = norm(n)
            if k:
                idx[k] = t
    return idx, aliases


def find(idx, aliases, name):
    k = norm(name)
    return idx.get(aliases.get(k, k))


def market_prices(odds, mk):
    """Медиана и лучшая цена по букмекерам на исход 1 и 2 рынка."""
    mid, o1, o2 = MARKETS[mk]
    p1, p2 = [], []
    for bk in (odds.get("bookmakerOdds") or {}).values():
        if not bk.get("bookmakerIsActive", True) or bk.get("suspended"):
            continue
        m = (bk.get("markets") or {}).get(mid)
        if not m or not m.get("marketActive", True):
            continue
        try:
            a = m["outcomes"][o1]["players"]["0"]
            b = m["outcomes"][o2]["players"]["0"]
        except (KeyError, TypeError):
            continue
        if a.get("active", True) and b.get("active", True) and a.get("price") and b.get("price"):
            if a["price"] > 1 and b["price"] > 1:
                p1.append(a["price"])
                p2.append(b["price"])
    if len(p1) < MIN_BOOKS:
        return None
    return {"med1": statistics.median(p1), "med2": statistics.median(p2), "best1": max(p1), "best2": max(p2),
            "books": len(p1)}


def best_of(odds):
    """Формат серии. Ничья (1X2) -> Bo2, пропускаем. Рынок на 3-ю карту (167) -> Bo3.
    Иначе сравниваем линии: в Bo3 фаворит на матч заметно сильнее фаворита на карту, в Bo1 они совпадают."""
    mk = set()
    for bk in (odds.get("bookmakerOdds") or {}).values():
        mk |= set((bk.get("markets") or {}).keys())
    if "167601" in mk:
        return 2
    if "167" in mk:
        return 3
    m, c = market_prices(odds, "match"), market_prices(odds, "map1")
    if not m or not c:
        return 0
    pm = (1 / m["med1"]) / (1 / m["med1"] + 1 / m["med2"])
    pc = (1 / c["med1"]) / (1 / c["med1"] + 1 / c["med2"])
    if abs(pm - 0.5) > abs(pc - 0.5) + 0.02:
        return 3
    if abs(pm - pc) <= 0.02:
        return 1
    return 0


def decide(con, f, odds, t1, t2):
    now = int(time.time())
    bo = best_of(odds)
    p_map = 1 / (1 + 10 ** ((t2["rating"] - t1["rating"]) / 400))
    for mk in DECIDE:
        if con.execute("select 1 from bets where fixture_id=? and market=?", (f["fixtureId"], mk)).fetchone():
            continue
        if mk == "match" and bo not in (1, 3, 5):
            continue
        if mk == "map1" and bo == 1:
            continue  # в Bo1 карта и матч — одна и та же ставка
        pr = market_prices(odds, mk)
        if not pr:
            continue
        p = series_p(p_map, bo) if mk == "match" else p_map
        ev1, ev2 = p * pr["med1"] - 1, (1 - p) * pr["med2"] - 1
        pick, price, ev = 0, None, max(ev1, ev2)
        if ev1 >= EDGE and ev1 >= ev2:
            pick, price = 1, pr["med1"]
        elif ev2 >= EDGE:
            pick, price = 2, pr["med2"]
        con.execute("insert into bets values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f["fixtureId"], mk, int(parse_t(f["startTime"])), f.get("tournamentName") or "",
                     f["participant1Name"], f["participant2Name"], bo, round(p, 4), pr["med1"], pr["med2"],
                     pr["best1"], pr["best2"], pr["books"], pick, price, round(ev, 4), now, None, None))


def settle(con):
    """Рассчитать прошедшие матчи по официальному результату OddsPapi."""
    now = time.time()
    rows = con.execute("select distinct fixture_id from bets where result is null and start_time < ?",
                       (now - 3600,)).fetchall()
    for (fid,) in rows[:40]:
        st = call("/settlements", fixtureId=fid)
        markets = (st or {}).get("markets") or {}
        for mk, (mid, o1, o2) in MARKETS.items():
            row = con.execute("select pick, price, start_time from bets where fixture_id=? and market=? and result is null",
                              (fid, mk)).fetchone()
            if not row:
                continue
            pick, price, start = row
            try:
                r1 = markets[mid]["outcomes"][o1]["players"]["0"]["result"]
                r2 = markets[mid]["outcomes"][o2]["players"]["0"]["result"]
            except (KeyError, TypeError):
                if now - start > 4 * 86400:  # результата так и нет — считаем отменённым
                    con.execute("update bets set result='VOID', profit=0 where fixture_id=? and market=?", (fid, mk))
                continue
            if r1 == "WIN":
                res = "1"
            elif r2 == "WIN":
                res = "2"
            else:
                res = "VOID"
            profit = None
            if pick:
                profit = 0.0 if res == "VOID" else (price - 1 if str(pick) == res else -1.0)
            con.execute("update bets set result=?, profit=? where fixture_id=? and market=?", (res, profit, fid, mk))
    con.commit()


def find_key(x, key):
    if isinstance(x, dict):
        if key in x:
            return x[key]
        for v in x.values():
            r = find_key(v, key)
            if r is not None:
                return r
    elif isinstance(x, list):
        for v in x:
            r = find_key(v, key)
            if r is not None:
                return r
    return None


def plan_budget():
    """Делим остаток месячного лимита на оставшиеся запуски (4 в сутки), чтобы не исчерпать его раньше времени."""
    acc = call("/account") or {}
    limit, used = find_key(acc, "request_limit"), find_key(acc, "request_count")
    if not isinstance(limit, (int, float)) or not isinstance(used, (int, float)):
        print("OddsPapi: остаток лимита неизвестен, бюджет на запуск", STATE["budget"])
        return None
    now = datetime.now(timezone.utc)
    nxt = (now.replace(day=1) + timedelta(days=32)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    runs_left = max(1, int((nxt - now).total_seconds() // (6 * 3600)) + 1)
    left = max(0, limit - used)
    STATE["budget"] = max(0, min(80, left // runs_left if left > 20 else 0))
    print(f"OddsPapi: использовано {used} из {limit}, запусков до сброса {runs_left}, бюджет на запуск {STATE['budget']}")
    return {"limit": limit, "used": used}


def update(con, ratings):
    """Главная функция: рассчитать старые ставки, принять решения по ближайшим матчам, вернуть данные для сайта."""
    db_init(con)
    con.execute("delete from bets where market='map1'")  # старые ставки на 1-ю карту до пиков убираем
    if not KEY:
        print("OddsPapi: ключ не задан, ставки пропущены")
        return export(con, [])
    quota = plan_budget()
    now = time.time()
    fx = call("/fixtures", sportId=SPORT, **{"from": iso(now), "to": iso(now + SHOW_HOURS * 3600)}) or []
    settle(con)
    idx, aliases = build_index(ratings)
    upcoming = []
    for f in fx if isinstance(fx, list) else []:
        if f.get("statusId") != 0:
            continue
        start = parse_t(f["startTime"])
        t1, t2 = find(idx, aliases, f["participant1Name"]), find(idx, aliases, f["participant2Name"])
        p = 1 / (1 + 10 ** ((t2["rating"] - t1["rating"]) / 400)) if t1 and t2 and t1 is not t2 else None
        upcoming.append({"id": f["fixtureId"], "t": int(start), "tour": f.get("tournamentName") or "",
                         "t1": f["participant1Name"], "t2": f["participant2Name"],
                         "p": round(p, 4) if p is not None else None,
                         "miss": [n for n, t in ((f["participant1Name"], t1), (f["participant2Name"], t2)) if not t]})
        if p is not None and f.get("hasOdds") and start - now <= DECIDE_HOURS * 3600:
            odds = call("/odds", fixtureId=f["fixtureId"])
            if odds:
                decide(con, f, odds, t1, t2)
    con.commit()
    print("OddsPapi: матчей впереди", len(upcoming), "сопоставлено команд",
          sum(1 for u in upcoming if u["p"] is not None))
    out = export(con, upcoming)
    out["quota"] = quota
    return out


def export(con, upcoming):
    rows = con.execute("select fixture_id, market, start_time, tournament, t1, t2, best_of, p1, med1, med2, best1, best2,"
                       " books, pick, price, ev, result, profit from bets order by start_time desc").fetchall()
    cols = ["id", "market", "t", "tour", "t1", "t2", "bo", "p1", "med1", "med2", "best1", "best2", "books", "pick",
            "price", "ev", "result", "profit"]
    bets = [dict(zip(cols, r)) for r in rows]
    summary = {}
    for mk in list(DECIDE) + ["all"]:
        done = [b for b in bets if b["pick"] and b["result"] and (mk == "all" or b["market"] == mk)]
        open_ = [b for b in bets if b["pick"] and not b["result"] and (mk == "all" or b["market"] == mk)]
        won = sum(1 for b in done if b["profit"] and b["profit"] > 0)
        profit = sum(b["profit"] or 0 for b in done)
        staked = sum(1 for b in done if b["result"] != "VOID")
        summary[mk] = {"bets": len(done), "open": len(open_), "won": won, "profit": round(profit, 2),
                       "roi": round(profit / staked, 4) if staked else None}
    # кто точнее: модель или рынок (вероятность букмекеров без маржи), по всем оценённым матчам с результатом
    cmp_ = {}
    for mk in DECIDE:
        ev = [b for b in bets if b["market"] == mk and b["result"] in ("1", "2")]
        if ev:
            w = [1.0 if b["result"] == "1" else 0.0 for b in ev]
            pm = [(1 / b["med1"]) / (1 / b["med1"] + 1 / b["med2"]) for b in ev]
            cmp_[mk] = {"n": len(ev),
                        "brier_model": round(sum((b["p1"] - x) ** 2 for b, x in zip(ev, w)) / len(ev), 4),
                        "brier_market": round(sum((p - x) ** 2 for p, x in zip(pm, w)) / len(ev), 4)}
    upcoming = sorted(upcoming, key=lambda u: u["t"])
    return {"edge": EDGE, "summary": summary, "compare": cmp_, "bets": bets[:500], "upcoming": upcoming[:80]}
