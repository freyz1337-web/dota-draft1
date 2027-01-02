"""Оценка драфта по docs/data.json — та же логика, что на сайте (режим «Вместе (взвешенно)»).

Используется Telegram-ботом. Если меняешь формулы здесь, поменяй и в docs/index.html.
"""
import json
import math
import os

KILLS_FILE = "docs/kills.json"  # модель фрагов (kills_model.py): герои + команды + игроки + лига
WIN_FILE = "docs/win.json"      # модель победы (win_model.py): команды + игроки + герои
K = 30  # сила сглаживания: при K играх у героя про-статистика и опора весят одинаково


def sm(w, g):
    return (w + K / 2) / (g + K)


class Model:
    def __init__(self, data, patch=None):
        try:
            self.kills = json.load(open(KILLS_FILE, encoding="utf-8")) if os.path.exists(KILLS_FILE) else data.get("kills")
        except ValueError:
            self.kills = data.get("kills")
        try:
            self.win = json.load(open(WIN_FILE, encoding="utf-8"))
        except (OSError, ValueError):
            self.win = None
        self.data = data
        self.patch = patch or data["patches"][0]
        st = data["stats"].get(self.patch, {})
        self.pro, self.pub = st.get("pro"), st.get("public")
        self.names = data.get("heroes", {})
        self.by_name = {v.lower(): k for k, v in self.names.items()}
        draft = data.get("draft") or {}
        self.k = draft.get("k", 1.0)
        self.tot = draft.get("totals") or {}

    def hero(self, hid, src):
        c = getattr(self, src)
        return (c or {}).get("heroes", {}).get(str(hid)) if c else None

    def winrate(self, hid):
        """Взвешенный винрейт героя: про-матчи с опорой на пабы."""
        p = self.hero(hid, "pro") or [0, 0]
        q = self.hero(hid, "pub")
        prior = sm(q[1], q[0]) if q and q[0] else 0.5
        return (p[1] + K * prior) / (p[0] + K), p[0]

    def win_prob(self, rad, dire):
        """Шанс Radiant по драфту (с калибровкой k по реальным результатам)."""
        def side(hs):
            return sum(math.log(w / (1 - w)) for w in (self.winrate(h)[0] for h in hs))
        x = self.k * (side(rad) - side(dire))
        return 1 / (1 + math.exp(-x))

    def _effect(self, hid, idx_sum, idx_n, mean_pro, mean_pub):
        """Сглаженное отклонение героя от среднего (секунды или фраги), про с опорой на пабы."""
        def raw(row, mean):
            if not row or len(row) <= idx_n or not row[idx_n]:
                return 0.0, 0
            return row[idx_sum] - row[idx_n] * mean, row[idx_n]
        prior = 0.0
        if mean_pub is not None:
            d, n = raw(self.hero(hid, "pub"), mean_pub)
            prior = d / (n + K) if n else 0.0
        d, n = raw(self.hero(hid, "pro"), mean_pro) if mean_pro is not None else (0.0, 0)
        return (d + K * prior) / (n + K)

    def win_full(self, rad, dire, teams=(0, 0), players=((), ())):
        """Шанс Radiant с учётом силы команд, игроков и героев; второе число — сколько игроков модель знает."""
        m = self.win
        if not m:
            return None, 0
        z, known = m["side"], 0
        for s, hs, t, pl in ((1, rad, teams[0], players[0]), (-1, dire, teams[1], players[1])):
            z += s * (sum(m["heroes"].get(str(h), 0) for h in hs) + m["teams"].get(str(t), 0))
            for p in pl:
                c = m["players"].get(str(p))
                known += c is not None
                z += s * (c or 0)
        return 1 / (1 + math.exp(-z)), known

    def kills_pred(self, heroes, ctx=None):
        """Прогноз фрагов: среднее + поправки героев, а если известны — команд, игроков и лиги.
        ctx = {"teams": [id, id], "players": [id…], "leagues": [id]}"""
        m = self.kills
        pred = m["base"] + sum(m["heroes"].get(str(h), 0) for h in heroes)
        known = 0
        for kind in ("teams", "players", "leagues"):
            for k in (ctx or {}).get(kind) or []:
                c = m.get(kind, {}).get(str(k))
                known += c is not None and kind != "leagues"
                pred += c or 0
        dev = abs(pred - m["base"])
        bs = (m.get("check") or {}).get("buckets" if known >= 3 else "buckets_hero", [])
        hist = next((b for b in bs if b["lo"] <= dev and (b["hi"] is None or dev < b["hi"])), None)
        return {"pred": pred, "mean": m["base"], "ok": True, "hist": hist, "known": known}

    def totals(self, heroes, ctx=None):
        """Ожидаемые время (мин) и фраги по 10 героям; None, если данных мало."""
        out = {}
        if self.kills:
            out["kills"] = self.kills_pred(heroes, ctx)
        for key, i_sum, i_n in (("dur", 2, 3), ("kills", 4, 5)):
            t = self.tot.get(key)
            if not t or key in out:
                continue
            mp = (self.pro or {}).get(key + "_mean")
            mq = (self.pub or {}).get(key + "_mean")
            base = mp if mp is not None else mq
            if base is None:
                continue
            pred = base + t["scale"] * sum(self._effect(h, i_sum, i_n, mp, mq) for h in heroes)
            dev = abs(pred - base)
            hist = next((b for b in t.get("buckets", []) if b["lo"] <= dev and (b["hi"] is None or dev < b["hi"])), None)
            out[key] = {"pred": pred, "mean": base, "ok": t.get("useful", False), "hist": hist}
        return out


def strength(hist):
    """Словесная сила сигнала по тому, как часто исторически угадывалась сторона тотала при таком отклонении."""
    if not hist or not hist.get("n") or hist.get("hit") is None:
        return "нет данных"
    h = hist["hit"]
    word = "сильный" if h >= 0.7 else "средний" if h >= 0.6 else "слабый" if h >= 0.55 else "нет сигнала"
    return f"{word}: при таком отклонении угадано {100 * h:.0f}% из {hist['n']} матчей"
