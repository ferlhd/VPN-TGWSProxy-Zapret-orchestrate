"""Смена сети и обход DPI: Wi-Fi ↔ Ethernet, отключения и переподключения.

Раньше перевязка zapret2 жила в NM-хуке: «up» перезапускал подбор, «down»
ничего не делал. Этого мало для обычного ноутбука:

* при отключении Ethernet default route уходит на уже подключённый Wi-Fi —
  события «up» для него не будет, и конфиг zapret2 остаётся привязан к
  исчезнувшему интерфейсу: обход работает только на одном подключении;
* «up» приходит раньше, чем NetworkManager переключает default route, поэтому
  хук видел старую сеть;
* служба, остановленная при потере сети, больше никогда не запускалась: код
  считал остановку ручным выключением (`is-active`), и обход оставался мёртвым
  даже после возврата сети.

Теперь решение принимает ``zapret2-strategy rebind``: он сам смотрит текущий
default route, берёт стратегию известной сети из кэша и возвращает обход, если
его решение — «работать». NM-хук только дёргает таймер-антидребезг.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash") or "/bin/bash"
STRATEGY = REPO / "zapret" / "zapret2-strategy.sh"
INSTALLER = REPO / "zapret" / "zapret2-strategy-install.sh"
UNINSTALL = REPO / "uninstall.sh"
WAN_SH = REPO / "zapret" / "zapret2-wan.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash недоступен")

STRATEGY_OPT = "--filter-tcp=443 --lua-desync=fake:blob=fake_default_tls:tcp_md5"


def _stub(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


class Harness:
    """Песочница вокруг настоящего ``zapret2-strategy`` с подменённой сетью."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.script = root / "zapret2-strategy"
        self.cfg = root / "config"
        self.state = root / "cache"
        self.log = root / "strategy.log"
        self.lock = root / "lock"
        self.calls = root / "systemctl.log"
        self.where = root / "bound"
        shutil.copyfile(STRATEGY, self.script)
        self.state.mkdir()
        self.set_unit("zapret2.service", active=0, enabled=1)
        self.set_unit("zapret2-strategy.service", active=0, enabled=0)
        self.set_wan("wlan0")
        self.set_bound("wlan0")
        self.write_env()

    # --- управление песочницей ------------------------------------------- #
    def _flag(self, unit: str, kind: str) -> Path:
        return self.root / f"{kind}.{unit}"

    def set_unit(self, unit: str, *, active: int, enabled: int, failed: int = 0) -> None:
        for kind, value in (("active", active), ("enabled", enabled), ("failed", failed)):
            self._flag(unit, kind).write_text(str(value), encoding="utf-8")

    def unit(self, unit: str, kind: str) -> int:
        try:
            return int(self._flag(unit, kind).read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return 0

    def set_wan(self, wan: str) -> None:
        (self.root / "wan").write_text(wan or "", encoding="utf-8")

    def set_bound(self, wan: str) -> None:
        self.where.write_text(wan, encoding="utf-8")

    def bound(self) -> str:
        try:
            return self.where.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def cache(self, key: str, *, status: str, wan: str, strategy: str = "", opt: str | None = "") -> None:
        (self.state / f"{key}.conf").write_text(
            f"status={status}\nupdated=1\nwan={wan}\nstrategy={strategy}\n",
            encoding="utf-8",
        )
        if opt is not None:
            (self.state / f"{key}.opt").write_text(opt + "\n", encoding="utf-8")

    def config_opt(self) -> str:
        text = self.cfg.read_text(encoding="utf-8")
        return text.split('NFQWS2_OPT="', 1)[1].split('"', 1)[0].strip()

    def write_env(self) -> None:
        (self.root / "zapret2-strategy-env.sh").write_text(
            f"""
ZAPRET_DIR="$TEST_ROOT/zapret"
id() {{ printf '0\\n'; }}
sleep() {{ :; }}
pgrep() {{ return 0; }}
nft() {{ echo 'queue bypass num 300'; }}
iwgetid() {{ printf 'Lab'; }}
systemctl() {{
  printf '%s\\n' "$*" >> "$TEST_ROOT/systemctl.log"
  unit=""
  for arg in "$@"; do unit="$arg"; done
  case "$1" in
    is-active) [ "$(cat "$TEST_ROOT/active.$unit" 2>/dev/null)" = 1 ] && return 0 || return 3 ;;
    is-enabled)
      if [ "$(cat "$TEST_ROOT/enabled.$unit" 2>/dev/null)" = 1 ]; then
        case "$*" in *--quiet*) return 0 ;; *) echo enabled; return 0 ;; esac
      fi
      case "$*" in *--quiet*) return 1 ;; *) echo disabled; return 1 ;; esac ;;
    is-failed) [ "$(cat "$TEST_ROOT/failed.$unit" 2>/dev/null)" = 1 ] && return 0 || return 1 ;;
    start|restart|try-restart) echo 1 > "$TEST_ROOT/active.$unit" ;;
    stop) echo 0 > "$TEST_ROOT/active.$unit" ;;
  esac
  return 0
}}
""",
            encoding="utf-8",
        )
        (self.root / "zapret2-strategy-wan.sh").write_text(
            """
zapret2_wan() {
  WAN="$(cat "$TEST_ROOT/wan" 2>/dev/null)"
  [ -n "$WAN" ] || return 1
  WAN_FAMILY=4
  WAN_ROUTE4="default via 192.0.2.1 dev $WAN"
  WAN_ROUTE6=""
  WAN_GATEWAY=192.0.2.1
  return 0
}
zapret2_managed() { return 0; }
zapret2_adopted() { return 0; }
zapret2_hosts_write() { return 0; }
zapret2_scope() {
  case "${2:-}" in
    check) [ "$(cat "$TEST_ROOT/bound" 2>/dev/null)" = "$WAN" ] ;;
    update|setup) printf '%s' "$WAN" > "$TEST_ROOT/bound" ;;
    *) return 1 ;;
  esac
}
""",
            encoding="utf-8",
        )

    def run(self, command: str, *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        merged = dict(PATH=f"{self.root}:{Path(sys.executable).parent}:{os.defpath}")
        merged.update(
            HOME=str(self.root),
            TEST_ROOT=str(self.root),
            STATE_DIR=str(self.state),
            LOCK=str(self.lock),
            LOG=str(self.log),
            ZAPRET_CONFIG=str(self.cfg),
            # Сеть-стаб не должен сам себе мешать: боевые пути не трогаем.
            ZAPRET_SERVICE="zapret2.service",
        )
        merged.update(env or {})
        return subprocess.run(
            [BASH, str(self.script), command],
            capture_output=True, text=True, env=merged, timeout=60,
        )

    def systemctl_calls(self) -> list[str]:
        try:
            return self.calls.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []

    def log_text(self) -> str:
        try:
            return self.log.read_text(encoding="utf-8")
        except OSError:
            return ""


@pytest.fixture
def net(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    harness = Harness(root)
    harness.cfg.write_text(f'NFQWS2_OPT="{STRATEGY_OPT}"\n', encoding="utf-8")
    return harness


# --------------------------------------------------------------------------- #
# rebind: перевязка без перебора
# --------------------------------------------------------------------------- #


def test_rebind_moves_binding_to_other_interface(net):
    """Ethernet выдернули, Wi-Fi уже был подключён: «up» не придёт, нужен rebind."""
    net.set_wan("wlan0")
    net.set_bound("eth0")                     # конфиг привязан к пропавшему eth0
    net.cache("wifi-Lab", status="ok", wan="wlan0", strategy="saved",
              opt="--filter-tcp=443 --lua-desync=cached")
    net.set_unit("zapret2.service", active=1, enabled=1)

    done = net.run("rebind")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert net.bound() == "wlan0", "привязка обязана переехать на новый WAN"
    assert net.config_opt() == "--filter-tcp=443 --lua-desync=cached", (
        "стратегия известной сети берётся из кэша, без перебора"
    )
    assert net.unit("zapret2.service", "active") == 1
    assert "rebind: привязка WAN обновлена" in net.log_text()


def test_rebind_stops_filter_without_wan_but_keeps_intent(net):
    net.set_wan("")
    net.set_unit("zapret2.service", active=1, enabled=1)

    done = net.run("rebind")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert net.unit("zapret2.service", "active") == 0, "без сети фильтр не держим"
    assert net.unit("zapret2.service", "enabled") == 1, (
        "автозапуск не снимаем: это не ручное выключение, обход вернётся сам"
    )
    assert "автозапуск не снят" in net.log_text()


def test_rebind_restores_filter_after_network_returned(net):
    """Сеть вернулась: службу остановил наш автостоп, а не человек."""
    net.set_wan("wlan0")
    net.set_bound("wlan0")
    net.cache("wifi-Lab", status="ok", wan="wlan0", strategy="saved", opt=STRATEGY_OPT)
    net.set_unit("zapret2.service", active=0, enabled=1)

    done = net.run("rebind")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert net.unit("zapret2.service", "active") == 1
    assert "rebind: служба поднята" in net.log_text()


def test_rebind_respects_manual_off(net):
    """Ручное выключение снимает автозапуск — событие сети его не отменяет."""
    net.set_wan("wlan0")
    net.set_bound("wlan0")
    net.cache("wifi-Lab", status="ok", wan="wlan0", strategy="saved", opt=STRATEGY_OPT)
    net.set_unit("zapret2.service", active=0, enabled=0)

    done = net.run("rebind")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert net.unit("zapret2.service", "active") == 0
    assert "rebind: служба поднята" not in net.log_text()


def test_rebind_delegates_unknown_network_to_run(net):
    """Неизвестная сеть: перебор — дело `run`, rebind его только запускает."""
    net.set_wan("wlan0")
    net.set_bound("eth0")
    net.set_unit("zapret2.service", active=1, enabled=1)

    done = net.run("rebind")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "restart --no-block zapret2-strategy.service" in net.systemctl_calls(), (
        "неизвестную сеть настраивает полный подбор"
    )
    assert "ещё не настроена" in net.log_text()
    assert net.unit("zapret2.service", "active") == 1, "чужой останов не наш"


def test_rebind_restarts_stale_scan_after_wan_change(net):
    """Идущий перебор привязан к прежнему WAN — его нужно перезапустить."""
    net.set_wan("wlan0")
    net.set_bound("eth0")
    net.set_unit("zapret2-strategy.service", active=1, enabled=0)
    with net.lock.open("w") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        done = net.run("rebind")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "restart --no-block zapret2-strategy.service" in net.systemctl_calls()
    assert "со старой привязкой" in net.log_text()


def test_rebind_does_not_disturb_scan_on_current_wan(net):
    net.set_wan("wlan0")
    net.set_bound("wlan0")
    net.set_unit("zapret2-strategy.service", active=1, enabled=0)
    with net.lock.open("w") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        done = net.run("rebind")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "запускаю подбор" not in net.log_text()
    assert all("zapret2-strategy.service" not in call for call in net.systemctl_calls())


# --------------------------------------------------------------------------- #
# run: возврат обхода после потери сети
# --------------------------------------------------------------------------- #


def _verify_stubs(root: Path) -> None:
    _stub(root, "curl", """
last=""
for arg in "$@"; do last="$arg"; done
case "$last" in
  https://www.youtube.com/) echo 200 ;;
  https://redirector.googlevideo.com/generate_204) echo 204 ;;
  *) echo 200000 ;;
esac
""")
    _stub(root, "yt-dlp", "echo https://fixture.invalid/video\n")
    (root / "zapret").mkdir(exist_ok=True)
    _stub(root / "zapret", "blockcheck2.sh", 'touch "$TEST_ROOT/unexpected-scan"\nexit 88\n')


def test_run_brings_back_filter_stopped_by_network_loss(net):
    _verify_stubs(net.root)
    net.set_wan("wlan0")
    net.set_bound("wlan0")
    net.cache("wifi-Lab", status="ok", wan="wlan0", strategy="saved", opt=STRATEGY_OPT)
    net.set_unit("zapret2.service", active=0, enabled=1)

    done = net.run("run")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert net.unit("zapret2.service", "active") == 1, (
        "службу остановил автостоп при потере сети — таймер обязан её вернуть"
    )
    assert "служба была остановлена" in net.log_text()
    assert not (net.root / "unexpected-scan").exists(), "перебор тут не нужен"


def test_run_keeps_manual_off(net):
    _verify_stubs(net.root)
    net.set_wan("wlan0")
    net.set_bound("wlan0")
    net.cache("wifi-Lab", status="ok", wan="wlan0", strategy="saved", opt=STRATEGY_OPT)
    net.set_unit("zapret2.service", active=0, enabled=0)

    done = net.run("run")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert net.unit("zapret2.service", "active") == 0
    assert "выключен вручную" in net.log_text()


# --------------------------------------------------------------------------- #
# NM-хук и юниты
# --------------------------------------------------------------------------- #


def _hook_source() -> str:
    text = INSTALLER.read_text(encoding="utf-8")
    begin = text.index('write_file "$NM_DIR/90-zapret2-strategy" 755 <<\'EOF\'')
    begin = text.index("\n", begin) + 1
    end = text.index("\nEOF\n", begin)
    return text[begin:end] + "\n"


def test_dispatcher_hook_is_valid_shell():
    hook = _hook_source()
    assert hook.startswith("#!/bin/sh")
    done = subprocess.run(["sh", "-n"], input=hook, text=True, capture_output=True)
    assert done.returncode == 0, done.stderr


def test_dispatcher_arms_debounce_for_every_physical_event():
    hook = _hook_source()
    # Перевязка нужна на up И на down: при отключении Ethernet «up» для Wi-Fi
    # не приходит, а default route уже ушёл на него.
    assert "up|down|dhcp4-change|dhcp6-change)" in hook
    assert "zapret2-strategy physical" in hook
    assert "systemctl restart --no-block zapret2-rebind.timer" in hook
    # Полный перебор — только «up» и не чаще раза в две минуты на интерфейс.
    assert '[ "${2:-}" = up ] || exit 0' in hook
    assert "-lt 120" in hook
    assert "systemctl restart --no-block zapret2-strategy.service" in hook


def test_installer_ships_rebind_units():
    text = INSTALLER.read_text(encoding="utf-8")
    assert '"$UNIT_DIR/zapret2-rebind.service"' in text
    assert '"$UNIT_DIR/zapret2-rebind.timer"' in text
    assert "ExecStart=/usr/local/bin/zapret2-strategy rebind" in text
    # Таймер — антидребезг, а не расписание: включать его не нужно.
    assert "OnActiveSec=6s" in text
    assert "Unit=zapret2-rebind.service" in text


def test_uninstall_removes_rebind_units():
    text = UNINSTALL.read_text(encoding="utf-8")
    for unit in ("zapret2-rebind.service", "zapret2-rebind.timer"):
        assert f"/etc/systemd/system/{unit}" in text, f"{unit} не удаляется при uninstall"
        assert f" {unit} " in text, f"{unit} не гасится при uninstall"


# --------------------------------------------------------------------------- #
# Физический WAN: список устройств совпадает с omavpn-net-rebuild
# --------------------------------------------------------------------------- #


def _physical(sysfs: Path, dev: str) -> bool:
    code = f'. "{WAN_SH}"; ZAPRET2_SYSFS="{sysfs}"; zapret2_physical "{dev}"'
    return subprocess.run([BASH, "-c", code], capture_output=True).returncode == 0


def test_physical_accepts_adapter_bridge_bond_and_vlan(tmp_path):
    sysfs = tmp_path / "net"
    (sysfs / "wlan0" / "device").mkdir(parents=True)
    (sysfs / "enp1s0" / "device").mkdir(parents=True)
    (sysfs / "br0" / "bridge").mkdir(parents=True)
    (sysfs / "bond0" / "bonding").mkdir(parents=True)
    (sysfs / "vlan100").mkdir(parents=True)
    (sysfs / "vlan100" / "lower_eth0").mkdir(parents=True)
    for dev in ("wlan0", "enp1s0", "br0", "bond0", "vlan100"):
        assert _physical(sysfs, dev), f"{dev} — настоящий выход в сеть"


def test_physical_rejects_tunnels_and_containers(tmp_path):
    sysfs = tmp_path / "net"
    # Даже если у «виртуального» устройства нашёлся device, это не WAN.
    for dev in ("omavpn0", "lo", "docker0", "veth12ab", "wg0", "tailscale0", "tun0"):
        (sysfs / dev / "device").mkdir(parents=True)
        assert not _physical(sysfs, dev), f"{dev} не должен считаться WAN"
    # Мусор вместо имени не должен превращаться в путь.
    assert not _physical(sysfs, "../etc")


def test_wan_picks_lowest_metric_even_if_listed_second(tmp_path):
    """Два линка подняты: `ip route show` может перечислить не тот, через
    который ядро реально отправляет трафик. WAN — маршрут с меньшей метрикой."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _stub(bindir, "ip", """
case "$*" in
  "-4 route show table all")
    echo 'default via 192.0.2.1 dev eth0 proto dhcp src 192.0.2.20 metric 20100'
    echo 'default via 192.0.2.1 dev wlan0 proto dhcp src 192.0.2.10 metric 600'
    ;;
  "-4 -o addr show dev eth0 scope global up") echo "2: eth0 inet 192.0.2.20/24 scope global" ;;
  "-4 -o addr show dev wlan0 scope global up") echo "3: wlan0 inet 192.0.2.10/24 scope global" ;;
  "rule show") echo "32766:	from all lookup main" ;;
  *) exit 1 ;;
esac
""")
    sysfs = tmp_path / "net"
    for dev in ("eth0", "wlan0"):
        (sysfs / dev / "device").mkdir(parents=True)
    done = subprocess.run(
        [BASH, "-c",
         f'. "{WAN_SH}"; ZAPRET2_SYSFS="{sysfs}"; PATH="{bindir}:$PATH"; '
         'zapret2_wan && printf "%s" "$WAN"'],
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == "wlan0", done.stdout
