"""Оркестратор установки zapret2-bin: bin/omavpn-zapret2-install.

Пакетный менеджер, sudo/pkexec, paru/yay, терминал, curl и мигратор — заглушки
в PATH: настоящие pacman/systemctl/sudo не вызываются, сети нет. HOME, каталог
состояния и каталог zapret2 — временные, чтобы тесты не задели рабочую систему.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "bin" / "omavpn-zapret2-install"
INSTALL = REPO_ROOT / "install.sh"
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None, reason="bash недоступен")

ZAPRET2_MANAGED = '# Managed by omavpn zapret2\nIFACE_WAN="eth9"\n'
ZAPRET2_DEFAULT = 'IFACE_WAN=""\nNFQWS2_OPT="--filter-tcp=443"\n'
LEGACY_CONFIG = 'IFACE_WAN="eth0"\nNFQWS_OPT="--dpi-desync=fake"\n'

# Что нужно самому скрипту и install.sh до раннего выхода.
TOOLS = (
    "bash", "dirname", "basename", "cat", "cp", "mv", "rm", "mkdir",
    "mktemp", "chmod", "chown", "date", "sed", "awk", "grep", "head",
    "tail", "sort", "id", "python3", "sleep", "timeout", "seq", "install",
    "cmp", "sha256sum",
)

PACMAN_STUB = r"""#!/bin/sh
printf 'pacman %s\n' "$*" >> "$Z2_LOG"
case "$1" in
  -Qq)
    shift
    for p in "$@"; do
      awk '{print $1}' "$Z2_DB" 2>/dev/null | grep -Fxq "$p" && exit 0
    done
    exit 1 ;;
  -Q)
    shift
    for p in "$@"; do
      line="$(awk -v p="$p" '$1==p {print $1" "$2; exit}' "$Z2_DB" 2>/dev/null)"
      [ -n "$line" ] && { printf '%s\n' "$line"; exit 0; }
    done
    exit 1 ;;
  -Si)
    [ -f "$Z2_REPO_OK" ] && exit 0
    exit 1 ;;
  -S)
    grep -q '^zapret2-bin ' "$Z2_DB" 2>/dev/null ||
      printf 'zapret2-bin 1.0-1\n' >>"$Z2_DB"
    exit 0 ;;
esac
exit 1
"""

# sudo без Z2_SUDO_OK ведёт себя как «нет NOPASSWD»: -n не проходит и ничего
# не выполняет. С флагом — выполняет команду (как NOPASSWD ALL).
SUDO_STUB = r"""#!/bin/sh
printf 'sudo %s\n' "$*" >> "$Z2_LOG"
case "$1" in
  -n)
    shift
    if [ "${1:-}" = true ]; then
      [ -f "$Z2_SUDO_OK" ] && exit 0
      exit 1
    fi
    [ -f "$Z2_SUDO_OK" ] || exit 1
    exec "$@" ;;
  -u)
    shift
    user="$1"; shift
    [ "${1:-}" = -n ] && shift
    if [ "${1:-}" = true ]; then
      [ -f "$Z2_SUDO_OK" ] && exit 0
      exit 1
    fi
    [ -f "$Z2_SUDO_OK" ] || exit 1
    exec "$@" ;;
esac
exit 1
"""

PKEXEC_STUB = r"""#!/bin/sh
printf 'pkexec %s\n' "$*" >> "$Z2_LOG"
[ -f "$Z2_PKEXEC_OK" ] || exit 126
exec "$@"
"""

HELPER_STUB = r"""#!/bin/sh
printf '%s %s\n' "${0##*/}" "$*" >> "$Z2_LOG"
case " $* " in
  *" -S "*)
    grep -q '^zapret2-bin ' "$Z2_DB" 2>/dev/null ||
      printf 'zapret2-bin 1.0-1\n' >>"$Z2_DB"
    exit 0 ;;
esac
exit 1
"""

TERMINAL_STUB = r"""#!/bin/sh
printf 'terminal %s\n' "$*" >> "$Z2_LOG"
exit 0
"""

CURL_STUB = r"""#!/bin/sh
printf 'curl %s\n' "$*" >> "$Z2_LOG"
[ -f "$Z2_CURL_FAIL" ] && exit 22
printf '{"tag_name":"v1.0","name":"zapret2-v1.0.tar.gz"}\n'
"""

MIGRATE_STUB = r"""#!/bin/sh
printf 'migrate %s\n' "$*" >> "$Z2_LOG"
printf 'migrate-env Z2_FRESH_OK=%s\n' "${Z2_FRESH_OK:-}" >> "$Z2_LOG"
if [ -n "$Z2_MIGRATE_PHASE" ]; then
  mkdir -p "$ZAPRET2_STATE_DIR"
  {
    printf 'phase=%s\n' "$Z2_MIGRATE_PHASE"
    printf 'reason=test-migration\n'
    printf 'package=zapret2-bin\n'
    printf 'version=1.0-1\n'
    printf 'ts=2026-01-01T00:00:00Z\n'
    printf 'backup=%s\n' "$Z2_MIGRATE_BACKUP"
    printf 'rollback=%s\n' "$Z2_MIGRATE_ROLLBACK"
  } >"$ZAPRET2_STATE_DIR/zapret2.install-state"
fi
exit "$Z2_MIGRATE_RC"
"""

# Обновление системной копии стратегии: логируем --update и кладём новый скрипт,
# как это сделал бы настоящий установщик под root.
STRATEGY_STUB = r"""#!/bin/sh
printf 'strategy %s\n' "$*" >> "$Z2_LOG"
[ "${1:-}" = --update ] || exit 1
[ -n "${Z2_SRC_STRATEGY:-}" ] || exit 1
cp "$Z2_SRC_STRATEGY" "$Z2_STRATEGY_BIN"
exit 0
"""


def _stub(bindir: Path, name: str, text: str) -> None:
    path = bindir / name
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _tools(bindir: Path) -> None:
    for name in TOOLS:
        found = shutil.which(name)
        if found:
            (bindir / name).symlink_to(found)


def _world(
    tmp_path: Path,
    *,
    legacy: bool = False,
    managed: bool = False,
    foreign: bool = False,
    packages=(),
    repo: bool = False,
    helper: str | None = None,
    sudo_ok: bool = False,
    pkexec: bool = True,
    terminal: bool = True,
    curl_fail: bool = False,
    migrate_phase: str | None = "migrated",
    migrate_rc: int = 0,
    migrate_backup: str = "",
    migrate_rollback: str = "",
    euid: str | None = None,
    cooldown: int = 0,
    user_state: dict | None = None,
) -> dict:
    root = tmp_path
    bindir = root / "bin"
    home = root / "home"
    z1 = root / "opt-zapret"
    z2 = root / "opt-zapret2"
    state = root / "etc-omavpn"
    cache = root / "cache"
    units = root / "units"
    nm = root / "nm"
    usrbin = root / "usr-bin"
    for path in (bindir, home, state, cache, units, nm, usrbin):
        path.mkdir(parents=True, exist_ok=True)
    if legacy:
        z1.mkdir()
        (z1 / "config").write_text(LEGACY_CONFIG, encoding="utf-8")
    if managed or foreign:
        z2.mkdir()
        (z2 / "config").write_text(
            ZAPRET2_MANAGED if managed else ZAPRET2_DEFAULT, encoding="utf-8")

    db = root / "pacman-db"
    db.write_text("".join(f"{line}\n" for line in packages), encoding="utf-8")
    log = root / "calls.log"
    log.touch()
    repook = root / "repo-ok"
    if repo:
        repook.touch()
    sudo_flag = root / "sudo-ok"
    if sudo_ok:
        sudo_flag.touch()
    pkexec_flag = root / "pkexec-ok"
    pkexec_flag.touch()

    _tools(bindir)
    _stub(bindir, "pacman", PACMAN_STUB)
    _stub(bindir, "pgrep", "#!/bin/sh\nexit 1\n")
    _stub(bindir, "sudo", SUDO_STUB)
    _stub(bindir, "curl", CURL_STUB)
    if pkexec:
        _stub(bindir, "pkexec", PKEXEC_STUB)
    if terminal:
        _stub(bindir, "omarchy-launch-terminal", TERMINAL_STUB)
    if helper:
        _stub(bindir, helper, HELPER_STUB)

    migrate = root / "migrate-stub.sh"
    _stub(root, migrate.name, MIGRATE_STUB)
    strategy = root / "strategy-install-stub.sh"
    _stub(root, strategy.name, STRATEGY_STUB)
    system_strategy = usrbin / "zapret2-strategy"

    env = {
        "PATH": str(bindir),
        "HOME": str(home),
        "TMPDIR": str(root / "tmp"),
        "SHELL": str(BASH),
        "Z2_TS": "20260101-000000",
        "Z2_DB": str(db),
        "Z2_LOG": str(log),
        "Z2_REPO_OK": str(repook),
        "Z2_SUDO_OK": str(sudo_flag),
        "Z2_PKEXEC_OK": str(pkexec_flag),
        "Z2_CURL_FAIL": str(root / "curl-fail"),
        "ZAPRET2_STATE_DIR": str(state),
        "ZAPRET_DIR_OVERRIDE": str(z2),
        "ZAPRET1_DIR_OVERRIDE": str(z1),
        "Z2_UNIT_DIRS": str(units),
        "Z2_NM_DIR": str(nm),
        "Z2_AUTOTUNE_CONF": str(root / "autotune.conf"),
        "Z2_CACHE_DIR": str(cache),
        "Z2_BACKUP_ROOT": str(root / "backups"),
        "Z2_MIGRATE": str(migrate),
        "Z2_MIGRATE_PHASE": migrate_phase or "",
        "Z2_MIGRATE_RC": str(migrate_rc),
        "Z2_MIGRATE_BACKUP": migrate_backup,
        "Z2_MIGRATE_ROLLBACK": migrate_rollback,
        "Z2_STRATEGY_INSTALL": str(strategy),
        "Z2_STRATEGY_BIN": str(system_strategy),
        "Z2_SRC_STRATEGY": str(REPO_ROOT / "zapret" / "zapret2-strategy.sh"),
    }
    (root / "tmp").mkdir(exist_ok=True)
    if curl_fail:
        (root / "curl-fail").touch()
    if euid is not None:
        env["Z2_EUID"] = euid
    if cooldown:
        cache.mkdir(exist_ok=True)
        (cache / "zapret2-install.json").write_text(
            json.dumps({"cooldown_until": cooldown}), encoding="utf-8")
    if user_state is not None:
        # Готовый ~/.cache/omavpn/zapret2-install.json: Z2_CACHE_DIR уже
        # указывает на временный каталог, поэтому пишем именно туда.
        (cache / "zapret2-install.json").write_text(
            json.dumps(user_state), encoding="utf-8")
    return {"root": root, "env": env, "db": db, "log": log, "state": state,
            "cache": cache, "z2": z2, "z1": z1,
            "system_strategy": system_strategy}


def _run(world: dict, *args: str, timeout: int = 60):
    return subprocess.run([BASH, str(SCRIPT), *args], capture_output=True,
                          text=True, env=world["env"], timeout=timeout)


def _calls(world: dict) -> list[str]:
    return world["log"].read_text().splitlines()


def _mutations(world: dict) -> list[str]:
    """Только меняющие систему вызовы: установка, sudo/pkexec, миграция, терминал."""
    return [line for line in _calls(world)
            if "-S " in line or line.startswith(
                ("sudo", "pkexec", "migrate", "terminal", "paru", "yay"))]


def _state(world: dict) -> dict:
    path = world["state"] / "zapret2.install-state"
    if not path.is_file():
        return {}
    return dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)


def _cache(world: dict) -> dict:
    path = world["cache"] / "zapret2-install.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text())


# --- пропуски ---------------------------------------------------------------

def test_managed_zapret2_syncs_without_package_manager(tmp_path: Path):
    world = _world(tmp_path, legacy=True, managed=True, repo=True, sudo_ok=True)
    # Штатная системная копия уже совпадает с этой версией.
    world["system_strategy"].write_bytes(
        (REPO_ROOT / "zapret" / "zapret2-strategy.sh").read_bytes())
    done = _run(world)
    assert done.returncode == 0, done.stderr
    assert "уже под управлением" in done.stdout
    calls = _calls(world)
    # Регрессия 4.0.8: ранний выход по совпадению одного zapret2-strategy.sh
    # не дозаписывал env/wan/юниты. Установщик идемпотентен — зовём всегда.
    assert "strategy --update" in calls, calls
    assert not any("-S " in line for line in calls), "пакетный менеджер не нужен"


def test_managed_zapret2_updates_stale_system_strategy(tmp_path: Path):
    """Апгрейд управляемой установки: миграции нет, системный скрипт обновлён.

    Регрессия 4.0.6: ранний выход «уже под управлением» оставлял
    /usr/local/bin/zapret2-strategy от прошлой версии без новой команды status.
    """
    world = _world(tmp_path, legacy=True, managed=True, repo=True, sudo_ok=True)
    world["system_strategy"].write_text(
        "#!/bin/sh\n# Managed by omavpn zapret2 (старая версия без status)\n",
        encoding="utf-8")
    done = _run(world)
    assert done.returncode == 0, done.stderr
    assert "системные файлы zapret2-strategy синхронизированы" in done.stdout
    calls = _calls(world)
    assert any(line.startswith("sudo -n bash ") and line.endswith(" --update")
               for line in calls), calls
    assert world["system_strategy"].read_bytes() == (
        REPO_ROOT / "zapret" / "zapret2-strategy.sh").read_bytes()
    # Миграция и подбор не запускаются.
    assert not any(line.startswith("migrate") for line in calls)
    assert not any("zapret2-strategy run" in line for line in calls)


def test_managed_marker_with_failed_rollback_preserves_state(tmp_path: Path):
    cache = {"needs_user": True, "cooldown_until": 4102444800, "attempts": 2}
    world = _world(tmp_path, legacy=True, foreign=True, user_state=cache)
    config = world["z2"] / "config"
    (world["state"] / "zapret2.managed").write_text(f"config={config}\n")
    backup = str(tmp_path / "backups" / "zapret1-20260101-000000")
    state = {"phase": "failed", "reason": "rollback incomplete",
             "rollback": "failed", "backup": backup}
    (world["state"] / "zapret2.install-state").write_text(
        "".join(f"{key}={value}\n" for key, value in state.items()))

    done = _run(world, "--quiet")
    assert done.returncode == 5, done.stdout + done.stderr
    assert done.stdout.splitlines()[-1] == f"zapret2: провал миграции, откат НЕ удался; бэкап: {backup}"
    assert _state(world) == state and _cache(world) == cache
    assert _calls(world) == []


def test_foreign_zapret2_is_untouched(tmp_path: Path):
    world = _world(tmp_path, foreign=True, repo=True, packages=("zapret2-bin 1.0-1",))
    done = _run(world)
    assert done.returncode == 0, done.stderr
    assert _state(world)["phase"] == "foreign"
    assert _mutations(world) == [], "чужой zapret2 не трогаем совсем"


def test_cooldown_skips_without_touching_anything(tmp_path: Path):
    world = _world(tmp_path, legacy=True, repo=True, sudo_ok=True,
                   cooldown=4102444800)  # 2100 год: кулдаун ещё идёт
    done = _run(world)
    assert done.returncode == 0, done.stderr
    assert "cooldown" in done.stdout
    assert _mutations(world) == []


def test_clean_system_installs_package_and_adopts_fresh(tmp_path: Path):
    # Ни zapret1, ни zapret2: задача — поставить zapret2-bin самому, а не
    # оставлять человека настраивать DPI вручную.
    world = _world(tmp_path, repo=True)
    done = _run(world)
    assert done.returncode == 0, done.stdout + done.stderr
    calls = _calls(world)
    assert any("-S " in line and "zapret2-bin" in line for line in calls)
    assert "migrate --migrate --fresh" in calls, \
        "свежую установку мигратор принимает только с --fresh"
    assert "migrate-env Z2_FRESH_OK=1" in calls, \
        "признак установщика нужен мигратору вместе с --fresh"
    assert _state(world)["phase"] == "migrated"
    assert "установлен и мигрирован" in done.stdout


def test_existing_package_migration_has_no_fresh_proof(tmp_path: Path):
    # Пакет уже стоял: это обычная миграция, признак свежей установки не нужен
    # и не должен утекать в мигратор.
    world = _world(tmp_path, legacy=True, packages=("zapret2-bin 1.0-1",))
    done = _run(world)
    assert done.returncode == 0, done.stdout + done.stderr
    calls = _calls(world)
    assert "migrate --migrate" in calls
    assert "migrate-env Z2_FRESH_OK=" in calls, \
        "при обычной миграции Z2_FRESH_OK пустой"


# --- прерванная fresh-установка и раскладка ---------------------------------

LAYOUT_MIGRATE_STUB = r"""#!/bin/sh
printf 'layout:%s %s\n' "${0##*/}" "$*" >> "$Z2_LOG"
mkdir -p "$ZAPRET2_STATE_DIR"
{
  printf 'phase=migrated\n'
  printf 'reason=test-layout\n'
  printf 'package=zapret2-bin\n'
  printf 'version=1.0-1\n'
  printf 'ts=2026-01-01T00:00:00Z\n'
  printf 'backup=\n'
  printf 'rollback=\n'
} >"$ZAPRET2_STATE_DIR/zapret2.install-state"
exit 0
"""


def _installed_layout(world: dict) -> Path:
    """Раскладка как после install.sh: ~/.local/share/omavpn/zapret."""
    share = Path(world["env"]["HOME"]) / ".local" / "share" / "omavpn" / "zapret"
    share.mkdir(parents=True)
    for name in ("zapret-env.sh", "zapret2-state.sh", "zapret2-wan.sh"):
        shutil.copy2(REPO_ROOT / "zapret" / name, share / name)
    migrate = share / "zapret2-migrate.sh"
    migrate.write_text(LAYOUT_MIGRATE_STUB, encoding="utf-8")
    migrate.chmod(0o755)
    return share


def test_pending_fresh_install_is_retried(tmp_path: Path):
    # Прерванная установка: пакет поставили мы, /opt/zapret2 без marker,
    # в кэше осталась отметка pending/fresh=1 — значит, это не чужой zapret2.
    world = _world(tmp_path, foreign=True, packages=("zapret2-bin 1.0-1",),
                   user_state={"install_phase": "pending", "fresh": 1})
    done = _run(world)
    assert done.returncode == 0, done.stdout + done.stderr
    calls = _calls(world)
    assert "migrate --migrate --fresh" in calls, \
        "повтор приёма тоже требует --fresh"
    assert not [line for line in calls if "pacman -S " in line], \
        "стоящий пакет повторно не ставим"
    assert _state(world)["phase"] == "migrated"
    cache = _cache(world)
    assert cache["install_phase"] == "done" and str(cache["fresh"]) == "0", \
        "успешный повтор снимает отметку прерванной установки"


def test_stale_cache_does_not_adopt_foreign_zapret2(tmp_path: Path):
    # Кэш без pending: /opt/zapret2 без marker остаётся чужим, мигратор не зовём.
    world = _world(tmp_path, foreign=True, packages=("zapret2-bin 1.0-1",),
                   user_state={"install_phase": "done", "fresh": "0",
                               "attempts": 2})
    done = _run(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _state(world)["phase"] == "foreign"
    assert _mutations(world) == [], "старый кэш не даёт трогать чужой zapret2"


def test_failed_retry_finishes_without_pending(tmp_path: Path):
    world = _world(tmp_path, foreign=True, packages=("zapret2-bin 1.0-1",),
                   user_state={"install_phase": "pending", "fresh": 1},
                   migrate_phase="failed", migrate_rc=1)
    done = _run(world)
    assert done.returncode == 5, done.stdout + done.stderr
    assert _state(world)["phase"] == "failed"
    cache = _cache(world)
    assert cache["install_phase"] == "done" and str(cache["fresh"]) == "0", \
        "после провала второй автоматический повтор не нужен"


def test_installed_layout_finds_migrator(tmp_path: Path):
    # Без бандла рядом: OMAVPN_ZAPRET_SRC указывает на установленную раскладку,
    # оттуда же берётся zapret2-migrate.sh.
    world = _world(tmp_path, legacy=True, packages=("zapret2-bin 1.0-1",))
    share = _installed_layout(world)
    world["env"].pop("Z2_MIGRATE", None)
    world["env"]["OMAVPN_ZAPRET_SRC"] = str(share)
    done = _run(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "layout:zapret2-migrate.sh --migrate" in _calls(world)
    assert _state(world)["phase"] == "migrated"


def test_omavpn_zapret2_migrate_overrides_path(tmp_path: Path):
    world = _world(tmp_path, legacy=True, packages=("zapret2-bin 1.0-1",))
    alt = world["root"] / "alt-migrate.sh"
    alt.write_text(LAYOUT_MIGRATE_STUB, encoding="utf-8")
    alt.chmod(0o755)
    world["env"].pop("Z2_MIGRATE", None)
    world["env"]["OMAVPN_ZAPRET2_MIGRATE"] = str(alt)
    done = _run(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "layout:alt-migrate.sh --migrate" in _calls(world), \
        "OMAVPN_ZAPRET2_MIGRATE важнее найденного рядом мигратора"


# --- установка пакета -------------------------------------------------------

def test_repo_install_via_sudo_then_migration(tmp_path: Path):
    world = _world(tmp_path, legacy=True, repo=True, sudo_ok=True)
    done = _run(world)
    assert done.returncode == 0, done.stdout + done.stderr
    calls = _calls(world)
    assert "sudo -n pacman -S --needed --noconfirm zapret2-bin" in calls
    assert any(line.startswith("migrate --migrate") for line in calls)
    assert _state(world)["phase"] == "migrated"
    assert "установлен и мигрирован" in done.stdout
    assert _cache(world)["upstream_version"] == "v1.0"
    assert _cache(world)["upstream_status"] == "current"


def test_repo_install_without_sudo_uses_pkexec(tmp_path: Path):
    world = _world(tmp_path, legacy=True, repo=True, sudo_ok=False, pkexec=True)
    done = _run(world)
    assert done.returncode == 0, done.stdout + done.stderr
    calls = _calls(world)
    assert "pkexec pacman -S --needed --noconfirm zapret2-bin" in calls
    assert _state(world)["phase"] == "migrated"


def test_existing_package_is_not_reinstalled(tmp_path: Path):
    world = _world(tmp_path, legacy=True, repo=True,
                   packages=("zapret2-bin 1.0-1",))
    done = _run(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not [line for line in _calls(world) if "pacman -S " in line], \
        "стоящий пакет переустанавливать нельзя"
    assert "migrate --migrate" in _calls(world), \
        "без установки пакета --fresh не нужен"
    assert "migrate --migrate --fresh" not in _calls(world)


def test_aur_helper_runs_as_user_not_root(tmp_path: Path):
    world = _world(tmp_path, legacy=True, repo=False, helper="paru", sudo_ok=True)
    done = _run(world)
    assert done.returncode == 0, done.stdout + done.stderr
    calls = _calls(world)
    assert "paru -S --needed --noconfirm zapret2-bin" in calls
    assert not [line for line in calls if line.startswith("sudo -u")], \
        "без root хелпер запускается напрямую"
    assert _state(world)["phase"] == "migrated"


def test_helper_under_root_runs_via_sudo_u(tmp_path: Path):
    world = _world(tmp_path, legacy=True, repo=False, helper="paru",
                   sudo_ok=True, euid="0")
    world["env"]["SUDO_USER"] = "tester"
    done = _run(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "sudo -u tester paru -S --needed --noconfirm zapret2-bin" in _calls(world)


# --- отложенная установка и отказ -------------------------------------------

def test_no_rights_and_no_helper_opens_terminal_and_defers(tmp_path: Path):
    world = _world(tmp_path, legacy=True, repo=True, sudo_ok=False,
                   pkexec=False, terminal=True)
    done = _run(world)
    assert done.returncode == 3, done.stdout + done.stderr
    calls = _calls(world)
    terminal = [line for line in calls if line.startswith("terminal ")]
    assert terminal, "должен быть открыт терминал"
    assert "sudo pacman -S --needed zapret2-bin" in terminal[0]
    assert "Готово" in terminal[0]
    assert _state(world)["phase"] == "pending"
    cache = _cache(world)
    assert cache["deferred"] is True and cache["needs_user"] is True
    assert "отложено" in done.stdout


def test_no_helper_and_no_terminal_needs_user(tmp_path: Path):
    world = _world(tmp_path, legacy=True, repo=False, sudo_ok=False,
                   pkexec=False, terminal=False)
    done = _run(world)
    assert done.returncode == 4, done.stdout + done.stderr
    state = _state(world)
    assert state["phase"] == "pending" and state["reason"] == "no_helper"
    assert _cache(world)["needs_user"] is True
    assert "пропущен" in done.stdout


def test_migration_failure_exits_5_with_backup(tmp_path: Path):
    backup = "/var/backups/omavpn/zapret1-20260101-000000"
    world = _world(tmp_path, legacy=True, packages=("zapret2-bin 1.0-1",),
                   migrate_phase="failed", migrate_rc=1,
                   migrate_backup=backup, migrate_rollback="ok")
    done = _run(world)
    assert done.returncode == 5, done.stdout + done.stderr
    assert _state(world)["phase"] == "failed"
    assert backup in done.stdout, "в сообщении должен быть путь бэкапа"
    assert "откат выполнен" in done.stdout


# --- план -------------------------------------------------------------------

def test_plan_is_read_only_and_reports_repo_install(tmp_path: Path):
    world = _world(tmp_path, legacy=True, repo=True, sudo_ok=True)
    done = _run(world, "--plan")
    assert done.returncode == 0, done.stderr
    plan = json.loads(done.stdout)
    assert plan["action"] == "install" and plan["reason"] == "repo"
    assert plan["package"]["repo"] is True
    assert plan["package"]["name"] == ""
    assert plan["upstream"] == {"tag": "v1.0", "status": "unknown"}
    assert not (world["state"] / "zapret2.install-state").exists()
    assert not (world["cache"] / "zapret2-install.json").exists()
    assert not [line for line in _calls(world) if "pacman -S " in line]
    assert not [line for line in _calls(world) if line.startswith("migrate ")]


def test_plan_on_clean_system_reports_install(tmp_path: Path):
    world = _world(tmp_path, repo=True, sudo_ok=True)
    done = _run(world, "--plan")
    assert done.returncode == 0, done.stderr
    plan = json.loads(done.stdout)
    assert plan["action"] == "install" and plan["reason"] == "repo"
    assert plan["legacy"] is False
    assert plan["package"]["name"] == ""


def test_plan_without_network_reports_unknown_upstream(tmp_path: Path):
    world = _world(tmp_path, legacy=True, repo=True, sudo_ok=True, curl_fail=True)
    done = _run(world, "--plan")
    assert done.returncode == 0, done.stderr
    plan = json.loads(done.stdout)
    assert plan["action"] == "install"
    assert plan["upstream"]["status"] == "unknown"
    assert plan["upstream"]["tag"] == ""


def test_plan_for_deferred_aur_mentions_password(tmp_path: Path):
    world = _world(tmp_path, legacy=True, repo=False, helper="yay", sudo_ok=False)
    plan = json.loads(_run(world, "--plan").stdout)
    assert plan["action"] == "defer" and plan["reason"] == "aur-password"
    assert plan["helper"] == "yay"


# --- install.sh -------------------------------------------------------------

def _install_zapret2_functions() -> str:
    text = INSTALL.read_text(encoding="utf-8")
    start = text.find('ZAPRET2_NOTE=""')
    call = text.find("\ninstall_zapret2\n", start)
    assert start != -1 and call != -1, "в install.sh нет install_zapret2"
    return text[start:call]


def _run_install_zapret2(tmp_path: Path, *, skip: int, plugin_only: int,
                         installer_rc: int = 3) -> tuple[subprocess.CompletedProcess, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "installer.log"
    installer = bindir / "omavpn-zapret2-install"
    installer.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >>"{log}"\n'
        "printf 'zapret2: отложено: тест\\n'\n"
        f"exit {installer_rc}\n",
        encoding="utf-8",
    )
    installer.chmod(0o755)
    script = (
        "set -euo pipefail\n"
        f'HERE="{tmp_path}"\n'
        f"PLUGIN_ONLY={plugin_only}\n"
        f"SKIP_ZAPRET2={skip}\n"
        + _install_zapret2_functions()
        + "\ninstall_zapret2\n"
        + "printf 'NOTE=%s\\n' \"$ZAPRET2_NOTE\"\n"
    )
    done = subprocess.run([BASH, "-c", script], capture_output=True, text=True,
                          timeout=30)
    return done, log.read_text() if log.exists() else ""


def test_install_sh_skips_zapret2_with_flag(tmp_path: Path):
    done, calls = _run_install_zapret2(tmp_path, skip=1, plugin_only=0)
    assert done.returncode == 0, done.stderr
    assert calls == "", "--no-zapret2 не должен запускать установщик пакета"
    assert "пропущен" in done.stdout


def test_install_sh_runs_installer_and_ignores_its_exit_code(tmp_path: Path):
    done, calls = _run_install_zapret2(tmp_path, skip=0, plugin_only=0,
                                       installer_rc=5)
    assert done.returncode == 0, "код установщика zapret2 не ломает install.sh"
    assert "--quiet" in calls
    assert "отложено: тест" in done.stdout, "строка установщика должна попасть в итог"


def test_install_sh_plugin_only_skips_zapret2(tmp_path: Path):
    done, calls = _run_install_zapret2(tmp_path, skip=0, plugin_only=1)
    assert done.returncode == 0, done.stderr
    assert calls == ""


def test_install_help_lists_no_zapret2_and_touches_nothing(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _tools(bindir)
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "PATH": str(bindir)}
    done = subprocess.run([BASH, str(INSTALL), "--help"], capture_output=True,
                          text=True, env=env, timeout=30)
    assert done.returncode == 0, done.stderr
    assert "--no-zapret2" in done.stdout
    assert not (home / ".config").exists()
    assert not (home / ".local").exists()


def test_install_no_root_does_not_call_zapret2_installer(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _tools(bindir)
    home = tmp_path / "home"
    home.mkdir()
    log = tmp_path / "z2.log"
    installer = tmp_path / "fake-z2-install"
    installer.write_text(f'#!/usr/bin/env bash\nprintf x >>"{log}"\n',
                         encoding="utf-8")
    installer.chmod(0o755)
    for name in ("omarchy-shell",):
        _stub(bindir, name, '#!/bin/sh\nexit 0\n')
    _stub(bindir, "omarchy", '#!/bin/sh\nexit 0\n')
    for name in ("sudo", "pkexec", "setcap", "systemctl", "curl"):
        _stub(bindir, name, '#!/bin/sh\nexit 1\n')
    env = {"HOME": str(home), "PATH": str(bindir),
           "OMAVPN_ZAPRET2_INSTALL": str(installer)}
    done = subprocess.run([BASH, str(INSTALL), "--no-root"], capture_output=True,
                          text=True, env=env, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not log.exists(), "--no-root не должен ставить zapret2"


# --- раскладка install.sh/uninstall.sh (статика) ----------------------------

UNINSTALL = REPO_ROOT / "uninstall.sh"

ZAPRET2_SHIPPED_SCRIPTS = (
    "zapret2-state.sh", "zapret2-migrate.sh", "zapret2-wan.sh",
    "zapret-setup.sh", "zapret2-strategy.sh", "zapret2-strategy-install.sh",
    "zapret-env.sh",
)


def test_install_sh_ships_zapret2_installer_and_scripts():
    # install.sh без запуска не проверить: проверяем, что он ставит установщик
    # в ~/.local/bin, семь zapret-скриптов в ~/.local/share/omavpn/zapret,
    # и что режим --no-zapret2 объявлен в разборе аргументов и справке.
    text = INSTALL.read_text(encoding="utf-8")
    assert 'LOCAL_BIN="$HOME_DIR/.local/bin"' in text
    assert 'SHARE="$HOME_DIR/.local/share/omavpn"' in text
    assert '"$LOCAL_BIN/omavpn-zapret2-install"' in text
    assert '"$SHARE/zapret/$name"' in text
    start = text.index("for name in zapret2-state.sh")
    block = text[start:text.index("done", start)]
    for name in ZAPRET2_SHIPPED_SCRIPTS:
        assert name in block, f"{name} не попадает в ~/.local/share/omavpn/zapret"
    assert len(ZAPRET2_SHIPPED_SCRIPTS) == 7
    assert "--no-zapret2) SKIP_ZAPRET2=1" in text
    assert "./install.sh --no-zapret2" in text, "флага нет в справке"


def test_uninstall_sh_removes_zapret2_installer_and_scripts():
    text = UNINSTALL.read_text(encoding="utf-8")
    assert 'rm -f "$HOME_DIR/.local/bin/omavpn-zapret2-install"' in text
    assert 'rm -rf "$HOME_DIR/.local/share/omavpn/zapret"' in text


def test_uninstall_sh_removes_zapret_root_components():
    """Root-компоненты zapret должны сниматься при uninstall (отчёт 4.1.1, п.7).

    Иначе таймеры продолжают гонять подбор стратегии после удаления программы.
    Проверяем, что uninstall.sh перечисляет все файлы обоих установщиков —
    включая новые zapret2-rescan.{service,path} — и гасит юниты до удаления.
    """
    text = UNINSTALL.read_text(encoding="utf-8")
    # Юниты гасятся до удаления файлов, иначе таймер успевает сработать.
    assert "systemctl disable --now" in text
    disable = text.index("systemctl disable --now")
    remove = text.index("remove_root_files \\")
    assert disable < remove, "юниты нужно гасить до remove_root_files"
    # Бинарники обоих установщиков.
    for name in (
        "/usr/local/bin/zapret2-strategy",
        "/usr/local/bin/zapret2-strategy-env.sh",
        "/usr/local/bin/zapret2-strategy-wan.sh",
        "/usr/local/bin/zapret-autotune",
        "/usr/local/bin/zapret-env.sh",
        "/usr/local/bin/zapret-routefix",
    ):
        assert name in text, f"{name} не удаляется при uninstall"
    # Юниты: zapret2-strategy, zapret2-rescan (новые из PR #17), zapret-autotune.
    for unit in (
        "zapret2-strategy.service", "zapret2-strategy.timer",
        "zapret2-rescan.service", "zapret2-rescan.path",
        "zapret-autotune.service", "zapret-autotune.timer",
        "zapret-autotune-rescan.service", "zapret-autotune-rescan.path",
        "zapret-routefix.service",
    ):
        assert f"/etc/systemd/system/{unit}" in text, f"{unit} не удаляется"
    # Drop-in, NM-хуки и конфиг autotune.
    assert "/etc/systemd/system/zapret2.service.d/90-omavpn-wan.conf" in text
    assert "/etc/NetworkManager/dispatcher.d/90-zapret2-strategy" in text
    assert "/etc/NetworkManager/dispatcher.d/90-zapret-autotune" in text
    assert "/etc/zapret-autotune.conf" in text
    # Состояние и метки — только с --purge (данные сохраняются по умолчанию).
    purge = text.index('if [ "$PURGE" = "--purge" ]; then', remove)
    tail = text[purge:]
    assert "/var/lib/omavpn/zapret2-strategy" in tail
    assert "/var/lib/zapret-autotune" in tail
    assert "/etc/omavpn/zapret2.managed" in tail
    assert "/etc/omavpn/zapret2.install-state" in tail
    # На чистой системе root не запрашиваем: блок gated наличием артефактов.
    assert "zapret_root_present" in text
