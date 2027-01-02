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
from collections import deque
from statistics import NormalDist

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
    "stake_usd": 10,           # ставка — всегда $10
    "win_ev": 0.05,            # победа: ставим, если ожидание не меньше 5%
    "win_trust": 0.5,          # вес нашей модели против кэфа букмекера
    "win_max_odds": 3.0,       # кэфы от 3 на истории теряли почти половину банка
    "win_min_known": 7,        # сколько из 10 игроков модель должна знать
    "win_model": 2,            # версия модели победы: 2 — команды + игроки + герои (с 02.01.2027)
    "kills_edge": 4,           # тотал: ставим, если прогноз отличается от твоей линии на 4+ фрага
    "kills_edge_over": 6,      # для ТБ строже (с 02.01.2027): на настоящих кэфах ТБ с разницей 4–6 были в минусе
    "kills_trust": 0.5,        # насколько верим своему прогнозу против линии: 0.5 — берём середину между ними
    "kills_sd_k": 0.27,        # обычный разброс фрагов: 27% от прогноза (по прошлым картам)
    "kills_model": 2,          # версия модели тоталов: 2 — герои + команды + игроки + лига (с 24.12.2026)
    "kills_odds_default": 1.85,  # тотал: кэф, если в сообщении указана только линия
    "reply_minutes": 30,       # кэфы можно прислать в течение 30 минут после драфта
}


def load_state():
    try:
        return json.load(open(STATE_FILE, encoding="utf-8"))
    except Exception:
        return {"chat": None, "sent": {}, "offset": 0}


RESTART = False                    # /restart из Telegram: bot_loop.py увидит и перезапустит бота
LOG = deque(maxlen=400)            # последние строки журнала (их пишет bot_loop.py) — для команды /log


def hide(text):
    """Убрать ключи из текста, прежде чем отправлять его в Telegram."""
    text = re.sub(r"\b\d{6,}:[\w-]{20,}", "[ключ]", text)
    for k in (TOKEN, oddin.key()):
        if k:
            text = text.replace(k, "[ключ]")
    return text


def log_tail(n=3500):
    return hide("\n".join(LOG))[-n:] or "Журнал пока пуст."


def commands(st, incoming):
    """/log, /restart и /help — до всего остального, чтобы работали, даже если проверка матчей сломалась."""
    global RESTART
    rest = []
    for msg in incoming:
        text = (msg.get("text") or "").strip().lower()
        if text.startswith("/log"):
            tg("sendMessage", chat_id=st["chat"], text="Последние строки журнала:\n\n" + log_tail())
        elif text.startswith("/restart"):
            tg("sendMessage", chat_id=st["chat"], text="Перезапускаюсь и забираю свежие обновления. Вернусь через минуту, проверь командой /test.")
            RESTART = True
        elif text.startswith("/help"):
            tg("sendMessage", chat_id=st["chat"], text="/test — проверить, что бот работает\n/log — последние строки журнала\n"
               "/restart — перезапустить и обновить\n/demo — пример сообщения")
        else:
            rest.append(msg)
    if len(rest) != len(incoming):
        save_state(st)
    return rest


def save_state(st):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    cutoff = time.time() - 3 * 86400
    st["sent"] = {k: v for k, v in st["sent"].items() if v > cutoff}
    st["msgs"] = {k: v for k, v in st.get("msgs", {}).items() if v["t"] > cutoff}
    st["series"] = {k: v for k, v in st.get("series", {}).items() if max(v.values()) > cutoff}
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


OD_CALLS = {"day": "", "n": 0}


def od_calls():
    day = time.strftime("%Y-%m-%d", time.gmtime())
    if OD_CALLS["day"] != day:
        OD_CALLS.update(day=day, n=0)
    return OD_CALLS["n"]


def od(path):
    od_calls()
    OD_CALLS["n"] += 1
    try:
        r = S.get(OD + path, timeout=30)
        return r.json() if r.status_code == 200 else None
    except Exception as e:
        print("OpenDota ошибка:", e)
        return None


def map_number(series_id, match_id, recent, seen=None):
    """Номер карты в серии. OpenDota выкладывает сыгранные карты с опозданием, поэтому дополнительно
    считаем карты этой серии, которые бот сам видел в эфире (seen: series_id -> {match_id: время})."""
    if not series_id:
        return None
    done = {m.get("match_id") for m in recent if m.get("series_id") == series_id and str(m.get("match_id")) != str(match_id)}
    mine = {int(x) for x in (seen or {}).get(str(series_id), {}) if int(x) < int(match_id)}
    return len(done | mine) + 1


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
    stake = float(RULES["stake_usd"])
    b["bets"].append(dict({"id": f"{target['match_id']}-{strategy}", "match_id": target["match_id"], "t": int(time.time()),
                           "rad": target["rad"], "dire": target["dire"], "map": target.get("map"), "patch": model.patch,
                           "strategy": strategy, "source": "Parik24", "stake": stake, "result": None, "profit": None}, **kw))
    return stake


NO_KILLS, NO_WIN = "Тотал не ставим:", "Победу не ставим:"


def verdict(out):
    """Что писать в Telegram: сделанные ставки и причину, если тотал (или единственный рынок) не поставили."""
    bets = [x for x in out if x.startswith("✅")]
    why = [x for x in out if x.startswith((NO_KILLS, "По этой карте"))] or ([] if bets else [x for x in out if x.startswith(NO_WIN)])
    if not bets:
        why = [re.sub(r"^(Тотал|Победу) не ставим:", "Не ставим:", x) for x in why]
    return bets + why or ["Не ставим."]


def chance(pred, line):
    """Прогноз, сдвинутый к линии, и шанс нашей стороны."""
    fair = line + RULES["kills_trust"] * (pred - line)
    return fair, NormalDist().cdf(abs(fair - line) / (RULES["kills_sd_k"] * fair))


def borders(pred):
    """Крайние линии (x.5) для ТМ и ТБ и минимальный кэф на них — чтобы сразу сверить с Parik24."""
    out = []
    for name, line in (("ТМ", math.ceil(pred + RULES["kills_edge"] - 0.5 - 1e-9) + 0.5),
                       ("ТБ", math.floor(pred - RULES["kills_edge_over"] - 0.5 + 1e-9) + 0.5)):
        out.append((name, line, math.floor(100 / chance(pred, line)[1] + 1) / 100))
    return out


def judge_kills(b, target, model, line, odds, source="Parik24"):
    pred = target["pred"]
    dev = pred - line
    side = "over" if dev > 0 else "under"
    o = (odds[0] if side == "over" else odds[1]) if len(odds) >= 2 else (odds[0] if odds else RULES["kills_odds_default"])
    # линия букмекера учитывает и то, чего мы не видим (стиль команд и т.д.), поэтому прогноз сдвигаем к ней
    fair, hit = chance(pred, line)
    ev = hit * o - 1
    name = "ТБ" if side == "over" else "ТМ"
    out = [f"<b>Тотал:</b> линия {line}, модель ждёт ~{pred:.0f} фрагов → {name} {line} (отклонение {abs(dev):.1f})",
           f"С поправкой на линию ждём ~{fair:.1f} → шанс {name} {hit * 100:.0f}%, кэф {o} → ожидание {ev * 100:+.1f}%"]
    need = RULES["kills_edge_over"] if side == "over" else RULES["kills_edge"]
    if abs(dev) < need:
        out.append(f"{NO_KILLS} линия {line}, разница {math.floor(abs(dev) * 10) / 10}"
                   + (f" (для ТБ нужно от {need})" if abs(dev) >= RULES["kills_edge"] else ""))
    elif ev <= 0:
        out.append(f"{NO_KILLS} линия {line}, разница {math.floor(abs(dev) * 10) / 10}, но кэф на {name} {o} маловат "
                   f"(нужен от {math.floor(100 / hit + 1) / 100:.2f})")
    elif target.get("demo"):
        out.append(f"✅ <b>Ставить: {name} {line}</b> по кэфу {o}")
    else:
        stake = make_bet(b, target, model, "kills", pick=side, line=line, pred=round(pred, 1), odds=o, p=round(hit, 4), v=RULES["kills_model"],
                         source=source)
        out.append(f"✅ <b>Ставить: {name} {line}</b> по кэфу {o}. Виртуальная ставка ${stake:.2f}" if stake is not None
                   else "По этой карте ставка на тотал уже рассчитана.")
    return out


def judge_win(b, target, model, o1, o2, source="Parik24"):
    """Шанс = середина между кэфом букмекера (без маржи) и нашей моделью силы команд, игроков и героев."""
    e = html.escape
    p_model = target.get("p_win")
    if p_model is None or (target.get("known", 0) < RULES["win_min_known"] and not target.get("demo")):
        return [f"{NO_WIN} мало данных об игроках"]
    p1_book = (1 / o1) / (1 / o1 + 1 / o2)
    a = RULES["win_trust"]
    p1 = 1 / (1 + math.exp(-((1 - a) * logit(p1_book) + a * logit(p_model))))
    ev1, ev2 = p1 * o1 - 1, (1 - p1) * o2 - 1
    out = [f"<b>Победа:</b> букмекер {e(target['rad'])} {pct(p1_book)}, модель {pct(p_model)}, вместе {pct(p1)}",
           f"Ожидание: {e(target['rad'])} по {o1} → {ev1 * 100:+.1f}%, {e(target['dire'])} по {o2} → {ev2 * 100:+.1f}%"]
    pick, o, ev = ("radiant", o1, ev1) if ev1 >= ev2 else ("dire", o2, ev2)
    team = target["rad"] if pick == "radiant" else target["dire"]
    if ev < RULES["win_ev"]:
        out.append(f"{NO_WIN} нет перевеса над кэфами букмекера")
    elif o >= RULES["win_max_odds"]:
        out.append(f"{NO_WIN} кэф {o} слишком высокий, на такие кэфы ставки были сильно в минусе")
    elif target.get("demo"):
        out.append(f"✅ <b>Ставить: победа {e(team)}</b> по кэфу {o}")
    else:
        stake = make_bet(b, target, model, "win", pick=pick, odds=o, p=round(p1 if pick == "radiant" else 1 - p1, 4),
                         v=RULES["win_model"], source=source)
        out.append(f"✅ <b>Ставить: победа {e(team)}</b> по кэфу {o}. Виртуальная ставка ${stake:.2f}" if stake is not None
                   else "По этой карте ставка на победу уже рассчитана.")
    return out


def auto_bets(b, model, g, target):
    """Кэфы Oddin (OddiWire) на эту карту: решение и виртуальная ставка без ручного ввода."""
    q = oddin.map_odds(target["rad"], target["dire"], target.get("map"))
    if "error" in q:
        print("   кэфы Oddin:", q["error"])
        return [f"Не ставим: {html.escape(q['error'])}. Можешь прислать кэфы с Parik24."]
    out = []
    if q.get("kills"):
        line, po, pu = q["kills"]
        out += judge_kills(b, target, model, line, [po, pu], source="Oddin")
    else:
        out.append(f"{NO_KILLS} тотала на эту карту у Oddin нет")
    if q.get("win"):
        out += judge_win(b, target, model, q["win"][0], q["win"][1], source="Oddin")
    for x in out:  # подробности — только в окно бота, не в Telegram
        print("   ", re.sub(r"<[^>]+>", "", x))
    return verdict(out)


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
    odd = [x for x in out[1:] if x.startswith("Кэфы на победу")]
    res = verdict(out[1:])
    out = [out[0]] + ([] if odd and res == ["Не ставим."] else res) + odd
    if target.get("demo"):
        out += ["", "🧪 Это пример — ставки не записаны."]
    return "\n".join(out)


def settle(b, chat):
    """Рассчитать ставки по итогам карты (OpenDota) и прислать итог."""
    by_match = {}
    for x in b["bets"]:
        if x["result"] is None and time.time() - x["t"] > 15 * 60:
            by_match.setdefault(x["match_id"], []).append(x)
    pro = None
    for mid, bets in list(by_match.items())[:10]:
        m = od(f"/matches/{mid}")
        if not m or m.get("radiant_win") is None or m.get("radiant_score") is None:
            # запасной источник: список последних про-матчей (там тоже есть победитель и фраги)
            if pro is None:
                pro = od("/proMatches") or []
            m = next((x for x in pro if str(x.get("match_id")) == str(mid)), None)
        if not m or m.get("radiant_win") is None or m.get("radiant_score") is None:
            print(f"   ставка {bets[0]['rad']} — {bets[0]['dire']}: OpenDota ещё не выложил результат карты, жду")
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
            out.append(f"{'✅ Ставка зашла' if won else '❌ Ставка не зашла'}: {html.escape(what)} по кэфу {x.get('odds', 1.85)}, "
                       f"{x['profit']:+.2f}$ → банк ${bank(b, x['strategy']):.2f}")
        x = bets[0]
        head = f"<b>Итог: {html.escape(x['rad'])} — {html.escape(x['dire'])}</b>" + (f", карта {x['map']}" if x.get("map") else "")
        wn = x["rad"] if winner == "radiant" else x["dire"]
        text = "\n".join([head, f"Победил {html.escape(wn)}, фрагов {kills}"] + out)
        if chat:
            tg("sendMessage", chat_id=chat, text=text, parse_mode="HTML")


def ctx_of(g):
    """Команды, игроки и лига матча — для модели фрагов."""
    return {"teams": [x for x in (g.get("team_id_radiant"), g.get("team_id_dire")) if x],
            "players": [p["account_id"] for p in g.get("players") or [] if p.get("account_id") and p.get("team") in (0, 1)],
            "leagues": [g["league_id"]] if g.get("league_id") else []}


def win_ctx(model, g, rad, dire):
    """Прогноз победы новой моделью: {"p_win", "known"} для target."""
    side = lambda t: [p.get("account_id") for p in g.get("players") or [] if p.get("team") == t and p.get("account_id")]
    p, known = model.win_full(rad, dire, (g.get("team_id_radiant"), g.get("team_id_dire")), (side(0), side(1)))
    return {"p_win": p, "known": known}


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
    tot = model.totals(rad + dire, ctx_of(g))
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
    if tot.get("kills"):
        (_, lu, ou), (_, lo, oo) = borders(tot["kills"]["pred"])
        lines.append("<b>Для Parik24:</b>")
        lines.append(f"   ТМ — линия {lu} или выше, кэф от {ou:.2f}")
        lines.append(f"   ТБ — линия {lo} или ниже, кэф от {oo:.2f}")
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
                                                         "p_draft": model.win_prob(hs[:5], hs[5:]),
                                                         **win_ctx(model, g, hs[:5], hs[5:])}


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
    incoming = commands(st, incoming)
    if RESTART:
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
    seen = st.setdefault("series", {})  # какие карты каждой серии бот видел в эфире
    for g in games:
        if g.get("series_id") and g.get("match_id"):
            seen.setdefault(str(g["series_id"]), {}).setdefault(str(g["match_id"]), int(time.time()))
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
        map_no = map_number(g.get("series_id"), g.get("match_id"), recent, seen)
        text = message(model, g, rad, dire, map_no)
        kills0 = model.totals(rad + dire, ctx_of(g)).get("kills")
        if kills0:
            print(f"    {pair}: прогноз фрагов {kills0['pred']:.1f}, узнал команд и игроков: {kills0.get('known', 0)} из 12")
        target = {"match_id": g["match_id"], "t": int(time.time()), "map": map_no,
                  "rad": g.get("team_name_radiant") or "Radiant", "dire": g.get("team_name_dire") or "Dire",
                  "pred": kills0["pred"] if kills0 else None, "p_draft": model.win_prob(rad, dire),
                  **win_ctx(model, g, rad, dire)}
        if kills0:
            bets_now = auto_bets(b, model, g, target)
            if bets_now:
                text += "\n\n" + "\n".join(bets_now)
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
    for text in oddin.alerts():  # лимит запросов OddiWire
        tg("sendMessage", chat_id=st["chat"], text=text)
    if st.pop("test", False):
        pm = polymarket.status() + ". OddiWire: " + oddin.status()
        tg("sendMessage", chat_id=st["chat"], text=f"Бот работает. Турнирных матчей в эфире: {len(games)}. "
           f"Polymarket {pm}.\n\n" + ("\n".join("• " + r for r in report) or "Сейчас нет турнирных матчей.")
           + "\n\nPolymarket сейчас: " + "; ".join(dict.fromkeys(f"{a} — {b}" for a, b, _ in (polymarket.pairs() or [])))[:1500])
    print(time.strftime("%H:%M:%S"), f"турнирных матчей в эфире: {len(games)}, отправлено: {sent_now}, "
          f"пропущено (нет на Polymarket): {skipped}, Polymarket {polymarket.status()}")
    for r in report:
        print("   ", r)
    save_bets(b)
    save_state(st)


if __name__ == "__main__":
    main()
