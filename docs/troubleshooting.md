# Диагностика

## Быстрая проверка «всё ли живо»

Самый быстрый способ — **виджет «Обходы»** в панели (иконка-щит, справа): цвет
щита и список показывают состояние VPN, zapret, tg-ws-proxy и бота; кнопка
«Проверить доступность» прогоняет живые запросы. Ниже — то же самое из терминала.

```bash
systemctl is-active zapret.service zapret-autotune.timer
omavpn --json status | python3 -m json.tool | head
zapret-autotune show
curl -s -o /dev/null -w 'youtube %{http_code}\n' https://www.youtube.com/
curl -s -o /dev/null -w 'discord %{http_code}\n' https://discord.com/
curl -s -o /dev/null -w 'max %{http_code}\n' https://max.ru/
journalctl --user -u telegram-inbox-bot -n 5
```

---

## YouTube не открывается, хотя VPN включён

Сначала — **идёт ли сейчас скан автотюна**: на время скана он выводит
Discord/YouTube напрямую (чтобы их видел nfqws), и они недоступны, пока не
завершится.

```bash
systemctl is-active zapret-autotune.service   # activating = идёт скан
tail -20 /var/log/zapret-autotune.log
```

Другие причины и что смотреть:

1. **Режим сети.** `zapret-autotune show`. Если `vpn` — Discord/YouTube должны
   идти через туннель. Проверь `~/.config/omavpn/direct_domains.txt` (в режиме
   `vpn` там только `max.ru`).
2. **VPN реально работает.** `omavpn --json status`, `omavpn check`. Если узел
   мёртв — `omavpn nodes`, выбери живой `omavpn profile N` / `omavpn node M`.
3. **Зависший/битый кэш.** `sudo zapret-autotune rescan`.
4. **Фантомная сеть.** Если в логе `net-unknown-` — обнови автотюн
   (`sudo bash zapret/zapret-autotune-install.sh`): в актуальной версии запуск
   на неопределённой сети пропускается.

---

## Бот не получает сообщения / файлы

Проверь VPN и API:

```bash
journalctl --user -u telegram-inbox-bot -n 20
curl -s -o /dev/null -w '%{http_code}\n' --max-time 10 https://api.telegram.org/
```

Ошибки `Temporary failure in name resolution` или `Network is unreachable`
означают, что нет рабочего туннеля (Bot API ходит только через VPN). Включи/почини
VPN (`omavpn on`, смени профиль).

---

## zapret не обходит

С 4.0.2 обход ставится пакетом `zapret2-bin` из AUR, а zapret1 переводится на
него автоматически. Состояние миграции: `bypass-status | jq .zapret2`; где
бэкап, как откатиться и что делать без AUR-хелпера — `docs/zapret2.md`.

```bash
systemctl status zapret.service
journalctl -u zapret.service -n 50
pgrep -a nfqws                 # nfqws должен быть запущен
grep -m1 NFQWS_OPT /opt/zapret/config
```

- Убедись, что `MODE_FILTER=hostlist` и `IFACE_WAN` — твой реальный интерфейс
  (после смены Wi-Fi ↔ Ethernet его перевязывает
  `sudo zapret2-strategy rebind`, см. `docs/zapret.md`).
- Списки доменов: `/opt/zapret/ipset/list-google.txt` и
  `zapret-hosts-user.txt` (скрипт `zapret-hostlist.sh`).
- Серверы VPN должны быть в `/opt/zapret/ipset/zapret-ip-exclude.txt` (иначе
  zapret сломает туннель) — пересоздаётся `zapret-setup.sh`.
- Перебор стратегий вручную: `sudo bash zapret/zapret-strategy.sh scan`.
- Глубокий перебор: `sudo bash zapret/zapret-blockcheck.sh standard`
  (10–30 мин, VPN выключится; лог `/var/log/zapret-blockcheck.log`).
- Если `blockcheck` не находит ничего — в этой сети обход zapret невозможен,
  правильный режим `vpn`.

Ручное выключение обхода не отменяется: выключение из панели
(`zapret.stop`) снимает автозапуск юнита (`systemctl disable --now`), и
таймер `zapret2-strategy.timer`, перевязка WAN и автоподбор больше его не
поднимают. Новые стратегия и привязка WAN при этом сохраняются (в конфиг и
кэш), но запуска нет. Вернуть обход можно только явно: `zapret.start` /
`sudo systemctl enable --now zapret2`.

Обратное тоже верно: если обход пропал вместе с сетью (нет WAN), служба
останавливается, но автозапуск остаётся — после возврата сети обход
поднимается сам. Простой `systemctl stop zapret2` автозапуск не снимает:
следующее сетевое событие вернёт обход. Чтобы выключить надолго — через
панель или `systemctl disable --now zapret2`.

`zapret.start` из панели (и `omavpn zapret start`) теперь включает и автозапуск
(`systemctl enable --now`), поэтому после перезагрузки обход возвращается сам.
`zapret.stop` снимает автозапуск (`disable --now`), так что ручное выключение
по-прежнему переживает ребут. Если служба запускалась вручную через
`systemctl start` и осталась `disabled` — выполните `sudo systemctl enable
zapret2`, иначе следующий ребут снова её выключит.

Кэш «нет стратегии» (6 часов) больше не запирает обход после ребута: запись,
сделанная до текущей загрузки, перепроверяется. Принудительный переподбор —
кнопка «Подобрать стратегию заново» в карточке диагноза или
`sudo zapret2-strategy rescan`.

---

## VPN не поднимается / медленный

```bash
omavpn --json status | python3 -m json.tool
omavpn check        # IP через туннель; прямой — best-effort
tail -40 ~/.local/state/omavpn/xray.log
tail -40 ~/.local/state/omavpn/singbox.log
```

- `omavpn check` измеряет выход через туннель (SOCKS → `cdn-cgi/trace`) и
  печатает `proxy_ip`/`loc`. Прямой IP — **best-effort**: при поднятом TUN обычный
  запрос ушёл бы в туннель, поэтому он берётся через WAN-интерфейс
  (`curl --interface`), а если интерфейс не определился — честно пишет «прямой
  IP не измерен» и `changed: false`. Это не ошибка VPN: судить о работе туннеля
  надо по `ok` (trace прошёл) и полю `proxy_ip`.
- Мёртвый узел: посмотри `omavpn nodes`, проверь доступность адресов и смени
  профиль/ноду (`omavpn profile N`, `omavpn node M`).
- Перезапуск: `omavpn restart`.

---

## Steam Remote Play лагает / пропал звук

Симптом: стрим идёт через далёкий релей (например `country AE`, RTT 170+ мс),
картинка дёргается, звук пропадает — хотя хост в своей сети и прямой канал до
релея быстрый.

Причина: `api.steampowered.com` (метод `ISteamApps/GetSDRConfig`) уходил в
туннель, конфиг SDR падал по таймауту, и клиент выбирал релей наугад. Домены
SDR и подсети релеев Valve встроены как «напрямую», поэтому это не требует
правки файлов; профиль лишь закрепляет их явно.

```bash
grep -c "Failed to get SDR network config" ~/.steam/steam/logs/remote_connections.txt
grep -m5 "Timed out downloading\|GetSDRConfig" ~/.steam/steam/logs/remote_connections.txt
ss -tin | grep -A1 -m3 "155.133\."      # RTT до текущего релея
omavpn --json route list | python3 -m json.tool   # steampowered.com → direct
```

- Включи профиль «Steam Remote Play» (панель → Профили). Он ставит
  `steampowered.com`, `steamcommunity.com`, `steamusercontent.com` напрямую
  и не трогает туннель целиком.
- Если в `route list` домен уже `direct` с источником `always`, профиль не
  нужен: встроенный `ALWAYS_DIRECT_DOMAINS` его и так держит.
- RTT в `ss -tin` — до релея Valve; через туннель он выше прямого в разы.
  Если релей по-прежнему далёкий — переподключи стрим: клиент кэширует
  выбранный релей до конца сессии.

---

## Telegram Desktop (tg-ws-proxy)

```bash
pgrep -af tg-ws-proxy
ss -lntp | grep 1443
tail -30 ~/.config/TgWsProxy/proxy.log
```

- Нет трея — нужен `libayatana-appindicator` (на Omarchy обычно есть).
- Не подключается — перепроверь прокси в Telegram (`127.0.0.1:1443`, secret из
  `~/.config/TgWsProxy/config.json`).
- Фото/видео не грузятся — поправь DC→IP в настройках прокси Telegram (см.
  [telegram.md](telegram.md)).
- Бот/скрипт не достучался до `api.telegram.org` — нужен VPN: Bot API идёт через
  встроенный вход Xray `127.0.0.1:10810` (`HTTPS_PROXY`), а он поднимается только
  вместе с туннелем. Занятый порт виден так: `ss -ltnp | grep :10810`; health-строка
  «Telegram API (VPN)» объясняет причину.

---

## Полный сброс автотюна

```bash
sudo systemctl stop zapret-autotune.service
sudo rm -f /var/lib/zapret-autotune/*.strategy /var/lib/zapret-autotune/*.opt
sudo bash zapret/zapret-autotune-install.sh
```

## Где логи

| Лог | Что |
|---|---|
| `/var/log/zapret-autotune.log` | автотюн (выбор стратегии по сетям) |
| `/var/log/zapret-blockcheck.log` | глубокий перебор blockcheck |
| `journalctl -u zapret.service` | сам zapret/nfqws |
| `~/.local/state/omavpn/{xray,singbox}.log` | VPN-движки |
| `~/.config/TgWsProxy/proxy.log` | tg-ws-proxy |
| `journalctl --user -u telegram-inbox-bot` | бот |
