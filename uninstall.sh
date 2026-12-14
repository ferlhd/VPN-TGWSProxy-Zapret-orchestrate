#!/usr/bin/env bash
# Удаление omavpn.
set -euo pipefail

HOME_DIR="${HOME:?}"

usage() {
  cat <<'EOF'
Удаление omavpn.

  ./uninstall.sh            удалить программу, сохранить настройки
  ./uninstall.sh --purge    удалить программу и настройки
  ./uninstall.sh --help     показать эту справку
EOF
}

# Больше одного аргумента — всегда ошибка, ещё до любых действий: иначе
# `--purge --help` удалял программу вместо того, чтобы показать справку.
if [ "$#" -gt 1 ]; then
  printf 'Лишние аргументы: %s\n\n' "$*" >&2
  usage >&2
  exit 2
fi

case "${1:-}" in
  "") PURGE="" ;;
  --purge) PURGE="--purge" ;;
  -h|--help) usage; exit 0 ;;
  *)
    printf 'Неизвестный аргумент: %s\n\n' "$1" >&2
    usage >&2
    exit 2
    ;;
esac

abort_cleanup() {
  printf '%s\nПользовательские файлы не удалены.\n' "$1" >&2
  exit 1
}

stop_unit() {
  local unit="$1"
  if ! systemctl --user stop "$unit" >/dev/null; then
    case "$(systemctl --user show -p ActiveState --value "$unit" 2>/dev/null || true)" in
      inactive|failed) ;;
      *) abort_cleanup "Не удалось остановить $unit." ;;
    esac
  fi
}

# --- 1. Сначала гасим всё, что может ПОДНЯТЬ VPN --------------------------
# Остановить таймер недостаточно: его oneshot уже мог запуститься.
for unit in omavpn-guard.timer omavpn-autostart.service \
            omavpn-route-audit.timer omavpn-route-recheck.timer \
            omavpn-updates.timer omavpn-refilter.timer \
            omavpn-autoupdate.timer omavpn-agent.service; do
  if ! systemctl --user disable --now "$unit" >/dev/null 2>&1; then
    # Юниты опциональны и после предыдущего uninstall могут отсутствовать.
    if [ "$(systemctl --user show -p LoadState --value "$unit" 2>/dev/null || true)" != not-found ]; then
      abort_cleanup "Не удалось отключить $unit."
    fi
    stop_unit "$unit"
  fi
done
for unit in omavpn-guard.service omavpn-autoupdate.service omavpn-refilter.service \
            omavpn-route-audit.service omavpn-route-recheck.service; do
  stop_unit "$unit"
done

# Сначала убираем root-триггеры, чтобы они не запустили worker заново.
# Пути соответствуют install.sh; не удаляем каталог libexec целиком.
SYS_BIN=/usr/local/libexec/omavpn
ROOT_HOOKS=(
  /etc/NetworkManager/dispatcher.d/95-omavpn-net
  /usr/lib/systemd/system-sleep/omavpn-net
)
remove_root_files() {
  if ! rm -f -- "$@" 2>/dev/null; then
    if ! command -v pkexec >/dev/null 2>&1 || ! timeout 60 pkexec rm -f -- "$@"; then
      printf 'Не удалось очистить системные файлы (нужен root). Проверь:\n' >&2
      printf '  %s\n' "$@" >&2
      abort_cleanup "Повтори uninstall после очистки."
    fi
  fi
}

remove_root_files "${ROOT_HOOKS[@]}"
stop_unit omavpn-net-rebuild.service

cli="$HOME_DIR/.local/bin/omavpn"
if [ ! -e "$cli" ] && [ ! -L "$cli" ]; then
  cli="$SYS_BIN/omavpn"
fi
if [ -e "$cli" ] || [ -L "$cli" ]; then
  "$cli" off >/dev/null || abort_cleanup "Не удалось выполнить $cli off."
fi

# off может вернуть успех, даже если PID-файл потерян и процесс остался жив.
# Сверяем argv с точными путями установки, не трогая чужие Xray/sing-box.
user_bin="$HOME_DIR/.local/share/omavpn/bin"
processes="$(ps -ww -u "$EUID" -o args=)" || abort_cleanup "Не удалось проверить остановку VPN."
while IFS= read -r args; do
  case "$args " in
    "$SYS_BIN/xray "*|"$SYS_BIN/sing-box "*|"$user_bin/xray "*|"$user_bin/sing-box "*)
      abort_cleanup "VPN всё ещё запущен. Останови процессы omavpn и повтори uninstall."
      ;;
  esac
done <<< "$processes"

# Пока остановка не подтверждена, оставляем системную копию CLI и бинарники.
remove_root_files "$SYS_BIN/omavpn" "$SYS_BIN/xray" "$SYS_BIN/sing-box" \
                  /etc/polkit-1/rules.d/49-omavpn.rules

# --- 2. Файлы юнитов -------------------------------------------------------
# Надзиратель за обходами: таймеры уже погашены выше, иначе после удаления CLI
# они продолжали бы поднимать VPN и слать уведомления каждые 10 минут.
rm -f "$HOME_DIR/.config/systemd/user/omavpn-guard.service" \
      "$HOME_DIR/.config/systemd/user/omavpn-guard.timer" \
      "$HOME_DIR/.config/systemd/user/omavpn-autostart.service" \
      "$HOME_DIR/.config/systemd/user/omavpn-net-rebuild.service"
systemctl --user daemon-reload >/dev/null 2>&1 || true
rm -f "$HOME_DIR/.local/bin/omavpn-guard" "$HOME_DIR/.local/bin/omavpn-net-rebuild"

# v4: агент, его клиент и библиотека, плюс автообновление. Это программа, а не
# данные, поэтому убираем в любом режиме. Раньше здесь оставались живой
# omavpn-agent.service и omavpn-autoupdate.timer: оба ссылались на уже
# удалённые файлы и копили ошибки после «полного удаления».
rm -f "$HOME_DIR/.config/systemd/user/omavpn-agent.service" \
      "$HOME_DIR/.config/systemd/user/omavpn-autoupdate.service" \
      "$HOME_DIR/.config/systemd/user/omavpn-autoupdate.timer"
systemctl --user daemon-reload >/dev/null 2>&1 || true
rm -f "$HOME_DIR/.local/bin/omavpn-agent" "$HOME_DIR/.local/bin/omavpnctl"
rm -rf "$HOME_DIR/.local/lib/omavpn_core"

# Проверка обновлений и CLI виджета: без этого «полное удаление» оставляло
# включённый omavpn-updates.timer (он дёргает уже удалённый bypass-status и
# копит ошибки) и живой ~/.local/bin/bypass-status.
rm -f "$HOME_DIR/.config/systemd/user/omavpn-updates.service" \
      "$HOME_DIR/.config/systemd/user/omavpn-updates.timer"
systemctl --user daemon-reload >/dev/null 2>&1 || true
rm -f "$HOME_DIR/.local/bin/bypass-status"
rm -f "$HOME_DIR/.local/bin/omavpn-updater"

# zapret2: наш установщик и его shell-скрипты. Пакетный /opt/zapret2 не
# трогаем: он принадлежит zapret2-bin и удаляется через pacman, а не нами.
rm -f "$HOME_DIR/.local/bin/omavpn-zapret2-install"
rm -f "$HOME_DIR/.local/bin/omavpn-telegram"
rm -rf "$HOME_DIR/.local/share/omavpn/zapret"

# zapret: root-компоненты самой программы omavpn (установщики zapret2-strategy
# и zapret-autotune). Это не пакет zapret2-bin — его /opt/zapret2 снимает
# pacman, а не мы: здесь наши бинарники, юниты, NM-хуки и drop-in. Если их
# оставить, таймеры гоняют подбор стратегии после удаления программы (отчёт
# 4.1.1, п.7). Сначала гасим таймеры/юниты, потом удаляем файлы; состояние и
# метки владения — данные, снимаем только с --purge. На чистой системе, где
# zapret не ставился, root не запрашиваем.
zapret_root_present=0
for probe in /usr/local/bin/zapret2-strategy /usr/local/bin/zapret-autotune \
             /etc/systemd/system/zapret2-strategy.service \
             /etc/systemd/system/zapret-autotune.service \
             /etc/zapret-autotune.conf; do
  [ -e "$probe" ] && zapret_root_present=1 && break
done
if [ "$zapret_root_present" = 1 ]; then
  for zunit in zapret2-strategy.timer zapret2-strategy.service \
               zapret2-rescan.path zapret2-rescan.service \
               zapret2-rebind.timer zapret2-rebind.service \
               zapret-autotune.timer zapret-autotune.service \
               zapret-autotune-rescan.path zapret-autotune-rescan.service \
               zapret-routefix.service; do
    # Не просим root ради юнита, которого нет: трогаем только загруженные.
    [ "$(systemctl show -p LoadState --value "$zunit" 2>/dev/null || true)" = loaded ] || continue
    systemctl disable --now "$zunit" >/dev/null 2>&1 ||
      timeout 60 pkexec systemctl disable --now "$zunit" >/dev/null 2>&1 || true
  done
  remove_root_files \
    /usr/local/bin/zapret2-strategy \
    /usr/local/bin/zapret2-strategy-env.sh \
    /usr/local/bin/zapret2-strategy-wan.sh \
    /usr/local/bin/zapret-autotune \
    /usr/local/bin/zapret-env.sh \
    /usr/local/bin/zapret-routefix \
    /etc/systemd/system/zapret2-strategy.service \
    /etc/systemd/system/zapret2-strategy.timer \
    /etc/systemd/system/zapret2-rescan.service \
    /etc/systemd/system/zapret2-rescan.path \
    /etc/systemd/system/zapret2-rebind.service \
    /etc/systemd/system/zapret2-rebind.timer \
    /etc/systemd/system/zapret-autotune.service \
    /etc/systemd/system/zapret-autotune.timer \
    /etc/systemd/system/zapret-autotune-rescan.service \
    /etc/systemd/system/zapret-autotune-rescan.path \
    /etc/systemd/system/zapret-routefix.service \
    /etc/systemd/system/zapret2.service.d/90-omavpn-wan.conf \
    /etc/NetworkManager/dispatcher.d/90-zapret2-strategy \
    /etc/NetworkManager/dispatcher.d/90-zapret-autotune \
    /etc/zapret-autotune.conf
  # Drop-in-каталог убираем, только если он опустел после нашего conf.
  rmdir /etc/systemd/system/zapret2.service.d 2>/dev/null ||
    timeout 30 pkexec rmdir /etc/systemd/system/zapret2.service.d 2>/dev/null || true
  systemctl daemon-reload >/dev/null 2>&1 ||
    timeout 30 pkexec systemctl daemon-reload >/dev/null 2>&1 || true
  if [ "$PURGE" = "--purge" ]; then
    # Состояние и метки владения — кэши, бэкапы и признаки: это данные, их
    # убираем только с --purge (обычный uninstall их сохраняет).
    rm -rf -- /var/lib/omavpn/zapret2-strategy /var/lib/zapret-autotune 2>/dev/null ||
      timeout 60 pkexec rm -rf -- /var/lib/omavpn/zapret2-strategy /var/lib/zapret-autotune 2>/dev/null || true
    remove_root_files /etc/omavpn/zapret2.managed /etc/omavpn/zapret2.install-state
  fi
fi

# Re:filter: юнит обновления списков. Сам кэш наборов (0,6 МБ состояния) — это
# данные, а не мусор установки: в обычном режиме оставляем (как прочие каталоги
# состояния), удаляем только с --purge — иначе сообщение «данные сохранены»
# было бы неправдой.
rm -f "$HOME_DIR/.config/systemd/user/omavpn-refilter.service" \
      "$HOME_DIR/.config/systemd/user/omavpn-refilter.timer"
systemctl --user daemon-reload >/dev/null 2>&1 || true

# Аудит маршрутов: те же правила — сначала таймеры (погашены выше), потом файлы.
rm -f "$HOME_DIR/.config/systemd/user/omavpn-route-audit.service" \
      "$HOME_DIR/.config/systemd/user/omavpn-route-audit.timer" \
      "$HOME_DIR/.config/systemd/user/omavpn-route-recheck.service" \
      "$HOME_DIR/.config/systemd/user/omavpn-route-recheck.timer"
systemctl --user daemon-reload >/dev/null 2>&1 || true

# Оверрайды маршрутов — это решение человека, а не мусор установки: в обычном
# режиме сохраняем их и убираем только записи аудита (reason начинается с
# «аудит»). Иначе переустановка молча стирает ручные `omavpn route set`, а
# автоматические оверрайды остаются и тихо уводят домены под другую сеть.
OVERRIDES="$HOME_DIR/.config/omavpn/route_overrides.json"
if [ "$PURGE" = "--purge" ]; then
  rm -f "$OVERRIDES"
else
  if [ -f "$OVERRIDES" ]; then
    cp -f "$OVERRIDES" "$OVERRIDES.bak" 2>/dev/null || true
    if command -v jq >/dev/null 2>&1; then
      TMP_OVR="$(mktemp)"
      if jq 'with_entries(select(((.value.reason // "") | startswith("аудит")) | not))' \
           "$OVERRIDES" >"$TMP_OVR" 2>/dev/null; then
        mv -f "$TMP_OVR" "$OVERRIDES"
      else
        rm -f "$TMP_OVR"
        echo "предупреждение: не удалось разобрать $OVERRIDES — оставил как есть" >&2
      fi
      echo "  ручные оверрайды маршрутов сохранены (копия: $OVERRIDES.bak)"
    else
      echo "  jq не найден — оверрайды оставлены целиком: $OVERRIDES (копия: $OVERRIDES.bak)"
      echo "  записи аудита можно убрать вручную: reason начинается с «аудит»"
    fi
  fi
fi
# Кэш аудита (в т.ч. route-audit-state.json с кулдаунами) — состояние машины,
# чистим в любом режиме: после переустановки кулдауны от другой сети вредны.
rm -f "$HOME_DIR"/.cache/omavpn/route-audit*.json 2>/dev/null || true

rm -rf "$HOME_DIR/.config/omarchy/plugins/io.github.blazeeers.omavpn"
command -v omarchy-shell >/dev/null && omarchy-shell shell rescanPlugins >/dev/null 2>&1 || true

rm -f "$HOME_DIR/.local/bin/omavpn"

if [ "$PURGE" = "--purge" ]; then
  rm -rf "$HOME_DIR/.local/share/omavpn" \
         "$HOME_DIR/.config/omavpn" \
         "$HOME_DIR/.local/state/omavpn" \
         "$HOME_DIR/.local/state/omavpn-guard" \
         "$HOME_DIR/.cache/omavpn"
  # Копии юнитов, которые install.sh оставляет рядом с перезаписанными файлами
  # (write_unit пишет .bak, транзакция runtime — .bak-<ts>). Перечисляем ровно
  # свои юниты, а не glob по всему каталогу: чужое имя, случайно начинающееся с
  # omavpn, не должно попасть под удаление.
  for unit in omavpn-agent.service \
              omavpn-guard.service omavpn-guard.timer \
              omavpn-autostart.service \
              omavpn-net-rebuild.service \
              omavpn-updates.service omavpn-updates.timer \
              omavpn-autoupdate.service omavpn-autoupdate.timer \
              omavpn-refilter.service omavpn-refilter.timer \
              omavpn-route-audit.service omavpn-route-audit.timer \
              omavpn-route-recheck.service omavpn-route-recheck.timer; do
    rm -f "$HOME_DIR/.config/systemd/user/$unit.bak" \
          "$HOME_DIR/.config/systemd/user/$unit.bak-"* 2>/dev/null || true
  done
  # Бэкапы runtime, которые транзакция install.sh кладёт рядом с целями.
  rm -f "$HOME_DIR/.local/bin/omavpn-agent.bak-"* \
        "$HOME_DIR/.local/bin/omavpnctl.bak-"* 2>/dev/null || true
  rm -rf "$HOME_DIR/.local/lib/omavpn_core.bak-"* 2>/dev/null || true
  systemctl --user daemon-reload >/dev/null 2>&1 || true
  echo "Удалено полностью (бинари, агент, конфиги, состояние)."
else
  echo "Удалены CLI, агент, надзиратель, автообновление и виджет. Данные сохранены в:"
  echo "  ~/.local/share/omavpn  ~/.config/omavpn  ~/.local/state/omavpn"
  echo "  ~/.local/state/omavpn-guard  ~/.cache/omavpn"
  # Копии юнитов install.sh пишет рядом (omavpn-*.service.bak) при изменении
  # шаблона — это не мусор, а откат, поэтому оставлены. Убрать: --purge.
  echo "  ~/.config/systemd/user/omavpn*.bak — копии юнитов от прошлых установок (удаляются с --purge)"
  echo "Для полного удаления: $0 --purge"
fi
