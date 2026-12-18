#!/usr/bin/env python3
"""Управление демоном snapshotd."""
import os
import re
import subprocess
import sys
from pathlib import Path

import snapshotd

SERVICE = "snapshotd.service"
KEYS = ("source", "target", "frequency", "keep")
USAGE = """Использование: snapshotctl <команда>

  status                  состояние, настройки, последняя копия
  enable                  запустить и включить автозапуск
  disable                 остановить и выключить автозапуск
  restart                 перезапустить
  run                     сделать копию прямо сейчас
  log                     журнал за последний час
  set source <путь>       что копировать
  set target <путь>       куда копировать
  set frequency <время>   как часто: 30s, 15min, 2h, 1d, 1w
  set keep <число>        сколько копий хранить, 0 - все"""


def need_root():
    """Перезапускает команду через sudo, если прав не хватает."""
    if os.geteuid() != 0:
        script = os.path.realpath(__file__)
        os.execvp("sudo", ["sudo", sys.executable, script, *sys.argv[1:]])


def systemctl(*args):
    return subprocess.run(["systemctl", *args]).returncode


def ask_systemctl(command):
    result = subprocess.run(["systemctl", command, SERVICE], capture_output=True, text=True)
    return result.stdout.strip() or "неизвестно"


def set_value(key, value):
    """Сначала проверяет новое значение и только потом меняет конфиг."""
    key = key.upper()
    if "\n" in value:
        raise ValueError("значение должно быть одной строкой")
    values = snapshotd.read_config(snapshotd.CONFIG)
    values[key] = value
    snapshotd.check_config(values)
    if key == "SOURCE" and not Path(value).is_dir():
        raise ValueError(f"нет такого каталога: {value}")

    text = snapshotd.CONFIG.read_text(encoding="utf-8")
    line = f"{key}={value}"
    text, count = re.subn(rf"^{key}=.*$", lambda _: line, text, flags=re.M)
    if not count:
        text = text.rstrip("\n") + f"\n{line}\n"
    snapshotd.CONFIG.write_text(text, encoding="utf-8")


def show_status():
    print("Демон:          ", ask_systemctl("is-active"))
    print("Автозапуск:     ", ask_systemctl("is-enabled"))
    values = snapshotd.read_config(snapshotd.CONFIG)
    for key in KEYS:
        print(f"{key.upper() + ':':<17}{values.get(key.upper(), '-')}")
    config = snapshotd.check_config(values)
    backups = snapshotd.list_backups(config["target"])
    print("Копий:          ", len(backups))
    print("Последняя копия:", backups[-1][1] if backups else "ещё нет")
    print("\nПоследние записи журнала:", flush=True)
    subprocess.run(["journalctl", "-t", "snapshotd", "-n", "5", "--no-pager", "-q"])


def main():
    args = sys.argv[1:]
    try:
        if args == ["status"]:
            show_status()
        elif args in (["enable"], ["disable"]):
            need_root()
            return systemctl(args[0], "--now", SERVICE)
        elif args == ["restart"]:
            need_root()
            return systemctl("restart", SERVICE)
        elif args == ["run"]:
            script = Path(__file__).resolve().with_name("snapshotd.py")
            return subprocess.run([sys.executable, str(script), "--once"]).returncode
        elif args == ["log"]:
            need_root()
            return subprocess.run(["journalctl", "-t", "snapshotd", "--since", "1 hour ago"]).returncode
        elif len(args) == 3 and args[0] == "set" and args[1] in KEYS:
            need_root()
            set_value(args[1], args[2])
            print(f"{args[1].upper()}={args[2]}")
            return systemctl("try-restart", SERVICE)
        else:
            print(USAGE)
            return 0 if args in (["help"], ["-h"], ["--help"]) else 1
    except (OSError, ValueError) as error:
        print(f"snapshotctl: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
