"""A real, throw-away PostgreSQL server for the tests in this folder."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


def _server_programs():
    """Folder with initdb and pg_ctl, or None."""
    found = shutil.which("initdb")
    folders = [Path(found).parent] if found else []
    folders += sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True)
    for folder in folders:
        if (folder / "initdb").exists() and (folder / "pg_ctl").exists():
            return folder
    return None


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    programs = _server_programs()
    if programs is None:
        pytest.skip("no PostgreSQL server programs")
    root = tmp_path_factory.mktemp("pg")
    data = root / "data"
    # A socket path has a length limit, so the socket goes to a short folder.
    socket = Path(subprocess.check_output(["mktemp", "-d", "/tmp/pgXXXXXX"], text=True).strip())
    subprocess.run(
        [programs / "initdb", "-D", data, "-U", "tester", "-A", "trust", "--no-sync"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [programs / "pg_ctl", "-D", data, "-w", "-l", root / "log"]
        + ["-o", f"-k {socket} -c listen_addresses='' -c fsync=off", "start"],
        check=True,
        capture_output=True,
    )
    yield str(socket)
    subprocess.run(
        [programs / "pg_ctl", "-D", data, "-m", "immediate", "stop"],
        check=True,
        capture_output=True,
    )
    shutil.rmtree(socket, ignore_errors=True)
