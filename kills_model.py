"""Модель тотала фрагов: герои + команды + игроки + лига, обучение на истории за ~2 года с затуханием.

Все эффекты подбираются совместно (ridge-регрессия), поэтому модель не приписывает героям то,
что на самом деле объясняется стилем команды или лиги. Запускается из collect.py каждые 6 часов.
  history/ГГГГ-ММ.jsonl.gz — матчи (меняется только файл текущего месяца)
  docs/kills.json          — готовые поправки, их читает бот (draft_model.py); часть идёт в data.json для сайта
Строка истории: [match_id, start_time, фраги, 1 если про-турнир, лига, команда R, команда D, [герои R], [герои D], [10 игроков],
                 фраги R, фраги D, победа R (1/0), длительность]  — последние 4 поля нужны win_model.py
"""
import glob
import gzip
import json
import os
import time

import numpy as np
from scipy.sparse import csr_matrix, diags, hstack
from scipy.sparse.linalg import LinearOperator, cg

DIR = "history"
OUT = "docs/kills.json"
HALF_LIFE = 120                       # дней: матч четырёхмесячной давности весит вдвое меньше
PENALTY = {"heroes": 80, "teams": 40, "players": 60, "leagues": 25, "amateur": 1}
SD_K = 0.27                           # разброс фрагов вокруг прогноза ≈ 27% от него
STEPS = (2, 4, 6, 8)


def month_file(t):
    return os.path.join(DIR, time.strftime("%Y-%m", time.gmtime(t)) + ".jsonl.gz")


def load():
    rows = {}
    for f in glob.glob(os.path.join(DIR, "*.jsonl.gz")):
        with gzip.open(f, "rt") as h:
            for line in h:
                r = json.loads(line)
                rows[r[0]] = r
    return rows


def save(rows, months):
    os.makedirs(DIR, exist_ok=True)
    for f in months:
        part = sorted((r for r in rows.values() if month_file(r[1]) == f), key=lambda r: (r[1], r[0]))
        data = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in part).encode()
        with open(f, "wb") as h:
            h.write(gzip.compress(data, mtime=0))


def make_row(m, players):
    """players: [[слот, герой, игрок], …]. None — если данные матча неполные."""
    pl = sorted(players, key=lambda p: p[0])
    r, d = [p for p in pl if p[0] < 128], [p for p in pl if p[0] >= 128]
    if len(r) != 5 or len(d) != 5 or not all(p[1] for p in pl) or (m.get("duration") or 0) <= 600:
        return None
    if m.get("radiant_score") is None or m.get("dire_score") is None:
        return None
    return [m["match_id"], m["start_time"], m["radiant_score"] + m["dire_score"],
            int(m.get("tier") in ("professional", "premium")), m.get("leagueid") or 0,
            m.get("radiant_team_id") or 0, m.get("dire_team_id") or 0,
            [p[1] for p in r], [p[1] for p in d], [p[2] or 0 for p in pl],
            m["radiant_score"], m["dire_score"], int(bool(m.get("radiant_win"))), int(m["duration"])]


def update(get, rows):
    """Докачать новые матчи одним-двумя SQL-запросами к OpenDota (с перекрытием в 3 дня: данные приходят с опозданием)."""
    last = max((r[1] for r in rows.values()), default=int(time.time()) - 30 * 86400)
    a, now, months = last - 3 * 86400, int(time.time()), set()
    old = [r[1] for r in rows.values() if len(r) < 14 and r[1] > now - 60 * 86400]  # строки старого формата — докачать поля
    if old:
        a = min(a, min(old) - 3600)
    while a < now:
        b = min(a + 6 * 86400, now)
        ms = get("/explorer", {"sql": "select m.match_id,m.start_time,m.duration,m.radiant_win,m.radiant_score,m.dire_score,"
                               "m.radiant_team_id,m.dire_team_id,m.leagueid,l.tier from matches m left join leagues l"
                               f" using(leagueid) where m.start_time>={a} and m.start_time<{b}"})
        ps = get("/explorer", {"sql": "select p.match_id,p.player_slot,p.hero_id,p.account_id from player_matches p"
                               f" join matches m using(match_id) where m.start_time>={a} and m.start_time<{b}"})
        if not ms or not ps or ms.get("err") or ps.get("err"):
            print("история фрагов: OpenDota не ответила, докачаю в следующий раз")
            break
        by = {}
        for p in ps["rows"]:
            by.setdefault(p["match_id"], []).append([p["player_slot"], p["hero_id"], p["account_id"]])
        for m in ms["rows"]:
            r = make_row(m, by.get(m["match_id"], []))
            if r and rows.get(r[0]) != r:
                rows[r[0]] = r
                months.add(month_file(r[1]))
        a = b
    save(rows, months)
    print("история фрагов:", len(rows), "матчей, обновлены файлы:", sorted(months))


class Fit:
    def __init__(self, rows):
        self.R = R = sorted(rows.values(), key=lambda r: (r[1], r[0]))
        self.n = n = len(R)
        self.T = np.array([r[1] for r in R], float) / 86400
        self.K = np.array([r[2] for r in R], float)
        self.pro = np.array([bool(r[3]) for r in R])
        # среднее по про-матчам последних недель (полураспад 20 дней) — без самого матча
        self.base = np.zeros(n)
        s = w = 0.0
        last = self.T[0]
        for i in range(n + 1):
            t = self.T[i] if i < n else time.time() / 86400
            f = 0.5 ** ((t - last) / 20)
            s, w, last = s * f, w * f, t
            b = (s + 55 * 10) / (w + 10)
            if i == n:
                self.base_now = b
            else:
                self.base[i] = b
                if self.pro[i]:
                    s, w = s + self.K[i], w + 1
        self.names, mats = [], []
        for kind, keys in (("heroes", [r[7] + r[8] for r in R]), ("teams", [r[5:7] for r in R]),
                           ("players", [r[9] for r in R]), ("leagues", [[r[4]] for r in R]),
                           ("amateur", [[0 if r[3] else 1] for r in R])):
            ix, ri, ci = {}, [], []
            for i, ks in enumerate(keys):
                for k in ks:
                    if k:
                        ri.append(i)
                        ci.append(ix.setdefault(k, len(ix)))
            mats.append(csr_matrix((np.full(len(ri), 1 / PENALTY[kind] ** 0.5), (ri, ci)), shape=(n, len(ix))))
            self.names += [(kind, k) for k in ix]
        self.nh = mats[0].shape[1]
        self.X = hstack(mats).tocsr()

    def solve(self, now, i1, x0=None):
        """Коэффициенты по матчам [.., i1) с весами по давности."""
        i0 = np.searchsorted(self.T, now - 5 * HALF_LIFE)
        w = np.sqrt(0.5 ** ((now - self.T[i0:i1]) / HALF_LIFE))
        A = (diags(w) @ self.X[i0:i1]).tocsr()
        At = A.T.tocsr()
        op = LinearOperator((self.X.shape[1],) * 2, matvec=lambda z: At @ (A @ z) + z, dtype=float)
        return cg(op, At @ ((self.K - self.base)[i0:i1] * w), x0=x0, rtol=1e-4, maxiter=400)[0]

    def check(self, days=120, step=100):
        """Честная проверка: каждый матч предсказан моделью, обученной только на более ранних."""
        lo = int(np.searchsorted(self.T, self.T[-1] - days))
        full, hero, x = np.zeros(self.n), np.zeros(self.n), None
        for s in range(lo, self.n, step):
            x = self.solve(self.T[s], np.searchsorted(self.T, self.T[s] - 0.15), x)
            te = slice(s, min(s + step, self.n))
            full[te] = self.X[te] @ x
            hero[te] = self.X[te][:, :self.nh] @ x[:self.nh]
        v = (np.arange(self.n) >= lo) & self.pro
        y = self.K - self.base

        def buckets(d):
            hit, out = np.sign(d) == np.sign(y), []
            for a, b in zip((0,) + STEPS, STEPS + (None,)):
                m = v & (abs(d) >= a) & (abs(d) < (b or 1e9))
                out.append({"lo": a, "hi": b, "n": int(m.sum()), "hit": round(float(hit[m].mean()), 4) if m.any() else None})
            return out
        return {"n": int(v.sum()), "days": days, "buckets": buckets(full), "buckets_hero": buckets(hero),
                "rmse_mean": round(float(np.sqrt(np.mean(y[v] ** 2))), 2),
                "rmse_model": round(float(np.sqrt(np.mean((y - full)[v] ** 2))), 2)}

    def export(self):
        now = time.time() / 86400
        x = self.solve(now, self.n)
        fresh = self.T > now - 200
        used = np.asarray(abs(self.X[fresh]).sum(axis=0)).ravel() > 0
        out = {"heroes": {}, "teams": {}, "players": {}, "leagues": {}}
        amateur = 0.0
        for i, (kind, k) in enumerate(self.names):
            c = x[i] / PENALTY[kind] ** 0.5
            if kind == "amateur":
                amateur = c
            elif used[i] and (kind == "heroes" or abs(c) >= 0.05):
                out[kind][str(k)] = round(float(c), 2)
        for lg in {r[4] for r, f in zip(self.R, fresh) if f and not r[3] and r[4]}:  # любительские лиги: свой уровень
            out["leagues"][str(lg)] = round(out["leagues"].get(str(lg), 0.0) + float(amateur), 2)
        return dict({"updated": int(time.time()), "matches": self.n, "base": round(float(self.base_now), 2),
                     "sd_k": SD_K}, **out)


def run(get=None):
    """Обновить историю и модель. Возвращает часть для сайта (без команд и игроков)."""
    rows = load()
    if get:
        update(get, rows)
    if len(rows) < 1000:
        return None
    try:
        import win_model
        win_model.run(rows)
    except Exception as e:  # модель победы не должна мешать модели фрагов
        print("ошибка в модели победы:", repr(e))
    f = Fit(rows)
    data = f.export()
    data["check"] = f.check()
    with open(OUT, "w", encoding="utf-8") as h:
        json.dump(data, h, separators=(",", ":"))
    c = data["check"]
    print("модель фрагов: среднее", data["base"], "ошибка", c["rmse_mean"], "→", c["rmse_model"], c["buckets"])
    return {k: data[k] for k in ("updated", "matches", "base", "sd_k", "heroes", "check")}


if __name__ == "__main__":
    run()
