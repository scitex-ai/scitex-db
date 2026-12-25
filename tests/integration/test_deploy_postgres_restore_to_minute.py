"""restore-to-minute.sh: the full copy plus the archived WAL give the server of a moment.

The server, its full copy and its WAL archive are real, see `copied_server` in
tests/scitex_db/deploy/postgres/backup/conftest.py: 1005 rows are in the copy, one more was written before the moment, and
1001 were deleted after it.
"""

from __future__ import annotations

import datetime
import shutil

import pytest

from tests.scitex_db.deploy.postgres.backup.conftest import (  # noqa: F401
    copied_server,
    restore_job,
)

# ruff: noqa: F811  (the arguments below are the fixtures imported above)
JOB = "restore-to-minute.sh"
NEEDED = [
    "SCITEX_DB_RESTORE_COPIES_HOST",
    "SCITEX_DB_RESTORE_BASE_PATH",
    "SCITEX_DB_RESTORE_WAL_PATH",
    "SCITEX_DB_RESTORE_FOLDER",
    "SCITEX_DB_RESTORE_PG_BIN",
    "SCITEX_DB_RESTORE_ROLE",
]


@pytest.fixture(scope="module")
def restored(restore_job, copied_server):
    return restore_job(JOB, copied_server.moment)


def test_the_server_is_as_it_was_at_the_moment(restored):
    # Arrange
    wanted = "app: 2 tables, 1006 rows"
    # Act
    said = restored.said
    # Assert
    assert wanted in said


def test_a_restore_to_the_moment_ends_with_success(restored):
    # Arrange
    # Act
    code = restored.code
    # Assert
    assert code == 0, restored.said


def test_a_restore_to_the_moment_leaves_no_data_behind(restored):
    # Arrange
    # Act
    left = restored.left
    # Assert
    assert left == []


def test_the_restore_can_be_started_from_another_host(restore_job, copied_server):
    # Arrange
    moment = copied_server.moment
    # Act
    done = restore_job("start-restore-to-minute.sh", moment)
    # Assert
    assert (done.code, "app: 2 tables, 1006 rows" in done.said) == (0, True), done.said


def test_a_full_copy_without_a_checksum_file_is_skipped_and_named(
    restore_job, copied_server
):
    # Arrange
    folder = copied_server.home / "half-basebackups"
    shutil.copytree(copied_server.home / "basebackups", folder)
    whole = next(folder.glob("base-*.tar.gz"))
    made = datetime.datetime.strptime(whole.name, "base-%Y%m%dT%H%M%SZ.tar.gz")
    second = datetime.timedelta(seconds=1)
    half = folder / f"base-{made + second:%Y%m%dT%H%M%SZ}.tar.gz"
    half.write_bytes(b"half-written")
    # Act
    done = restore_job(
        JOB, copied_server.moment, SCITEX_DB_RESTORE_BASE_PATH=folder.name
    )
    # Assert
    named = f"skipped, no checksum file: {half.name}" in done.said
    assert (done.code, named) == (0, True), done.said


def test_a_moment_after_the_last_archived_change_fails(restore_job):
    # Arrange
    later = "2099-01-01 00:00:00+00"
    # Act
    done = restore_job(JOB, later)
    # Assert
    assert "recovery ended before configured recovery target was reached" in done.said


def test_a_moment_before_every_full_copy_fails(restore_job):
    # Arrange
    before = "2020-01-01 00:00:00+00"
    # Act
    done = restore_job(JOB, before)
    # Assert
    assert (done.code, "no full copy with a checksum file" in done.said) == (1, True)


def test_a_moment_without_a_time_zone_is_refused(restore_job):
    # Arrange
    bare = "2030-01-31 09:45:00"
    # Act
    done = restore_job(JOB, bare)
    # Assert
    assert (done.code, "with its time zone" in done.said) == (2, True)


@pytest.mark.parametrize("name", NEEDED)
def test_a_missing_setting_stops_with_a_sentence(restore_job, copied_server, name):
    # Arrange
    # Act
    done = restore_job(JOB, copied_server.moment, without=name)
    # Assert
    assert (done.code != 0, f"{name}: is not set: " in done.said) == (True, True)
