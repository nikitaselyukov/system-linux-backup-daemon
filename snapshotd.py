#!/usr/bin/env python3
"""Демон резервного копирования."""
import logging
import logging.handlers
import os
import re
import shutil
import signal
import stat
import sys
import time
from datetime import datetime
from pathlib import Path

CONFIG = Path("/etc/snapshotd/snapshotd.conf")
STAMP = "%Y-%m-%d_%H-%M-%S"
UNITS = {"s": 1, "min": 60, "h": 3600, "d": 86400, "w": 604800}
MIN_FREQUENCY = 10
RETRY = 60
FORBIDDEN = ("/proc", "/sys", "/dev")

log = logging.getLogger("snapshotd")


def parse_frequency(text):
    """'15min' -> 900 секунд."""
    match = re.fullmatch(r"(\d+)(s|min|h|d|w)", text)
    if not match:
        raise ValueError(f"неверная частота '{text}', примеры: 30s, 15min, 2h, 1d, 1w")
    seconds = int(match[1]) * UNITS[match[2]]
    if seconds < MIN_FREQUENCY:
        raise ValueError(f"частота не может быть меньше {MIN_FREQUENCY}s")
    return seconds


def check_paths(source, target):
    for name, path in (("SOURCE", source), ("TARGET", target)):
        if not path.is_absolute():
            raise ValueError(f"{name}: нужен абсолютный путь, а указан '{path}'")
        real = path.resolve()
        if real == Path("/") or any(real.is_relative_to(bad) for bad in FORBIDDEN):
            raise ValueError(f"{name}: системный каталог {real} использовать нельзя")
    # Иначе копия будет копировать саму себя
    if target.resolve().is_relative_to(source.resolve()):
        raise ValueError("TARGET не может совпадать с SOURCE или лежать внутри него")


def read_config(path):
    """Читает строки КЛЮЧ=значение, комментарии пропускает."""
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def check_config(values):
    """Проверяет настройки и переводит их в нужные типы."""
    for key in ("SOURCE", "TARGET", "FREQUENCY"):
        if not values.get(key):
            raise ValueError(f"в конфиге не указан {key}")
    keep = values.get("KEEP", "0")
    if not keep.isdecimal():
        raise ValueError(f"KEEP должен быть целым числом, а указано '{keep}'")
    source, target = Path(values["SOURCE"]), Path(values["TARGET"])
    check_paths(source, target)
    return {"source": source, "target": target, "keep": int(keep),
            "frequency": parse_frequency(values["FREQUENCY"])}


def list_backups(target):
    """Готовые копии от старых к новым. Посторонние папки не трогаем."""
    result = []
    if target.is_dir():
        for path in target.iterdir():
            try:
                result.append((datetime.strptime(path.name, STAMP), path))
            except ValueError:
                continue
    return sorted(result)


def skip_special(folder, names):
    """Сокеты, каналы и устройства скопировать нельзя, пропускаем их."""
    skipped = []
    for name in names:
        try:
            mode = os.lstat(os.path.join(folder, name)).st_mode
        except FileNotFoundError:
            continue
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            skipped.append(name)
    return skipped


def is_unchanged(path, old):
    """Файл тот же, если совпали размер, время изменения и права."""
    if os.path.realpath(old) != old or not os.path.isfile(old):
        return False
    new_stat, old_stat = os.stat(path), os.stat(old)
    return ((new_stat.st_size, new_stat.st_mtime_ns, new_stat.st_mode)
            == (old_stat.st_size, old_stat.st_mtime_ns, old_stat.st_mode))


def copy_files(source, temp, previous):
    """Изменённые файлы копирует, на остальные ставит жёсткие ссылки из прошлой копии."""
    count = {"copied": 0, "linked": 0}

    def copy_one(path, destination):
        if previous:
            old = os.path.join(previous, os.path.relpath(path, source))
            if is_unchanged(path, old):
                try:
                    os.link(old, destination)
                    count["linked"] += 1
                    return
                except OSError:
                    pass    # файловая система без жёстких ссылок, копируем как обычно
        shutil.copy2(path, destination)
        count["copied"] += 1

    shutil.copytree(source, temp, symlinks=True, ignore=skip_special,
                    copy_function=copy_one, dirs_exist_ok=True)
    return count


def make_backup(config):
    source, target = config["source"], config["target"]
    if not source.is_dir():
        raise ValueError(f"нет исходного каталога {source}")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)

    stamp = datetime.now().strftime(STAMP)
    final = target / stamp
    temp = target / f".{stamp}.tmp"
    if final.exists():
        raise ValueError(f"копия {final} уже существует")
    backups = list_backups(target)
    previous = os.path.realpath(backups[-1][1]) if backups else None
    temp.mkdir(mode=0o700)
    try:
        count = copy_files(source, temp, previous)
        temp.chmod(0o700)
        # Имя без .tmp копия получает, только когда скопировано всё
        temp.rename(final)
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    log.info("копия создана: %s -> %s, скопировано файлов: %d, без изменений: %d",
             source, final, count["copied"], count["linked"])

    if config["keep"]:
        for _, old in list_backups(target)[:-config["keep"]]:
            shutil.rmtree(old)
            log.info("старая копия удалена: %s", old)
    return final


def seconds_to_next(config, now=None):
    """Сколько ждать до следующей копии. Если копий ещё нет, то 0."""
    backups = list_backups(config["target"])
    if not backups:
        return 0
    passed = ((now or datetime.now()) - backups[-1][0]).total_seconds()
    return min(max(config["frequency"] - passed, 0), config["frequency"])


def remove_unfinished(target):
    """Остатки копий, прерванных выключением компьютера."""
    if target.is_dir():
        for path in target.glob(".????-??-??_??-??-??.tmp"):
            shutil.rmtree(path, ignore_errors=True)
            log.warning("удалена незаконченная копия: %s", path)


def run_daemon():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    log.info("демон запущен")
    cleaned = False
    try:
        while True:
            try:
                config = check_config(read_config(CONFIG))
                if not cleaned:
                    remove_unfinished(config["target"])
                    cleaned = True
                wait = seconds_to_next(config)
                if wait > 0:
                    time.sleep(wait)
                make_backup(config)
            except (OSError, ValueError) as error:
                log.error("ошибка: %s. Повтор через %d с", error, RETRY)
                time.sleep(RETRY)
    finally:
        log.info("демон остановлен")


def setup_logging():
    """Пишем в системный журнал, а при ручном запуске ещё и в терминал."""
    log.setLevel(logging.INFO)
    if os.path.exists("/dev/log"):
        handler = logging.handlers.SysLogHandler("/dev/log")
        handler.ident = "snapshotd: "
        log.addHandler(handler)
    if sys.stderr.isatty() or not log.handlers:
        log.addHandler(logging.StreamHandler())


def main():
    setup_logging()
    if sys.argv[1:] == ["--once"]:
        try:
            make_backup(check_config(read_config(CONFIG)))
        except (OSError, ValueError) as error:
            log.error("ошибка: %s", error)
            sys.exit(1)
    else:
        run_daemon()


if __name__ == "__main__":
    main()
