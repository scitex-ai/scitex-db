"""restore_check.py: the newest dumps are restored for real, counted, and removed.

The server, its dumps and its full copy are real, see `copied_server` in conftest.py.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

BACKUP = Path(__file__).resolve().parents[5] / "src/scitex_db/deploy/postgres/backup"
JOB = "restore_check.py"
NEEDED = [
    "SCITEX_DB_RESTORE_COPIES_HOST",
    "SCITEX_DB_RESTORE_SOURCE_HOST",
    "SCITEX_DB_RESTORE_HOST",
    "SCITEX_DB_RESTORE_FOLDER",
    "SCITEX_DB_RESTORE_PG_BIN",
    "SCITEX_DB_RESTORE_SETS",
    "SCITEX_DB_ALARM_COMMAND",
]


def _stamp(hours_ago: float) -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    return f"{now - datetime.timedelta(hours=hours_ago):%Y%m%dT%H%M%SZ}"


@pytest.fixture
def copies(copied_server, request):
    """A folder of this test alone with the newest dump of `app`, and its settings."""
    folder = copied_server.home / re.sub(r"\W+", "-", request.node.name)
    folder.mkdir()
    for file in (copied_server.home / "dumps").iterdir():
        if file.name.startswith(("app-", "globals-")):
            shutil.copy(file, folder)
    yield folder
    shutil.rmtree(folder)


def _sets(folder: Path) -> dict[str, str]:
    return {"SCITEX_DB_RESTORE_SETS": f"main:{folder.name}:app:jobs.env"}


@pytest.fixture(scope="module")
def good_run(restore_job, tmp_path_factory):
    state = tmp_path_factory.mktemp("good") / "state.json"
    done = restore_job(JOB, "run", SCITEX_DB_RESTORE_STATE=str(state))
    done.state = state
    return done


def test_a_good_copy_passes(good_run):
    # Arrange
    # Act
    code = good_run.code
    # Assert
    assert code == 0, good_run.said


def test_every_table_and_row_is_counted(good_run):
    # Arrange
    wanted = (
        "tables 3 (source now 3, not in the copy 0, gone since 0); rows 1005 of 1005"
    )
    # Act
    said = good_run.said
    # Assert
    assert wanted in said


def test_roles_come_back_although_the_first_role_may_not_sign_in(good_run):
    # Arrange
    wanted = "roles 4 (source 4)"
    # Act
    said = good_run.said
    # Assert
    assert wanted in said


def test_a_good_run_leaves_no_data_behind(good_run):
    # Arrange
    # Act
    left = good_run.left
    # Assert
    assert left == []


def test_a_good_run_raises_no_alarm(good_run):
    # Arrange
    # Act
    alarm = good_run.alarm
    # Assert
    assert alarm == ""


def test_a_good_run_is_recorded_for_the_watch(good_run):
    # Arrange
    # Act
    recorded = json.loads(good_run.state.read_text())["last_success"]
    # Assert
    assert time.time() - recorded < 3600


def test_a_newer_copy_without_a_checksum_file_is_skipped_and_named(restore_job, copies):
    # Arrange
    half = copies / f"app-{_stamp(-1)}.dump"
    half.write_bytes(b"half-written")
    # Act
    done = restore_job(JOB, "run", **_sets(copies))
    # Assert
    assert (done.code, half.name in done.said) == (0, True), done.said


def test_the_alarm_names_the_copy_when_none_has_a_checksum_file(restore_job, copies):
    # Arrange
    next(copies.glob("app-*.sha256")).unlink()
    only = next(copies.glob("app-*.dump"))
    # Act
    done = restore_job(JOB, "run", **_sets(copies))
    # Assert
    assert only.name in done.alarm


def test_a_copy_with_other_bytes_than_its_checksum_fails(restore_job, copies):
    # Arrange
    with open(next(copies.glob("app-*.dump")), "ab") as dump:
        dump.write(b"x")
    # Act
    done = restore_job(JOB, "run", **_sets(copies))
    # Assert
    assert (done.code, "checksum of app differs" in done.alarm) == (3, True)


def test_a_dump_cut_short_before_its_checksum_was_made_fails(restore_job, copies):
    # Arrange
    dump = next(copies.glob("app-*.dump"))
    dump.write_bytes(dump.read_bytes()[: dump.stat().st_size // 2])
    digest = hashlib.sha256(dump.read_bytes()).hexdigest()
    Path(f"{dump}.sha256").write_text(f"{digest}  {dump.name}\n")
    # Act
    done = restore_job(JOB, "run", **_sets(copies))
    # Assert
    assert "errors while restoring" in done.alarm


def test_a_missing_file_with_the_roles_fails(restore_job, copies):
    # Arrange
    next(copies.glob("globals-*")).unlink()
    # Act
    done = restore_job(JOB, "run", **_sets(copies))
    # Assert
    assert "no file with the roles" in done.alarm


def test_an_old_copy_fails(restore_job, copies):
    # Arrange
    old = _stamp(50)
    for file in list(copies.iterdir()):
        name = re.sub(r"\d{8}T\d{6}Z", old, file.name)
        file.rename(copies / name)
    digest = hashlib.sha256((copies / f"app-{old}.dump").read_bytes()).hexdigest()
    (copies / f"app-{old}.dump.sha256").write_text(f"{digest}  app-{old}.dump\n")
    # Act
    done = restore_job(JOB, "run", **_sets(copies))
    # Assert
    assert "the newest copy is 50 hours old" in done.alarm


@pytest.fixture(scope="module")
def run_without_room(restore_job):
    return restore_job(
        JOB,
        "run",
        SCITEX_DB_RESTORE_SETS="main:dumps:slow:jobs.env",
        SCITEX_DB_RESTORE_STOP_FREE_GB="1000000",
    )


def test_a_restore_that_fills_the_disk_is_stopped(run_without_room):
    # Arrange
    # Act
    alarm = run_without_room.alarm
    # Assert
    assert "stopped: less than 1000000 GB free" in alarm


def test_a_stopped_restore_leaves_no_data_behind(run_without_room):
    # Arrange
    # Act
    left = run_without_room.left
    # Assert
    assert left == []


def test_a_restore_that_hangs_and_ignores_the_first_signal_is_removed(tmp_path):
    # Arrange
    folder = tmp_path / "work"
    hangs = "trap '' TERM; cd $W; while :; do sleep 100; done"
    head = f"FOLDER='{folder}' LIMIT=2 GRACE=2\n"
    around = head + (BACKUP / "restore_check_around.sh").read_text()
    # Act
    subprocess.run(["bash", "-c", around], input=hangs, text=True, capture_output=True)
    # Assert
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize("name", NEEDED)
def test_a_missing_setting_stops_with_a_sentence(restore_job, name):
    # Arrange
    # Act
    done = restore_job(JOB, "run", without=name)
    # Assert
    assert (done.code, f"stopped: {name} is not set: " in done.said) == (2, True)


def test_a_set_that_cannot_be_read_stops_with_a_sentence(restore_job):
    # Arrange
    broken = {"SCITEX_DB_RESTORE_SETS": "main:dumps"}
    # Act
    done = restore_job(JOB, "run", **broken)
    # Assert
    assert "cannot read 'main:dumps'" in done.said


def test_an_alarm_command_that_fails_does_not_look_like_a_raised_alarm(restore_job):
    # Arrange
    settings = {"SCITEX_DB_ALARM_COMMAND": "exit 7"}
    # Act
    done = restore_job(JOB, "crashed", **settings)
    # Assert
    assert done.code == 2


def _state(folder: Path, days_ago: float) -> dict[str, str]:
    file = folder / "state.json"
    file.write_text(json.dumps({"last_success": time.time() - days_ago * 86400}))
    return {"SCITEX_DB_RESTORE_STATE": str(file)}


def test_the_watch_is_silent_while_both_are_recent(restore_job, tmp_path):
    # Arrange
    state = _state(tmp_path, days_ago=6)
    # Act
    done = restore_job(JOB, "watch", **state)
    # Assert
    assert (done.code, done.alarm) == (0, ""), done.said


def test_the_watch_reports_restore_tests_that_no_longer_succeed(restore_job, tmp_path):
    # Arrange
    state = _state(tmp_path, days_ago=9)
    # Act
    done = restore_job(JOB, "watch", **state)
    # Assert
    assert "Last good restore: 9 days ago" in done.alarm


def test_the_watch_reports_an_old_full_copy(restore_job, copied_server, tmp_path):
    # Arrange
    old = copied_server.home / "old-basebackups"
    old.mkdir()
    (old / f"base-{_stamp(24 * 9)}.tar.gz").write_bytes(b"older copy")
    check = copied_server.settings["SCITEX_DB_RESTORE_FULL_COPY_CHECK"].replace(
        "set +a;", f"SCITEX_PG_OFFSITE_BASE_PATH={old.name}; set +a;"
    )
    state = _state(tmp_path, days_ago=1)
    # Act
    done = restore_job(JOB, "watch", SCITEX_DB_RESTORE_FULL_COPY_CHECK=check, **state)
    # Assert
    assert (done.code, "is 9 days old (limit 8)" in done.alarm) == (3, True), done.said


def test_the_watch_refuses_to_run_without_the_question_about_the_full_copy(restore_job):
    # Arrange
    name = "SCITEX_DB_RESTORE_FULL_COPY_CHECK"
    # Act
    done = restore_job(JOB, "watch", without=name)
    # Assert
    assert (done.code, f"{name} is not set" in done.said) == (2, True)


@pytest.mark.parametrize("unit", ["restore-check", "restore-watch"])
def test_timers_name_their_time_zone(unit):
    # Arrange
    timer = (BACKUP / f"scitex-pg-{unit}.timer").read_text()
    # Act
    times = re.findall(r"^OnCalendar=(.*)$", timer, re.M)
    # Assert
    assert [t.split()[-1] for t in times] == ["UTC"]


def test_a_shell_reads_the_example_settings_unchanged():
    # Arrange
    example = BACKUP / "restore-check.env.example"
    command = f"set -a; . '{example}'; printf %s \"$SCITEX_DB_ALARM_COMMAND\""
    # Act
    done = subprocess.run(
        ["bash", "-c", command], env={"PATH": os.environ["PATH"]}, capture_output=True
    )
    # Assert
    assert b'"$SCITEX_DB_ALARM_SUBJECT"' in done.stdout
