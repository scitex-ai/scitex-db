"""dump-primary.sh with SCITEX_PG_DUMP_VERIFY=1: a dump ships only when it is readable.

Runs the real script with bash against a real PostgreSQL in a throwaway
container (SCITEX_PG_EXEC = ``docker exec -i <container>``, as the
tenant-store instance does), real pg_dump / pg_restore / rsync / sha256sum.
The offsite host is a second temp directory reached through SCITEX_PG_RSH,
a remote-shell stand-in with ssh's calling convention (HOST CMD...).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "scitex_db"
    / "deploy"
    / "postgres"
    / "backup"
    / "dump-primary.sh"
)
OFFSITE = "pg-backups/test/tenant-store-dumps"
FAKE_RSH = """#!/bin/sh
shift
cd "$FAKE_REMOTE_HOME" || exit 255
exec sh -c "$*"
"""


def _docker_ok() -> bool:
    if shutil.which("docker") is None or shutil.which("rsync") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not _docker_ok(), reason="needs docker and rsync")


@dataclass
class Run:
    returncode: int
    stdout: str
    local: Path
    far: Path


@pytest.fixture(scope="module")
def cluster():
    name = f"scitex-db-dumpverify-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            name,
            "--network",
            "none",
            "-e",
            "POSTGRES_USER=store_admin",
            "-e",
            "POSTGRES_DB=store",
            "-e",
            "POSTGRES_HOST_AUTH_METHOD=trust",
            "postgres:15-alpine",
        ],
        check=True,
        capture_output=True,
    )
    try:
        for _ in range(60):
            ready = subprocess.run(
                [
                    "docker",
                    "exec",
                    name,
                    "pg_isready",
                    "-U",
                    "store_admin",
                    "-d",
                    "store",
                ],
                capture_output=True,
            )
            if ready.returncode == 0:
                break
            time.sleep(1)
        time.sleep(2)
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                name,
                "psql",
                "-U",
                "store_admin",
                "-d",
                "store",
                "-q",
            ],
            input=b"CREATE SCHEMA tenant_u_a; CREATE TABLE tenant_u_a.claims_rows(id int, v text);"
            b"INSERT INTO tenant_u_a.claims_rows SELECT g, 'x' FROM generate_series(1,500) g;",
            check=True,
            capture_output=True,
        )
        yield name
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def _run(root: Path, container: str, min_bytes: str) -> Run:
    local, remote = root / "local", root / "remote"
    remote.mkdir(parents=True)
    rsh = root / "rsh"
    rsh.write_text(FAKE_RSH)
    rsh.chmod(0o755)
    env = {
        **os.environ,
        "SCITEX_PG_EXEC": f"docker exec -i {container}",
        "SCITEX_PG_DUMP_HOST": "/var/run/postgresql",
        "SCITEX_PG_PORT": "5432",
        "SCITEX_PG_DUMP_USER": "store_admin",
        "SCITEX_PG_DUMP_DBS": "store",
        "SCITEX_PG_DUMP_DIR": str(local),
        "SCITEX_PG_OFFSITE_HOST": "far",
        "SCITEX_PG_OFFSITE_DUMP_PATH": OFFSITE,
        "SCITEX_PG_RSH": str(rsh),
        "FAKE_REMOTE_HOME": str(remote),
        "SCITEX_PG_DUMP_VERIFY": "1",
        "SCITEX_PG_DUMP_MIN_BYTES": min_bytes,
    }
    proc = subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True
    )
    return Run(proc.returncode, proc.stdout + proc.stderr, local, remote / OFFSITE)


@pytest.fixture(scope="module")
def good_run(cluster, tmp_path_factory):
    return _run(tmp_path_factory.mktemp("good"), cluster, "1024")


@pytest.fixture(scope="module")
def short_run(cluster, tmp_path_factory):
    return _run(tmp_path_factory.mktemp("short"), cluster, "999999999")


def _names(directory: Path, pattern: str) -> list[str]:
    return sorted(p.name for p in directory.glob(pattern)) if directory.exists() else []


def test_readable_dump_run_exits_zero_with_verified_and_confirmed_lines(good_run):
    # Arrange
    expected = (0, True, True)
    # Act
    observed = (
        good_run.returncode,
        "verified store" in good_run.stdout,
        "CONFIRMED offsite" in good_run.stdout,
    )
    # Assert
    assert observed == expected, good_run.stdout


def test_readable_dump_checksum_verifies_on_the_offsite_copy(good_run):
    # Arrange
    dump = _names(good_run.local, "store-*.dump")[0]
    # Act
    check = subprocess.run(
        ["sha256sum", "-c", f"{dump}.sha256"],
        cwd=good_run.far,
        capture_output=True,
        text=True,
    )
    # Assert
    assert check.returncode == 0, check.stdout + check.stderr + good_run.stdout


def test_dump_below_minimum_fails_the_run_and_leaves_no_artifact(short_run):
    # Arrange
    expected = (1, True, [], [])
    # Act
    observed = (
        short_run.returncode,
        "DUMP UNREADABLE: store" in short_run.stdout,
        _names(short_run.local, "store-*.dump*"),
        _names(short_run.far, "store-*.dump*"),
    )
    # Assert
    assert observed == expected, short_run.stdout
