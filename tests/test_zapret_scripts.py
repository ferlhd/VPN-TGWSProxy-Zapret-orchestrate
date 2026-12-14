"""Скрипты zapret: синтаксис bash, версионный слой zapret1/zapret2 и чистые
части автоподбора стратегии zapret2 (разбор blockcheck2, сегменты NFQWS2_OPT,
слияние с дефолтным конфигом, ключ сети)."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ZDIR = Path(__file__).resolve().parents[1] / "zapret"
BASH = shutil.which("bash")
STRATEGY = ZDIR / "zapret2-strategy.sh"

pytestmark = pytest.mark.skipif(BASH is None, reason="bash недоступен")


def _scripts() -> list[Path]:
    items = [p for p in ZDIR.glob("*.sh")]
    autotune = ZDIR / "zapret-autotune"
    if autotune.is_file():
        items.append(autotune)
    return sorted(items)


@pytest.mark.parametrize("script", _scripts(), ids=lambda p: p.name)
def test_bash_syntax(script: Path):
    done = subprocess.run([BASH, "-n", str(script)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def _source_env(version: str) -> str:
    code = (
        'set -euo pipefail; '
        f'ZAPRET_FORCE_VERSION={version}; '
        f'. "{ZDIR / "zapret-env.sh"}"; '
        'printf "%s|%s|%s|%s|%s" '
        '"$ZAPRET_VERSION" "$ZAPRET_DIR" "$ZAPRET_SERVICE" '
        '"$ZAPRET_OPT_VAR" "$NFQWS_BIN"'
    )
    done = subprocess.run([BASH, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_env_picks_zapret2():
    ver, zdir, service, opt_var, binary = _source_env("2").split("|")
    assert ver == "2"
    assert zdir == "/opt/zapret2"
    assert service == "zapret2.service"
    assert opt_var == "NFQWS2_OPT"
    assert binary == "nfqws2"


def test_env_picks_zapret1():
    ver, zdir, service, opt_var, binary = _source_env("1").split("|")
    assert ver == "1"
    assert zdir == "/opt/zapret"
    assert service == "zapret.service"
    assert opt_var == "NFQWS_OPT"
    assert binary == "nfqws"


# --- zapret2-strategy: разбор лога blockcheck2 ------------------------------

BC_LOG = """\
!!!!! https_tls12: working strategy found for ipv4 youtube.com : nfqws2 --filter-tcp=443 --filter-l7=tls --payload=tls_client_hello --lua-desync=fake:blob=fake_default_tls:tcp_md5 --lua-desync=multidisorder:pos=1,midsld !!!!!
!!!!! https_tls12: working strategy found for ipv4 googlevideo.com : nfqws2 --filter-tcp=443 --filter-l7=tls --payload=tls_client_hello --lua-desync=fake:blob=fake_default_tls:tcp_md5 --lua-desync=multidisorder:pos=1,midsld !!!!!
!!!!! http: working strategy found for ipv4 youtube.com : nfqws2 --filter-tcp=80 --filter-l7=http --payload=http_req --lua-desync=fake:blob=fake_default_http:tcp_md5 !!!!!

* SUMMARY

* COVERAGE
2/2 : --filter-tcp=443 --filter-l7=tls --payload=tls_client_hello --lua-desync=fake:blob=fake_default_tls:tcp_md5 --lua-desync=multidisorder:pos=1,midsld
1/2 : --filter-tcp=80 --filter-l7=http --payload=http_req --lua-desync=fake:blob=fake_default_http:tcp_md5
"""

DEFAULT_OPT = """\
NFQWS2_OPT="
--filter-tcp=80 --filter-l7=http <HOSTLIST> --payload=http_req --lua-desync=fake:blob=fake_default_http:tcp_md5 --lua-desync=multisplit:pos=method+2 --new
--filter-tcp=443 --filter-l7=tls <HOSTLIST> --payload=tls_client_hello --lua-desync=fake:blob=fake_default_tls:tcp_md5:tcp_seq=-10000 --lua-desync=multidisorder:pos=1,midsld --new
--filter-udp=443 --filter-l7=quic <HOSTLIST_NOAUTO> --payload=quic_initial --lua-desync=fake:blob=fake_default_quic:repeats=6
"
"""


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    merged = os.environ.copy()
    merged.update(env or {})
    return subprocess.run([BASH, str(STRATEGY), *args], capture_output=True,
                          text=True, env=merged)


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_parse_takes_best_coverage(tmp_path: Path):
    log = _write(tmp_path, "bc.log", BC_LOG)
    done = _run("parse", str(log))
    assert done.returncode == 0, done.stderr
    args = done.stdout.strip()
    assert "--filter-tcp=443" in args
    assert "--lua-desync=multidisorder:pos=1,midsld" in args
    assert "--filter-tcp=80" not in args  # стратегия для http не должна победить


def test_parse_without_coverage_uses_found_lines(tmp_path: Path):
    log = _write(tmp_path, "bc.log", "\n".join(BC_LOG.splitlines()[:3]) + "\n")
    done = _run("parse", str(log))
    assert done.returncode == 0, done.stderr
    assert "--filter-tcp=443" in done.stdout


def test_parse_no_strategy(tmp_path: Path):
    log = _write(tmp_path, "bc.log", "https_tls12: nfqws2 strategy for ipv4 a.com not found\n")
    done = _run("parse", str(log))
    assert done.returncode == 1
    assert done.stdout.strip() == ""


def test_segment_inserts_hostlist_marker():
    tls = _run("segment", "--filter-tcp=443", "--filter-l7=tls",
               "--payload=tls_client_hello", "--lua-desync=x")
    assert tls.returncode == 0, tls.stderr
    tokens = tls.stdout.split()
    assert tokens[:4] == ["--filter-tcp=443", "--filter-l7=tls", "<HOSTLIST>", "--payload=tls_client_hello"]
    quic = _run("segment", "--filter-udp=443", "--filter-l7=quic", "--payload=quic_initial")
    assert "<HOSTLIST_NOAUTO>" in quic.stdout.split()


def test_segment_does_not_duplicate_markers():
    done = _run("segment", "--filter-tcp=443", "--hostlist=/tmp/x", "<HOSTLIST>",
                "--payload=tls_client_hello")
    assert done.returncode == 0, done.stderr
    out = done.stdout
    assert out.count("<HOSTLIST>") == 1
    assert "--hostlist=/tmp/x" not in out


def test_classify_segments():
    assert _run("classify", "--filter-tcp=80 --payload=http_req").stdout.strip() == "http"
    assert _run("classify", "--filter-tcp=443 --filter-l7=tls").stdout.strip() == "tls"
    assert _run("classify", "--filter-udp=443 --filter-l7=quic").stdout.strip() == "quic"


def test_merge_replaces_only_same_protocol(tmp_path: Path):
    cfg = _write(tmp_path, "config", DEFAULT_OPT)
    tls_args = ["--filter-tcp=443", "--filter-l7=tls", "--payload=tls_client_hello",
                "--lua-desync=NEW"]
    # Конфиг ниже — NFQWS2_OPT, поэтому merge обязан читать переменную v2.
    done = _run("merge", str(cfg), *tls_args, env={"ZAPRET_FORCE_VERSION": "2"})
    assert done.returncode == 0, done.stderr
    body = done.stdout
    assert "--lua-desync=NEW" in body
    assert "--lua-desync=multisplit:pos=method+2" in body      # http не тронут
    assert "quic_initial" in body                               # quic не тронут
    assert body.count("<HOSTLIST>") == 2
    assert body.count("<HOSTLIST_NOAUTO>") == 1


def test_merge_keeps_tls_default_for_http_strategy(tmp_path: Path):
    cfg = _write(tmp_path, "config", DEFAULT_OPT)
    done = _run("merge", str(cfg), "--filter-tcp=80", "--filter-l7=http",
                "--payload=http_req", "--lua-desync=NEWHTTP",
                env={"ZAPRET_FORCE_VERSION": "2"})
    assert done.returncode == 0, done.stderr
    assert "--lua-desync=NEWHTTP" in done.stdout
    assert "tcp_seq=-10000" in done.stdout


# --- zapret2-strategy: ключ сети -------------------------------------------

def _fake_tools(tmp_path: Path, dev: str, ssid: str, mac: str, *,
                family: int = 4, physical: bool = True, default: bool = True) -> dict:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gateway, address = ("192.0.2.1", "192.0.2.2/24") if family == 4 else (
        "fe80::1", "2001:db8::2/64")
    route = f"default via {gateway} dev {dev} proto static" if default else ""
    (bindir / "ip").write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'  "-{family} -o route show default"|"-{family} route show table all") echo "{route}";;\n'
        '  "rule show") echo "32766:	from all lookup main";;\n'
        f'  "-{family} -o addr show dev {dev} scope global up") echo "2: {dev} {address} scope global";;\n'
        f'  "-{family} neigh show {gateway} dev {dev}") echo "{gateway} dev {dev} lladdr {mac} REACHABLE";;\n'
        "  *) exit 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    (bindir / "iwgetid").write_text(
        f"#!/bin/sh\n[ -n '{ssid}' ] && echo '{ssid}'\nexit 0\n", encoding="utf-8"
    )
    (bindir / "nmcli").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    for name in ("ip", "iwgetid", "nmcli"):
        (bindir / name).chmod(0o755)
    bash_env = tmp_path / "bash-env"
    bash_env.write_text(
        'function [ {\n'
        '  if [[ "$1" == -e && "$2" == /sys/class/net/*/device ]]; then\n'
        f'    [[ "$2" == "/sys/class/net/{dev if physical else ""}/device" ]]\n'
        '  else\n'
        '    builtin [ "$@"\n'
        '  fi\n'
        '}\n',
        encoding="utf-8",
    )
    return {"PATH": f"{bindir}:{os.environ['PATH']}", "BASH_ENV": str(bash_env)}


def test_netkey_is_stable_and_uses_ssid(tmp_path: Path):
    env = _fake_tools(tmp_path, "wlp2s0", "HomeNet", "aa:bb:cc:dd:ee:ff")
    first = _run("netkey", env=env)
    second = _run("netkey", env=env)
    assert first.returncode == 0, first.stderr
    assert first.stdout.strip() == second.stdout.strip() == "wifi-HomeNet"


def test_netkey_falls_back_to_iface_and_mac(tmp_path: Path):
    env = _fake_tools(tmp_path, "eth0", "", "11:22:33:44:55:66")
    done = _run("netkey", env=env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "net-eth0-11_22_33_44_55_66"


@pytest.mark.parametrize("dev,physical,default", [("eth0", True, False), ("tun0", False, True)])
def test_netkey_requires_physical_default(tmp_path, dev, physical, default):
    env = _fake_tools(tmp_path, dev, "", "", physical=physical, default=default)
    done = _run("netkey", env=env)
    assert done.returncode != 0 and not done.stdout, "no physical default must mean no cache key"


def test_netkey_accepts_ipv6_only_default(tmp_path):
    env = _fake_tools(tmp_path, "eth0", "", "11:22:33:44:55:66", family=6)
    done = _run("netkey", env=env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "net-eth0-11_22_33_44_55_66"


def _stub(bindir, name, script):
    executable = bindir / name
    executable.write_text("#!/bin/sh\n" + script + "\n")
    executable.chmod(0o755)


@pytest.mark.parametrize("wan_disappears,starts", [(False, 2), (True, 1)])
def test_failed_candidate_restores_config_and_restarts_only_on_valid_wan(
        tmp_path, wan_disappears, starts):
    env = _fake_tools(tmp_path, "eth0", "", "11:22:33:44:55:66")
    bindir = tmp_path / "bin"
    cfg = tmp_path / "config"
    original = (
        '# Managed by omavpn zapret2\nIFACE_WAN="eth0"\nIFACE_WAN6="eth0"\n'
        'MODE_FILTER=hostlist\n'
        'DISABLE_IPV4=0\nDISABLE_IPV6=1\nINIT_APPLY_FW=1\nNFQWS2_ENABLE=1\n'
        + DEFAULT_OPT
    )
    cfg.write_text(original)
    if wan_disappears:
        ip = bindir / "ip"
        ip.write_text(ip.read_text().replace("#!/bin/sh\n", '#!/bin/sh\n[ ! -f "$WAN_LOST" ] || exit 1\n'))
    _stub(bindir, "id", "echo 0")
    _stub(bindir, "sleep", "exit 0")
    _stub(bindir, "pgrep", "exit 0")
    _stub(bindir, "nft", "echo 'queue to 300'")
    _stub(bindir, "systemctl", """
case "$1" in
  is-active) test -f "$ACTIVE" ;;
  stop) echo stop >> "$CALLS"; rm -f -- "$ACTIVE" ;;
  start) echo start >> "$CALLS"; touch "$ACTIVE" ;;
  *) exit 99 ;;
esac
""")
    _stub(bindir, "curl", 'touch "$WAN_LOST"; echo 503')
    _stub(bindir, "yt-dlp", "exit 1")
    _stub(tmp_path, "blockcheck2.sh", """
echo '* COVERAGE'
echo '2/2 : --filter-tcp=443 --filter-l7=tls --payload=tls_client_hello --lua-desync=fake:blob=fake_default_tls:tcp_md5'
""")
    active = tmp_path / "active"
    active.touch()
    calls = tmp_path / "calls"
    env.update(ZAPRET_FORCE_VERSION="2", ZAPRET_DIR_OVERRIDE=str(tmp_path),
               LOG=str(tmp_path / "log"), LOCK=str(tmp_path / "lock"),
               STATE_DIR=str(tmp_path / "state"), ACTIVE=str(active),
               CALLS=str(calls), WAN_LOST=str(tmp_path / "wan-lost"), WAN_IFACE="")
    done = _run("rescan", env=env)
    assert done.returncode == 3, done.stdout + done.stderr
    assert cfg.read_text() == original, "failed candidate must not remain in config"
    assert calls.read_text().splitlines().count("start") == starts
    assert active.exists() is not wan_disappears


def _strategy_env(tmp_path: Path, *, active: bool) -> tuple[dict, Path, str]:
    """Мини-стенд для `run`: физический eth0, конфиг под управлением omavpn."""
    env = _fake_tools(tmp_path, "eth0", "", "11:22:33:44:55:66")
    bindir = tmp_path / "bin"
    cfg = tmp_path / "config"
    cfg.write_text(
        '# Managed by omavpn zapret2\nIFACE_WAN="eth0"\nIFACE_WAN6="eth0"\n'
        'MODE_FILTER=hostlist\n'
        'DISABLE_IPV4=0\nDISABLE_IPV6=1\nINIT_APPLY_FW=1\nNFQWS2_ENABLE=1\n'
        + DEFAULT_OPT
    )
    _stub(bindir, "id", "echo 0")
    _stub(bindir, "sleep", "exit 0")
    _stub(bindir, "pgrep", "exit 0")
    _stub(bindir, "nft", "echo 'queue to 300'")
    _stub(bindir, "systemctl", """
case "$1" in
  is-active) test -f "$ACTIVE" ;;
  stop) echo stop >> "$CALLS"; rm -f -- "$ACTIVE" ;;
  start) echo start >> "$CALLS"; touch "$ACTIVE" ;;
  *) exit 99 ;;
esac
""")
    _stub(bindir, "curl", "echo 503")
    _stub(bindir, "yt-dlp", "exit 1")
    _stub(tmp_path, "blockcheck2.sh", "exit 0")
    active_path = tmp_path / "active"
    if active:
        active_path.touch()
    calls = tmp_path / "calls"
    env.update(ZAPRET_FORCE_VERSION="2", ZAPRET_DIR_OVERRIDE=str(tmp_path),
               LOG=str(tmp_path / "log"), LOCK=str(tmp_path / "lock"),
               STATE_DIR=str(tmp_path / "state"), ACTIVE=str(active_path),
               CALLS=str(calls), WAN_IFACE="")
    key = _run("netkey", env=env).stdout.strip()
    assert key, "не удалось определить ключ сети"
    return env, cfg, key


def _seed_no_strategy(tmp_path: Path, key: str, updated: int) -> None:
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    (state / f"{key}.conf").write_text(
        "status=no-strategy\n"
        f"updated={updated}\n"
        "wan=eth0\n"
        "strategy=\n",
        encoding="utf-8",
    )


def test_no_strategy_cache_from_previous_boot_is_rechecked(tmp_path: Path):
    """Кэш «нет стратегии» из прошлой загрузки не запирает обход на 6 часов."""
    env, _cfg, key = _strategy_env(tmp_path, active=False)
    _seed_no_strategy(tmp_path, key, updated=1000)
    env["ZAPRET2_BOOT_TIME"] = "5000"

    done = _run("run", env=env)
    log = (tmp_path / "log").read_text(encoding="utf-8")

    assert "записан до текущей загрузки -> переподбор" in log, log
    assert "перебор: BATCH=1" in log, log
    # Без найденной стратегии scan_and_apply честно возвращает 3.
    assert done.returncode == 3, done.stdout + done.stderr


def test_no_strategy_cache_is_rechecked_when_service_is_active(tmp_path: Path):
    """Служба работает, а кэш говорит «нет стратегии» — противоречие, перебор."""
    env, _cfg, key = _strategy_env(tmp_path, active=True)
    now = 2000
    _seed_no_strategy(tmp_path, key, updated=now)
    env["ZAPRET2_BOOT_TIME"] = str(now - 1000)
    # scope уже верный: службу не трогаем до перебора, active_before = 1.
    done = _run("run", env=env)
    log = (tmp_path / "log").read_text(encoding="utf-8")

    assert "служба активна, но в кэше «нет стратегии» -> переподбор" in log, log
    assert done.returncode == 3, done.stdout + done.stderr


def test_changed_wan_does_not_leave_service_down(tmp_path: Path):
    """WAN сменился посреди перебора: конфиг возвращается, привязка переезжает
    на новый интерфейс, служба поднимается — иначе health увидит сбой до
    следующего таймера."""
    env = _fake_tools(tmp_path, "eth0", "", "11:22:33:44:55:66")
    bindir = tmp_path / "bin"
    cfg = tmp_path / "config"
    cfg.write_text(
        '# Managed by omavpn zapret2\nIFACE_WAN="eth0"\nIFACE_WAN6="eth0"\n'
        'MODE_FILTER=hostlist\n'
        'DISABLE_IPV4=0\nDISABLE_IPV6=1\nINIT_APPLY_FW=1\nNFQWS2_ENABLE=1\n'
        + DEFAULT_OPT
    )
    switched = tmp_path / "wan-switched"
    # ip до перебора отвечает eth0, после — wlan0; оба физические.
    (bindir / "ip").write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  "-4 -o route show default"|"-4 route show table all")\n'
        f'    if [ -f "{switched}" ]; then echo "default via 192.0.2.1 dev wlan0 proto static";\n'
        '    else echo "default via 192.0.2.1 dev eth0 proto static"; fi ;;\n'
        '  "rule show") echo "32766:	from all lookup main" ;;\n'
        '  "-4 -o addr show dev eth0 scope global up") echo "2: eth0 192.0.2.2/24 scope global" ;;\n'
        '  "-4 -o addr show dev wlan0 scope global up") echo "3: wlan0 192.0.2.3/24 scope global" ;;\n'
        '  "-4 neigh show 192.0.2.1 dev eth0") echo "192.0.2.1 dev eth0 lladdr 11:22:33:44:55:66 REACHABLE" ;;\n'
        '  "-4 neigh show 192.0.2.1 dev wlan0") echo "192.0.2.1 dev wlan0 lladdr 11:22:33:44:55:66 REACHABLE" ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    (bindir / "ip").chmod(0o755)
    # Оба интерфейса считаются физическими (подмена `[ -e /sys/class/net/... ]`).
    bash_env = tmp_path / "bash-env"
    bash_env.write_text(
        "function [ {\n"
        '  if [[ "$1" == -e && "$2" == /sys/class/net/*/device ]]; then\n'
        '    [[ "$2" == "/sys/class/net/eth0/device" || "$2" == "/sys/class/net/wlan0/device" ]]\n'
        "  else\n"
        '    builtin [ "$@"\n'
        "  fi\n"
        "}\n",
        encoding="utf-8",
    )
    env["BASH_ENV"] = str(bash_env)
    _stub(bindir, "id", "echo 0")
    _stub(bindir, "sleep", "exit 0")
    _stub(bindir, "pgrep", "exit 0")
    _stub(bindir, "nft", "echo 'queue to 300'")
    _stub(bindir, "systemctl", """
case "$1" in
  is-active) test -f "$ACTIVE" ;;
  stop) echo stop >> "$CALLS"; rm -f -- "$ACTIVE" ;;
  start) echo start >> "$CALLS"; touch "$ACTIVE" ;;
  *) exit 99 ;;
esac
""")
    _stub(bindir, "curl", f'touch "{switched}"; echo 503')
    _stub(bindir, "yt-dlp", "exit 1")
    _stub(tmp_path, "blockcheck2.sh", """
echo '* COVERAGE'
echo '2/2 : --filter-tcp=443 --filter-l7=tls --payload=tls_client_hello --lua-desync=fake:blob=fake_default_tls:tcp_md5'
""")
    active = tmp_path / "active"
    active.touch()
    calls = tmp_path / "calls"
    env.update(ZAPRET_FORCE_VERSION="2", ZAPRET_DIR_OVERRIDE=str(tmp_path),
               LOG=str(tmp_path / "log"), LOCK=str(tmp_path / "lock"),
               STATE_DIR=str(tmp_path / "state"), ACTIVE=str(active),
               CALLS=str(calls), WAN_IFACE="")
    done = _run("rescan", env=env)
    assert done.returncode == 3, done.stdout + done.stderr
    text = cfg.read_text()
    assert 'IFACE_WAN="wlan0"' in text, text
    assert 'IFACE_WAN="eth0"' not in text, "осталась привязка к старому WAN"
    assert "--lua-desync=" in text, "восстановленный конфиг потерял стратегию"
    assert active.exists(), "служба осталась выключенной после смены WAN"
    assert "перевожу привязку" in done.stdout


def test_setup_does_not_restart_unadopted_config(tmp_path):
    env = _fake_tools(tmp_path, "eth0", "", "")
    bindir = tmp_path / "bin"
    _stub(bindir, "id", "echo 0")
    _stub(bindir, "getent", 'printf "tester:x:1:1::%s:/bin/sh\\n" "$HOME"')
    calls = tmp_path / "calls"
    _stub(bindir, "systemctl", f'touch "{calls}"; exit 97')
    cfg = tmp_path / "config"
    cfg.write_text(DEFAULT_OPT)
    env.update(ZAPRET_FORCE_VERSION="2", ZAPRET_DIR_OVERRIDE=str(tmp_path))
    # Prevent any future ordering regression from opening the real lock file.
    script = STRATEGY.with_name("zapret-setup.sh")
    setup = tmp_path / script.name
    setup.write_text(script.read_text().replace(
        '/run/zapret2-strategy.lock', str(tmp_path / "lock")))
    for name in ("zapret-env.sh", "zapret2-wan.sh"):
        (tmp_path / name).write_bytes(script.with_name(name).read_bytes())
    done = subprocess.run([BASH, str(setup)], env={**os.environ, **env},
                          capture_output=True, text=True, timeout=10)
    assert done.returncode == 1 and "--adopt-zapret2" in done.stderr
    assert not calls.exists(), "unadopted config must not trigger service operations"
    assert cfg.read_text() == DEFAULT_OPT


# --- check-wan: восстановление после обновления пакета ---------------------

MANAGED_MARKER = "# Managed by omavpn zapret2\n"


def _check_wan_env(tmp_path: Path, *, marker: bool) -> tuple[dict, Path, Path]:
    """Фейковые ip/iwgetid/nmcli, конфиг zapret2 без метки и marker-файл."""
    env = _fake_tools(tmp_path, "eth0", "", "11:22:33:44:55:66")
    cfg = _write(tmp_path, "config", DEFAULT_OPT)
    state = tmp_path / "state"
    state.mkdir()
    if marker:
        (state / "zapret2.managed").write_text(f"config={cfg}\n", encoding="utf-8")
    env.update(ZAPRET_FORCE_VERSION="2", ZAPRET_DIR_OVERRIDE=str(tmp_path),
               ZAPRET2_STATE_DIR=str(state))
    return env, cfg, state


def test_check_wan_restores_binding_after_package_update(tmp_path: Path):
    """pacman -Syu перезаписал config без метки, marker-файл в /etc остался:
    служба не отказывает, а возвращает привязку WAN и метку."""
    env, cfg, _ = _check_wan_env(tmp_path, marker=True)
    done = _run("check-wan", env=env)
    assert done.returncode == 0, done.stderr
    text = cfg.read_text()
    assert 'IFACE_WAN="eth0"' in text
    assert 'IFACE_WAN6="eth0"' in text
    assert "DISABLE_IPV4=0" in text
    assert "DISABLE_IPV6=1" in text
    assert "INIT_APPLY_FW=1" in text
    assert "NFQWS2_ENABLE=1" in text
    assert "MODE_FILTER=hostlist" in text
    assert MANAGED_MARKER.strip() in text.splitlines()


def test_check_wan_records_marker_for_legacy_managed_config(tmp_path: Path):
    """zapret2 принят старым кодом: метка только в config, /etc/omavpn пуст.
    check-wan обязан не отказать и дозаписать marker-файл."""
    env = _fake_tools(tmp_path, "eth0", "", "11:22:33:44:55:66")
    cfg = _write(tmp_path, "config", MANAGED_MARKER + DEFAULT_OPT)
    state = tmp_path / "state"
    state.mkdir()
    env.update(ZAPRET_FORCE_VERSION="2", ZAPRET_DIR_OVERRIDE=str(tmp_path),
               ZAPRET2_STATE_DIR=str(state))
    done = _run("check-wan", env=env)
    assert done.returncode == 0, done.stderr
    marker = state / "zapret2.managed"
    assert marker.is_file(), "marker-файл должен появиться и пережить обновление пакета"
    assert marker.read_text().splitlines()[0] == f"config={cfg}"


def test_check_wan_refuses_without_marker_file(tmp_path: Path):
    env, cfg, _ = _check_wan_env(tmp_path, marker=False)
    # Случай именно «чужой конфиг»: метки нет ни в файле, ни в /etc.
    assert MANAGED_MARKER.strip() not in cfg.read_text().splitlines()
    done = _run("check-wan", env=env)
    assert done.returncode != 0
    assert cfg.read_text() == DEFAULT_OPT, "чужой конфиг не трогаем"


def test_check_wan_waits_for_late_default_route(tmp_path: Path):
    env, cfg, _ = _check_wan_env(tmp_path, marker=True)
    bindir = tmp_path / "bin"
    (bindir / "ip").rename(bindir / "ip-ready")
    _stub(bindir, "ip", 'dir=$(dirname "$0"); [ -f "$dir/ready" ] && exec "$dir/ip-ready" "$@"')
    _stub(bindir, "sleep", '[ "$1" = 1 ] && touch "$(dirname "$0")/ready"')
    env["ZAPRET2_WAN_WAIT_SECONDS"] = "20"

    done = _run("check-wan", env=env)

    assert done.returncode == 0, done.stderr
    assert (bindir / "ready").exists()
    assert 'IFACE_WAN="eth0"' in cfg.read_text(encoding="utf-8")


def test_check_wan_rejects_missing_route_without_changing_config(tmp_path: Path):
    env, cfg, _ = _check_wan_env(tmp_path, marker=True)
    _stub(tmp_path / "bin", "ip", "exit 0")
    env["ZAPRET2_WAN_WAIT_SECONDS"] = "0"

    done = _run("check-wan", env=env)

    assert done.returncode == 1
    assert "нет физического WAN" in done.stderr
    assert cfg.read_text(encoding="utf-8") == DEFAULT_OPT


# --- zapret2 hostlist: MODE_FILTER и управляемый список доменов ------------

WAN_SH = ZDIR / "zapret2-wan.sh"


def _wan_shell(code: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    """Выполнить код с подключённым zapret2-wan.sh и без /etc-каталога по умолчанию."""
    merged = {k: v for k, v in os.environ.items()
              if k not in ("ZAPRET2_HOSTS_FILE", "ZAPRET2_STATE_DIR")}
    merged.update(env)
    return subprocess.run([BASH, "-c", f'. "{WAN_SH}"\n{code}'], capture_output=True,
                          text=True, env=merged)


def _scope(mode: str, cfg: Path, tmp_path: Path) -> subprocess.CompletedProcess:
    return _wan_shell(
        f'WAN4=eth0 WAN6=eth0; zapret2_scope "{cfg}" {mode}',
        {"ZAPRET2_STATE_DIR": str(tmp_path / "state")},
    )


def test_scope_setup_uses_hostlist_and_check_requires_it(tmp_path: Path):
    """none десинкал весь WAN-трафик и ломал Steam; политика — hostlist, и
    check обязан считать none чужим, иначе миграции не случится."""
    cfg = _write(tmp_path, "config", "MODE_FILTER=none\n")
    assert _scope("check", cfg, tmp_path).returncode != 0
    setup = _scope("setup", cfg, tmp_path)
    assert setup.returncode == 0, setup.stderr
    assert "MODE_FILTER=hostlist" in cfg.read_text().splitlines()
    assert _scope("check", cfg, tmp_path).returncode == 0


def test_hosts_write_block_is_idempotent_and_keeps_user_lines(tmp_path: Path):
    hosts = tmp_path / "ipset" / "zapret-hosts-user.txt"
    hosts.parent.mkdir()
    hosts.write_text("example.org\n# мой комментарий\n", encoding="utf-8")
    # Режим задаём явно: часть тестов меняет umask процесса, и созданный
    # write_text файл иначе получает другие права — проверка ниже становится
    # зависимой от порядка тестов.
    hosts.chmod(0o644)
    env = {"ZAPRET2_HOSTS_FILE": str(hosts)}
    first = _wan_shell("zapret2_hosts_write", env)
    assert first.returncode == 0, first.stderr
    text = hosts.read_text(encoding="utf-8")
    lines = text.splitlines()
    for domain in ("youtube.com", "googlevideo.com", "discord.com", "discord.gg"):
        assert lines.count(domain) == 1, f"{domain} должен быть ровно один раз"
    assert lines.count("# BEGIN omavpn hostlist") == 1
    assert "example.org" in lines and "# мой комментарий" in lines
    assert stat.S_IMODE(hosts.stat().st_mode) == 0o644
    assert _wan_shell("zapret2_hosts_write", env).returncode == 0
    assert hosts.read_text(encoding="utf-8") == text, "повторный вызов не должен менять файл"


def test_hosts_write_keeps_existing_mode(tmp_path: Path):
    hosts = _write(tmp_path, "zapret-hosts-user.txt", "example.org\n")
    hosts.chmod(0o600)
    done = _wan_shell("zapret2_hosts_write", {"ZAPRET2_HOSTS_FILE": str(hosts)})
    assert done.returncode == 0, done.stderr
    assert stat.S_IMODE(hosts.stat().st_mode) == 0o600


def test_hosts_write_failure_is_reported_but_not_fatal(tmp_path: Path):
    target = tmp_path / "blocked" / "zapret-hosts-user.txt"
    (tmp_path / "blocked").write_text("не каталог\n", encoding="utf-8")
    done = _wan_shell("zapret2_hosts_write", {"ZAPRET2_HOSTS_FILE": str(target)})
    assert done.returncode == 1
    assert "не удалось записать" in done.stderr


def test_check_wan_restores_hostlist_after_package_rewrite(tmp_path: Path):
    env, _, _ = _check_wan_env(tmp_path, marker=True)
    hosts = tmp_path / "ipset" / "zapret-hosts-user.txt"
    hosts.parent.mkdir()
    hosts.write_text("example.org\n", encoding="utf-8")  # так выглядит файл после пакета
    env["ZAPRET2_HOSTS_FILE"] = str(hosts)
    done = _run("check-wan", env=env)
    assert done.returncode == 0, done.stderr
    lines = hosts.read_text(encoding="utf-8").splitlines()
    assert "youtube.com" in lines and "discord.com" in lines and "example.org" in lines


def test_run_restores_hostlist_before_using_cache(tmp_path: Path):
    """ExecStartPre покрывает старт службы, run() — ручной/таймерный запуск."""
    env = _fake_tools(tmp_path, "eth0", "", "11:22:33:44:55:66")
    bindir = tmp_path / "bin"
    state = tmp_path / "state"
    state.mkdir()
    key = "net-eth0-11_22_33_44_55_66"
    (state / f"{key}.conf").write_text(
        "status=ok\nupdated=9999999999\nwan=eth0\nstrategy=\n", encoding="utf-8")
    (state / f"{key}.opt").write_text(DEFAULT_OPT.split('"')[1].strip(), encoding="utf-8")
    _write(tmp_path, "config", MANAGED_MARKER +
           'IFACE_WAN="eth0"\nIFACE_WAN6="eth0"\nMODE_FILTER=hostlist\n'
           'DISABLE_IPV4=0\nDISABLE_IPV6=1\nINIT_APPLY_FW=1\nNFQWS2_ENABLE=1\n' + DEFAULT_OPT)
    hosts = tmp_path / "ipset" / "zapret-hosts-user.txt"
    hosts.parent.mkdir()
    hosts.write_text("example.org\n", encoding="utf-8")
    _stub(bindir, "id", "echo 0")
    _stub(bindir, "systemctl", "exit 0")
    _stub(bindir, "curl", """
case "$*" in
  *youtube.com*) echo 200 ;;
  *generate_204*) echo 204 ;;
  *) echo 300000 ;;
esac
""")
    _stub(bindir, "yt-dlp", "echo https://video.example/x")
    _stub(tmp_path, "blockcheck2.sh", "exit 0")
    env.update(ZAPRET_FORCE_VERSION="2", ZAPRET_DIR_OVERRIDE=str(tmp_path),
               ZAPRET2_STATE_DIR=str(state), ZAPRET2_HOSTS_FILE=str(hosts),
               STATE_DIR=str(state), LOG=str(tmp_path / "log"), LOCK=str(tmp_path / "lock"))
    done = _run("run", env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = hosts.read_text(encoding="utf-8").splitlines()
    assert "youtube.com" in lines and "discord.com" in lines and "example.org" in lines
    assert "кэш работает" in done.stdout


# --- ручное выключение обхода не отменяется таймером/перебором -------------
#
# begin_change снимает PENDING_ACTIVE до остановки службы; и run() (ветка
# применения WAN), и scan_and_apply возвращают сервис только при
# PENDING_ACTIVE=1. systemctl здесь — стаб, который пишет вызовы в файл.

_WAN_CFG = (
    MANAGED_MARKER +
    'IFACE_WAN="eth0"\nIFACE_WAN6="eth0"\nMODE_FILTER=hostlist\n'
    'DISABLE_IPV4=0\nDISABLE_IPV6=1\nINIT_APPLY_FW=1\nNFQWS2_ENABLE=1\n'
    + DEFAULT_OPT
)
# Привязка к чужому интерфейсу: zapret2_scope check падает, update её лечит.
_STALE_WAN_CFG = (
    MANAGED_MARKER +
    'IFACE_WAN="wrong0"\nIFACE_WAN6=""\nMODE_FILTER=hostlist\n'
    'DISABLE_IPV4=0\nDISABLE_IPV6=1\nINIT_APPLY_FW=1\nNFQWS2_ENABLE=1\n'
    + DEFAULT_OPT
)
_KEY = "net-eth0-11_22_33_44_55_66"


def _strategy_world(tmp_path: Path, *, active: bool, scope_ok: bool):
    """Песочница для run(): фейковые ip/systemctl/blockcheck, без живых служб."""
    env = _fake_tools(tmp_path, "eth0", "", "11:22:33:44:55:66")
    bindir = tmp_path / "bin"
    cfg = _write(tmp_path, "config", _WAN_CFG if scope_ok else _STALE_WAN_CFG)
    hosts = tmp_path / "ipset" / "zapret-hosts-user.txt"
    hosts.parent.mkdir()
    hosts.write_text("example.org\n", encoding="utf-8")
    active_file = tmp_path / "active"
    if active:
        active_file.touch()
    calls = tmp_path / "calls"
    calls.touch()
    _stub(bindir, "id", "echo 0")
    _stub(bindir, "sleep", "exit 0")
    _stub(bindir, "pgrep", "exit 0")
    _stub(bindir, "nft", "echo 'queue to 300'")
    _stub(bindir, "systemctl", """
case "$1" in
  is-active) test -f "$ACTIVE" ;;
  stop) echo stop >> "$CALLS"; rm -f -- "$ACTIVE" ;;
  start) echo start >> "$CALLS"; touch "$ACTIVE" ;;
  *) exit 99 ;;
esac
""")
    # Прямые проверки не проходят: результат перебора в кэш идёт как no-strategy,
    # но сам факт запуска службы виден по $CALLS.
    _stub(bindir, "curl", "echo 503")
    _stub(bindir, "yt-dlp", "exit 1")
    _stub(tmp_path, "blockcheck2.sh", """
echo '* COVERAGE'
echo '2/2 : --filter-tcp=443 --filter-l7=tls --payload=tls_client_hello --lua-desync=fake:blob=fake_default_tls:tcp_md5'
""")
    state = tmp_path / "state"
    state.mkdir()
    env.update(ZAPRET_FORCE_VERSION="2", ZAPRET_DIR_OVERRIDE=str(tmp_path),
               ZAPRET2_STATE_DIR=str(tmp_path / "etc"),
               ZAPRET2_HOSTS_FILE=str(hosts), STATE_DIR=str(state),
               LOG=str(tmp_path / "log"), LOCK=str(tmp_path / "lock"),
               ACTIVE=str(active_file), CALLS=str(calls))
    return env, cfg, calls, state


def _starts(calls: Path) -> list[str]:
    return [line for line in calls.read_text().splitlines() if line == "start"]


def test_run_does_not_start_service_disabled_by_hand(tmp_path: Path):
    """scope чинится, но выключенный вручную сервис не поднимается ни в run(), ни в переборе."""
    env, cfg, calls, state = _strategy_world(tmp_path, active=False, scope_ok=False)

    done = _run("rescan", env=env)

    assert done.returncode == 0, done.stdout + done.stderr
    assert "сервис был выключен до настройки WAN" in done.stdout
    assert "сервис был выключен до перебора" in done.stdout
    assert _starts(calls) == [], "выключенный вручную сервис запущен"
    assert 'IFACE_WAN="eth0"' in cfg.read_text(), "scope не обновлён"
    cached = (state / f"{_KEY}.conf").read_text()
    assert "status=ok" in cached, "стратегия не сохранена в кэш"
    assert "--lua-desync=" in cached


def test_run_keeps_service_active_after_scope_update(tmp_path: Path):
    """Работавший сервис возвращается: PENDING_ACTIVE=1 в run() и в переборе."""
    env, cfg, calls, _state = _strategy_world(tmp_path, active=True, scope_ok=False)

    done = _run("rescan", env=env)

    assert "сервис был выключен до настройки WAN" not in done.stdout
    # Запуски: ветка WAN в run(), затем перебор; третий — откат EXIT-трапом
    # (прямые пробы в песочнице не проходят), это штатное восстановление.
    assert len(_starts(calls)) >= 2, f"активный сервис не вернули: {_starts(calls)}"
    assert 'IFACE_WAN="eth0"' in cfg.read_text(), "scope не обновлён"


def test_run_with_correct_scope_leaves_disabled_service_off(tmp_path: Path):
    """scope уже верный, служба выключена: run() только логирует и не запускает."""
    env, cfg, calls, state = _strategy_world(tmp_path, active=False, scope_ok=True)

    done = _run("rescan", env=env)

    assert done.returncode == 0, done.stdout + done.stderr
    assert "сервис zapret выключен вручную — работаю без запуска" in done.stdout
    assert "сервис был выключен до перебора" in done.stdout
    assert _starts(calls) == []
    assert "status=ok" in (state / f"{_KEY}.conf").read_text()


def test_begin_change_reads_state_before_stop():
    """PENDING_ACTIVE снимается до остановки, иначе выключение не отличить от работы."""
    text = STRATEGY.read_text(encoding="utf-8")
    scan = text.split("scan_and_apply() {", 1)[1].split("\nrun() {", 1)[0]
    assert scan.index("begin_change") < scan.index('systemctl stop "$SERVICE"')
    begin = text.split("begin_change() {", 1)[1].split("\n}\n", 1)[0]
    assert '"$SERVICE"' in begin


# --- zapret-setup: собственный бэкап-каталог не остаётся -------------------

def test_setup_removes_own_backup_dir(tmp_path: Path):
    env = _fake_tools(tmp_path, "eth0", "", "")
    bindir = tmp_path / "bin"
    home = tmp_path / "home"
    sub = home / ".cache" / "omavpn" / "sub.json"
    sub.parent.mkdir(parents=True)
    sub.write_text('{"configs":[{"outbounds":[{"protocol":"vless",'
                   '"settings":{"vnext":[{"address":"203.0.113.7"}]}}]}]}\n',
                   encoding="utf-8")
    (tmp_path / "ipset").mkdir()
    _stub(bindir, "id", "echo 0")
    _stub(bindir, "getent", 'printf "tester:x:1:1::%s:/bin/sh\\n" "$HOME"')
    active = tmp_path / "active"
    calls = tmp_path / "calls"
    _stub(bindir, "systemctl", """
case "$1" in
  is-active) test -f "$ACTIVE" ;;
  restart) echo restart >> "$CALLS"; touch "$ACTIVE" ;;
  *) exit 99 ;;
esac
""")
    cfg = tmp_path / "config"
    cfg.write_text(MANAGED_MARKER)
    env.update(ZAPRET_FORCE_VERSION="2", ZAPRET_DIR_OVERRIDE=str(tmp_path),
               ZAPRET2_STATE_DIR=str(tmp_path / "state"),
               ZAPRET2_STRATEGY_INSTALL="0", HOME=str(home),
               ACTIVE=str(active), CALLS=str(calls))
    script = STRATEGY.with_name("zapret-setup.sh")
    setup = tmp_path / script.name
    setup.write_text(script.read_text().replace(
        '/run/zapret2-strategy.lock', str(tmp_path / "lock")))
    for name in ("zapret-env.sh", "zapret2-wan.sh"):
        (tmp_path / name).write_bytes(script.with_name(name).read_bytes())
    done = subprocess.run([BASH, str(setup)], env={**os.environ, **env},
                          capture_output=True, text=True, timeout=10)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Готово" in done.stdout
    leftovers = list(tmp_path.glob("config.omavpn-backup.*"))
    assert leftovers == [], f"бэкап-каталог остался: {leftovers}"



# --- zapret2-strategy-install: апгрейд со старых немаркированных файлов ----

STRATEGY_INSTALL = ZDIR / "zapret2-strategy-install.sh"


def _strategy_install_world(tmp_path: Path) -> dict:
    """Копия установщика с путями в tmp: /usr/local/bin, /etc и NM не трогаем."""
    src = tmp_path / "src"
    src.mkdir()
    for name in ("zapret-env.sh", "zapret2-wan.sh", "zapret2-strategy.sh"):
        (src / name).write_bytes((ZDIR / name).read_bytes())
    bindir = tmp_path / "bin"
    bindir.mkdir()
    usrbin = tmp_path / "usr-bin"
    units = tmp_path / "units"
    nm = tmp_path / "nm"
    state = tmp_path / "state"
    z2 = tmp_path / "zapret2"
    for path in (usrbin, units, nm, state, z2):
        path.mkdir()
    # Конфиг уже наш: установщик стратегии требует управляемый zapret2.
    (z2 / "config").write_text(MANAGED_MARKER + DEFAULT_OPT, encoding="utf-8")
    script = src / STRATEGY_INSTALL.name
    text = STRATEGY_INSTALL.read_text(encoding="utf-8")
    for old, new in (
        ("BIN=/usr/local/bin/zapret2-strategy", f"BIN={usrbin}/zapret2-strategy"),
        ("UNIT_DIR=/etc/systemd/system", f"UNIT_DIR={units}"),
        ("NM_DIR=/etc/NetworkManager/dispatcher.d", f"NM_DIR={nm}"),
        ("STATE_DIR=/var/lib/omavpn/zapret2-strategy", f"STATE_DIR={state}"),
    ):
        assert old in text, f"в установщике нет строки {old!r}"
        text = text.replace(old, new)
    script.write_text(text, encoding="utf-8")
    _stub(bindir, "id", "echo 0")
    # is-enabled/is-active отвечают «нет» (иначе скрипт увидит legacy-автотюн),
    # daemon-reload и enable — «да».
    _stub(bindir, "systemctl", """
case "$1" in
  enable|daemon-reload) exit 0 ;;
  *) exit 1 ;;
esac
""")
    env = {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "ZAPRET_FORCE_VERSION": "2",
        "ZAPRET_DIR_OVERRIDE": str(z2),
        "ZAPRET2_STATE_DIR": str(state),
    }
    return {"script": script, "bin": usrbin / "zapret2-strategy",
            "usrbin": usrbin, "units": units, "nm": nm, "env": env,
            "src": src}


def _run_strategy_install(world: dict, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([BASH, str(world["script"]), *args], capture_output=True,
                          text=True, env={**os.environ, **world["env"]},
                          timeout=30)


def _legacy_strategy_text() -> str:
    """Наш скрипт 4.0.0/4.0.1: тот же код, но без строки маркера."""
    text = (ZDIR / "zapret2-strategy.sh").read_text(encoding="utf-8")
    body = [line for line in text.splitlines() if line != MANAGED_MARKER.strip()]
    return "\n".join(body) + "\n"


def test_strategy_install_replaces_legacy_unmarked_files(tmp_path: Path):
    world = _strategy_install_world(tmp_path)
    legacy = _legacy_strategy_text()
    world["bin"].write_text(legacy, encoding="utf-8")
    world["bin"].chmod(0o755)
    (world["units"] / "zapret2-strategy.service").write_text(
        "[Unit]\nDescription=Pick a working zapret2 desync strategy for the current network\n",
        encoding="utf-8")
    (world["units"] / "zapret2-strategy.timer").write_text(
        "[Unit]\nDescription=Periodic zapret2 strategy auto-pick\n", encoding="utf-8")
    (world["nm"] / "90-zapret2-strategy").write_text(
        "#!/bin/sh\n# Подбор стратегии zapret2 при появлении/смене физической сети.\n",
        encoding="utf-8")
    done = _run_strategy_install(world)
    assert done.returncode == 0, done.stdout + done.stderr
    # $BIN заменён новым скриптом, прежний сохранён рядом с .bak.
    assert MANAGED_MARKER.strip() in world["bin"].read_text(encoding="utf-8").splitlines()
    backups = sorted(world["usrbin"].glob("zapret2-strategy.bak.*"))
    assert backups, "старый скрипт должен остаться как .bak-<ts>"
    assert MANAGED_MARKER.strip() not in backups[0].read_text(
        encoding="utf-8").splitlines()
    for path in (world["units"] / "zapret2-strategy.service",
                 world["units"] / "zapret2-strategy.timer",
                 world["nm"] / "90-zapret2-strategy"):
        assert MANAGED_MARKER.strip() in path.read_text(encoding="utf-8").splitlines()
        assert list(path.parent.glob(path.name + ".bak.*")), f"нет бэкапа: {path}"


def test_nm_hook_restarts_stale_scan_on_new_network(tmp_path: Path):
    """Смена физической сети должна перезапускать перебор: start для уже
    активного юнита — no-op, и новый WAN оставался бы без подбора до таймера."""
    world = _strategy_install_world(tmp_path)
    done = _run_strategy_install(world)
    assert done.returncode == 0, done.stdout + done.stderr
    hook = (world["nm"] / "90-zapret2-strategy").read_text(encoding="utf-8")
    assert "restart --no-block zapret2-strategy.service" in hook
    assert "start --no-block zapret2-strategy.service" in hook


def test_strategy_install_refuses_foreign_file(tmp_path: Path):
    world = _strategy_install_world(tmp_path)
    foreign = "#!/bin/sh\necho это не наш скрипт\n"
    world["bin"].write_text(foreign, encoding="utf-8")
    world["bin"].chmod(0o755)
    done = _run_strategy_install(world)
    assert done.returncode != 0
    assert "Не заменяю существующий неуправляемый файл" in done.stderr
    assert world["bin"].read_text(encoding="utf-8") == foreign
    assert not list(world["usrbin"].glob("zapret2-strategy.bak.*"))


def test_strategy_install_refuses_symlink_even_if_legacy(tmp_path: Path):
    world = _strategy_install_world(tmp_path)
    real = tmp_path / "elsewhere"
    real.write_text(_legacy_strategy_text(), encoding="utf-8")
    world["bin"].symlink_to(real)
    done = _run_strategy_install(world)
    assert done.returncode != 0
    assert "Не заменяю существующий неуправляемый файл" in done.stderr
    assert real.read_text(encoding="utf-8") == _legacy_strategy_text()


def _log_systemctl(world: dict, tmp_path: Path) -> Path:
    """systemctl-заглушка с журналом: видно, трогали ли таймер/службу."""
    bindir = Path(world["env"]["PATH"].split(os.pathsep)[0])
    log = tmp_path / "systemctl.log"
    stub = bindir / "systemctl"
    stub.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> \"{log}\"\n"
        "case \"$1\" in\n"
        "  enable|daemon-reload) exit 0 ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return log


def test_strategy_install_update_refreshes_files_without_timer(tmp_path: Path):
    """Повторное обновление по отпечатку: файлы обновлены, таймер не тронут."""
    world = _strategy_install_world(tmp_path)
    first = _run_strategy_install(world)
    assert first.returncode == 0, first.stdout + first.stderr
    src = world["src"] / "zapret2-strategy.sh"
    src.write_text(src.read_text(encoding="utf-8") + "\n# новая версия\n",
                   encoding="utf-8")
    log = _log_systemctl(world, tmp_path)

    done = _run_strategy_install(world, "--update")
    assert done.returncode == 0, done.stdout + done.stderr
    assert world["bin"].read_bytes() == src.read_bytes()
    record = Path(world["env"]["ZAPRET2_STATE_DIR"]) / "installed.sha256"
    assert record.is_file(), "отпечаток установленного скрипта нужен для --update"
    calls = log.read_text(encoding="utf-8").splitlines()
    assert "daemon-reload" in calls
    assert not any(call.startswith("enable") for call in calls), calls
    assert not any("start" in call for call in calls), calls


def _prepare_first_update(world: dict, installed: bytes) -> Path:
    """Первое обновление без installed.sha256: старый BIN и новый исходник."""
    world["bin"].write_bytes(installed)
    world["bin"].chmod(0o755)
    src = world["src"] / "zapret2-strategy.sh"
    src.write_text(src.read_text(encoding="utf-8") + "\n# новая версия\n",
                   encoding="utf-8")
    return _log_systemctl(world, world["bin"].parent.parent)


def test_strategy_install_first_update_accepts_known_release(tmp_path: Path):
    """Без отпечатка точная копия выпуска обновляется, а не считается правкой."""
    world = _strategy_install_world(tmp_path)
    installed = (ZDIR / "zapret2-strategy.sh").read_bytes()
    # Рабочий файл — ещё не выпущенная версия, её хэша нет в историческом
    # KNOWN_RELEASE_SHA256. Для сценария «первое обновление без отпечатка»
    # объявляем именно эти байты известным выпуском в копии установщика.
    known = hashlib.sha256(installed).hexdigest()
    script = world["script"]
    text = script.read_text(encoding="utf-8")
    marker = 'KNOWN_RELEASE_SHA256="'
    assert marker in text
    script.write_text(
        text.replace(marker, marker + known + " ", 1), encoding="utf-8"
    )
    log = _prepare_first_update(world, installed)

    done = _run_strategy_install(world, "--update")
    assert done.returncode == 0, done.stdout + done.stderr
    src = world["src"] / "zapret2-strategy.sh"
    assert world["bin"].read_bytes() == src.read_bytes()
    calls = log.read_text(encoding="utf-8").splitlines()
    assert not any(call.startswith("enable") for call in calls), calls
    assert not any("start" in call for call in calls), calls


def test_strategy_install_first_update_keeps_manually_changed_release(tmp_path: Path):
    """Без отпечатка копия выпуска с ручной правкой остаётся нетронутой."""
    world = _strategy_install_world(tmp_path)
    modified = ((ZDIR / "zapret2-strategy.sh").read_text(encoding="utf-8")
                + "\n# моя правка\n").encode("utf-8")
    log = _prepare_first_update(world, modified)

    done = _run_strategy_install(world, "--update")
    assert done.returncode == 2, done.stdout + done.stderr
    assert "изменён вручную" in done.stderr
    assert world["bin"].read_bytes() == modified
    calls = log.read_text(encoding="utf-8").splitlines()
    assert not any(call.startswith("enable") for call in calls), calls
    assert not any("start" in call for call in calls), calls


def test_strategy_install_update_keeps_manually_changed_bin(tmp_path: Path):
    world = _strategy_install_world(tmp_path)
    first = _run_strategy_install(world)
    assert first.returncode == 0, first.stdout + first.stderr
    modified = world["bin"].read_text(encoding="utf-8") + "\n# моя правка\n"
    world["bin"].write_text(modified, encoding="utf-8")

    done = _run_strategy_install(world, "--update")
    assert done.returncode == 2, done.stdout + done.stderr
    assert "изменён вручную" in done.stderr
    assert world["bin"].read_text(encoding="utf-8") == modified
