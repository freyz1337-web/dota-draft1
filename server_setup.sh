#!/usr/bin/env bash
# Установка бота на сервер (Debian/Ubuntu), чтобы он работал без домашнего компьютера.
#   curl -fsSLO https://raw.githubusercontent.com/freyz1337-web/dota-draft1/main/server_setup.sh && bash server_setup.sh
# Повторный запуск безопасен: можно ввести ключи заново.
# Ключи хранятся только на сервере, в файлах, которые читает один пользователь. На GitHub они не попадают.
set -euo pipefail
REPO=freyz1337-web/dota-draft1
DIR="$HOME/dota-bot"
SERVICE=dota-bot

echo "== 1/4. Ставлю программы (1-2 минуты)"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git python3 python3-requests >/dev/null
sudo timedatectl set-timezone Europe/Warsaw || true

echo "== 2/4. Скачиваю бота"
sudo systemctl stop "$SERVICE" 2>/dev/null || true
if [ -d "$DIR/.git" ]; then git -C "$DIR" pull -q --rebase --autostash; else git clone -q "https://github.com/$REPO.git" "$DIR"; fi
cd "$DIR"
umask 077

ask() {  # ask "что ввести" файл
  local v=""
  if [ -s "$2" ]; then
    read -rsp "$1 (уже сохранён, Enter - оставить): " v; echo
    if [ -z "$v" ]; then return; fi
  fi
  while [ -z "$v" ]; do read -rsp "$1: " v; echo; done
  printf '%s' "$v" | tr -d '[:space:]' > "$2"
}

echo "== 3/4. Ключи. Вставь и нажми Enter. На экране ничего не появится - так и должно быть."
ask "Токен Telegram-бота" bot_token.txt
until python3 - <<'PY'
import sys, requests
try:
    r = requests.get("https://api.telegram.org/bot%s/getMe" % open("bot_token.txt").read().strip(), timeout=20).json()
except Exception:
    print("   Telegram не ответил"); sys.exit(1)
print("   бот найден: @" + r["result"]["username"] if r.get("ok") else "   токен не подошёл")
sys.exit(0 if r.get("ok") else 1)
PY
do rm -f bot_token.txt; ask "Токен Telegram-бота ещё раз" bot_token.txt; done
ask "Ключ OddiWire" oddiwire_key.txt
mkdir -p .state
ask "Токен GitHub (начинается с github_pat_)" .state/github_token
git config credential.helper "store --file=$DIR/.state/git-credentials"
clean_gh() {  # достаём сам токен, даже если он вставился дважды или с лишними символами
  local t; t=$(grep -aoE 'github_pat_[A-Za-z0-9_]{82}|ghp_[A-Za-z0-9]{36}' .state/github_token | head -n 1 || true)
  echo "   вставлено символов: $(wc -c < .state/github_token), токен распознан: $([ -n "$t" ] && echo да || echo НЕТ)"
  if [ -n "$t" ]; then printf '%s' "$t" > .state/github_token; fi
}
save_gh() { printf 'https://%s:%s@github.com\n' "${REPO%%/*}" "$(cat .state/github_token)" > .state/git-credentials; }
check_gh() {
  clean_gh; save_gh
  GH_ERR=$(GIT_TERMINAL_PROMPT=0 git push -q --dry-run origin HEAD:refs/heads/access-check 2>&1) && return 0
  return 1
}
until check_gh; do
  echo "   GitHub не пустил. Его ответ:"
  printf '%s\n' "$GH_ERR" | sed -E 's/(github_pat_|ghp_)[A-Za-z0-9_]*/[ключ скрыт]/g; s#//[^/@]*@#//#g; s/^/     /'
  echo "   Нужен токен для $REPO с правом Contents: Read and write"
  rm -f .state/github_token; ask "Токен GitHub ещё раз" .state/github_token
done
echo "   GitHub: доступ есть"

echo "== 4/4. Включаю автозапуск"
rm -f .state/bot.lock
sudo tee "/etc/systemd/system/$SERVICE.service" >/dev/null <<UNIT
[Unit]
Description=Dota draft bot
Wants=network-online.target
After=network-online.target
[Service]
User=$USER
WorkingDirectory=$DIR
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 $DIR/bot_loop.py
Restart=always
RestartSec=20
[Install]
WantedBy=multi-user.target
UNIT
sudo chmod 644 "/etc/systemd/system/$SERVICE.service"
sudo systemctl daemon-reload
sudo systemctl enable -q "$SERVICE"
sudo systemctl restart "$SERVICE"
sleep 8
if systemctl is-active -q "$SERVICE"; then
  echo
  echo "ГОТОВО: бот работает на сервере. Напиши ему в Telegram /start, а потом /test."
  echo "Это окно можно закрыть. Посмотреть журнал: journalctl -u $SERVICE -f"
else
  echo "Бот не запустился, вот журнал:"; journalctl -u "$SERVICE" -n 30 --no-pager
fi
