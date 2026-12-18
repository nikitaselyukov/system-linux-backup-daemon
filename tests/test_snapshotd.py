import os
import stat
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import snapshotctl
import snapshotd


@pytest.fixture
def config(tmp_path):
    source = tmp_path / "source"
    (source / "sub").mkdir(parents=True)
    (source / "a.txt").write_text("a")
    (source / "sub" / "b.txt").write_text("b")
    return {"source": source, "target": tmp_path / "target", "keep": 0, "frequency": 60}


@pytest.fixture
def config_file(config, tmp_path, monkeypatch):
    path = tmp_path / "snapshotd.conf"
    path.write_text(f"# комментарий\nSOURCE={config['source']}\n"
                    f"TARGET={config['target']}\nFREQUENCY=15min\n")
    monkeypatch.setattr(snapshotd, "CONFIG", path)
    return path


@pytest.mark.parametrize("text, seconds", [
    ("30s", 30), ("15min", 900), ("2h", 7200), ("1d", 86400), ("1w", 604800)])
def test_frequency(text, seconds):
    assert snapshotd.parse_frequency(text) == seconds


@pytest.mark.parametrize("text", ["", "banana", "15", "-5min", "1s"])
def test_bad_frequency(text):
    with pytest.raises(ValueError):
        snapshotd.parse_frequency(text)


def test_backup_copies_everything(config):
    backup = snapshotd.make_backup(config)
    assert (backup / "a.txt").read_text() == "a"
    assert (backup / "sub" / "b.txt").read_text() == "b"
    assert stat.S_IMODE(backup.stat().st_mode) == 0o700


def test_broken_symlink_and_fifo_do_not_stop_backup(config):
    (config["source"] / "link").symlink_to("/no/such/file")
    os.mkfifo(config["source"] / "pipe")
    backup = snapshotd.make_backup(config)
    assert (backup / "link").is_symlink()
    assert not (backup / "pipe").exists()


def test_only_changed_files_are_copied(config):
    first = snapshotd.make_backup(config)
    old = first.rename(config["target"] / "2026-01-01_00-00-00")
    (config["source"] / "a.txt").write_text("changed")
    new = snapshotd.make_backup(config)
    assert (new / "sub" / "b.txt").samefile(old / "sub" / "b.txt")
    assert (new / "a.txt").read_text() == "changed"
    assert (old / "a.txt").read_text() == "a"
    snapshotd.shutil.rmtree(old)
    assert (new / "sub" / "b.txt").read_text() == "b"


def test_does_not_link_to_source_through_symlink(config):
    old = config["target"] / "2026-01-01_00-00-00"
    old.mkdir(parents=True)
    (old / "sub").symlink_to(config["source"] / "sub")
    new = snapshotd.make_backup(config)
    assert not (new / "sub" / "b.txt").samefile(config["source"] / "sub" / "b.txt")


def test_failed_backup_leaves_nothing(config, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("диск заполнен")
    monkeypatch.setattr(snapshotd.shutil, "copytree", fail)
    with pytest.raises(OSError):
        snapshotd.make_backup(config)
    assert list(config["target"].iterdir()) == []


def test_missing_source(config, tmp_path):
    config["source"] = tmp_path / "nope"
    with pytest.raises(ValueError):
        snapshotd.make_backup(config)


def test_target_inside_source(tmp_path):
    with pytest.raises(ValueError):
        snapshotd.check_paths(tmp_path, tmp_path / "Backups")
    with pytest.raises(ValueError):
        snapshotd.check_paths(tmp_path, tmp_path)


@pytest.mark.parametrize("path", ["/", "/proc", "/dev/shm"])
def test_system_folders_are_forbidden(tmp_path, path):
    with pytest.raises(ValueError):
        snapshotd.check_paths(Path(path), tmp_path)
    with pytest.raises(ValueError):
        snapshotd.check_paths(tmp_path, Path(path))


def test_old_backups_are_removed(config):
    for day in (1, 2, 3):
        (config["target"] / f"2026-01-0{day}_00-00-00").mkdir(parents=True)
    (config["target"] / "my_photos").mkdir()
    config["keep"] = 2
    snapshotd.make_backup(config)
    names = [path.name for _, path in snapshotd.list_backups(config["target"])]
    assert len(names) == 2 and names[0] == "2026-01-03_00-00-00"
    assert (config["target"] / "my_photos").exists()


def test_seconds_to_next(config):
    assert snapshotd.seconds_to_next(config) == 0
    (config["target"] / "2026-01-01_12-00-00").mkdir(parents=True)
    assert snapshotd.seconds_to_next(config, datetime(2026, 1, 1, 12, 0, 20)) == 40
    assert snapshotd.seconds_to_next(config, datetime(2026, 1, 2)) == 0


def test_set_value(config_file):
    snapshotctl.set_value("frequency", "2h")
    snapshotctl.set_value("keep", "5")
    values = snapshotd.read_config(config_file)
    assert values["FREQUENCY"] == "2h" and values["KEEP"] == "5"
    assert config_file.read_text().startswith("# комментарий")


@pytest.mark.parametrize("key, value", [
    ("frequency", "banana"), ("source", "not/absolute"), ("source", "/no/such/dir"), ("keep", "-1")])
def test_bad_value_does_not_change_config(config_file, key, value):
    before = config_file.read_text()
    with pytest.raises(ValueError):
        snapshotctl.set_value(key, value)
    assert config_file.read_text() == before
