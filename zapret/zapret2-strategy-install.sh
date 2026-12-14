#!/usr/bin/env bash
# Установка автоматического подбора стратегии zapret2: скрипт, systemd-юниты
# (по таймеру) и NM-хук (по смене сети). Запуск от root:
#     sudo bash zapret/zapret2-strategy-install.sh
#     sudo bash zapret/zapret2-strategy-install.sh --update
#
# `--update` обновляет файлы штатной установки, но не запускает подбор и не
# меняет состояние таймера: так очередной ./install.sh не дёргает сеть.
#
# Идемпотентно: юнит/хук перезаписываются только при изменении содержимого,
# прежняя версия сохраняется рядом как .bak-<ts>. Сторонние файлы и службы
# (включая legacy-автотюн) не меняются.
set -euo pipefail
_HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
. "$_HERE/zapret-env.sh"
. "$_HERE/zapret2-wan.sh"

# -h/--help — до проверки root: справка не должна требовать sudo.
case "${1:-}" in
  -h|--help)
    sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
    exit 0 ;;
esac

[ "$(id -u)" -eq 0 ] || { echo "Запусти через sudo: sudo bash $0"; exit 1; }

UPDATE_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --update|--files-only) UPDATE_ONLY=1 ;;
    *) echo "Неизвестный аргумент: $arg" >&2; exit 2 ;;
  esac
done

BIN=/usr/local/bin/zapret2-strategy
UNIT_DIR=/etc/systemd/system
NM_DIR=/etc/NetworkManager/dispatcher.d
STATE_DIR=/var/lib/omavpn/zapret2-strategy
# Запрос переподбора из панели кладёт пользователь, а systemd-path запускает
# службу от root. Каталог и путь — в кэше пользователя; владельца выставляем
# здесь, чтобы `bypass-status --rescan-request` мог писать без sudo.
USER_NAME="${SUDO_USER:-}"
if [ -z "$USER_NAME" ]; then
  USER_NAME="$(id -nu 1000 2>/dev/null || true)"
fi
USER_HOME=""
if [ -n "$USER_NAME" ]; then
  USER_HOME="$(getent passwd "$USER_NAME" 2>/dev/null | cut -d: -f6 || true)"
fi
RESCAN_DIR=""
RESCAN_REQUEST=""
if [ -n "$USER_HOME" ]; then
  RESCAN_DIR="$USER_HOME/.cache/omavpn"
  RESCAN_REQUEST="$RESCAN_DIR/zapret2-rescan.request"
fi
# Отпечаток установленного нами скрипта: по нему `--update` отличает нашу
# прошлую версию от файла, отредактированного вручную.
RECORD="$STATE_DIR/installed.sha256"
# Отпечатки `zapret2-strategy.sh` из выпусков до 4.0.7: тогда `installed.sha256`
# ещё не было, и первое обновление не может сравнить файл со своим прошлым
# отпечатком. Совпал с выпуском — это наша копия, её можно обновить; не совпал —
# файл правили руками, его не трогаем. Список пополнять не нужно: начиная с
# 4.0.7 установщик всегда оставляет RECORD.
KNOWN_RELEASE_SHA256="67cbfa7d50581b19704e3764c52ac8f0cefb5324ba86e1731e15143ea83ebc64 de0eb98a1d6d7aab5cc88a7f5460f4e6146e3478864ca64817632f4d83726e14 e9110971bcedd9d37fae27663f6a07cfee5b52c8e07caf7702b35c24ac5a884a 9aafbea0ee2e8d62f7accd4d71b5a26910a0bf4de073905c07fcd4d785d9ab3b"

if ! zapret2_managed "$ZAPRET_CONFIG" && ! zapret2_adopted "$ZAPRET_CONFIG"; then
  echo "Нужен управляемый zapret2; сначала настрой его через zapret-setup.sh." >&2
  exit 1
fi

say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }

if systemctl is-enabled --quiet zapret-autotune.timer 2>/dev/null ||
   systemctl is-active --quiet zapret-autotune.timer zapret-autotune.service 2>/dev/null ||
   [ -x "$NM_DIR/90-zapret-autotune" ]; then
  echo "Найден конкурирующий legacy-автотюн; отключи его вручную перед установкой." >&2
  exit 1
fi

for dst in "$BIN" "$BIN-env.sh" "$BIN-wan.sh" \
  "$UNIT_DIR/zapret2-strategy.service" "$UNIT_DIR/zapret2-strategy.timer" \
  "$UNIT_DIR/zapret2-rescan.service" "$UNIT_DIR/zapret2-rescan.path" \
  "$UNIT_DIR/zapret2-rebind.service" "$UNIT_DIR/zapret2-rebind.timer" \
  "$UNIT_DIR/zapret2.service.d/90-omavpn-wan.conf" \
  "$NM_DIR/90-zapret2-strategy"; do
  # Симлинк не трогаем никогда: за ним может быть чужой файл.
  if [ -L "$dst" ]; then
    echo "Не заменяю существующий неуправляемый файл: $dst" >&2
    exit 1
  fi
  # Свой файл прошлой версии (без метки) заменяем: write_file сделает .bak.
  if [ -e "$dst" ] && ! zapret2_managed "$dst" && ! zapret2_legacy_owned "$dst"; then
    echo "Не заменяю существующий неуправляемый файл: $dst" >&2
    exit 1
  fi
done

# Запись файла только при изменении: иначе правки пользователя (интервалы в
# таймере) молча пропадали при повторной установке.
write_file() { # $1 путь, $2 режим
  local dst="$1" mode="$2" tmp bak
  tmp="$(mktemp)"
  cat > "$tmp"
  if [ -f "$dst" ] && cmp -s "$tmp" "$dst"; then
    rm -f "$tmp"
    return 0
  fi
  if [ -f "$dst" ]; then
    bak="$dst.bak.$(date +%Y%m%d-%H%M%S)"
    if cp -p "$dst" "$bak" 2>/dev/null; then
      say "обновляю $dst (прежняя версия: $bak)"
    fi
  fi
  install -Dm"$mode" "$tmp" "$dst"
  rm -f "$tmp"
}

sha_of() { sha256sum "$1" 2>/dev/null | awk '{print $1}'; }

is_known_release_sha() {
  case " $KNOWN_RELEASE_SHA256 " in
    *" $1 "*) return 0 ;;
  esac
  return 1
}

# Свой прошлый файл и текущий исходник различаются — обновляем. Но если
# установленный BIN отличается и от нашего отпечатка, и от нового исходника,
# его правили руками: молча не затираем, а сообщаем. Перед первым обновлением
# отпечатка ещё нет (до 4.0.7) — тогда свою копию узнаём по контрольным суммам
# выпущенных версий.
MANUAL_BIN=0
NEW_BIN_SHA="$(sha_of "$_HERE/zapret2-strategy.sh")"
if [ "$UPDATE_ONLY" = 1 ] && [ -f "$BIN" ]; then
  installed_sha=""
  if [ -f "$RECORD" ]; then
    installed_sha="$(cat "$RECORD" 2>/dev/null || true)"
  fi
  current_sha="$(sha_of "$BIN")"
  if [ -n "$current_sha" ] && [ "$current_sha" != "$NEW_BIN_SHA" ]; then
    if [ -n "$installed_sha" ]; then
      if [ "$current_sha" != "$installed_sha" ]; then
        MANUAL_BIN=1
      fi
    elif ! is_known_release_sha "$current_sha"; then
      MANUAL_BIN=1
    fi
  fi
  if [ "$MANUAL_BIN" = 1 ]; then
    echo "[!] $BIN изменён вручную — не заменяю." >&2
    echo "    Сохрани свои правки и удали файл, либо повтори установку без --update." >&2
  fi
fi

if [ "$MANUAL_BIN" = 1 ]; then
  say "Пропускаю $BIN: файл изменён вручную"
else
  say "Ставлю $BIN"
  write_file "$BIN" 755 < "$_HERE/zapret2-strategy.sh"
  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR"
  sha_of "$BIN" > "$RECORD"
fi
{ printf '%s\n' "$ZAPRET2_MANAGED"; cat "$_HERE/zapret-env.sh"; } | write_file "$BIN-env.sh" 644
{ printf '%s\n' "$ZAPRET2_MANAGED"; cat "$_HERE/zapret2-wan.sh"; } | write_file "$BIN-wan.sh" 644
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR"

say "systemd: zapret2-strategy.service + .timer"
write_file "$UNIT_DIR/zapret2.service.d/90-omavpn-wan.conf" 644 <<'EOF'
# Managed by omavpn zapret2
[Service]
# network-online.target может наступить до появления физического интерфейса.
Environment=ZAPRET2_WAN_WAIT_SECONDS=20
ExecStartPre=/usr/local/bin/zapret2-strategy check-wan
EOF

write_file "$UNIT_DIR/zapret2-strategy.service" 644 <<'EOF'
# Managed by omavpn zapret2
[Unit]
Description=Pick a working zapret2 desync strategy for the current network
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/zapret2-strategy run
Nice=5
# Перебор держит zapret2 остановленным до нескольких минут: не даём systemd
# убить процесс раньше, чем он вернёт сервис обратно.
TimeoutStartSec=900
KillMode=control-group
EOF

write_file "$UNIT_DIR/zapret2-strategy.timer" 644 <<'EOF'
# Managed by omavpn zapret2
[Unit]
Description=Periodic zapret2 strategy auto-pick

[Timer]
OnBootSec=90s
OnUnitInactiveSec=30min
RandomizedDelaySec=120
Persistent=true

[Install]
WantedBy=timers.target
EOF

# Принудительный перебор по кнопке «Подобрать заново»: пользователь создаёт
# файл запроса, path-юнит поднимает oneshot-службу от root и она его убирает.
# Без этого zapret.rescan в панели упирался в legacy-юнит zapret-autotune,
# которого при zapret2 нет.
if [ -n "$RESCAN_REQUEST" ]; then
  if ! mkdir -p "$RESCAN_DIR" 2>/dev/null; then
    echo "[!] не удалось создать $RESCAN_DIR — переподбор по запросу не настроен" >&2
    RESCAN_REQUEST=""
  else
    chown "$USER_NAME" "$RESCAN_DIR" 2>/dev/null || true
    say "Переподбор по запросу: $RESCAN_REQUEST"
    write_file "$UNIT_DIR/zapret2-rescan.service" 644 <<EOF
# Managed by omavpn zapret2
[Unit]
Description=Forced zapret2 strategy rescan (requested from UI)

[Service]
Type=oneshot
ExecStart=/usr/local/bin/zapret2-strategy rescan
TimeoutStartSec=900
KillMode=control-group
# Кавычки обязательны: путь может содержать пробел.
ExecStopPost=/usr/bin/rm -f "$RESCAN_REQUEST"
EOF

    write_file "$UNIT_DIR/zapret2-rescan.path" 644 <<EOF
# Managed by omavpn zapret2
[Unit]
Description=Watch for a forced zapret2 rescan request

[Path]
# Без кавычек: systemd не снимает их в Path*-настройках.
PathExists=$RESCAN_REQUEST
Unit=zapret2-rescan.service

[Install]
WantedBy=paths.target
EOF
  fi
fi

say "NM dispatcher: $NM_DIR/90-zapret2-strategy"
write_file "$UNIT_DIR/zapret2-rebind.service" 644 <<'EOF'
# Managed by omavpn zapret2
[Unit]
Description=Rebind zapret2 DPI filter to the current network
After=network.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/zapret2-strategy rebind
# Неизвестную сеть rebind отдаёт `run` через zapret2-strategy.service, но сам
# он только перевязывает WAN — минуты ему не нужны. Запас на медленный NM.
TimeoutStartSec=120
KillMode=control-group
EOF

# Таймер — антидребезг сетевых событий. NetworkManager присылает пачку
# (up, dhcp4-change, down) на одно подключение, а default route переключается
# через несколько секунд после «up» (20.12: up в 20:15:04, policy на Ethernet
# в 20:15:09). Каждое событие перезапускает таймер, поэтому перевязка одна и
# на устоявшейся сети.
write_file "$UNIT_DIR/zapret2-rebind.timer" 644 <<'EOF'
# Managed by omavpn zapret2
[Unit]
Description=Debounce zapret2 rebind after a NetworkManager event

[Timer]
OnActiveSec=6s
AccuracySec=1s
Unit=zapret2-rebind.service
EOF

write_file "$NM_DIR/90-zapret2-strategy" 755 <<'EOF'
#!/bin/sh
# Managed by omavpn zapret2
#
# Любое событие физического интерфейса — повод перевязать фильтр: default route
# мог уйти на другой интерфейс (Wi-Fi ↔ Ethernet, кабель выдернули, подняли
# док). Решение принимает не хук, а zapret2-rebind: он сам смотрит текущий
# default route, поэтому «up» нового интерфейса до переключения маршрута и
# «down» старого без «up» для уже подключённого обрабатываются одинаково.
#
# Пачка событий одного подключения гасится таймером (zapret2-rebind.timer):
# перезапуск таймера сдвигает срок, перевязка выполняется один раз.
mark=/run/omavpn-zapret2.dispatcher
now="$(date +%s)"
# Провалившаяся попытка сна (apple-dcp -16 при подключённом доке) не должна
# запускать перевязку: NetworkManager в это время снимает и поднимает сеть, но
# это не пробуждение. 14.12.2026 такие события за 4.5 часа дали 401 «сон» и
# 772 перезапуска стратегии, каждый — с SIGTERM идущему перебору.
if [ -e /run/omavpn-sleep.pre ]; then exit 0; fi
if [ -e /run/omavpn-sleep.failed ]; then
  failed_at="$(stat -c %Y /run/omavpn-sleep.failed 2>/dev/null || echo 0)"
  case "$failed_at" in ''|*[!0-9]*) failed_at=0 ;; esac
  if [ "$failed_at" -gt 0 ] && [ $((now - failed_at)) -lt 15 ]; then
    exit 0
  fi
fi
case "${2:-}" in
  up|down|dhcp4-change|dhcp6-change) ;;
  *) exit 0 ;;
esac
/usr/local/bin/zapret2-strategy physical "${1:-}" || exit 0
systemctl restart --no-block zapret2-rebind.timer 2>/dev/null || true
# Полный перебор — только на «up» и не чаще раза в 2 минуты на тот же
# интерфейс: перебор занимает минуты, и пачка «up» держала обход выключенным
# (14.12.2026). «down» и смена адреса перебор не запускают — сети может не быть;
# привязку к новому WAN в этом случае сделает rebind.
[ "${2:-}" = up ] || exit 0
if systemctl is-active --quiet zapret2-strategy.service; then exit 0; fi
last_iface=""; last_at=0
[ -r "$mark" ] && read -r last_iface last_at <"$mark" 2>/dev/null
case "$last_at" in ''|*[!0-9]*) last_at=0 ;; esac
if [ "$last_iface" = "${1:-}" ] && [ $((now - last_at)) -lt 120 ]; then
  exit 0
fi
printf '%s %s\n' "${1:-}" "$now" >"$mark" 2>/dev/null || true
# restart, а не start: start для активного юнита — no-op, и новый WAN остался
# бы без подбора до таймера.
systemctl restart --no-block zapret2-strategy.service
exit 0
EOF

systemctl daemon-reload
# Активная служба без автозапуска после перезагрузки исчезала молча: health
# видел «zapret2 не работает» и красил бар. Включаем юнит, но не запускаем и
# не останавливаем: состояние сети это не меняет.
if systemctl is-active --quiet zapret2.service &&
   ! systemctl is-enabled --quiet zapret2.service 2>/dev/null; then
  say "Служба zapret2 активна — включаю автозапуск"
  systemctl enable zapret2.service || true
fi
# Path-юнит только ждёт файл и сеть не трогает — его можно включать и в
# режиме обновления.
if [ -n "$RESCAN_REQUEST" ]; then
  systemctl enable --now zapret2-rescan.path || true
fi
if [ "$UPDATE_ONLY" = 1 ]; then
  say "Обновление файлов: таймер и подбор не тронуты"
else
  say "Включаю таймер"
  systemctl enable --now zapret2-strategy.timer
fi

if [ "$UPDATE_ONLY" = 1 ]; then
  cat <<EOF

Готово (обновление).

  Лог:            /var/log/zapret2-strategy.log
  Статус:         sudo zapret2-strategy status
  Таймер:         systemctl status zapret2-strategy.timer

Файлы обновлены; подбор не запускался, состояние таймера не менялось.
EOF
else
  cat <<EOF

Готово.

  Лог:            /var/log/zapret2-strategy.log
  Кэш сетей:      sudo zapret2-strategy show
  Подобрать:      sudo zapret2-strategy run
  Переподобрать:  sudo zapret2-strategy rescan
  Статус:         systemctl status zapret2-strategy.service zapret2-strategy.timer

Первый подбор запустится при смене сети или по таймеру (до 30 минут).
Учти: на время перебора zapret2.service останавливается; VPN не трогается.
При откате zapret2 запускается только при валидной привязке к текущему WAN.
EOF
fi

[ "$MANUAL_BIN" = 1 ] && exit 2
exit 0
