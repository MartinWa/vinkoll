"""The deployment contract: Compose hardening, the shipped image and startup probes."""

from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

from vinkoll import server
from vinkoll.settings import base

REPO_ROOT = Path(__file__).resolve().parent.parent


def read(name):
    return (REPO_ROOT / name).read_text(encoding="utf-8")


def test_the_production_stack_hardens_the_container():
    text = read("compose.yaml")

    assert "read_only: true" in text
    assert "cap_drop: [ALL]" in text
    assert 'security_opt: ["no-new-privileges:true"]' in text
    assert "restart: unless-stopped" in text
    assert "ports:" not in text, "the listener stays reachable only on the proxy network"


def test_the_production_stack_deploys_a_named_image_without_building_it():
    base_file = read("compose.yaml")
    local_build = read("compose.local-build.yaml")

    assert "build:" not in base_file
    assert '"${VINKOLL_IMAGE:?Set a tested local or released image tag or digest}"' in base_file
    assert "image: vinkoll:local" in local_build
    assert "pull_policy: build" in local_build
    assert "target: production" in local_build
    assert "VINKOLL_IMAGE" not in local_build


def test_the_image_runs_unprivileged_and_publishes_a_healthcheck():
    production = read("Dockerfile").split("FROM runtime AS production", 1)[1]

    assert "USER 1000:1000" in production
    assert "HEALTHCHECK" in production
    assert "healthz" in production


def test_a_writable_data_directory_passes(tmp_path, monkeypatch):
    monkeypatch.setattr(server.settings, "DATA_DIR", tmp_path)

    server.verify_data_directory()

    assert list(tmp_path.iterdir()) == [], "the probe file is removed again"


def test_an_unwritable_data_directory_names_the_ownership_fix(tmp_path, monkeypatch):
    monkeypatch.setattr(server.settings, "DATA_DIR", tmp_path / "missing")

    with pytest.raises(RuntimeError, match="chown -R 1000:1000"):
        server.verify_data_directory()


def test_a_mounted_secret_file_is_read_when_the_environment_is_empty(tmp_path, monkeypatch):
    key_file = tmp_path / "secret-key"
    key_file.write_text("mounted-secret-key-value\n", encoding="utf-8")
    monkeypatch.delenv("VINKOLL_SECRET_KEY", raising=False)
    monkeypatch.setenv("VINKOLL_SECRET_KEY_FILE", str(key_file))

    assert base.read_secret("VINKOLL_SECRET_KEY") == "mounted-secret-key-value"


def test_the_environment_secret_wins_over_the_file(tmp_path, monkeypatch):
    key_file = tmp_path / "secret-key"
    key_file.write_text("from-the-file\n", encoding="utf-8")
    monkeypatch.setenv("VINKOLL_SECRET_KEY", "from-the-environment")
    monkeypatch.setenv("VINKOLL_SECRET_KEY_FILE", str(key_file))

    assert base.read_secret("VINKOLL_SECRET_KEY") == "from-the-environment"


def test_an_unreadable_secret_file_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv("VINKOLL_SECRET_KEY", raising=False)
    monkeypatch.setenv("VINKOLL_SECRET_KEY_FILE", str(tmp_path / "absent"))

    with pytest.raises(ImproperlyConfigured, match="VINKOLL_SECRET_KEY_FILE"):
        base.read_secret("VINKOLL_SECRET_KEY")
