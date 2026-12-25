"""basebackup-primary.sh: a full copy counts only when it is whole and confirmed offsite.

Runs the real script with bash against a real PostgreSQL in a throwaway
container. The offsite host is a second temp directory reached through
SCITEX_PG_RSH, a remote-shell stand-in with ssh's calling convention
(HOST CMD...).
"""

from __future__ import annotations

import datetime
import os
import shutil
import subprocess
import tarfile
import time
import uuid
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "src/scitex_db/deploy/postgres/backup/basebackup-primary.sh"
)
OFFSITE = "pg-backups/test/basebackups"
FAKE_RSH = """#!/bin/sh
shift
cd "$FAKE_REMOTE_HOME" || exit 255
exec sh -c "$*"
"""


def _docker_ok() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


needs_docker = pytest.mark.skipif(not _docker_ok(), reason="needs docker")


@pytest.fixture(scope="module")
def cluster():
    name = f"scitex-db-basebackup-{uuid.uuid4().hex[:8]}"
    settings = ["-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-e", "POSTGRES_USER=copier"]
    subprocess.run(
        ["docker", "run", "-d", "--name", name, "--network", "none"]
        + settings
        + ["postgres:15-alpine"],
        check=True,
        capture_output=True,
    )
    try:
        # Over TCP: the server that runs during initialisation has no TCP port.
        ready = [
            "docker",
            "exec",
            name,
            "pg_isready",
            "-h",
            "127.0.0.1",
            "-U",
            "copier",
        ]
        for _ in range(60):
            if subprocess.run(ready, capture_output=True).returncode == 0:
                break
            time.sleep(1)
        yield name
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)


@pytest.fixture
def lane(tmp_path):
    """Run the script; returns a callable and the two folders."""
    far_home = tmp_path / "far"
    far_home.mkdir()
    rsh = tmp_path / "rsh"
    rsh.write_text(FAKE_RSH)
    rsh.chmod(0o755)
    local = tmp_path / "local"

    def run(*args, container="no-such-container", **more):
        env = {
            **os.environ,
            "FAKE_REMOTE_HOME": str(far_home),
            "SCITEX_PG_RSH": str(rsh),
            "SCITEX_PG_OFFSITE_HOST": "far",
            "SCITEX_PG_OFFSITE_BASE_PATH": OFFSITE,
            "SCITEX_PG_EXEC": f"docker exec {container}",
            "SCITEX_PG_BASE_DIR": str(local),
            "SCITEX_PG_BASE_USER": "copier",
            "SCITEX_PG_PORT": "5432",
            **more,
        }
        return subprocess.run(
            ["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True
        )

    run.local = local
    run.far = far_home / OFFSITE
    return run


def _put_copy(folder: Path, age_days: float) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    made = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
        days=age_days
    )
    path = folder / f"base-{made:%Y%m%dT%H%M%SZ}.tar.gz"
    path.write_bytes(b"older copy")
    return path


@needs_docker
def test_copy_arrives_offsite_with_the_same_bytes(cluster, lane):
    # Arrange
    # Act
    lane(container=cluster)
    # Assert
    near = [p.read_bytes() for p in lane.local.glob("base-*.tar.gz")]
    assert near == [p.read_bytes() for p in lane.far.glob("base-*.tar.gz")] != []


@needs_docker
def test_a_database_name_for_a_pooler_does_not_disturb_the_copy(cluster, lane):
    # Arrange
    name = {"SCITEX_PG_BASE_DBNAME": "only_the_pooler_reads_this"}
    # Act
    done = lane(container=cluster, **name)
    # Assert
    assert done.returncode == 0, done.stdout + done.stderr


@needs_docker
def test_a_server_with_thousands_of_files_can_be_copied(cluster, lane):
    # Arrange
    many = (
        "do $$ begin for i in 1..5000 loop "
        "execute format('create table many_%s (n int)', i); "
        "if i % 500 = 0 then commit; end if; end loop; end $$"
    )
    client = ["docker", "exec", cluster, "psql", "-h", "127.0.0.1", "-U", "copier"]
    subprocess.run(client + ["-qc", "create database many"], check=True)
    subprocess.run(client + ["-d", "many", "-qc", many], check=True)
    # Act
    done = lane(container=cluster)
    subprocess.run(client + ["-qc", "drop database many"], check=True)
    # Assert
    assert done.returncode == 0, done.stdout + done.stderr


@needs_docker
def test_copy_carries_the_wal_it_needs_to_start(cluster, lane):
    # Arrange
    lane(container=cluster)
    copy = next(lane.far.glob("base-*.tar.gz"))
    # Act
    with tarfile.open(copy) as archive:
        names = [n.removeprefix("./") for n in archive.getnames()]
    # Assert
    assert any(n.startswith("pg_wal/0") for n in names)


@needs_docker
def test_only_the_owner_can_read_the_offsite_copy(cluster, lane):
    # Arrange
    # Act
    lane(container=cluster)
    # Assert
    copy = next(lane.far.glob("base-*.tar.gz"))
    assert (copy.stat().st_mode & 0o077, lane.far.stat().st_mode & 0o077) == (0, 0)


@needs_docker
def test_newest_three_offsite_copies_stay(cluster, lane):
    # Arrange
    old = [_put_copy(lane.far, days) for days in (28, 21, 14, 7)]
    # Act
    lane(container=cluster)
    # Assert
    assert [p.exists() for p in old] == [False, False, True, True]


@needs_docker
def test_files_with_other_names_are_never_pruned(cluster, lane):
    # Arrange
    for days in (28, 21, 14, 7):
        _put_copy(lane.far, days)
    other = lane.far / "base-by-hand.tgz"
    other.write_bytes(b"kept by a person")
    # Act
    lane(container=cluster)
    # Assert
    assert other.exists()


def test_failed_copy_fails_the_run(lane):
    # Arrange
    # Act
    result = lane()
    # Assert
    assert result.returncode == 1


def test_failed_copy_prunes_nothing(lane):
    # Arrange
    old = [_put_copy(lane.far, days) for days in (28, 21, 14, 7)]
    # Act
    lane()
    # Assert
    assert all(p.exists() for p in old)


def test_failed_copy_leaves_no_file_behind(lane):
    # Arrange
    # Act
    lane()
    # Assert
    assert list(lane.local.iterdir()) == []


@pytest.mark.parametrize("age_days, code", [(1, 0), (9, 1)])
def test_age_check_judges_the_newest_offsite_copy(lane, age_days, code):
    # Arrange
    _put_copy(lane.far, 40)
    _put_copy(lane.far, age_days)
    # Act
    result = lane("--check-age")
    # Assert
    assert result.returncode == code


def test_age_check_fails_when_there_is_no_copy(lane):
    # Arrange
    lane.far.mkdir(parents=True)
    # Act
    result = lane("--check-age")
    # Assert
    assert result.returncode == 1
