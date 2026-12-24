"""A test run must not touch the site that may be running on the same PC."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import pytest

from app.config import settings
from app.deployment import config_path


def test_the_app_keeps_its_data_in_a_folder_made_for_the_run():
    folder = Path(os.environ["PROGRAMDATA"]).resolve()
    assert folder.name.startswith("zirp-tests-") and Path(tempfile.gettempdir()).resolve() in folder.parents
    assert folder in Path(settings.data_dir).resolve().parents
    assert str(folder.name) in settings.resolved_database_url
    assert folder in config_path().resolve().parents


@pytest.mark.skipif(os.name != "nt", reason="Windows services")
def test_the_services_of_this_pc_cannot_be_seen_or_started():
    from app.desktop import launch

    # EventLog runs on every Windows PC.
    assert subprocess.run(["sc.exe", "query", "EventLog"], capture_output=True).returncode == 1060
    assert launch._windows_service_state("EventLog") is None
    assert launch._start_windows_service("EventLog") is False
    assert launch._scheduled_site_service_exists() is False
