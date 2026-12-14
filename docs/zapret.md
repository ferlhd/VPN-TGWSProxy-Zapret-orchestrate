# DPI-обход (zapret) и автотюн

> **Целевая версия — zapret2.** Проект ориентируется на
> [`bol-van/zapret2`](https://github.com/bol-van/zapret2) (ядро `nfqws2`) —
> это развитие zapret1. Репозиторий `bol-van/zapret` (v72.x) фактически EOL:
> начиная с v72.3 «дальше развивается только zapret2». Компонент обновлений
> в omavpn (`updater.py`) тянет релизы `bol-van/zapret2` и выбирает архив под
> Linux (generic `.tar.gz`, не `openwrt-embedded`, не `sha256sum.txt`).
> Часть параметров ниже (`/opt/zapret/config`, `NFQWS_OPT`, `nfqws`) относится
> к zapret1; у zapret2 бинарь — `nfqws2`, а конфиг/стратегии отличаются. Скрипты
> `zapret/` (setup, strategy, hostlist, blockcheck, autotune) **уже
> версионно-осознанные**: общий `zapret-env.sh` выбирает zapret2 при наличии
> `/opt/zapret2` (`NFQWS2_OPT`, `NFQWS2_ENABLE`, `zapret2.service`, `nfqws2`,
> `blockcheck2.sh`), иначе zapret1. Переопределение: `ZAPRET_FORCE_VERSION=2|1`.

Как устроен обход блокировок Discord/YouTube без VPN и как подбирается рабочая
стратегия под конкретную сеть.

## Что это

[zapret](https://github.com/bol-van/zapret) — набор утилит для обхода DPI.
На Linux используется ядро `nfqws` (Netfilter queue) + правила nftables/iptables.
`nfqws` перехватывает пакеты и модифицирует TLS ClientHello (дробит, подсовывает
фейковые пакеты, меняет TTL и т.п.), чтобы DPI провайдера не увидел запрещённый
домен. Пакетный уровень обязателен: userspace-прокси за TUN теряет эффект.

Установка (Arch):

```bash
yay -S zapret-git          # ipset, libnetfilter_queue, bind, nmap
```

Файлы: `/opt/zapret` (`nfq/nfqws`, `ipset/`, `config`), сервис `zapret.service`.

## Наша конфигурация

`zapret/zapret-setup.sh` (запуск под root) приводит `/opt/zapret/config` к виду:

| Параметр | Значение | Смысл |
|---|---|---|
| `IFACE_WAN` | `wlp2s0` | физический интерфейс (определяется автоматически) |
| `NFQWS_ENABLE` | `1` | включить nfqws |
| `MODE_FILTER` | `hostlist` | десинхронить только домены из списков |
| `INIT_APPLY_FW` | `1` | применять правила nftables |

Плюс исключение серверов omavpn: адреса из кэша подписки
(`~/.cache/omavpn/sub.json`) пишутся в `/opt/zapret/ipset/zapret-ip-exclude.txt`,
который создаёт nft-сет `nozapret` — иначе zapret мог бы сломать туннель.

`zapret/zapret-hostlist.sh` кладёт списки доменов:

- `/opt/zapret/ipset/list-google.txt` — YouTube;
- `/opt/zapret/ipset/zapret-hosts-user.txt` — Discord.

Поддомены в hostlist подхватываются автоматически (`youtube.com` покрывает
`www.youtube.com`).

## Стратегия = `NFQWS_OPT`

Автовыбора стратегии у zapret нет: всегда применяется ровно то, что записано в
`NFQWS_OPT` в `/opt/zapret/config`. Сменить — отредактировать и
`systemctl restart zapret.service`.

Встроенный дефолт bol-van (tcp80 `fake,multisplit`, tcp443 `fake,multidisorder`,
udp443 `fake`) во многих сетях не проходит — отсюда нужда в переборе.

### Ручной перебор/переключение

`zapret/zapret-strategy.sh` — аналог ручного перебора `.bat`-стратегий из
Windows-сборки Flowseal:

```bash
sudo bash zapret/zapret-strategy.sh list          # список пресетов
sudo bash zapret/zapret-strategy.sh scan          # перебрать и оставить рабочую
sudo bash zapret/zapret-strategy.sh set flowseal  # применить пресет
```

Пресеты: `flowseal`, `flowseal-alt` (переводы из репозитория Flowseal),
`disorder`, `simple-multisplit`, `default` (bol-van).

## Автотюн (`zapret-autotune`)

Устанавливается в `/usr/local/bin` скриптом
`zapret/zapret-autotune-install.sh`. Это systemd-сервис от root, который
подбирает и применяет стратегию под текущую сеть.

### Как определяется сеть

`netkey()`:

- Wi-Fi → `wifi-<SSID>` (`iwgetid`);
- иначе → `net-<iface>-<MAC шлюза>`.

Если физический WAN определить не удалось (например, кратковременный обрыв
Wi-Fi), запуск **пропускается** — иначе был бы полный скан на «фантомной» сети.

### Кэш и решения

`/var/lib/zapret-autotune/<ключ>.strategy` содержит одно из:

- `off` — сеть ничего не блокирует, zapret выключен;
- число — индекс встроенной стратегии из массива `STRATEGIES`;
- `custom` — стратегия найдена `blockcheck`, строка лежит в `<ключ>.opt`;
- `vpn` — ничего не помогло, Discord/YouTube уходят в туннель.

### Алгоритм

1. `run` определяет сеть; если есть кэш — применяет и проверяет, при провале
   пересканирует.
2. `run_scan` (изолированный режим, если доступен probe-пользователь):
   - Discord/YouTube временно **держит в VPN** (`direct_domains.txt` = `max.ru`),
     чтобы сервисы работали во время подбора;
   - добавляет `ip rule uidrange <probe> -> main`: трафик служебного
     пользователя `zapret-probe` идёт напрямую, и только он попадает под
     проверяемую стратегию;
   - **прямая проверка по сервисам**: отдельно проверяет, открываются ли
     youtube и discord вообще без обхода;
   - **если youtube работает напрямую** — он остаётся напрямую (мимо VPN и
     zapret), а zapret включается и перебирается **только для discord**;
     нашлась стратегия → discord тоже напрямую через zapret, иначе discord
     уходит в VPN, а youtube остаётся напрямую;
   - **если youtube напрямую не работает** — прежняя логика: перебор идёт по
     обоим сервисам сразу (youtube + discord), рабочая стратегия делает оба
     напрямую, иначе — оба через VPN (что успело заработать напрямую,
     остаётся напрямую);
   - перебор идёт трафиком probe, боевой трафик не затрагивается; `ip rule`
     удаляется по завершении;
   - в режиме `vpn` обход **периодически перепроверяется** (раз в
     `RETRY_SECONDS`, по умолчанию 1800 с).
   Если probe недоступен (нет пользователя `zapret-probe`/прав), используется
   прежний «боевой» перебор по обоим сервисам.

Кэш на сеть: `<ключ>.strategy` (стратегия), `<ключ>.services` (какие сервисы
обрабатывает zapret), `<ключ>.direct` (какие идут напрямую мимо VPN).

Изменения применяются только если реально изменились (сравнение `NFQWS_OPT` и
содержимого `direct_domains.txt`) — сервис не перезапускает VPN/zapret зря.

Запись `NFQWS_OPT` в `/opt/zapret/config` атомарная: временный файл рядом с
целью и `os.replace`, а первая правка оставляет копию `config.bak.autotune`.
Раньше файл писали прямо на месте, и сбой (нет прав, полный диск) не считался
ошибкой — автотюн «применял» стратегию, проверка проходила на старом конфиге, и
в кэш сети попадал индекс стратегии, которой в конфиге нет. Теперь при сбое в
лог уходит `запись NFQWS_OPT не удалась (код N)`, кандидат пропускается, индекс
не сохраняется.

### Изолированный перебор (без разрыва связи)

Подбор новых стратегий не трогает боевой трафик:

- трафик служебного пользователя `zapret-probe` направляется напрямую правилом
  `ip rule add uidrange <uid>-<uid> lookup main pref 100`;
- пока идёт подбор, Discord/YouTube остаются в VPN — ими можно пользоваться;
- выбранная стратегия применяется к продакшену только после успешной проверки; а
  если ни одна не подошла, всё остаётся в режиме `vpn`.

Проверить изоляцию (host должен показать VPN-IP, probe — прямой):

```bash
sudo zapret-autotune probe-selftest
```

Принудительный перебор можно запустить из виджета (кнопка **«Тест стратегий»**):
она создаёт файл `~/.cache/zapret-autotune/rescan.request`, а systemd-юнит
`zapret-autotune-rescan.path` запускает `zapret-autotune rescan` (юнит ставится
установщиком автотюна).

### Проверка YouTube

Проверка «YouTube напрямую» требует доступности **и** страницы, **и** CDN видео
(`googlevideo`), причём видео должно реально качаться с нормальной скоростью
(≥100 КиБ/с; замер через `yt-dlp` + `curl`, кусок 256 КиБ). Страница может
открываться, а видео не грузиться из-за троттлинга — такая сеть «чистой» не
считается. Ту же проверку использует автотюн при выборе стратегии, поэтому
стратегия с нерабочим видео не выбирается; если видео не качается, обход ищется
сразу для YouTube и Discord, а если ничего не помогает — оба сервиса уходят в
VPN. Кнопка **«Проверить YouTube»** (`bypass-status --yt`) делает такую же
проверку по кнопке.

### Управление и параметры

```bash
sudo zapret-autotune run|rescan|tune-wan
zapret-autotune show
sudo zapret-autotune probe-selftest   # проверить изоляцию пробника
```

`/etc/zapret-autotune.conf`:

```
USER_NAME=...
USER_HOME=...
AUTO_VPN=1               # автотюн сам поднимает omavpn на сетях, где обход не работает
PROBE_USER=zapret-probe  # служебный пользователь для изолированного перебора
RETRY_SECONDS=1800       # база: как часто в режиме vpn перепроверять обход, сек
RETRY_CAP_SECONDS=21600  # потолок затухания (6 ч), сек
```

В режиме `vpn` перепроверка затухает: интервал = `RETRY_SECONDS × 2^неудач`,
но не больше `RETRY_CAP_SECONDS`. Счётчик подряд неудачных переборов лежит в
`<кэш>/<сеть>.fails` и сбрасывается, когда обход нашёлся или сменилась сеть.
Так сеть, где обход не работает вовсе, не перебирается каждые полчаса.

### Триггеры

- NetworkManager dispatcher `/etc/NetworkManager/dispatcher.d/90-zapret-autotune`
  на `up`/`connectivity-change` (интерфейсы VPN/tun игнорируются);
- таймер `zapret-autotune.timer`: `OnBootSec=3min`, `OnUnitActiveSec=15min`;
- ручной `rescan`.

### Юниты и `KillMode=process`

Установщик создаёт два root-юнита: `zapret-autotune.service` (плановый/ручной
прогон) и `zapret-autotune-rescan.service` (перебор по кнопке из виджета). Оба
— `Type=oneshot`, и оба обязаны иметь в `[Service]`:

```ini
KillMode=process
```

Автотюн изнутри поднимает и перезапускает VPN (`ensure_vpn`, `omavpn_restart`),
а `xray`/`sing-box` при этом остаются в контрольной группе юнита (omavpn
запускает их через `setsid`, но из cgroup не выводит). С дефолтным
`KillMode=control-group` systemd по завершении oneshot-запуска гасит всю группу
— и VPN ложится **после каждого перебора**, то есть ровно тогда, когда он
только что понадобился. Проверка на живой машине:

```bash
systemctl show -p KillMode zapret-autotune.service zapret-autotune-rescan.service
# ожидается: KillMode=process
```

Если в выводе `control-group` — переустанови автотюн
(`sudo bash zapret/zapret-autotune-install.sh`) и сделай `systemctl daemon-reload`.

## Автоподбор стратегии zapret2 (`zapret2-strategy`)

Для zapret2 есть отдельный автоматический подборщик: `zapret/zapret2-strategy.sh`
(устанавливается `zapret2-strategy-install.sh`, а также сам из `zapret-setup.sh`
при наличии `/opt/zapret2`). Он не перебирает встроенные пресеты, а гоняет
штатный `blockcheck2.sh` и переносит найденные аргументы в `NFQWS2_OPT`.

- **Сеть.** `WAN` — физический выход (туннели/мосты пропускаются), ключ сети:
  `wifi-<SSID>`, иначе `net-<iface>-<MAC шлюза>`. Кэш:
  `/var/lib/omavpn/zapret2-strategy/<ключ>.conf` (+ `.opt` с применённым телом).
- **Кэш-хит.** Если стратегия из кэша совпадает с текущим `NFQWS2_OPT` и прямые
  проверки проходят — сервис не перезапускается, выход 0.
- **Подбор.** Бэкап `/opt/zapret2/config` в `backup-<ts>`, остановка
  `zapret2.service`, `BATCH=1 TEST=standard DOMAINS="youtube.com googlevideo.com"
  IPVS=4 SCANLEVEL=veryquick REPEATS=1 PARALLEL=0 CURL_OPT="--interface $WAN"`
  (таймаут 540 с). VPN и TUN не трогаются: тестовый трафик идёт через WAN
  привязкой `--interface`.
- **Применение.** Из строки `working strategy found` берётся стратегия с
  максимальным покрытием (`* COVERAGE`), в неё вставляется маркер
  `<HOSTLIST>` (tcp) или `<HOSTLIST_NOAUTO>` (udp/quic); заменяется только
  сегмент того же протокола, остальные строки конфига остаются дефолтными.
- **Проверка результата.** `curl -4 --interface $WAN` → youtube.com = 200,
  redirector.googlevideo.com/generate_204 = 204, кусок видео ≥ 150 КиБ.
  Плюс сервис активен, `nfqws2` запущен, в nft есть `queue … 300`.
- **Провал.** Конфиг восстанавливается из бэкапа, `zapret2.service` всегда
  поднимается (в том числе по трапу на INT/TERM/EXIT и по таймауту blockcheck),
  в кэш пишется `no-strategy` с TTL 6 ч, код возврата 3.

Запуск: `systemd`-таймер `zapret2-strategy.timer` (`OnBootSec=90s`,
`OnUnitInactiveSec=30min`, `RandomizedDelaySec=120`) и NM-хук
`/etc/NetworkManager/dispatcher.d/90-zapret2-strategy` на `up` /
`connectivity-change`. Старый хук `90-zapret-autotune` (стратегии zapret1)
установщик переименовывает в `.disabled`.

### Смена сети: Wi-Fi ↔ Ethernet, отключения, переподключения

`IFACE_WAN` в `/opt/zapret2/config` — один физический интерфейс. Если default
route уходит на другой интерфейс, а конфиг остаётся на прежнем, обход DPI
продолжает работать только на старом подключении: YouTube и Discord открываются
по Wi-Fi и ломаются на Ethernet (и наоборот). Поэтому на каждое сетевое событие
NetworkManager (`up`, `down`, `dhcp4-change`, `dhcp6-change`) ставится
`zapret2-rebind.timer` (6 с), а он запускает `zapret2-strategy rebind`:

1. смотрит **текущий** default route сам (хук не решает, какой интерфейс
   главный: «up» приходит раньше, чем NetworkManager переключает маршрут);
2. без физической сети останавливает `zapret2.service`, но **не снимает
   автозапуск** — после возврата сети обход поднимается сам, а ручное
   выключение (`zapret.stop`, то есть `disable --now`) остаётся выключением;
3. для известной сети берёт готовую стратегию из кэша (`<ключ>.opt`) и
   перезапускает службу — без многоминутного перебора;
4. для неизвестной сети (или если идёт перебор со старой привязкой) запускает
   полный подбор `zapret2-strategy.service`.

Таймер — это и антидребезг: пачка событий одного подключения перезапускает его
срок, поэтому перевязка одна и на устоявшейся сети. Полный перебор по-прежнему
запускается только на `up` и не чаще раза в две минуты на тот же интерфейс.

Проверить вручную:

```bash
sudo zapret2-strategy rebind          # перевязать WAN сейчас
journalctl -u zapret2-rebind.service -n 20
grep '^IFACE_WAN' /opt/zapret2/config # текущая привязка
sudo zapret2-strategy status          # WAN, сеть, итог кэша
```

```bash
sudo zapret2-strategy run|rescan
sudo zapret2-strategy show
```

Лог: `/var/log/zapret2-strategy.log`, последний вывод blockcheck —
`/var/lib/omavpn/zapret2-strategy/last-blockcheck.log`.

## Глубокий подбор (`blockcheck`)

`zapret/zapret-blockcheck.sh` запускает штатный `/opt/zapret/blockcheck.sh`
(он перебирает десятки вариантов: позиции split по SNI `sniext/host/midsld`,
режимы `fake/fakedsplit/hostfakesplit/fakeddisorder`, fooling
`md5sig/badseq/datanoack/ts/badsum`, TTL 1–12, seqovl и др.), выключает на время
VPN и zapret, парсит найденную стратегию, применяет её и сохраняет в автотюн как
`custom`.

```bash
sudo bash zapret/zapret-blockcheck.sh standard   # или quick
```

Лог: `/var/log/zapret-blockcheck.log`. Если стратегия не найдена — значит в этой
сети obход zapret невозможен и правильный режим — `vpn`.

Восстановление после прерывания: скрипт гасит zapret и VPN ради честного теста,
поэтому на `INT`/`TERM`/`EXIT` срабатывает `restore_state` — возвращает прежний
`NFQWS_OPT` (если рабочий вариант так и не был найден), включает zapret, если он
был включён, и поднимает VPN, если он был поднят. Ctrl-C больше не оставляет
машину без обхода и без VPN; функция идемпотентна, повторный вызов ничего не
делает.

## Связка VPN + zapret (маршрутизация пакетов nfqws)

wowvpn в режиме TUN ставит policy-routing: `ip rule 9001: from all lookup 2022`,
где таблица 2022 — `default dev wowvpn0`. Из-за этого пакеты, которые nfqws
дополнительно инжектирует при десинхронизации (метки `0x40000000` и
`0x20000000`), тоже уходят в туннель — провайдерский DPI их не видит, и обход
**не срабатывает**, хотя стратегия рабочая (YouTube/Discord не открываются).

Лечится скриптом `zapret-routefix.sh` (сервис `zapret-routefix.service`,
включается установщиком автотюна): он добавляет правила с приоритетом **8990**
(до правил wowvpn 9000+):

```
ip rule add fwmark 0x40000000/0x40000000 lookup main priority 8990
ip rule add fwmark 0x20000000/0x20000000 lookup main priority 8990
```

Так инжектируемые пакеты уходят через физический интерфейс. Без VPN правила
безвредны (main и так смотрит на WAN). Проверка: `systemctl status
zapret-routefix.service`, `ip rule show | grep 8990`.

## Логи и диагностика

```bash
systemctl status zapret.service
journalctl -u zapret.service -n 50
tail -f /var/log/zapret-autotune.log
zapret-autotune show
```

Если YouTube перестал открываться «при включённом VPN» — проверь, не идёт ли
сейчас скан автотюна (`/var/log/zapret-autotune.log`): на время скана
Discord/YouTube выводятся напрямую. Также см.
[docs/troubleshooting.md](troubleshooting.md).

---

Автор оригинального **zapret** — [bol-van](https://github.com/bol-van/zapret)
(MIT). См. [THIRD_PARTY.md](../THIRD_PARTY.md).
