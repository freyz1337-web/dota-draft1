"""Оценка драфта по docs/data.json — та же логика, что на сайте (режим «Вместе (взвешенно)»).

Используется Telegram-ботом. Если меняешь формулы здесь, поменяй и в docs/index.html.
"""
import math

K = 30  # сила сглаживания: при K играх у героя про-статистика и опора весят одинаково


def sm(w, g):
    return (w + K / 2) / (g + K)


class Model:
    def __init__(self, data, patch=None):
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

    def totals(self, heroes):
        """Ожидаемые время (мин) и фраги по 10 героям; None, если данных мало."""
        out = {}
        for key, i_sum, i_n in (("dur", 2, 3), ("kills", 4, 5)):
            t = self.tot.get(key)
            if not t:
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
