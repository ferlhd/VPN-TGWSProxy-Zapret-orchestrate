#!/usr/bin/env bash
# Shared by the managed zapret2 setup and strategy runner.
ZAPRET2_MANAGED='# Managed by omavpn zapret2'
# Признак «конфиг наш» живёт вне пакетных файлов: `pacman -Syu` перезаписывает
# /opt/zapret2/config вместе с меткой в нём. Файл в /etc принадлежит нам и
# переживает обновление; путь переопределяется для тестов.
ZAPRET2_STATE_DIR="${ZAPRET2_STATE_DIR:-/etc/omavpn}"
# Каталог sysfs с сетевыми устройствами. Переопределяется только в тестах:
# иначе физический WAN не проверить без настоящих интерфейсов.
ZAPRET2_SYSFS="${ZAPRET2_SYSFS:-/sys/class/net}"

zapret2_marker_file() {
  printf '%s/zapret2.managed' "$ZAPRET2_STATE_DIR"
}

# Записать признак владения. Best-effort: без прав на /etc конфиг всё равно
# настроен, поэтому вызывающий не должен падать из-за этого.
zapret2_mark() { # $1 — путь к конфигу
  local dir file tmp
  dir="$ZAPRET2_STATE_DIR"
  file="$dir/zapret2.managed"
  mkdir -p "$dir" 2>/dev/null || return 1
  tmp="$(mktemp "$dir/.zapret2.managed.XXXXXX" 2>/dev/null)" || return 1
  {
    printf 'config=%s\n' "$1"
    printf 'marker=%s\n' "$ZAPRET2_MANAGED"
    printf 'updated=%s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  } >"$tmp" 2>/dev/null || { rm -f "$tmp"; return 1; }
  chmod 0644 "$tmp" 2>/dev/null || true
  [ "$(id -u 2>/dev/null || echo 1)" = 0 ] && chown root:root "$tmp" 2>/dev/null
  mv -f "$tmp" "$file" 2>/dev/null || { rm -f "$tmp"; return 1; }
  return 0
}

zapret2_managed() {
  [ "${ZAPRET_VERSION:-}" = 2 ] && [ -f "$1" ] && [ ! -L "$1" ] &&
    grep -Fxq "$ZAPRET2_MANAGED" "$1"
}

# Наши прошлые версии (4.0.0/4.0.1) ставили скрипт, юниты и NM-хук без метки.
# Узнаём их по характерным строкам содержимого: апгрейд должен заменять свой
# файл с бэкапом, а не упираться в «неуправляемый». Чужой файл не подходит ни
# под одну подпись и по-прежнему блокирует установку.
zapret2_legacy_owned() { # $1 — путь
  local p="${1:-}"
  [ -n "$p" ] && [ -f "$p" ] && [ ! -L "$p" ] && [ -r "$p" ] || return 1
  case "$p" in
    */zapret2-strategy)
      grep -Fq 'zapret2-strategy — автоматический подбор' "$p" 2>/dev/null ||
        grep -Fq 'Pick a working zapret2 desync strategy' "$p" 2>/dev/null ;;
    */zapret2-strategy.service)
      grep -Fq 'Description=Pick a working zapret2 desync strategy' "$p" 2>/dev/null ;;
    */zapret2-strategy.timer)
      grep -Fq 'Description=Periodic zapret2 strategy auto-pick' "$p" 2>/dev/null ;;
    */90-zapret2-strategy)
      # Подпись 4.0.2 (physical) и подпись версии от 6 декабря (хук по $2).
      grep -Fq '/usr/local/bin/zapret2-strategy physical' "$p" 2>/dev/null ||
        grep -Fq 'Подбор стратегии zapret2 при появлении/смене физической сети' \
          "$p" 2>/dev/null ;;
    *) return 1 ;;
  esac
}

# Управляемый конфиг, даже если метку в нём стёрло обновление пакета: тогда
# доказательством служит marker-файл, указывающий ровно на этот конфиг.
zapret2_adopted() { # $1 — путь к конфигу
  local cfg="${1:-${ZAPRET_CONFIG:-}}"
  [ "${ZAPRET_VERSION:-}" = 2 ] || return 1
  [ -n "$cfg" ] && [ -f "$cfg" ] && [ ! -L "$cfg" ] || return 1
  [ -f "$(zapret2_marker_file)" ] || return 1
  grep -Fxq "config=$cfg" "$(zapret2_marker_file)" 2>/dev/null
}

zapret2_physical() { # $1 — имя интерфейса
  local dev="${1:-}"
  # Имя проверяем до подстановки в путь: «../» и пробелы недопустимы.
  [[ "$dev" =~ ^[[:alnum:]_.-]{1,15}$ ]] || return 1
  # Свой TUN, loopback, контейнерные и туннельные устройства выходом в интернет
  # не бывают. Список тот же, что у omavpn-net-rebuild: иначе подбор и
  # пересборка TUN понимали бы «физический WAN» по-разному.
  case "$dev" in
    lo|docker*|veth*|virbr*|br-*|cni*|flannel*|podman*|lxc*|vnet*|vmnet*|tun*|tap*|wg*|zt*|tailscale*|omavpn*)
      return 1 ;;
  esac
  # Обычный сетевой адаптер: у него есть каталог device.
  [ -e "$ZAPRET2_SYSFS/$dev/device" ] && return 0
  # Мост, bond и VLAN на реальном адаптере (док, Hyper-V-подобная схема, VLAN
  # у провайдера) — тоже настоящий выход, но каталога device у них нет.
  [ -d "$ZAPRET2_SYSFS/$dev/bridge" ] && return 0
  [ -d "$ZAPRET2_SYSFS/$dev/bonding" ] && return 0
  compgen -G "$ZAPRET2_SYSFS/$dev/lower_*" >/dev/null 2>&1 && return 0
  return 1
}

# Строки default route → "dev via table", без linkdown.
# Порядок — по метрике, а не по порядку FIB: при двух поднятых линках (Wi-Fi и
# Ethernet в одной подсети) `ip route show` может перечислить не тот, через
# который ядро реально отправляет трафик.
zapret2_default_rows() { # family
  ip "-$1" route show table all 2>/dev/null | awk '$1=="default" {
    d=v=""; t="254"; m=0;
    for (i=1; i<NF; i++) {
      if ($i=="dev") d=$(i+1);
      if ($i=="via") v=$(i+1);
      if ($i=="table") t=$(i+1);
      if ($i=="metric") m=$(i+1);
    }
    if (d!="" && $0 !~ / linkdown( |$)/) print m, d, (v=="" ? "-" : v), t
  }' | sort -n -k1,1 -s | cut -d' ' -f2-
}

# Таблицы, на которые действительно ссылается RPDB: default-маршрут в
# произвольной таблице без правила — мусор, а не выход в сеть.
zapret2_used_tables() {
  printf ' 254 main '
  ip rule show 2>/dev/null | sed -n 's/.*lookup \([0-9][0-9]*\).*/\1/p' | tr '\n' ' '
  printf ' '
}

zapret2_default() { # family, optional requested interface
  local dev via table used
  used="$(zapret2_used_tables)"
  # Сначала main-таблица и IPv6: это обычный путь NetworkManager. Только
  # потом policy-таблицы (NM ipv4.route-table, VPN) — они нужны, когда в main
  # маршрута по умолчанию нет вовсе.
  local -a passes=(main policy) pass
  for pass in "${passes[@]}"; do
    while read -r dev via table; do
      if [ "$pass" = main ]; then
        [ "$table" = 254 ] || [ "$table" = main ] || continue
      else
        [ "$table" != 254 ] && [ "$table" != main ] || continue
        [[ "$used" == *" $table "* ]] || continue
      fi
      zapret2_physical "$dev" || continue
      [ -z "${2:-}" ] || [ "$dev" = "$2" ] || continue
      ip "-$1" -o addr show dev "$dev" scope global up 2>/dev/null |
        awk '!/ tentative | dadfailed / && NF {ok=1} END {exit !ok}' || continue
      [ "$via" = "-" ] && via=""
      printf '%s %s\n' "$dev" "$via"
      return 0
    done < <(zapret2_default_rows "$1")
  done
  return 1
}

zapret2_wan() {
  local route4 route6
  route4="$(zapret2_default 4 "${WAN_IFACE:-}")" || route4=""
  route6="$(zapret2_default 6 "${WAN_IFACE:-}")" || route6=""
  WAN4="${route4%% *}"
  WAN6="${route6%% *}"
  WAN_ROUTE4="$route4"
  WAN_ROUTE6="$route6"
  WAN="${WAN4:-$WAN6}"
  WAN_FAMILY=4
  [ -n "$WAN4" ] || WAN_FAMILY=6
  WAN_GATEWAY="${route4#* }"
  [ -n "$WAN4" ] || WAN_GATEWAY="${route6#* }"
  [ -n "$WAN" ]
}

zapret2_scope() { # config, print effective scoped variables or update them
  local rc
  python3 - "$1" "$2" "$WAN4" "$WAN6" "$ZAPRET2_MANAGED" <<'PY'
import os, re, stat, sys, tempfile
from pathlib import Path
name, mode, wan4, wan6, marker = sys.argv[1:]
assert wan4 or wan6
path = Path(name)
text = path.read_text()
# MODE_FILTER=hostlist — часть политики, а не разовая настройка: при none
# десинкается весь TCP 80/443 и UDP 443 на WAN, и ломается чужой TCP (Steam
# GetSDRConfig таймаутил, Remote Play не поднимался). Значит, и check обязан
# требовать hostlist: старый none = конфиг не наш, check-wan переведёт setup'ом.
values = {"IFACE_WAN": f'"{wan4 or wan6}"', "IFACE_WAN6": f'"{wan6 or wan4}"',
          "MODE_FILTER": "hostlist",
          "DISABLE_IPV4": str(int(not wan4)), "DISABLE_IPV6": str(int(not wan6)),
          "INIT_APPLY_FW": "1", "NFQWS2_ENABLE": "1"}
if mode == "setup":
    if marker not in text.splitlines():
        text = text.rstrip("\n") + "\n" + marker + "\n"
for key, value in values.items():
    pattern = rf"^[ \t]*{key}=([^\n]*)$"
    entries = re.findall(pattern, text, re.M)
    if mode == "check":
        if entries not in ([value], [value.strip('"')]):
            sys.exit(1)
    else:
        text = re.sub(pattern + r"\n?", "", text, flags=re.M)
        text = text.rstrip("\n") + f"\n{key}={value}\n"
if mode != "check":
    info = path.stat()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".omavpn-zapret2-")
    try:
        with os.fdopen(fd, "w") as out:
            out.write(text)
            os.fchown(out.fileno(), info.st_uid, info.st_gid)
            os.fchmod(out.fileno(), stat.S_IMODE(info.st_mode))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
PY
  rc=$?
  [ "$rc" -eq 0 ] || return "$rc"
  # Метка в config остаётся для совместимости, но истина — marker-файл.
  if [ "${2:-}" = setup ]; then
    zapret2_mark "$1" || true
  fi
  return 0
}

# --- список доменов для MODE_FILTER=hostlist --------------------------------
# Файл пакету не принадлежит (наши домены), но `pacman -Syu` может его
# перезаписать своим содержимым — поэтому check-wan/run переписывают
# управляемый блок при каждом старте. Чужие строки в файле не трогаем.
ZAPRET2_HOSTS_BEGIN='# BEGIN omavpn hostlist'
ZAPRET2_HOSTS_END='# END omavpn hostlist'

zapret2_hosts_file() {
  printf '%s\n' "${ZAPRET2_HOSTS_FILE:-${ZAPRET_ULIST:-${ZAPRET_DIR:-/opt/zapret2}/ipset/zapret-hosts-user.txt}}"
}

# Атомарно гарантировать управляемый блок доменов YouTube/Discord.
# Best-effort: ошибка записи не должна валить setup, но возвращает 1 и пишет
# причину в stderr (вызывающий решает, считать ли это фатальным).
zapret2_hosts_write() {
  local file
  file="$(zapret2_hosts_file)"
  python3 - "$file" "$ZAPRET2_HOSTS_BEGIN" "$ZAPRET2_HOSTS_END" <<'PY'
import os, stat, sys, tempfile
from pathlib import Path

path, begin, end = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
domains = [
    # YouTube
    "youtube.com", "youtu.be", "ytimg.com", "googlevideo.com", "ggpht.com",
    "youtube-nocookie.com", "youtubekids.com", "youtubegaming.com",
    "youtubeeducation.com", "youtubemusic.com", "ytstatic.com",
    # Discord
    "discord.com", "discord.gg", "discordapp.com", "discordapp.net",
    "discord.co", "discord.dev", "discord.new", "discord.media",
    "discordmerch.com", "discordstatus.com", "discord-activities.com",
    "discordactivities.com", "discordpartygames.com", "discordapp.io",
    "discordcdn.com",
]
try:
    info = path.stat()
    mode = stat.S_IMODE(info.st_mode)
except OSError:
    info, mode = None, 0o644
try:
    old = path.read_text(encoding="utf-8", errors="replace").splitlines()
except OSError:
    old = []

# Старый блок выкидываем целиком вместе с прошлой версией списка; наши домены,
# оставшиеся вне блока (старый список zapret1), тоже — их место в блоке.
own = set(domains)
kept, in_block = [], False
for line in old:
    stripped = line.strip()
    if stripped == begin:
        in_block = True
        continue
    if stripped == end:
        in_block = False
        continue
    if in_block or stripped.lower() in own:
        continue
    kept.append(line)
while kept and not kept[-1].strip():
    kept.pop()
lines = kept + [begin, *domains, end]

try:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".omavpn-hosts-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
            os.fchmod(out.fileno(), mode)
            if info is not None:
                try:
                    os.fchown(out.fileno(), info.st_uid, info.st_gid)
                except OSError:
                    pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
except OSError as exc:
    print(f"zapret2 hostlist: не удалось записать {path}: {exc}", file=sys.stderr)
    sys.exit(1)
PY
}
