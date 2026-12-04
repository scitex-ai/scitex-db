"""scitex-pg-dump@.{service,timer}: one dump script, one unit pair per cluster.

The template must stay the same lane as the fleet primary's unit (same
script, same self-bound, same OnFailure alert) while taking every per-cluster
value from its own env file and log. Its timer has no default schedule, so an
instance without a schedule drop-in must be refused by systemd itself.
"""

from __future__ import annotations

import configparser
import shutil
import subprocess
from pathlib import Path

import pytest

BACKUP_DIR = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "scitex_db"
    / "deploy"
    / "postgres"
    / "backup"
)
SINGLETON = BACKUP_DIR / "scitex-pg-dump.service"
TEMPLATE = BACKUP_DIR / "scitex-pg-dump@.service"
TEMPLATE_TIMER = BACKUP_DIR / "scitex-pg-dump@.timer"
ALERT = BACKUP_DIR / "scitex-pg-backup-alert@.service"


def read_unit(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str  # systemd keys are case-sensitive
    parser.read_string(path.read_text())
    return parser


# --- the template is the same lane as the primary's unit --------------------


def test_template_runs_the_same_script_bound_and_alert_as_the_primary_unit():
    # Arrange
    singleton = read_unit(SINGLETON)
    template = read_unit(TEMPLATE)

    # Act
    observed = (
        template["Service"]["ExecStart"],
        template["Service"]["Type"],
        template["Unit"]["OnFailure"],
    )

    # Assert
    assert observed == (
        singleton["Service"]["ExecStart"],
        singleton["Service"]["Type"],
        singleton["Unit"]["OnFailure"],
    )


def test_template_takes_env_and_log_from_the_instance_name():
    # Arrange
    template = read_unit(TEMPLATE)

    # Act
    observed = (
        template["Service"]["EnvironmentFile"],
        template["Service"]["StandardOutput"],
        template["Service"]["StandardError"],
    )

    # Assert
    assert observed == (
        "%h/.scitex/pg/dump-%i.env",
        "append:%h/.scitex/pg/logs/dump-%i.log",
        "append:%h/.scitex/pg/logs/dump-%i.log",
    )


def test_template_timer_has_no_default_schedule_and_targets_its_instance():
    # Arrange
    timer = read_unit(TEMPLATE_TIMER)

    # Act
    observed = (
        "OnCalendar" in timer["Timer"],
        timer["Timer"]["Unit"],
        timer["Timer"]["Persistent"],
    )

    # Assert
    assert observed == (False, "scitex-pg-dump@%i.service", "true")


# --- systemd itself enforces the schedule drop-in ---------------------------

needs_systemd = pytest.mark.skipif(
    shutil.which("systemd-analyze") is None, reason="systemd-analyze not installed"
)


def verify_instance(unit_dir: Path) -> subprocess.CompletedProcess:
    for src in (TEMPLATE, TEMPLATE_TIMER, ALERT):
        shutil.copy(src, unit_dir / src.name)
    # --user needs a runtime dir to start its offline manager; CI runners
    # often have none, so give it a private one.
    runtime = unit_dir.parent / "run"
    runtime.mkdir(mode=0o700, exist_ok=True)
    return subprocess.run(
        [
            "systemd-analyze",
            "--user",
            "verify",
            str(unit_dir / "scitex-pg-dump@example.timer"),
        ],
        env={
            "SYSTEMD_UNIT_PATH": f"{unit_dir}:",
            "XDG_RUNTIME_DIR": str(runtime),
            "HOME": str(unit_dir.parent),
            "PATH": "/usr/bin:/bin",
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


@needs_systemd
def test_instance_without_schedule_drop_in_is_refused_by_systemd(tmp_path):
    # Arrange
    unit_dir = tmp_path / "units"
    unit_dir.mkdir()

    # Act
    result = verify_instance(unit_dir)

    # Assert
    assert (result.returncode != 0, "lacks value setting" in result.stderr) == (
        True,
        True,
    ), result.stderr


@needs_systemd
def test_instance_with_schedule_drop_in_verifies(tmp_path):
    # Arrange
    unit_dir = tmp_path / "units"
    drop_in = unit_dir / "scitex-pg-dump@example.timer.d"
    drop_in.mkdir(parents=True)
    (drop_in / "schedule.conf").write_text("[Timer]\nOnCalendar=*-*-* 16:45:00 UTC\n")

    # Act
    result = verify_instance(unit_dir)

    # Assert
    assert result.returncode == 0, result.stderr
