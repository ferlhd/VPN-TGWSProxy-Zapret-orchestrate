"""Состояние установки zapret2 и миграция с zapret1.

Проверяем zapret/zapret2-state.sh (детект, атомарное состояние, cooldown) и
zapret/zapret2-migrate.sh на фейковых systemctl/pacman/ip: настоящие службы и
пакеты не вызываются, PATH начинается с каталога заглушек.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ZDIR = Path(__file__).resolve().parents[1] / "zapret"
BASH = shutil.which("bash")
STATE = ZDIR / "zapret2-state.sh"
MIGRATE = ZDIR / "zapret2-migrate.sh"

pytestmark = pytest.mark.skipif(BASH is None, reason="bash недоступен")

LEGACY_CONFIG = 'IFACE_WAN="eth0"\nNFQWS_OPT="--dpi-desync=fake --dpi-desync-split-pos=1"\n'
ZAPRET2_DEFAULT = 'IFACE_WAN=""\nNFQWS2_OPT="--filter-tcp=443"\n'

# BASH_ENV подменяет только проверку /sys/class/net/<dev>/device: физический
# интерфейс в тестах не существует, а `zapret2_physical` без него не работает.
BASH_ENV = """function [ {
  if [[ "$1" == -e && "$2" == /sys/class/net/*/device ]]; then
    [[ "$2" == "/sys/class/net/eth9/device" ]]
  else
    builtin [ "$@"
  fi
}
"""

IP_STUB = r"""#!/bin/sh
case "$*" in
  "-4 -o route show default"|"-4 route show table all")
    [ -f "$WAN_OK" ] && echo "default via 192.0.2.1 dev eth9 proto static"
    ;;
  "-4 rule show")
    echo "0:	from all lookup local"
    echo "32766:	from all lookup main"
    ;;
  "-4 -o addr show dev eth9 scope global up")
    echo "2: eth9 inet 192.0.2.2/24 scope global"
    ;;
  *) exit 1 ;;
esac
"""

PACMAN_STUB = r"""#!/bin/sh
case "$1" in
  -Qq)
    shift
    for p in "$@"; do
      awk '{print $1}' "$PACMAN_DB" 2>/dev/null | grep -Fxq "$p" && exit 0
    done
    exit 1 ;;
  -Q)
    shift
    for p in "$@"; do
      line="$(awk -v p="$p" '$1==p {print $1" "$2; exit}' "$PACMAN_DB" 2>/dev/null)"
      [ -n "$line" ] && { echo "$line"; exit 0; }
    done
    exit 1 ;;
  *) exit 1 ;;
esac
"""

SYSTEMCTL_STUB = r"""#!/bin/sh
echo "$*" >> "$SYSTEMCTL_LOG"
STATE="$SYSTEMCTL_STATE"
mkdir -p "$STATE/active" "$STATE/enabled" "$STATE/never-active" "$STATE/fail-start"
cmd="$1"; shift
quiet=0; now=0; units=""
for a in "$@"; do
  case "$a" in
    --quiet) quiet=1 ;;
    --now) now=1 ;;
    --no-block) ;;
    -*) ;;
    *) units="$units $a" ;;
  esac
done
rc=0
for u in $units; do
  case "$cmd" in
    is-active)
      if [ -f "$STATE/active/$u" ] && [ ! -f "$STATE/never-active/$u" ]; then
        [ "$quiet" = 1 ] || echo active
      else
        [ "$quiet" = 1 ] || echo inactive
        rc=3
      fi ;;
    is-enabled)
      if [ -f "$STATE/enabled/$u" ]; then
        [ "$quiet" = 1 ] || echo enabled
      else
        [ "$quiet" = 1 ] || echo disabled
        rc=1
      fi ;;
    start)
      if [ -f "$STATE/fail-start/$u" ]; then rc=1; else : > "$STATE/active/$u"; fi ;;
    stop)
      rm -f "$STATE/active/$u" ;;
    enable)
      : > "$STATE/enabled/$u"
      if [ "$now" = 1 ]; then
        if [ -f "$STATE/fail-start/$u" ]; then rc=1; else : > "$STATE/active/$u"; fi
      fi ;;
    disable)
      rm -f "$STATE/enabled/$u"
      [ "$now" = 1 ] && rm -f "$STATE/active/$u" ;;
    daemon-reload) ;;
  esac
done
exit $rc
"""

SETUP_STUB = r"""#!/usr/bin/env bash
echo "setup $*" >> "$STUB_LOG"
if [ -f "$SETUP_FAIL" ]; then echo "adopt failed" >&2; exit 1; fi
cat > "$ZAPRET2_CFG" <<'EOF'
# Managed by omavpn zapret2
IFACE_WAN="eth9"
IFACE_WAN6="eth9"
MODE_FILTER=hostlist
DISABLE_IPV4=0
DISABLE_IPV6=1
INIT_APPLY_FW=1
NFQWS2_ENABLE=1
EOF
printf 'config=%s\n' "$ZAPRET2_CFG" > "$ZAPRET2_STATE_DIR/zapret2.managed"
: > "$SYSTEMCTL_STATE/active/zapret2.service"
"""

STRATEGY_STUB = r"""#!/bin/sh
echo "strategy $*" >> "$STUB_LOG"
[ -f "$STRATEGY_FAIL" ] && exit 143
exit 0
"""


def _stub(bindir: Path, name: str, text: str) -> None:
    path = bindir / name
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _world(tmp_path: Path, *, legacy: bool = False, autotune: bool = False,
           zapret2: bool = False, wan: bool = True, packages=(), active=(),
           enabled=(), never_active=(), setup_fail: bool = False,
           strategy_fail: bool = False) -> dict:
    """Временный «мир»: каталоги, заглушки и env для запуска скриптов."""
    root = tmp_path
    bindir = root / "bin"
    z1 = root / "opt-zapret"
    z2 = root / "opt-zapret2"
    units = root / "units"
    nm = root / "nm"
    state = root / "etc-omavpn"
    sysstate = root / "sysstate"
    cache = root / "cache"
    backups = root / "backups"
    home = root / "home"
    for path in (bindir, units, nm, state, sysstate, cache, home):
        path.mkdir(parents=True, exist_ok=True)

    db = root / "pacman-db"
    db.write_text("".join(f"{line}\n" for line in packages), encoding="utf-8")
    wan_ok = root / "wan-ok"
    if wan:
        wan_ok.touch()
    stub_log = root / "stub.log"
    stub_log.touch()
    sysctl_log = root / "systemctl.log"
    sysctl_log.touch()

    if legacy:
        z1.mkdir(exist_ok=True)
        (z1 / "config").write_text(LEGACY_CONFIG, encoding="utf-8")
        (z1 / "ipset").mkdir(exist_ok=True)
        (z1 / "ipset" / "zapret-ip-exclude.txt").write_text(
            "203.0.113.7/32\n", encoding="utf-8")
        (units / "zapret.service").write_text(
            "[Service]\nExecStart=/opt/zapret/init.d/sysv/zapret start\n",
            encoding="utf-8")
    if legacy and autotune:
        (units / "zapret-autotune.timer").write_text("[Timer]\n", encoding="utf-8")
        (units / "zapret-autotune.service").write_text("[Service]\n", encoding="utf-8")
        hook = nm / "90-zapret-autotune"
        hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        hook.chmod(0o755)
        (root / "autotune.conf").write_text("PRESET=1\n", encoding="utf-8")
    if zapret2:
        z2.mkdir(exist_ok=True)
        (z2 / "config").write_text(ZAPRET2_DEFAULT, encoding="utf-8")

    sysstate.joinpath("active").mkdir(exist_ok=True)
    sysstate.joinpath("enabled").mkdir(exist_ok=True)
    sysstate.joinpath("never-active").mkdir(exist_ok=True)
    sysstate.joinpath("fail-start").mkdir(exist_ok=True)
    for unit in active:
        (sysstate / "active" / unit).touch()
    for unit in enabled:
        (sysstate / "enabled" / unit).touch()
    for unit in never_active:
        (sysstate / "never-active" / unit).touch()

    _stub(bindir, "id", "#!/bin/sh\necho 0\n")
    _stub(bindir, "pgrep", '#!/bin/sh\nexit 1\n')
    _stub(bindir, "ip", IP_STUB)
    _stub(bindir, "pacman", PACMAN_STUB)
    _stub(bindir, "systemctl", SYSTEMCTL_STUB)
    env = {
        "PATH": f"{bindir}:{os.environ.get('PATH', '')}",
        "HOME": str(home),
        "BASH_ENV": str(root / "bash-env"),
        "WAN_OK": str(wan_ok),
        "PACMAN_DB": str(db),
        "SYSTEMCTL_LOG": str(sysctl_log),
        "SYSTEMCTL_STATE": str(sysstate),
        "STUB_LOG": str(stub_log),
        "SETUP_FAIL": str(root / "setup-fail"),
        "STRATEGY_FAIL": str(root / "strategy-fail"),
        "ZAPRET2_CFG": str(z2 / "config"),
        "ZAPRET2_STATE_DIR": str(state),
        "ZAPRET_DIR_OVERRIDE": str(z2),
        "ZAPRET1_DIR_OVERRIDE": str(z1),
        "Z2_UNIT_DIRS": str(units),
        "Z2_NM_DIR": str(nm),
        "Z2_AUTOTUNE_CONF": str(root / "autotune.conf"),
        "Z2_CACHE_DIR": str(cache),
        "Z2_BACKUP_ROOT": str(backups),
        "Z2_LOCK": str(root / "migrate.lock"),
        "ZAPRET2_STRATEGY_LOCK": str(root / "strategy.lock"),
        "Z2_TS": "20260101-000000",
        "Z2_SETUP_SCRIPT": str(root / "setup-stub.sh"),
        "Z2_STRATEGY_SCRIPT": str(root / "strategy-stub.sh"),
    }
    (root / "bash-env").write_text(BASH_ENV, encoding="utf-8")
    (root / "setup-stub.sh").write_text(SETUP_STUB, encoding="utf-8")
    (root / "strategy-stub.sh").write_text(STRATEGY_STUB, encoding="utf-8")
    if setup_fail:
        (root / "setup-fail").touch()
    if strategy_fail:
        (root / "strategy-fail").touch()
    return {"root": root, "env": env, "z1": z1, "z2": z2, "units": units,
            "nm": nm, "state": state, "sysstate": sysstate, "cache": cache,
            "backups": backups, "stub_log": stub_log, "sysctl_log": sysctl_log}


def _run(world: dict, *args: str, timeout: int = 40):
    return subprocess.run([BASH, str(MIGRATE), *args], capture_output=True,
                          text=True, env=world["env"], timeout=timeout)


def _state(world: dict) -> dict:
    path = world["state"] / "zapret2.install-state"
    if not path.is_file():
        return {}
    return dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)


def _calls(world: dict) -> list[str]:
    return world["sysctl_log"].read_text().splitlines()


def _stub_calls(world: dict) -> list[str]:
    return world["stub_log"].read_text().splitlines()


# --- state: детект и запись -------------------------------------------------

def test_state_file_validates_and_writes_atomically(tmp_path: Path):
    world = _world(tmp_path)
    code = (
        'set -uo pipefail; . "' + str(STATE) + '"; '
        'z2_state_write bogus x; echo "bad=$?"; '
        'z2_state_write pending "нет WAN" "" "" "" ""; echo "ok=$?"; '
        'z2_state_get phase; z2_state_get reason; z2_state_get rollback'
    )
    done = subprocess.run([BASH, "-c", code], capture_output=True, text=True,
                          env=world["env"])
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert lines[0] == "bad=2"
    assert lines[1] == "ok=0"
    assert lines[2:5] == ["pending", "нет WAN", ""]
    path = world["state"] / "zapret2.install-state"
    assert oct(path.stat().st_mode & 0o777) == "0o644"
    assert not list(world["state"].glob(".zapret2.install-state.*"))


def test_user_state_counts_attempts_and_sets_daily_cooldown(tmp_path: Path):
    world = _world(tmp_path)
    world["env"]["Z2_NOW"] = "1000"
    code = (
        'set -uo pipefail; . "' + str(STATE) + '"; '
        'z2_user_state_get attempts; '
        'z2_user_note_attempt; z2_user_note_attempt; '
        'z2_user_state_get attempts; z2_user_state_get last_attempt; '
        'z2_user_may_attempt && echo may || echo cooldown; '
        'z2_user_note_failure true; '
        'z2_user_state_get cooldown_until; z2_user_state_get needs_user; '
        'z2_user_may_attempt && echo may || echo cooldown'
    )
    done = subprocess.run([BASH, "-c", code], capture_output=True, text=True,
                          env=world["env"])
    assert done.returncode == 0, done.stderr
    out = done.stdout.split()
    assert out[0] == "0"
    assert out[1:4] == ["2", "1000", "may"]
    # cooldown_until, needs_user, may/cooldown
    assert out[4] == "87400"
    assert out[5] == "true"
    assert out[6] == "cooldown"
    data = json.loads((world["cache"] / "zapret2-install.json").read_text())
    assert data["attempts"] == 2 and data["cooldown_until"] == 87400


def test_plan_reports_legacy_with_autotune_and_available_zapret2(tmp_path: Path):
    world = _world(tmp_path, legacy=True, autotune=True, zapret2=True,
                   packages=("zapret-git 1:72.0-1", "zapret2-bin 1.0-1"))
    done = _run(world, "--plan")
    assert done.returncode == 0, done.stderr
    plan = json.loads(done.stdout)
    assert plan["action"] == "migrate"
    assert plan["legacy"]["package"] == "zapret-git"
    assert plan["legacy"]["dir"] and plan["legacy"]["autotune"]
    assert plan["legacy"]["unit"].endswith("zapret.service")
    assert plan["zapret2"]["package"] == "zapret2-bin"
    assert plan["zapret2"]["version"] == "1.0-1"
    assert plan["needs_reboot"] is False
    assert plan["needs_strategy_pick"] is True


def test_plan_clean_system_is_none_and_migrate_does_nothing(tmp_path: Path):
    world = _world(tmp_path)
    plan = json.loads(_run(world, "--plan").stdout)
    assert plan["action"] == "none"
    done = _run(world, "--migrate")
    assert done.returncode == 0, done.stderr
    assert _calls(world) == []
    assert not (world["state"] / "zapret2.install-state").exists()
    assert not (world["root"] / "setup-fail").exists()


def test_full_migration_marks_state_and_backs_up(tmp_path: Path):
    world = _world(tmp_path, legacy=True, autotune=True, zapret2=True,
                   packages=("zapret-git 1:72.0-1", "zapret2-bin 1.0-1"),
                   active=("zapret.service",), enabled=("zapret.service",))
    done = _run(world, "--migrate")
    assert done.returncode == 0, done.stdout + done.stderr
    state = _state(world)
    assert state["phase"] == "migrated"
    assert state["package"] == "zapret2-bin" and state["version"] == "1.0-1"
    assert state["rollback"] == ""
    backup = Path(state["backup"])
    assert backup == world["backups"] / "zapret1-20260101-000000"
    assert (backup / "manifest").is_file() and (backup / "restore.sh").is_file()
    assert (backup / "units" / "zapret.service").is_file()
    assert (backup / "nm" / "90-zapret-autotune").is_file()
    assert (backup / "autotune.conf").is_file()
    assert (backup / "zapret2" / "config").read_text() == ZAPRET2_DEFAULT
    assert (world["state"] / "zapret2.managed").is_file()
    # legacy-автотюн погашен и отложен, zapret1 остановлен.
    assert not (world["nm"] / "90-zapret-autotune").exists()
    assert (world["nm"] / "90-zapret-autotune.omavpn-disabled").exists()
    assert not (world["sysstate"] / "active" / "zapret.service").exists()


def test_adopt_failure_rolls_back_and_restarts_legacy(tmp_path: Path):
    world = _world(tmp_path, legacy=True, zapret2=True, setup_fail=True,
                   active=("zapret.service",), enabled=("zapret.service",))
    done = _run(world, "--migrate")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "ОШИБКА" in done.stderr
    state = _state(world)
    assert state["phase"] == "failed" and state["rollback"] == "ok"
    assert state["backup"].endswith("zapret1-20260101-000000")
    # zapret1 возвращён и снова запущен.
    assert (world["z1"] / "config").read_text() == LEGACY_CONFIG
    assert (world["sysstate"] / "active" / "zapret.service").exists()
    assert (world["sysstate"] / "enabled" / "zapret.service").exists()
    # Ни marker, ни изменённого пакетного config не осталось.
    assert not (world["state"] / "zapret2.managed").exists()
    assert (world["z2"] / "config").read_text() == ZAPRET2_DEFAULT
    assert any(line.startswith("is-active --quiet zapret.service") for line in _calls(world))


def test_zapret2_not_active_rolls_back(tmp_path: Path):
    world = _world(tmp_path, legacy=True, zapret2=True,
                   active=("zapret.service",), enabled=("zapret.service",),
                   never_active=("zapret2.service",))
    done = _run(world, "--migrate")
    assert done.returncode == 1, done.stdout + done.stderr
    state = _state(world)
    assert state["phase"] == "failed" and state["rollback"] == "ok"
    assert (world["sysstate"] / "active" / "zapret.service").exists()
    assert not (world["state"] / "zapret2.managed").exists()
    assert "zapret2.service не запустился" in done.stderr


def test_strategy_runs_after_commit_and_failure_does_not_roll_back(tmp_path: Path):
    timer = "zapret2-strategy.timer"
    world = _world(tmp_path, legacy=True, zapret2=True, active=(timer,),
                   enabled=(timer,), strategy_fail=True)
    setup = Path(world["env"]["Z2_SETUP_SCRIPT"])
    setup.write_text(SETUP_STUB.replace(
        'echo "setup $*"',
        '''[ "$ZAPRET2_STRATEGY_INSTALL" = 0 ] || exit 1
[ ! -e "$SYSTEMCTL_STATE/active/zapret2-strategy.timer" ] || exit 1
if flock -n "$ZAPRET2_STRATEGY_LOCK" true; then exit 1; fi
echo "setup $*"'''), encoding="utf-8")
    strategy = Path(world["env"]["Z2_STRATEGY_SCRIPT"])
    strategy.write_text(STRATEGY_STUB.replace(
        'echo "strategy $*"',
        '''grep -qx phase=migrated "$ZAPRET2_STATE_DIR/zapret2.install-state" || exit 0
flock -n "$ZAPRET2_STRATEGY_LOCK" true || exit 0
echo "strategy $*"'''), encoding="utf-8")
    done = _run(world, "--migrate")
    assert done.returncode == 0, done.stdout + done.stderr
    assert _stub_calls(world) == ["setup --adopt-zapret2", "strategy "]
    assert "автоподбор не установлен" in done.stderr
    assert _state(world)["phase"] == "migrated" and _state(world)["rollback"] == ""
    assert (world["sysstate"] / "active" / timer).exists()


def test_rollback_restores_service_and_timer_active_separately_from_enabled(tmp_path: Path):
    timer, service = "zapret2-strategy.timer", "zapret2.service"
    legacy_timer, legacy_service = "zapret-autotune.timer", "zapret-autotune.service"
    world = _world(tmp_path, legacy=True, autotune=True, zapret2=True, setup_fail=True,
                   active=(timer, service, legacy_service), enabled=(legacy_timer,))
    done = _run(world, "--migrate")
    assert done.returncode == 1, done.stdout + done.stderr
    assert _state(world)["rollback"] == "ok"
    assert {p.name for p in (world["sysstate"] / "active").iterdir()} == {
        timer, service, legacy_service}
    assert {p.name for p in (world["sysstate"] / "enabled").iterdir()} == {legacy_timer}
    assert not any(line.startswith("strategy ") for line in _stub_calls(world))


def test_busy_strategy_defers_migration_without_service_changes(tmp_path: Path):
    world = _world(tmp_path, legacy=True, zapret2=True, active=("zapret2-strategy.timer",))
    done = subprocess.run(
        ["flock", world["env"]["ZAPRET2_STRATEGY_LOCK"], BASH, str(MIGRATE), "--migrate"],
        capture_output=True, text=True, env=world["env"], timeout=30)
    assert done.returncode == 2, done.stdout + done.stderr
    assert not _calls(world) and not _stub_calls(world)
    assert _state(world) == {}


@pytest.mark.parametrize(("wan", "phase"), [(True, "migrated"), (False, "pending")])
def test_second_run_is_noop(tmp_path: Path, wan: bool, phase: str):
    world = _world(tmp_path, legacy=True, zapret2=True, wan=wan,
                   active=("zapret.service",), enabled=("zapret.service",))
    first = _run(world, "--migrate")
    assert first.returncode == 0, first.stdout + first.stderr
    before = _state(world)
    assert before["phase"] == phase and Path(before["backup"]).is_dir()
    calls = _calls(world)
    second = _run(world, "--migrate")
    assert second.returncode == 0, second.stdout + second.stderr
    assert _state(world) == before
    assert _calls(world) == calls


def test_foreign_zapret2_is_untouched(tmp_path: Path):
    world = _world(tmp_path, zapret2=True,
                   packages=("zapret2-bin 1.0-1",))
    done = _run(world, "--migrate")
    assert done.returncode == 0, done.stdout + done.stderr
    assert _state(world)["phase"] == "foreign"
    assert (world["z2"] / "config").read_text() == ZAPRET2_DEFAULT
    assert _calls(world) == []
    assert _stub_calls(world) == []


def test_noop_preserves_failed_rollback_and_needs_user(tmp_path: Path):
    world = _world(tmp_path, legacy=True, zapret2=True)
    first = _run(world, "--migrate")
    assert first.returncode == 0, first.stdout + first.stderr
    before = _state(world)
    # После неполного отката конфиг может всё ещё иметь признак управления.
    before.update(phase="failed", reason="rollback incomplete", rollback="failed")
    (world["state"] / "zapret2.install-state").write_text(
        "".join(f"{key}={value}\n" for key, value in before.items()))
    cache_file = world["cache"] / "zapret2-install.json"
    cache = {**json.loads(cache_file.read_text()), "needs_user": True,
             "cooldown_until": 86400}
    cache_file.write_text(json.dumps(cache))
    calls = _calls(world)
    done = _run(world, "--migrate")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "откат не завершился" in done.stderr
    assert _state(world) == before and Path(before["backup"]).is_dir()
    assert json.loads(cache_file.read_text()) == cache
    assert _calls(world) == calls


def test_fresh_adopts_unmarked_zapret2_with_backup(tmp_path: Path):
    # Свежепоставленный пакет: /opt/zapret2 без marker. Обычный режим его не
    # трогает (тест выше), --fresh — принимает и сохраняет исходный конфиг.
    world = _world(tmp_path, zapret2=True, packages=("zapret2-bin 1.0-1",))
    world["env"]["Z2_FRESH_OK"] = "1"
    done = _run(world, "--migrate", "--fresh")
    assert done.returncode == 0, done.stdout + done.stderr
    state = _state(world)
    assert state["phase"] == "adopted" and state["reason"] == "fresh-install-adopted"
    backup = Path(state["backup"])
    assert backup == world["backups"] / "zapret2-20260101-000000"
    assert (backup / "zapret2" / "config").read_text() == ZAPRET2_DEFAULT
    assert (world["state"] / "zapret2.managed").is_file()
    assert "setup --adopt-zapret2" in _stub_calls(world)


def test_fresh_env_enables_adoption_too(tmp_path: Path):
    world = _world(tmp_path, zapret2=True, packages=("zapret2-bin 1.0-1",))
    world["env"]["Z2_FRESH_INSTALL"] = "1"
    world["env"]["Z2_FRESH_OK"] = "1"
    done = _run(world, "--migrate")
    assert done.returncode == 0, done.stdout + done.stderr
    assert _state(world)["phase"] == "adopted"


def test_fresh_adopt_failure_rolls_back_to_package_config(tmp_path: Path):
    world = _world(tmp_path, zapret2=True, setup_fail=True,
                   packages=("zapret2-bin 1.0-1",))
    world["env"]["Z2_FRESH_OK"] = "1"
    done = _run(world, "--migrate", "--fresh")
    assert done.returncode == 1, done.stdout + done.stderr
    state = _state(world)
    assert state["phase"] == "failed" and state["rollback"] == "ok"
    assert state["backup"].endswith("zapret2-20260101-000000")
    # legacy не было — откат вернул пакетный конфиг и снял marker.
    assert (world["z2"] / "config").read_text() == ZAPRET2_DEFAULT
    assert not (world["state"] / "zapret2.managed").exists()


def test_fresh_without_installer_proof_is_refused(tmp_path: Path):
    # --fresh без Z2_FRESH_OK и без install_phase=pending в кэше — не право
    # трогать чужой /opt/zapret2: отказ, состояние не пишем, службы не зовём.
    world = _world(tmp_path, zapret2=True, packages=("zapret2-bin 1.0-1",))
    done = _run(world, "--migrate", "--fresh")
    assert done.returncode == 2, done.stdout + done.stderr
    assert "Z2_FRESH_OK" in done.stderr
    assert not (world["state"] / "zapret2.install-state").exists()
    assert not (world["state"] / "zapret2.managed").exists()
    assert (world["z2"] / "config").read_text() == ZAPRET2_DEFAULT
    assert _calls(world) == []
    assert _stub_calls(world) == []


def test_incomplete_backup_stops_and_keeps_sources(tmp_path: Path):
    # Z2_BACKUP_ROOT — обычный файл: mkdir бэкапа падает. Установка должна
    # остановиться до изменений, оставить phase=failed + backup=partial:…
    # и не удалять исходный конфиг zapret2.
    world = _world(tmp_path, zapret2=True, packages=("zapret2-bin 1.0-1",))
    world["env"]["Z2_FRESH_OK"] = "1"
    world["backups"].write_text("не каталог\n", encoding="utf-8")
    done = _run(world, "--migrate", "--fresh")
    assert done.returncode == 1, done.stdout + done.stderr
    state = _state(world)
    assert state["phase"] == "failed"
    assert state["reason"] == "backup-partial"
    assert state["backup"] == "partial:" + str(
        world["backups"] / "zapret2-20260101-000000")
    assert (world["z2"] / "config").read_text() == ZAPRET2_DEFAULT
    assert not (world["state"] / "zapret2.managed").exists()
    assert _calls(world) == []
    assert _stub_calls(world) == []


def test_missing_wan_leaves_pending_with_marker(tmp_path: Path):
    world = _world(tmp_path, legacy=True, zapret2=True, wan=False,
                   active=("zapret.service",), enabled=("zapret.service",))
    done = _run(world, "--migrate")
    assert done.returncode == 0, done.stdout + done.stderr
    state = _state(world)
    assert state["phase"] == "pending"
    assert (world["state"] / "zapret2.managed").is_file()
    assert not any(line.startswith("setup ") for line in _stub_calls(world))
    assert any(line.startswith("strategy ") for line in _stub_calls(world))
    # Только снимок для возможного отката, не проверка успешного старта.
    assert _calls(world).count("is-active --quiet zapret2.service") == 1


def test_missing_zapret2_package_fails_before_touching_legacy(tmp_path: Path):
    world = _world(tmp_path, legacy=True,
                   active=("zapret.service",), enabled=("zapret.service",))
    done = _run(world, "--migrate")
    assert done.returncode == 1
    state = _state(world)
    assert state["phase"] == "failed" and "zapret2" in state["reason"]
    assert _calls(world) == []


def test_manual_rollback_from_backup(tmp_path: Path):
    world = _world(tmp_path, legacy=True, zapret2=True,
                   active=("zapret.service",), enabled=("zapret.service",))
    assert _run(world, "--migrate").returncode == 0
    backup = Path(_state(world)["backup"])
    dropin = world["units"] / "zapret2.service.d" / "90-omavpn-wan.conf"
    dropin.parent.mkdir()
    dropin.write_text(
        "# Managed by omavpn zapret2\n[Service]\n"
        "ExecStartPre=/usr/local/bin/zapret2-strategy check-wan\n", encoding="utf-8")
    done = _run(world, "--rollback", str(backup))
    assert done.returncode == 0, done.stdout + done.stderr
    state = _state(world)
    assert state["rollback"] == "ok" and state["reason"] == "manual-rollback"
    assert (world["sysstate"] / "active" / "zapret.service").exists()
    assert not (world["state"] / "zapret2.managed").exists()
    assert not dropin.exists()


@pytest.mark.parametrize("lock_key", ["Z2_LOCK", "ZAPRET2_STRATEGY_LOCK"])
def test_direct_restore_uses_both_migrator_locks(tmp_path: Path, lock_key: str):
    world = _world(tmp_path, legacy=True, zapret2=True)
    assert _run(world, "--migrate").returncode == 0
    state, calls = _state(world), _calls(world)
    restore = str(Path(state["backup"]) / "restore.sh")
    for args in (
        [BASH, restore, "--locked"],
        ["flock", world["env"][lock_key], BASH, restore],
    ):
        blocked = subprocess.run(args, capture_output=True, text=True,
                                 env=world["env"], timeout=15)
        assert blocked.returncode == 2, blocked.stdout + blocked.stderr
        assert _state(world) == state and _calls(world) == calls
    done = subprocess.run([BASH, restore], capture_output=True, text=True,
                          env=world["env"], timeout=15)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _state(world)["reason"] == "manual-rollback"


@pytest.mark.parametrize("present", [True, False])
def test_failed_migration_restores_original_exclude_and_hostlist(tmp_path: Path, present: bool):
    world = _world(tmp_path, legacy=True, zapret2=True, never_active=("zapret2.service",))
    exclude = world["z2"] / "ipset" / "zapret-ip-exclude.txt"
    hosts = world["root"] / "custom-hosts.txt"
    exclude.parent.mkdir()
    world["env"]["ZAPRET2_HOSTS_FILE"] = str(hosts)
    world["env"]["TEST_EXCLUDE"] = str(exclude)
    if present:
        exclude.write_text("original exclude\n")
        hosts.write_text("original hostlist\n")
    with Path(world["env"]["Z2_SETUP_SCRIPT"]).open("a") as script:
        script.write('echo new > "$TEST_EXCLUDE"\necho new > "$ZAPRET2_HOSTS_FILE"\n')
    done = _run(world, "--migrate")
    assert done.returncode == 1, done.stdout + done.stderr
    assert _state(world)["rollback"] == "ok"
    if present:
        assert exclude.read_text() == "original exclude\n"
        assert hosts.read_text() == "original hostlist\n"
    else:
        assert not exclude.exists() and not hosts.exists()


@pytest.mark.parametrize("version", [1, 2])
def test_legacy_backup_runs_original_restore_without_internal_argument(tmp_path: Path, version: int):
    world = _world(tmp_path)
    backup = tmp_path / "old backup"
    backup.mkdir()
    (backup / "manifest").write_text(f"format={version}\n")
    (backup / "restore.sh").write_text(
        'test "$#" -eq 0 || exit 1\n'
        'for lock in "$Z2_LOCK" "$ZAPRET2_STRATEGY_LOCK"; do\n'
        '  if flock -n "$lock" true; then exit 1; fi\n'
        'done\n'
    )
    done = _run(world, "--rollback", str(backup))
    assert done.returncode == 0, done.stdout + done.stderr
    assert _state(world)["rollback"] == "ok"


def test_scripts_use_path_shims_not_real_tools(tmp_path: Path):
    world = _world(tmp_path, legacy=True, zapret2=True,
                   active=("zapret.service",), enabled=("zapret.service",))
    done = subprocess.run(
        [BASH, "-c", 'command -v systemctl; command -v pacman; command -v pgrep'],
        capture_output=True, text=True, env=world["env"])
    assert done.returncode == 0, done.stderr
    bindir = str(world["root"] / "bin")
    assert all(line.startswith(bindir) for line in done.stdout.splitlines())
    assert _run(world, "--migrate").returncode == 0
    assert _calls(world), "фейковый systemctl обязан получить вызовы"
    assert "setup --adopt-zapret2" in _stub_calls(world)


# --- zapret-setup --adopt-zapret2: снимает старый phase=failed -------------

def _setup_world(tmp_path: Path) -> dict:
    """Песочница zapret-setup.sh: сторонний config, /etc-каталог и заглушки."""
    src = tmp_path / "src"
    src.mkdir()
    for name in ("zapret-env.sh", "zapret2-wan.sh", "zapret2-state.sh"):
        (src / name).write_bytes((ZDIR / name).read_bytes())
    setup = src / "zapret-setup.sh"
    setup.write_text((ZDIR / "zapret-setup.sh").read_text(encoding="utf-8").replace(
        "/run/zapret2-strategy.lock", str(tmp_path / "lock")), encoding="utf-8")

    bindir = tmp_path / "bin"
    z2 = tmp_path / "zapret2"
    state = tmp_path / "etc-omavpn"
    home = tmp_path / "home"
    for path in (bindir, z2, state, home):
        path.mkdir()
    (z2 / "ipset").mkdir()
    (z2 / "config").write_text(ZAPRET2_DEFAULT, encoding="utf-8")  # без метки
    sub = home / ".cache" / "omavpn" / "sub.json"
    sub.parent.mkdir(parents=True)
    sub.write_text(json.dumps({"configs": [{"outbounds": [{
        "protocol": "vless",
        "settings": {"vnext": [{"address": "203.0.113.7"}]}}]}]}),
        encoding="utf-8")
    db = tmp_path / "pacman-db"
    db.write_text("zapret2-bin 1.20-1\n", encoding="utf-8")
    wan_ok = tmp_path / "wan-ok"
    wan_ok.touch()
    bash_env = tmp_path / "bash-env"
    bash_env.write_text(BASH_ENV, encoding="utf-8")

    _stub(bindir, "id", "#!/bin/sh\necho 0\n")
    _stub(bindir, "getent",
          '#!/bin/sh\nprintf "tester:x:1:1::%s:/bin/sh\\n" "$HOME"\n')
    _stub(bindir, "ip", IP_STUB)
    _stub(bindir, "pacman", PACMAN_STUB)
    _stub(bindir, "systemctl", "#!/bin/sh\nexit 0\n")

    # Прошлая неудачная авто-попытка: панель показывает failed.
    (state / "zapret2.install-state").write_text(
        "phase=failed\nreason=auto-attempt\npackage=\nversion=\nts=2026-01-01T00:00:00Z\n"
        "backup=\nrollback=\n", encoding="utf-8")

    env = {
        "PATH": f"{bindir}:{os.environ.get('PATH', '')}",
        "HOME": str(home),
        "BASH_ENV": str(bash_env),
        "WAN_OK": str(wan_ok),
        "PACMAN_DB": str(db),
        "ZAPRET_FORCE_VERSION": "2",
        "ZAPRET_DIR_OVERRIDE": str(z2),
        "ZAPRET2_STATE_DIR": str(state),
        "ZAPRET2_STRATEGY_INSTALL": "0",
    }
    return {"setup": setup, "env": env, "state": state, "cfg": z2 / "config",
            "home": home}


def test_setup_adopt_writes_phase_adopted(tmp_path: Path):
    """--adopt-zapret2 после успеха пишет adopted: старый failed не остаётся."""
    world = _setup_world(tmp_path)
    done = subprocess.run([BASH, str(world["setup"]), "--adopt-zapret2"],
                          capture_output=True, text=True,
                          env={**os.environ, **world["env"]}, timeout=30)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Готово" in done.stdout
    state_file = world["state"] / "zapret2.install-state"
    state = dict(line.split("=", 1)
                 for line in state_file.read_text(encoding="utf-8").splitlines()
                 if "=" in line)
    assert state["phase"] == "adopted", state
    assert state["reason"] == "setup-adopt"
    assert state["package"] == "zapret2-bin"
    assert state["version"] == "1.20-1"
    assert state["backup"] == "" and state["rollback"] == ""
    # Состояние — в /etc-каталоге (ZAPRET2_STATE_DIR), не в $HOME.
    assert not (world["home"] / ".cache" / "omavpn" / "zapret2.install-state").exists()
    # Конфиг принят: метка на месте.
    assert "# Managed by omavpn zapret2" in world["cfg"].read_text(
        encoding="utf-8").splitlines()


def test_nested_setup_leaves_parent_lock_and_state_intact(tmp_path: Path):
    world = _setup_world(tmp_path)
    lock = str(tmp_path / "lock")
    installer = world["setup"].with_name("zapret2-strategy-install.sh")
    installer.write_text('touch "$HOME/strategy-ran"\n', encoding="utf-8")
    done = subprocess.run(
        [BASH, "-ec", '''
exec 8>"$ZAPRET2_STRATEGY_LOCK"
flock -n 8
bash "$1" --adopt-zapret2 9<&8
if flock -n "$ZAPRET2_STRATEGY_LOCK" true; then exit 1; fi
''', "test", str(world["setup"])],
        capture_output=True, text=True,
        env={**world["env"], "ZAPRET2_STRATEGY_LOCK": lock, "ZAPRET2_MIGRATION": "1"},
        timeout=30)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not (world["home"] / "strategy-ran").exists()
    assert "phase=failed\n" in (world["state"] / "zapret2.install-state").read_text()
