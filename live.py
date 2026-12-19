"""Telegram-бот: оценка драфта турнирных матчей в прямом эфире и виртуальные ставки по готовым пикам.

Запускается каждые 5 минут (.github/workflows/live.yml). Состояние (чат и уже отправленные карты)
хранится в .state/live.json (кэш GitHub Actions). Ставки — в docs/live_bets.json (коммитится в репозиторий,
сайт показывает их на вкладке «Ставки»).
"""
import html
import json
import math
import os
import re
import time

import requests

import polymarket
from draft_model import Model, strength

TOKEN = os.environ.get("TELEGRAM_TOKEN")
STATE_FILE = ".state/live.json"
TG = f"https://api.telegram.org/bot{TOKEN}"
OD = "https://api.opendota.com/api"
S = requests.Session()

BETS_FILE = "docs/live_bets.json"
RULES = {
    "start_bank": 1000.0,      # стартовый банк каждой стратегии, $
    "stake": 0.01,             # ставка — 1% от текущего банка
    "win_ev": 0.03,            # победа: ставим, если ожидание по цене Polymarket +3% и выше
    "max_spread": 0.15,        # победа: не ставим, если разница цен покупки и продажи больше 15 центов
    "kills_edge": 4,           # тотал: ставим, если прогноз отличается от твоей линии на 4+ фрага
    "kills_odds_default": 1.85,  # тотал: кэф, если в сообщении указана только линия
    "reply_minutes": 30,       # линию на тотал можно прислать в течение 30 минут после драфта
    "max_game_time": 600,      # ставку на победу делаем, только если игра идёт не дольше 10 минут
}


def load_state():
    try:
        return json.load(open(STATE_FILE, encoding="utf-8"))
    except Exception:
        return {"chat": None, "sent": {}, "offset": 0}


def save_state(st):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    cutoff = time.time() - 3 * 86400
    st["sent"] = {k: v for k, v in st["sent"].items() if v > cutoff}
    st["msgs"] = {k: v for k, v in st.get("msgs", {}).items() if v["t"] > cutoff}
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


def updates(st):
    """Новые сообщения боту. Привязка к первому написавшему; чужие чаты игнорируются."""
    upd = tg("getUpdates", offset=st.get("offset", 0), timeout=0).get("result") or []
    print("новых сообщений боту:", len(upd))
    mine = []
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
        elif chat["id"] == st["chat"]:
            mine.append(msg)
    return mine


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


def load_bets():
    try:
        b = json.load(open(BETS_FILE, encoding="utf-8"))
    except Exception:
        b = {"bets": []}
    b["_was"] = json.dumps([b["bets"], b.get("rules")], sort_keys=True)
    b["rules"] = RULES
    return b


def save_bets(b):
    """Пишем файл только при изменениях, чтобы не делать коммит каждые 5 минут."""
    was = b.pop("_was", None)
    if json.dumps([b["bets"], b["rules"]], sort_keys=True) == was:
        return
    b["updated"] = int(time.time())
    json.dump(b, open(BETS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=0)


def bank(b, strategy):
    return RULES["start_bank"] + sum(x["profit"] for x in b["bets"] if x["strategy"] == strategy and x.get("profit") is not None)


def logit(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def place_bets(b, model, g, rad, dire, map_no):
    """Ставка на победу на карте по живой цене Polymarket. Возвращает строки для сообщения."""
    rn, dn = g.get("team_name_radiant") or "Radiant", g.get("team_name_dire") or "Dire"
    e = html.escape
    lines = []
    if g.get("game_time", 0) > RULES["max_game_time"]:
        return [f"Победа: ставки нет, игра идёт уже {g['game_time'] // 60} мин."]
    q = polymarket.quote(rn, dn, map_no)
    if "error" in q:
        return [f"Победа: ставки нет — {e(q['error'])}."]
    r, d = q["r"], q["d"]
    # цена рынка на Radiant: середина между покупкой и продажей
    mid_r = (r["ask"] + r["bid"]) / 2 if r.get("bid") is not None else (r["ask"] + 1 - d["ask"]) / 2
    p_draft = model.win_prob(rad, dire)
    p_r = 1 / (1 + math.exp(-(logit(mid_r) + logit(p_draft))))  # цена рынка + поправка на драфт
    lines.append(f"Polymarket: {e(rn)} {r['ask'] * 100:.0f}¢ (кэф {1 / r['ask']:.2f}), {e(dn)} {d['ask'] * 100:.0f}¢ (кэф {1 / d['ask']:.2f})")
    lines.append(f"С поправкой на драфт: {e(rn)} {pct(p_r)}, {e(dn)} {pct(1 - p_r)}")
    spread = max(r["ask"] - (r.get("bid") or 0), d["ask"] - (d.get("bid") or 0))
    ev_r, ev_d = p_r / r["ask"] - 1, (1 - p_r) / d["ask"] - 1
    pick, ask, ev = ("radiant", r["ask"], ev_r) if ev_r >= ev_d else ("dire", d["ask"], ev_d)
    if spread > RULES["max_spread"]:
        lines.append("Победа: ставки нет — на рынке слишком мало денег (большой разрыв цен).")
    elif ev < RULES["win_ev"]:
        lines.append(f"Победа: ставки нет — выгоды нет (лучшее ожидание {ev * 100:+.1f}%).")
    else:
        odds = round(1 / ask, 2)
        stake = round(bank(b, "win") * RULES["stake"], 2)
        b["bets"].append({"id": f"{g['match_id']}-win", "match_id": g["match_id"], "t": int(time.time()),
                          "rad": rn, "dire": dn, "map": map_no, "patch": model.patch, "game_time": g.get("game_time", 0),
                          "strategy": "win", "pick": pick, "p": round(p_r if pick == "radiant" else 1 - p_r, 4),
                          "odds": odds, "source": "Polymarket", "market": q.get("slug"),
                          "stake": stake, "result": None, "profit": None})
        lines.append(f"🎯 Ставка: победа {e(rn if pick == 'radiant' else dn)} на карте, кэф {odds} (Polymarket), "
                     f"ожидание {ev * 100:+.1f}%, ${stake:.2f}")
    return lines


def handle_line(b, st, model, msg):
    """Пользователь прислал линию тотала с Parik24: «57.5 1.83 1.95» (линия, кэф ТБ, кэф ТМ)."""
    nums = [float(x.replace(",", ".")) for x in re.findall(r"\d+(?:[.,]\d+)?", msg.get("text") or "")]
    if not nums or not 10 <= nums[0] <= 150:
        return ("Не понял. Пришли линию тотала фрагов и кэфы ответом на сообщение с драфтом, например:\n"
                "<code>57.5 1.83 1.95</code> — линия, кэф на ТБ, кэф на ТМ.")
    line, odds = nums[0], [x for x in nums[1:] if 1.01 <= x <= 20]
    msgs = st.get("msgs", {})
    rid = str((msg.get("reply_to_message") or {}).get("message_id", ""))
    target = msgs.get(rid) or (msgs.get(str(st.get("last_msg"))) if not rid else None)
    if not target:
        return "Не нашёл, к какой карте это относится. Ответь (Reply) прямо на сообщение с драфтом."
    if time.time() - target["t"] > RULES["reply_minutes"] * 60:
        return f"Слишком поздно: с драфта прошло больше {RULES['reply_minutes']} минут, ставку не делаю."
    pred = target["pred"]
    dev = pred - line
    side = "over" if dev > 0 else "under"
    if len(odds) >= 2:
        o = odds[0] if side == "over" else odds[1]
    elif odds:
        o = odds[0]
    else:
        o = RULES["kills_odds_default"]
    tot = (model.data.get("draft") or {}).get("totals", {}).get("kills", {})
    hist = next((x for x in tot.get("buckets", []) if x["lo"] <= abs(dev) and (x["hi"] is None or abs(dev) < x["hi"])), None)
    hit = hist["hit"] if hist and hist.get("hit") is not None else 0.5
    ev = hit * o - 1
    name = "ТБ" if side == "over" else "ТМ"
    head = f"<b>{html.escape(target['rad'])} — {html.escape(target['dire'])}</b>" + (f", карта {target['map']}" if target.get("map") else "")
    out = [head, f"Твоя линия {line}, модель ждёт ~{pred:.0f} фрагов → {name} {line} (отклонение {abs(dev):.1f})",
           f"Исторически при таком отклонении угадано {hit * 100:.0f}%" + (f" из {hist['n']} матчей" if hist else "")
           + f", кэф {o} → ожидание {ev * 100:+.1f}%"]
    if target.get("demo"):
        verdict = (f"✅ <b>Ставить: {name} {line}</b>" if abs(dev) >= RULES["kills_edge"] and ev > 0
                   else "❌ Не ставить" + (": сигнал слабый" if abs(dev) < RULES["kills_edge"] else ": кэф невыгодный"))
        out.append(verdict + "\n🧪 Это пример — ставка не записана. В настоящем матче бот сделает виртуальную ставку и покажет её на сайте.")
        return "\n".join(out)
    if abs(dev) >= RULES["kills_edge"] and ev > 0:
        old = next((x for x in b["bets"] if x["match_id"] == target["match_id"] and x["strategy"] == "kills"), None)
        if old and old.get("result"):
            out.append("По этой карте ставка уже рассчитана.")
            return "\n".join(out)
        if old:
            b["bets"].remove(old)
        stake = round(bank(b, "kills") * RULES["stake"], 2)
        b["bets"].append({"id": f"{target['match_id']}-kills", "match_id": target["match_id"], "t": int(time.time()),
                          "rad": target["rad"], "dire": target["dire"], "map": target.get("map"), "patch": model.patch,
                          "strategy": "kills", "pick": side, "line": line, "pred": round(pred, 1), "odds": o,
                          "source": "линия Parik24", "stake": stake, "result": None, "profit": None})
        out.append(f"✅ <b>Ставить: {name} {line}</b>. Виртуальная ставка ${stake:.2f} по кэфу {o}.")
    elif abs(dev) < RULES["kills_edge"]:
        out.append(f"❌ Не ставить: отклонение меньше {RULES['kills_edge']} фрагов, сигнал слабый.")
    else:
        out.append("❌ Не ставить: при таком кэфе ставка невыгодна.")
    return "\n".join(out)


def settle(b, chat):
    """Рассчитать ставки по итогам карты (OpenDota) и прислать итог."""
    by_match = {}
    for x in b["bets"]:
        if x["result"] is None and time.time() - x["t"] > 15 * 60:
            by_match.setdefault(x["match_id"], []).append(x)
    for mid, bets in list(by_match.items())[:10]:
        m = od(f"/matches/{mid}")
        if not m or m.get("radiant_win") is None or m.get("radiant_score") is None:
            if time.time() - bets[0]["t"] > 8 * 3600:  # результата так и нет — отменяем
                for x in bets:
                    x.update(result="void", profit=0.0)
            continue
        kills = m["radiant_score"] + m["dire_score"]
        winner = "radiant" if m["radiant_win"] else "dire"
        out = []
        for x in bets:
            if x["strategy"] == "kills":
                won = (kills > x["line"]) == (x["pick"] == "over")
                what = f"{'ТБ' if x['pick'] == 'over' else 'ТМ'} {x['line']}"
            else:
                won = winner == x["pick"]
                what = f"победа {x['rad'] if x['pick'] == 'radiant' else x['dire']}"
            x.update(result="win" if won else "lose", actual_kills=kills, winner=winner,
                     profit=round(x["stake"] * (x.get("odds", 1.85) - 1) if won else -x["stake"], 2))
            out.append(f"{'✅' if won else '❌'} {html.escape(what)}: {x['profit']:+.2f}$ → банк ${bank(b, x['strategy']):.2f}")
        x = bets[0]
        head = f"<b>Итог: {html.escape(x['rad'])} — {html.escape(x['dire'])}</b>" + (f", карта {x['map']}" if x.get("map") else "")
        wn = x["rad"] if winner == "radiant" else x["dire"]
        text = "\n".join([head, f"Победил {html.escape(wn)}, фрагов {kills}"] + out)
        if chat:
            tg("sendMessage", chat_id=chat, text=text, parse_mode="HTML")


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
        lines.append(f"Перевес по драфту: {e(fav)} {pct(pf)}")
    best = sorted(((model.winrate(h)[0], h) for h in rad + dire), reverse=True)
    lines.append("Сильнейшие в патче: " + e(", ".join(f"{name(h)} {pct(w)}" for w, h in best[:2])))
    tot = model.totals(rad + dire)
    if tot.get("kills"):
        t = tot["kills"]
        side = "больше" if t["pred"] > t["mean"] else "меньше"
        lines.append(f"<b>Фраги: ~{t['pred']:.0f}</b> при среднем {t['mean']:.0f} → тотал <b>{side}</b>")
        lines.append(f"   ({e(strength(t['hist']))})")
        lines.append("   Пришли ответом линию и кэфы с Parik24, например <code>57.5 1.83 1.95</code> (линия, ТБ, ТМ) — скажу, выгодно ли.")
    if tot.get("dur"):
        t = tot["dur"]
        side = "больше" if t["pred"] > t["mean"] else "меньше"
        lines.append(f"Время: ~{fmt_minutes(t['pred'])} при среднем {fmt_minutes(t['mean'])} → тотал {side}")
        lines.append(f"   ({e(strength(t['hist']))})")
    return "\n".join(lines)


def demo(st, model):
    """/demo — пример сообщения с драфтом и ценами (ставки не записываются)."""
    import random
    rnd = random.Random(7)
    heroes = [int(k) for k in model.names]
    best = None
    for _ in range(2000):  # драфт с заметным сигналом по фрагам, чтобы пример был наглядным
        hs = rnd.sample(heroes, 10)
        t = model.totals(hs).get("kills")
        if t and 7 <= abs(t["pred"] - t["mean"]) <= 12 and (best is None or rnd.random() < 0.3):
            best = hs
    hs = best or rnd.sample(heroes, 10)
    g = {"match_id": 0, "team_name_radiant": "Team Spirit", "team_name_dire": "Team Liquid", "game_time": 60}
    text = "🧪 <b>ПРИМЕР</b> (не настоящий матч, ставки не записываются)\n\n" + message(model, g, hs[:5], hs[5:], 2)
    p_draft = model.win_prob(hs[:5], hs[5:])
    ask_r, ask_d = 0.47, 0.55
    p_r = 1 / (1 + math.exp(-(logit((ask_r - 0.01 + 1 - ask_d + 0.01) / 2) + logit(p_draft))))
    ev_r, ev_d = p_r / ask_r - 1, (1 - p_r) / ask_d - 1
    text += (f"\n\nPolymarket: Team Spirit {ask_r * 100:.0f}¢ (кэф {1 / ask_r:.2f}), Team Liquid {ask_d * 100:.0f}¢ (кэф {1 / ask_d:.2f})"
             f"\nС поправкой на драфт: Team Spirit {pct(p_r)}, Team Liquid {pct(1 - p_r)}")
    pick, ev, o = ("Team Spirit", ev_r, 1 / ask_r) if ev_r >= ev_d else ("Team Liquid", ev_d, 1 / ask_d)
    if ev >= RULES["win_ev"]:
        text += f"\n🎯 Ставка: победа {pick} на карте, кэф {o:.2f} (Polymarket), ожидание {ev * 100:+.1f}%, $10.00"
    else:
        text += f"\nПобеда: ставки нет — выгоды нет (лучшее ожидание {ev * 100:+.1f}%)."
    text += ("\n\n👉 <b>Попробуй:</b> нажми на это сообщение → «Ответить» и напиши линию и кэфы, например "
             "<code>57.5 1.83 1.95</code>")
    res = tg("sendMessage", chat_id=st["chat"], text=text, parse_mode="HTML")
    kills = model.totals(hs).get("kills")
    if res.get("ok") and kills:
        st["msgs"][str(res["result"]["message_id"])] = {"match_id": 0, "t": int(time.time()), "map": 2, "demo": True,
                                                         "rad": "Team Spirit", "dire": "Team Liquid", "pred": kills["pred"]}


def main():
    if not TOKEN:
        print("TELEGRAM_TOKEN не задан — бот не запускается")
        return
    st = load_state()
    st.setdefault("msgs", {})
    me = tg("getMe").get("result") or {}
    print("бот:", "@" + str(me.get("username")))
    incoming = updates(st)
    if not st.get("chat"):
        print("Чат не найден: откройте бота в Telegram и нажмите Start")
        save_state(st)
        return
    model = Model(json.load(open("docs/data.json", encoding="utf-8")))
    b = load_bets()
    for msg in incoming:
        text = msg.get("text") or ""
        if text.startswith("/test"):
            st["test"] = True
        elif text.startswith("/demo"):
            demo(st, model)
        elif text.startswith("/"):
            continue
        else:
            tg("sendMessage", chat_id=st["chat"], text=handle_line(b, st, model, msg), parse_mode="HTML",
               reply_to_message_id=msg.get("message_id"))
    settle(b, st["chat"])
    live = od("/live") or []
    games = [g for g in live if g.get("league_id") and g.get("team_name_radiant") and g.get("team_name_dire")]
    recent = None
    sent_now = 0
    skipped = 0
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
        on_pm = polymarket.has_match(g.get("team_name_radiant"), g.get("team_name_dire"))
        if on_pm is False:  # матча нет на Polymarket — не анализируем
            st["sent"][mid] = time.time()
            skipped += 1
            continue
        if recent is None:
            recent = od("/proMatches") or []
        map_no = map_number(g.get("series_id"), g.get("match_id"), recent)
        text = message(model, g, rad, dire, map_no)
        if not any(x["match_id"] == g["match_id"] for x in b["bets"]):
            text += "\n\n" + "\n".join(place_bets(b, model, g, rad, dire, map_no))
        res = tg("sendMessage", chat_id=st["chat"], text=text, parse_mode="HTML", disable_web_page_preview=True)
        if res.get("ok"):
            st["sent"][mid] = time.time()
            sent_now += 1
            kills = model.totals(rad + dire).get("kills")
            if kills:
                mid_tg = res["result"]["message_id"]
                st["msgs"][str(mid_tg)] = {"match_id": g["match_id"], "t": int(time.time()), "map": map_no,
                                           "rad": g.get("team_name_radiant") or "Radiant",
                                           "dire": g.get("team_name_dire") or "Dire", "pred": kills["pred"]}
                st["last_msg"] = mid_tg
    if st.pop("test", False):
        pm = "недоступен" if polymarket._cache.get("error") else "доступен"
        tg("sendMessage", chat_id=st["chat"], text=f"Бот работает. Турнирных матчей в эфире: {len(games)}. "
           f"Polymarket {pm}. Отправлено сейчас: {sent_now}, пропущено (нет на Polymarket): {skipped}.")
    print(f"турнирных матчей в эфире: {len(games)}, отправлено: {sent_now}, пропущено (нет на Polymarket): {skipped}")
    save_bets(b)
    save_state(st)


if __name__ == "__main__":
    main()
