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
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git python3 python3-requests openssh-client >/dev/null
sudo timedatectl set-timezone Europe/Warsaw || true

echo "== 2/4. Скачиваю бота"
sudo systemctl stop "$SERVICE" 2>/dev/null || true
if [ -d "$DIR/.git" ]; then git -C "$DIR" pull -q --rebase --autostash "https://github.com/$REPO.git" main; else git clone -q "https://github.com/$REPO.git" "$DIR"; fi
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

# Доступ к GitHub: сервер создаёт свой ключ. Секретная половина остаётся здесь, открытую добавляют в репозиторий
rm -f .state/github_token .state/git-credentials
git config --unset-all credential.helper || true
KEY="$DIR/.state/deploy_key"
if [ ! -s "$KEY" ]; then rm -f "$KEY" "$KEY.pub"; ssh-keygen -q -t ed25519 -N "" -C dota-bot-server -f "$KEY"; fi
python3 - <<'PY'
import requests
# подлинный ключ github.com (опубликован в документации GitHub); если получится, берём свежий список у самого GitHub
keys = ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"]
try:
    keys = requests.get("https://api.github.com/meta", timeout=20).json().get("ssh_keys") or keys
except Exception:
    pass
open(".state/known_hosts", "w").write("".join("github.com %s\n" % k for k in keys))
PY
git config core.sshCommand "ssh -i $KEY -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=15 -o UserKnownHostsFile=$DIR/.state/known_hosts"
git remote set-url origin "git@github.com:$REPO.git"
if ! git push -q --dry-run origin HEAD:refs/heads/access-check 2>/dev/null; then
  clear 2>/dev/null || true
  echo "== Ключ сервера для GitHub (он НЕ секретный):"
  echo
  cat "$KEY.pub"
  echo
  ssh-keygen -lf "$KEY.pub"
  echo
  echo "Добавить: https://github.com/$REPO/settings/keys/new (с галочкой Allow write access)"
  echo "Больше ничего нажимать не надо. Жду, пока ключ добавят, и продолжу сам. Окно не закрывай."
  while ! GH_ERR=$(git push -q --dry-run origin HEAD:refs/heads/access-check 2>&1); do printf .; sleep 10; done
  echo
fi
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
