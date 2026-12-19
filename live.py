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

import oddin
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
    "win_ev": 0.03,            # победа: ставим, если ожидание по твоим кэфам П1/П2 от +3%
    "kills_edge": 4,           # тотал: ставим, если прогноз отличается от твоей линии на 4+ фрага
    "kills_odds_default": 1.85,  # тотал: кэф, если в сообщении указана только линия
    "reply_minutes": 30,       # кэфы можно прислать в течение 30 минут после драфта
    "max_real_minutes": 10,    # авто-ставка по кэфам Oddin, только если с реального начала игры прошло не больше 10 мин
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
    st["why"] = {k: v for k, v in st.get("why", {}).items() if k in st["sent"]}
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


def parse_reply(text):
    """«62.5 1.89 1.81 1.75 2.05» → тотал, ТБ, ТМ, П1, П2. «п 1.75 2.05» → только победа."""
    t = (text or "").strip().lower()
    nums = [float(x.replace(",", ".")) for x in re.findall(r"\d+(?:[.,]\d+)?", t)]
    win_only = bool(re.match(r"^(п|p|п1|p1)\b", t))
    if win_only:
        nums = [x for x in nums if not (x == 1 and t.startswith(("п1", "p1")))]
        return {"win": nums[:2]} if len(nums) >= 2 else None
    if not nums or not 10 <= nums[0] <= 150:
        return None
    out = {"line": nums[0], "kills_odds": nums[1:3]}
    if len(nums) >= 5:
        out["win"] = nums[3:5]
    elif len(nums) == 4:
        return None
    return out


def make_bet(b, target, model, strategy, **kw):
    old = next((x for x in b["bets"] if x["match_id"] == target["match_id"] and x["strategy"] == strategy), None)
    if old and old.get("result"):
        return None
    if old:
        b["bets"].remove(old)
    stake = round(bank(b, strategy) * RULES["stake"], 2)
    b["bets"].append(dict({"id": f"{target['match_id']}-{strategy}", "match_id": target["match_id"], "t": int(time.time()),
                           "rad": target["rad"], "dire": target["dire"], "map": target.get("map"), "patch": model.patch,
                           "strategy": strategy, "source": "Parik24", "stake": stake, "result": None, "profit": None}, **kw))
    return stake


def judge_kills(b, target, model, line, odds, source="Parik24"):
    pred = target["pred"]
    dev = pred - line
    side = "over" if dev > 0 else "under"
    o = (odds[0] if side == "over" else odds[1]) if len(odds) >= 2 else (odds[0] if odds else RULES["kills_odds_default"])
    tot = (model.data.get("draft") or {}).get("totals", {}).get("kills", {})
    hist = next((x for x in tot.get("buckets", []) if x["lo"] <= abs(dev) and (x["hi"] is None or abs(dev) < x["hi"])), None)
    hit = hist["hit"] if hist and hist.get("hit") is not None else 0.5
    ev = hit * o - 1
    name = "ТБ" if side == "over" else "ТМ"
    out = [f"<b>Тотал:</b> линия {line}, модель ждёт ~{pred:.0f} фрагов → {name} {line} (отклонение {abs(dev):.1f})",
           f"Исторически при таком отклонении угадано {hit * 100:.0f}%" + (f" из {hist['n']} матчей" if hist else "")
           + f", кэф {o} → ожидание {ev * 100:+.1f}%"]
    if abs(dev) < RULES["kills_edge"]:
        out.append(f"❌ Не ставить: отклонение меньше {RULES['kills_edge']} фрагов.")
    elif ev <= 0:
        out.append("❌ Не ставить: при таком кэфе невыгодно.")
    elif target.get("demo"):
        out.append(f"✅ <b>Ставить: {name} {line}</b> по кэфу {o}")
    else:
        stake = make_bet(b, target, model, "kills", pick=side, line=line, pred=round(pred, 1), odds=o, source=source)
        out.append(f"✅ <b>Ставить: {name} {line}</b> по кэфу {o}. Виртуальная ставка ${stake:.2f}" if stake is not None
                   else "По этой карте ставка на тотал уже рассчитана.")
    return out


def judge_win(b, target, model, o1, o2, source="Parik24"):
    """Кэфы букмекера уже учитывают силу команд; модель добавляет к ним поправку на драфт."""
    e = html.escape
    p1_book = (1 / o1) / (1 / o1 + 1 / o2)                      # шанс первой команды по букмекеру, без маржи
    p_draft = target.get("p_draft", 0.5)
    p1 = 1 / (1 + math.exp(-(logit(p1_book) + logit(p_draft))))  # + поправка на драфт
    ev1, ev2 = p1 * o1 - 1, (1 - p1) * o2 - 1
    out = [f"<b>Победа:</b> букмекер {e(target['rad'])} {pct(p1_book)}, с поправкой на драфт {pct(p1)}",
           f"Ожидание: {e(target['rad'])} по {o1} → {ev1 * 100:+.1f}%, {e(target['dire'])} по {o2} → {ev2 * 100:+.1f}%"]
    pick, o, ev = ("radiant", o1, ev1) if ev1 >= ev2 else ("dire", o2, ev2)
    team = target["rad"] if pick == "radiant" else target["dire"]
    if ev < RULES["win_ev"]:
        out.append("❌ Не ставить: драфт не даёт перевеса над линией букмекера.")
    elif target.get("demo"):
        out.append(f"✅ <b>Ставить: победа {e(team)}</b> по кэфу {o}")
    else:
        stake = make_bet(b, target, model, "win", pick=pick, odds=o, p=round(p1 if pick == "radiant" else 1 - p1, 4),
                         source=source)
        out.append(f"✅ <b>Ставить: победа {e(team)}</b> по кэфу {o}. Виртуальная ставка ${stake:.2f}" if stake is not None
                   else "По этой карте ставка на победу уже рассчитана.")
    return out


def auto_bets(b, model, g, target):
    """Кэфы Oddin (OddiWire) на эту карту: решение и виртуальная ставка без ручного ввода."""
    e = html.escape
    q = oddin.map_odds(target["rad"], target["dire"], target.get("map"))
    if "error" in q:
        return [f"Кэфы Oddin: {e(q['error'])}. Можешь прислать кэфы с Parik24 ответом на это сообщение."]
    real = (g.get("game_time") or 0) + (g.get("delay") or 0)
    head = ["<b>Кэфы Oddin" + (" (live)" if q.get("live") else "") + ":</b>"
            + (f" тотал {q['kills'][0]} (ТБ {q['kills'][1]} / ТМ {q['kills'][2]})" if q.get("kills") else "")
            + (f"; П1 {q['win'][0]} / П2 {q['win'][1]}" if q.get("win") else "")]
    if real > RULES["max_real_minutes"] * 60:
        return head + [f"⏳ Ставки не делаются: на самом деле игра идёт уже ~{real // 60} мин "
                       f"(задержка трансляции {(g.get('delay') or 0) // 60} мин) — линия уже учитывает ход игры."]
    out = head
    if q.get("kills"):
        line, po, pu = q["kills"]
        out += judge_kills(b, target, model, line, [po, pu], source="Oddin")
    if q.get("win"):
        out += judge_win(b, target, model, q["win"][0], q["win"][1], source="Oddin")
    return out


HELP = ("Ответь (Reply) на сообщение с драфтом кэфами с Parik24:\n"
        "<code>62.5 1.89 1.81 1.75 2.05</code> — тотал, ТБ, ТМ, П1, П2\n"
        "<code>62.5 1.89 1.81</code> — только тотал\n"
        "<code>п 1.75 2.05</code> — только победа\n"
        "П1 — первая команда в сообщении бота, П2 — вторая.")


def handle_reply(b, st, model, msg):
    req = parse_reply(msg.get("text"))
    if not req:
        return "Не понял.\n" + HELP
    msgs = st.get("msgs", {})
    rid = str((msg.get("reply_to_message") or {}).get("message_id", ""))
    target = msgs.get(rid) or (msgs.get(str(st.get("last_msg"))) if not rid else None)
    if not target:
        return "Не нашёл, к какой карте это относится. Ответь (Reply) прямо на сообщение с драфтом."
    if time.time() - target["t"] > RULES["reply_minutes"] * 60 and not target.get("demo"):
        return f"Слишком поздно: с драфта прошло больше {RULES['reply_minutes']} минут, ставку не делаю."
    out = [f"<b>{html.escape(target['rad'])} — {html.escape(target['dire'])}</b>" + (f", карта {target['map']}" if target.get("map") else "")]
    if "line" in req:
        out += [""] + judge_kills(b, target, model, req["line"], [x for x in req["kills_odds"] if 1.01 <= x <= 20])
    if req.get("win"):
        o1, o2 = req["win"]
        if 1.01 <= o1 <= 50 and 1.01 <= o2 <= 50:
            out += [""] + judge_win(b, target, model, o1, o2)
        else:
            out += ["", "Кэфы на победу странные, пропускаю."]
    if target.get("demo"):
        out += ["", "🧪 Это пример — ставки не записаны."]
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
    gt = g.get("game_time") or 0
    delay = g.get("delay") or 0
    if gt > 0 or delay:
        when = f"Игра идёт {gt // 60} мин" if gt >= 60 else ("Игра только началась" if gt >= 0 else "Пики готовы, игра вот-вот начнётся")
        lines.append(f"<i>{when}" + (f"; турнир показывает матч с задержкой {delay // 60} мин" if delay else "") + "</i>")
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

    if tot.get("dur"):
        t = tot["dur"]
        side = "больше" if t["pred"] > t["mean"] else "меньше"
        lines.append(f"Время: ~{fmt_minutes(t['pred'])} при среднем {fmt_minutes(t['mean'])} → тотал {side}")
        lines.append(f"   ({e(strength(t['hist']))})")
    lines.append("")
    lines.append(f"👉 Ответь кэфами с Parik24: <code>тотал ТБ ТМ П1 П2</code>, например <code>62.5 1.89 1.81 1.75 2.05</code>"
                 f"\n   П1 — {e(rn)}, П2 — {e(dn)}")
    return "\n".join(lines)


def demo(st, model):
    """/demo — пример сообщения (ставки не записываются)."""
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
    res = tg("sendMessage", chat_id=st["chat"], text=text, parse_mode="HTML")
    kills = model.totals(hs).get("kills")
    if res.get("ok") and kills:
        st["msgs"][str(res["result"]["message_id"])] = {"match_id": 0, "t": int(time.time()), "map": 2, "demo": True,
                                                         "rad": "Team Spirit", "dire": "Team Liquid", "pred": kills["pred"],
                                                         "p_draft": model.win_prob(hs[:5], hs[5:])}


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
            tg("sendMessage", chat_id=st["chat"], text=handle_reply(b, st, model, msg), parse_mode="HTML",
               reply_to_message_id=msg.get("message_id"))
    settle(b, st["chat"])
    live = od("/live") or []
    games = [g for g in live if g.get("league_id") and g.get("team_name_radiant") and g.get("team_name_dire")]
    recent = None
    sent_now = 0
    skipped = 0
    report = []  # что с каждым матчем — для консоли и /test
    for g in games:
        mid = str(g.get("match_id"))
        pair = f'{g.get("team_name_radiant")} — {g.get("team_name_dire")}'
        if mid in st["sent"]:
            report.append(f"{pair}: уже обработан ({st.get('why', {}).get(mid, 'прислан')})")
            continue
        pl = g.get("players") or []
        rad = [p["hero_id"] for p in pl if p.get("team") == 0 and p.get("hero_id")]
        dire = [p["hero_id"] for p in pl if p.get("team") == 1 and p.get("hero_id")]
        if len(rad) != 5 or len(dire) != 5:
            report.append(f"{pair}: идёт драфт или задержка трансляции, пики ещё не видны")
            continue
        if g.get("game_time", 0) > 25 * 60:  # игра давно идёт (например, бот был выключен) — не спамим старым
            st["sent"][mid] = time.time()
            st.setdefault("why", {})[mid] = "пропущен: игра уже давно шла"
            report.append(f"{pair}: пропущен, игра уже давно идёт")
            continue
        on_pm = polymarket.has_match(g.get("team_name_radiant"), g.get("team_name_dire"))
        if on_pm is False:  # матча нет на Polymarket — не присылаем
            st["sent"][mid] = time.time()
            st.setdefault("why", {})[mid] = "пропущен: не найден на Polymarket"
            report.append(f"{pair}: пропущен, не найден на Polymarket")
            skipped += 1
            continue
        if recent is None:
            recent = od("/proMatches") or []
        map_no = map_number(g.get("series_id"), g.get("match_id"), recent)
        text = message(model, g, rad, dire, map_no)
        kills0 = model.totals(rad + dire).get("kills")
        target = {"match_id": g["match_id"], "t": int(time.time()), "map": map_no,
                  "rad": g.get("team_name_radiant") or "Radiant", "dire": g.get("team_name_dire") or "Dire",
                  "pred": kills0["pred"] if kills0 else None, "p_draft": model.win_prob(rad, dire)}
        if kills0:
            text += "\n\n" + "\n".join(auto_bets(b, model, g, target))
        if on_pm is None:
            text = "⚠️ <i>Не удалось проверить, есть ли этот матч на Polymarket (сайт не ответил) — присылаю на всякий случай.</i>\n\n" + text
        res = tg("sendMessage", chat_id=st["chat"], text=text, parse_mode="HTML", disable_web_page_preview=True)
        if res.get("ok"):
            st["sent"][mid] = time.time()
            report.append(f"{pair}: прислан сейчас")
            sent_now += 1
            if kills0:
                mid_tg = res["result"]["message_id"]
                st["msgs"][str(mid_tg)] = target
                st["last_msg"] = mid_tg
    if st.pop("test", False):
        pm = polymarket.status() + ". OddiWire: " + oddin.status()
        tg("sendMessage", chat_id=st["chat"], text=f"Бот работает. Турнирных матчей в эфире: {len(games)}. "
           f"Polymarket {pm}.\n\n" + ("\n".join("• " + r for r in report) or "Сейчас нет турнирных матчей.")
           + "\n\nPolymarket сейчас: " + "; ".join(f"{a} — {b}" for a, b, _ in (polymarket.pairs() or []))[:1500])
    print(time.strftime("%H:%M:%S"), f"турнирных матчей в эфире: {len(games)}, отправлено: {sent_now}, "
          f"пропущено (нет на Polymarket): {skipped}, Polymarket {polymarket.status()}")
    for r in report:
        print("   ", r)
    save_bets(b)
    save_state(st)


if __name__ == "__main__":
    main()
