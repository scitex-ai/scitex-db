"""dump-primary.sh: how long copies stay on the second machine.

Runs the real script with bash. The database client is a small stand-in program
(SCITEX_PG_EXEC is a command prefix by contract); the second machine is another
temp directory behind SCITEX_PG_RSH, as in test_deploy_postgres_dump_verify.py.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "src/scitex_db/deploy/postgres/backup/dump-primary.sh"
)
OFFSITE = "pg-backups/test"
RSH = """#!/bin/sh
shift
cd "$FAKE_REMOTE_HOME" || exit 255
exec sh -c "$*"
"""
CLIENT = """#!/bin/sh
[ -n "$CLIENT_FAILS" ] && exit 1
echo content
"""

pytestmark = pytest.mark.skipif(shutil.which("rsync") is None, reason="needs rsync")


def _name(days, db="store", end="dump"):
    taken = datetime.now(timezone.utc) - timedelta(days=days)
    return f"{db}-{taken:%Y%m%dT%H%M%SZ}.{end}"


OLD = [_name(91), _name(91, end="dump.sha256"), _name(120, "globals", "sql")]
YOUNG = [_name(88), _name(3, "globals", "sql")]
OTHERS = [_name(200, "somebody"), "store-2020-01-01.dump", "notes.txt"]


@pytest.fixture
def run(tmp_path):
    far = tmp_path / "remote" / OFFSITE
    far.mkdir(parents=True)
    for name in OLD + YOUNG + OTHERS:
        (far / name).write_text("x")
    for name, text in (("rsh", RSH), ("client", CLIENT)):
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)

    def _run(*args, **extra):
        env = {
            **os.environ,
            "SCITEX_PG_EXEC": str(tmp_path / "client"),
            "SCITEX_PG_DUMP_DBS": "store",
            "SCITEX_PG_DUMP_DIR": str(tmp_path / "local"),
            "SCITEX_PG_OFFSITE_HOST": "far",
            "SCITEX_PG_OFFSITE_DUMP_PATH": OFFSITE,
            "SCITEX_PG_RSH": str(tmp_path / "rsh"),
            "FAKE_REMOTE_HOME": str(tmp_path / "remote"),
            **extra,
        }
        done = subprocess.run(
            ["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True
        )
        return done, {path.name for path in far.iterdir()}

    return _run


def test_without_the_setting_nothing_is_removed(run):
    # Arrange
    before = set(OLD + YOUNG + OTHERS)
    # Act
    _done, there = run()
    # Assert
    assert before <= there


def test_old_copies_of_this_instance_go(run):
    # Arrange
    days = "89"
    # Act
    done, there = run(SCITEX_PG_OFFSITE_KEEP_DAYS=days)
    # Assert
    assert (done.returncode, there & set(OLD)) == (0, set()), done.stdout


def test_younger_copies_and_other_files_stay(run):
    # Arrange
    days = "89"
    # Act
    _done, there = run(SCITEX_PG_OFFSITE_KEEP_DAYS=days)
    # Assert
    assert set(YOUNG + OTHERS) <= there


def test_a_run_whose_dump_failed_removes_nothing(run):
    # Arrange
    failing = {"CLIENT_FAILS": "1", "SCITEX_PG_OFFSITE_KEEP_DAYS": "89"}
    # Act
    done, there = run(**failing)
    # Assert
    assert (done.returncode, set(OLD) <= there) == (1, True)


def test_the_dry_run_names_them_and_changes_nothing(run):
    # Arrange
    before = set(OLD + YOUNG + OTHERS)
    # Act
    done, there = run("--offsite-dry-run", SCITEX_PG_OFFSITE_KEEP_DAYS="89")
    # Assert
    assert (there, f"would remove {len(OLD)} file(s)" in done.stdout) == (before, True)
