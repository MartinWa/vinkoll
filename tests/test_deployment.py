"""The deployment contract: Compose hardening, the shipped image and startup probes."""

import os
import threading
import time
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
    keys = [
        line.strip()
        for line in base_file.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    assert not any(line.startswith("build:") for line in keys), (
        "building belongs in compose.local-build.yaml"
    )
    assert '"${VINKOLL_IMAGE:?Set a tested local or released image tag or digest}"' in base_file
    assert "image: vinkoll:local" in local_build
    assert "pull_policy: build" in local_build
    assert "target: production" in local_build
    assert "VINKOLL_IMAGE" not in local_build


def test_the_image_runs_unprivileged_and_publishes_a_healthcheck():
    production = read("Dockerfile").split("FROM runtime AS production", 1)[1]

    assert "USER 1000:1000" in production
    assert "HEALTHCHECK" in production
    assert 'CMD ["python", "-m", "tools.healthcheck"]' in production


def test_an_unpinned_proxy_may_only_assert_the_scheme(monkeypatch):
    monkeypatch.delenv("VINKOLL_TRUSTED_PROXY", raising=False)

    assert server.proxy_trust() == ("*", {"x-forwarded-proto"})


def test_a_pinned_proxy_may_also_name_the_client(monkeypatch):
    monkeypatch.setenv("VINKOLL_TRUSTED_PROXY", "172.18.0.2")

    assert server.proxy_trust() == ("172.18.0.2", {"x-forwarded-proto", "x-forwarded-for"})


def test_a_trusted_proxy_that_names_nobody_is_refused(monkeypatch):
    # Waitress compares the peer address as text, so "caddy" would trust nobody and every
    # page would redirect.
    monkeypatch.setenv("VINKOLL_TRUSTED_PROXY", "caddy")

    with pytest.raises(RuntimeError, match="VINKOLL_TRUSTED_PROXY"):
        server.proxy_trust()


def test_a_trusted_proxy_is_written_the_way_the_peer_is_reported(monkeypatch):
    monkeypatch.setenv("VINKOLL_TRUSTED_PROXY", "2001:0db8:0000:0000:0000:0000:0000:0001")

    assert server.proxy_trust()[0] == "2001:db8::1"


def test_an_ipv4_mapped_proxy_is_written_as_the_peer_is_reported(monkeypatch):
    # Docker reports an IPv4 peer as 172.18.0.2, so the mapped spelling would trust nobody
    # and every page would redirect.
    monkeypatch.setenv("VINKOLL_TRUSTED_PROXY", "::ffff:172.18.0.2")

    assert server.proxy_trust()[0] == "172.18.0.2"


def test_a_writable_data_directory_passes(tmp_path, monkeypatch):
    monkeypatch.setattr(server.settings, "DATA_DIR", tmp_path)

    server.verify_data_directory()

    assert list(tmp_path.iterdir()) == [], "the probe file is removed again"


def test_an_unwritable_data_directory_names_the_ownership_fix(tmp_path, monkeypatch):
    monkeypatch.setattr(server.settings, "DATA_DIR", tmp_path / "missing")

    with pytest.raises(RuntimeError, match=f"chown -R {os.getuid()}:{os.getgid()}"):
        server.verify_data_directory()


def test_a_read_only_data_directory_is_refused(tmp_path, monkeypatch):
    read_only = tmp_path / "read-only"
    read_only.mkdir()
    read_only.chmod(0o555)
    monkeypatch.setattr(server.settings, "DATA_DIR", read_only)
    try:
        if os.access(read_only, os.W_OK):
            pytest.skip("root ignores directory permissions")
        with pytest.raises(RuntimeError, match="is not writable"):
            server.verify_data_directory()
    finally:
        read_only.chmod(0o755)


def test_the_data_directory_is_checked_before_migrating(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "check_runtime", lambda: calls.append("runtime"))
    monkeypatch.setattr(server.os, "getuid", lambda: 1000)
    monkeypatch.setattr(server, "verify_data_directory", lambda: calls.append("data"))
    monkeypatch.setattr(server, "call_command", lambda *a, **k: calls.append("migrate"))
    monkeypatch.setattr(server, "serve", lambda *a, **k: calls.append("serve"))

    server.main()

    assert calls.index("data") < calls.index("migrate"), calls


def test_migrating_waits_for_the_container_that_holds_the_lock(tmp_path, monkeypatch):
    import fcntl

    monkeypatch.setattr(server.settings, "DATA_DIR", tmp_path)
    calls = []
    monkeypatch.setattr(server, "call_command", lambda *args, **kwargs: calls.append(kwargs))
    with open(tmp_path / ".migrate.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        worker = threading.Thread(target=server.migrate)
        worker.start()
        time.sleep(0.2)
        assert calls == [], "migrating must wait for the other container"
        fcntl.flock(held, fcntl.LOCK_UN)
    worker.join(timeout=10)

    assert not worker.is_alive(), "migrating finishes once the lock is released"
    assert len(calls) == 2, calls


def test_a_blank_environment_secret_falls_back_to_the_file(tmp_path, monkeypatch):
    key_file = tmp_path / "secret-key"
    key_file.write_text("mounted-secret-key-value\n", encoding="utf-8")
    monkeypatch.setenv("VINKOLL_SECRET_KEY", "   ")
    monkeypatch.setenv("VINKOLL_SECRET_KEY_FILE", f"  {key_file}  ")

    assert base.read_secret("VINKOLL_SECRET_KEY") == "mounted-secret-key-value"


def test_the_environment_secret_is_returned_verbatim(tmp_path, monkeypatch):
    key_file = tmp_path / "secret-key"
    key_file.write_text("from-the-file\n", encoding="utf-8")
    monkeypatch.setenv("VINKOLL_SECRET_KEY", " padded-environment-secret ")
    monkeypatch.setenv("VINKOLL_SECRET_KEY_FILE", str(key_file))

    assert base.read_secret("VINKOLL_SECRET_KEY") == " padded-environment-secret "


def test_a_secret_file_with_a_byte_order_mark_is_read(tmp_path, monkeypatch):
    key_file = tmp_path / "secret-key"
    key_file.write_text("bom-secret-key-value", encoding="utf-8-sig")
    monkeypatch.delenv("VINKOLL_SECRET_KEY", raising=False)
    monkeypatch.setenv("VINKOLL_SECRET_KEY_FILE", str(key_file))

    assert base.read_secret("VINKOLL_SECRET_KEY") == "bom-secret-key-value"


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


def test_a_secret_file_in_another_encoding_is_refused(tmp_path, monkeypatch):
    key_file = tmp_path / "secret-key"
    key_file.write_bytes("utf-16-secret-key-value".encode("utf-16"))
    monkeypatch.delenv("VINKOLL_SECRET_KEY", raising=False)
    monkeypatch.setenv("VINKOLL_SECRET_KEY_FILE", str(key_file))

    with pytest.raises(ImproperlyConfigured, match="VINKOLL_SECRET_KEY_FILE"):
        base.read_secret("VINKOLL_SECRET_KEY")


def test_a_secret_file_in_bomless_utf16_is_refused(tmp_path, monkeypatch):
    key_file = tmp_path / "secret-key"
    key_file.write_bytes("secret-key-value".encode("utf-16-le"))
    monkeypatch.delenv("VINKOLL_SECRET_KEY", raising=False)
    monkeypatch.setenv("VINKOLL_SECRET_KEY_FILE", str(key_file))

    with pytest.raises(ImproperlyConfigured, match="VINKOLL_SECRET_KEY_FILE"):
        base.read_secret("VINKOLL_SECRET_KEY")
