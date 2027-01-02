"""Запуск Telegram-бота на своём компьютере: проверка матчей раз в минуту.

Запускай через start_bot.bat (Windows). Бот работает, пока открыто окно.
Ставки сохраняются в docs/live_bets.json и отправляются на GitHub, чтобы их было видно на сайте.
"""
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
INTERVAL = 60          # обычная пауза между проверками, секунд
FAST = 30              # днём и вечером проверяем чаще: каждая минута после пиков съедает преимущество
OD_LIMIT = 2500        # запросов к OpenDota в сутки (бесплатно 3000), дальше — снова раз в минуту
PULL_EVERY = 10 * 60   # раз в 10 минут забираем свежую статистику героев с GitHub
LOCK = os.path.join(HERE, ".state", "bot.lock")


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


os.environ["GIT_EDITOR"] = "true"        # git никогда не открывает текстовый редактор
os.environ["GIT_MERGE_AUTOEDIT"] = "no"


def fix_git():
    """Чинит типичные зависания git: незавершённое объединение или перебазирование."""
    gitdir = os.path.join(HERE, ".git")
    if os.path.exists(os.path.join(gitdir, "MERGE_HEAD")):
        log("завершаю незаконченное объединение git")
        if not git("commit", "-q", "-m", "merge"):
            git("merge", "--abort")
    if os.path.isdir(os.path.join(gitdir, "rebase-merge")) or os.path.isdir(os.path.join(gitdir, "rebase-apply")):
        log("отменяю незаконченное перебазирование git")
        git("rebase", "--abort")


def git(*args):
    r = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        log("git", " ".join(args), "->", (r.stderr or r.stdout).strip()[:300])
    return r.returncode == 0


def token():
    t = os.environ.get("TELEGRAM_TOKEN")
    if not t and os.path.exists("bot_token.txt"):
        t = open("bot_token.txt", encoding="utf-8-sig").read().strip()
    return t


def single_instance():
    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    if os.path.exists(LOCK) and time.time() - os.path.getmtime(LOCK) < 3 * INTERVAL:
        log("Похоже, бот уже запущен в другом окне. Закрой лишнее окно.")
        sys.exit(1)


def ahead():
    r = subprocess.run(["git", "rev-list", "--count", "@{u}..HEAD"], capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() not in ("", "0")


def push_bets():
    """Сохранить ставки в git и отправить на GitHub. Если раньше отправка не удалась — повторить."""
    changed = subprocess.run(["git", "diff", "--quiet", "--", "docs/live_bets.json"]).returncode != 0
    untracked = subprocess.run(["git", "ls-files", "--error-unmatch", "docs/live_bets.json"], capture_output=True).returncode != 0
    if changed or untracked:
        git("add", "docs/live_bets.json")
        git("commit", "-q", "-m", "live bets")
    if ahead():
        if git("pull", "--rebase", "-q") and git("push", "-q"):
            log("ставки отправлены на сайт")
        else:
            log("не удалось отправить ставки на GitHub — повторю через минуту. Если открылось окно входа в GitHub, войди в него.")


def code_version():
    """Время изменения файлов бота: если после git pull они обновились, бот перезапускается сам."""
    return tuple(os.path.getmtime(f) for f in ("bot_loop.py", "live.py", "draft_model.py", "polymarket.py", "oddin.py") if os.path.exists(f))


class Tee:
    """Пишет в окно/журнал как обычно и запоминает последние строки для команды /log."""
    def __init__(self, stream, keep):
        self.stream, self.keep, self.buf = stream, keep, ""

    def write(self, s):
        self.buf += s
        *lines, self.buf = self.buf.split("\n")
        self.keep.extend(x for x in lines if x.strip())
        return self.stream.write(s)

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def pause():
    import live
    hour = time.localtime().tm_hour
    return FAST if (hour >= 8 or hour < 1) and live.od_calls() < OD_LIMIT else INTERVAL


def restart():
    if os.path.exists(LOCK):
        os.remove(LOCK)
    sys.exit(3)  # start_bot.bat или systemd запустит бота заново


def main():
    t = token()
    if not t:
        log("Нет токена Telegram. Запусти start_bot.bat ещё раз и вставь токен.")
        sys.exit(1)
    os.environ["TELEGRAM_TOKEN"] = t
    single_instance()
    git("config", "user.name", "live-bot")
    git("config", "user.email", "live-bot@users.noreply.github.com")
    git("config", "pull.rebase", "true")
    fix_git()
    git("pull", "--rebase", "-q")
    import live  # импорт после установки токена
    sys.stdout, sys.stderr = Tee(sys.stdout, live.LOG), Tee(sys.stderr, live.LOG)
    fails = 0
    log("Бот запущен. Проверка турнирных матчей каждые 30–60 секунд. Чтобы остановить, закрой это окно.")
    last_pull = time.time()
    version = code_version()
    while True:
        open(LOCK, "w").write(str(time.time()))
        try:
            live.main()
            if fails >= 5:
                live.tg("sendMessage", chat_id=live.load_state().get("chat"), text="✅ Бот снова работает нормально.")
            fails = 0
        except Exception:
            log("ошибка при проверке матчей:")
            traceback.print_exc()
            fails += 1
            if fails == 5:  # пять минут подряд — пишем владельцу один раз
                try:
                    live.tg("sendMessage", chat_id=live.load_state().get("chat"),
                            text="⚠️ Бот 5 минут подряд не может проверить матчи. Перешли это сообщение Claude:\n\n"
                                 + live.hide(traceback.format_exc())[-3000:])
                except Exception:
                    traceback.print_exc()
        if live.RESTART:
            log("перезапуск по команде /restart")
            restart()
        try:
            fix_git()
            push_bets()
            if time.time() - last_pull > PULL_EVERY:
                git("pull", "--rebase", "-q")
                last_pull = time.time()
                if code_version() != version:
                    log("получено обновление бота — перезапускаюсь")
                    restart()
        except Exception:
            traceback.print_exc()
        time.sleep(pause())


if __name__ == "__main__":
    main()
