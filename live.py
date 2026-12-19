"""Telegram-бот: оценка драфта турнирных матчей в прямом эфире.

Запускается каждые 5 минут (.github/workflows/live.yml). Состояние (чат и уже отправленные карты)
хранится в .state/live.json, который сохраняется между запусками через кэш GitHub Actions.
"""
import html
import json
import os
import time

import requests

from draft_model import Model, strength

TOKEN = os.environ.get("TELEGRAM_TOKEN")
STATE_FILE = ".state/live.json"
TG = f"https://api.telegram.org/bot{TOKEN}"
OD = "https://api.opendota.com/api"
S = requests.Session()


def load_state():
    try:
        return json.load(open(STATE_FILE, encoding="utf-8"))
    except Exception:
        return {"chat": None, "sent": {}, "offset": 0}


def save_state(st):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    cutoff = time.time() - 3 * 86400
    st["sent"] = {k: v for k, v in st["sent"].items() if v > cutoff}
    json.dump(st, open(STATE_FILE, "w", encoding="utf-8"))


def tg(method, **params):
    try:
        r = S.post(f"{TG}/{method}", json=params, timeout=30)
        j = r.json()
        if not j.get("ok"):
            print("Telegram:", method, j.get("description"))
        return j
    except Exception as e:
        print("Telegram ошибка:", e)
        return {}


def find_chat(st):
    """Привязать бота к первому человеку, который написал ему /start. Чужие чаты игнорируются."""
    upd = tg("getUpdates", offset=st.get("offset", 0), timeout=0).get("result") or []
    print("новых сообщений боту:", len(upd))
    for u in upd:
        st["offset"] = u["update_id"] + 1
        msg = u.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            continue
        if st.get("chat") is None:
            st["chat"] = chat["id"]
            tg("sendMessage", chat_id=st["chat"], text="Бот подключён. Буду присылать оценку драфта турнирных матчей, "
               "как только у обеих команд будет по 5 героев.")
        elif chat["id"] == st["chat"] and (msg.get("text") or "").startswith("/test"):
            st["test"] = True


def od(path):
    try:
        r = S.get(OD + path, timeout=30)
        return r.json() if r.status_code == 200 else None
    except Exception as e:
        print("OpenDota ошибка:", e)
        return None


def map_number(series_id, match_id, recent):
    if not series_id:
        return None
    done = [m for m in recent if m.get("series_id") == series_id and m.get("match_id") != match_id]
    return len(done) + 1


def pct(x):
    return f"{100 * x:.0f}%"


def fmt_minutes(sec):
    return f"{sec / 60:.0f} мин"


def message(model, g, rad, dire, map_no):
    e = html.escape
    rn, dn = g.get("team_name_radiant") or "Radiant", g.get("team_name_dire") or "Dire"
    name = lambda h: model.names.get(str(h), str(h))
    p = model.win_prob(rad, dire)
    fav, pf = (rn, p) if p >= 0.5 else (dn, 1 - p)
    lines = [f"<b>{e(rn)} — {e(dn)}</b>" + (f", карта {map_no}" if map_no else "")]
    lines.append(f"{e(rn)}: " + e(", ".join(name(h) for h in rad)))
    lines.append(f"{e(dn)}: " + e(", ".join(name(h) for h in dire)))
    lines.append("")
    if abs(p - 0.5) < 0.02:
        lines.append(f"Драфт примерно равный ({e(rn)} {pct(p)})")
    else:
        lines.append(f"Перевес по драфту: {e(fav)} {pct(pf)} (на победу драфт почти не влияет, не ставь только по нему)")
    best = sorted(((model.winrate(h)[0], h) for h in rad + dire), reverse=True)
    lines.append("Сильнейшие в патче: " + e(", ".join(f"{name(h)} {pct(w)}" for w, h in best[:2])))
    tot = model.totals(rad + dire)
    if tot.get("kills"):
        t = tot["kills"]
        side = "больше" if t["pred"] > t["mean"] else "меньше"
        lines.append(f"<b>Фраги: ~{t['pred']:.0f}</b> при среднем {t['mean']:.0f} → тотал <b>{side}</b>")
        lines.append(f"   ({e(strength(t['hist']))})")
    if tot.get("dur"):
        t = tot["dur"]
        side = "больше" if t["pred"] > t["mean"] else "меньше"
        lines.append(f"Время: ~{fmt_minutes(t['pred'])} при среднем {fmt_minutes(t['mean'])} → тотал {side}")
        lines.append(f"   ({e(strength(t['hist']))})")
    lines.append(f"<i>Патч {e(model.patch)}. Оценка только по героям, без учёта силы команд.</i>")
    return "\n".join(lines)


def main():
    if not TOKEN:
        print("TELEGRAM_TOKEN не задан — бот не запускается")
        return
    st = load_state()
    me = tg("getMe").get("result") or {}
    print("бот:", "@" + str(me.get("username")))
    find_chat(st)
    if not st.get("chat"):
        print("Чат не найден: откройте бота в Telegram и нажмите Start")
        save_state(st)
        return
    model = Model(json.load(open("docs/data.json", encoding="utf-8")))
    live = od("/live") or []
    games = [g for g in live if g.get("league_id") and g.get("team_name_radiant") and g.get("team_name_dire")]
    recent = None
    sent_now = 0
    for g in games:
        mid = str(g.get("match_id"))
        if mid in st["sent"]:
            continue
        pl = g.get("players") or []
        rad = [p["hero_id"] for p in pl if p.get("team") == 0 and p.get("hero_id")]
        dire = [p["hero_id"] for p in pl if p.get("team") == 1 and p.get("hero_id")]
        if len(rad) != 5 or len(dire) != 5:
            continue
        if g.get("game_time", 0) > 25 * 60:  # игра давно идёт (например, бот был выключен) — не спамим старым
            st["sent"][mid] = time.time()
            continue
        if recent is None:
            recent = od("/proMatches") or []
        text = message(model, g, rad, dire, map_number(g.get("series_id"), g.get("match_id"), recent))
        if tg("sendMessage", chat_id=st["chat"], text=text, parse_mode="HTML", disable_web_page_preview=True).get("ok"):
            st["sent"][mid] = time.time()
            sent_now += 1
    if st.pop("test", False):
        tg("sendMessage", chat_id=st["chat"], text=f"Бот работает. Турнирных матчей в эфире: {len(games)}, "
           f"с готовым драфтом и без сообщения: {sent_now}.")
    print(f"турнирных матчей в эфире: {len(games)}, отправлено: {sent_now}")
    save_state(st)


if __name__ == "__main__":
    main()
