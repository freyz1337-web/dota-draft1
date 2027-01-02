"""Модель победы на карте: сила команд и игроков + опыт состава + герои (с 02.01.2027).

Проверена на настоящих кэфах октября–декабря 2026: один драфт сверх кэфа ничего не даёт, а общая оценка силы,
взятая пополам с кэфом букмекера, — возможно, даёт немного. Поэтому ставки по ней пока только виртуальные.
Всё складывается из поправок: шанс = sigmoid(сторона + команды + игроки + герои), сторона Radiant со знаком «+».
Запускается из kills_model.py (та же история матчей), результат — docs/win.json, его читает бот.
"""
import collections
import json
import math
import time

import numpy as np
from scipy.sparse import csr_matrix, diags, hstack
from scipy.sparse.linalg import LinearOperator, cg

OUT = "docs/win.json"
HALF_LIFE = 200
PENALTY = {"teams": 10, "players": 20, "side": 1, "heroes": 100}
# веса частей подобраны на матчах февраля–сентября 2026 (до проверочного периода)
COEF = {"side": 0.0972, "ridge": 0.8832, "elo": 0.5547, "exp": 0.0681, "hero": 3.3784}


def margin(r):
    """Разгромность карты: разница фрагов с поправкой на их число и длительность."""
    kr, kd, dur = r[10], r[11], min(max(r[13] / 60, 18), 70)
    return (kr - kd) / math.sqrt(kr + kd + 5) * math.sqrt(38 / dur)


def fit(rows, now=None):
    R = sorted((r for r in rows.values() if len(r) >= 14 and (now is None or r[1] < now)), key=lambda r: (r[1], r[0]))
    if len(R) < 1000:
        return None
    now = now or time.time()
    mg = np.array([margin(r) for r in R])
    y = 0.5 * np.array([1.0 if r[12] else -1.0 for r in R]) + 0.5 * mg / mg.std()
    t = np.array([r[1] for r in R], float) / 86400
    w = np.sqrt(0.5 ** ((now / 86400 - t) / HALF_LIFE))
    names, mats = [], []
    for kind, f in (("teams", lambda r: ((1, r[5:6]), (-1, r[6:7]))), ("players", lambda r: ((1, r[9][:5]), (-1, r[9][5:]))),
                    ("side", lambda r: ((1, [1]),)), ("heroes", lambda r: ((1, r[7]), (-1, r[8])))):
        ix, ri, ci, vi = {}, [], [], []
        for i, r in enumerate(R):
            for s, keys in f(r):
                for k in keys:
                    if k:
                        ri.append(i)
                        ci.append(ix.setdefault(k, len(ix)))
                        vi.append(s / PENALTY[kind] ** 0.5)
        mats.append(csr_matrix((vi, (ri, ci)), shape=(len(R), len(ix))))
        names += [(kind, k) for k in ix]
    A = (diags(w) @ hstack(mats).tocsr()).tocsr()
    At = A.T.tocsr()
    x = cg(LinearOperator((A.shape[1],) * 2, matvec=lambda z: At @ (A @ z) + z, dtype=float), At @ (y * w), rtol=1e-4, maxiter=400)[0]
    out = {"teams": collections.defaultdict(float), "players": collections.defaultdict(float), "heroes": {}}
    for (kind, k), v in zip(names, x):
        if kind in ("teams", "players"):
            out[kind][k] += COEF["ridge"] * v / PENALTY[kind] ** 0.5
    # личный рейтинг и опыт игроков, сила героев сверх силы игроков — последовательно, матч за матчем
    P, N, H = collections.defaultdict(lambda: 1500.0), collections.Counter(), collections.defaultdict(lambda: [0, 0.0])
    last = {}
    avg = lambda s: sum(P[p] if p else 1500.0 for p in s) / 5
    for r, m in zip(R, mg):
        e = 1 / (1 + 10 ** ((avg(r[9][5:]) - avg(r[9][:5])) / 400))
        o = (1 if r[12] else 0) - e
        for pl, hs, d in ((r[9][:5], r[7], o), (r[9][5:], r[8], -o)):
            for h in hs:
                H[h][0] += 1
                H[h][1] += d
            for p in pl:
                if p:
                    P[p] += 24 * d * (0.6 + 0.35 * abs(m))
                    N[p] += 1
                    last[p] = r[1]
    for p in N:
        out["players"][p] += COEF["elo"] * (P[p] - 1500) / 5 / 174 + COEF["exp"] * math.log1p(N[p])
    recent = now - 200 * 86400
    return {"updated": int(now), "matches": len(R), "side": COEF["side"],
            "teams": {str(k): round(v, 3) for k, v in out["teams"].items() if abs(v) >= 0.002},
            "players": {str(k): round(v, 3) for k, v in out["players"].items() if last.get(k, 0) > recent},
            "heroes": {str(h): round(COEF["hero"] * s / (c + 40), 3) for h, (c, s) in H.items()}}


def run(rows):
    d = fit(rows)
    if d:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(d, f, separators=(",", ":"))
        print("модель победы:", d["matches"], "матчей,", len(d["players"]), "игроков")
