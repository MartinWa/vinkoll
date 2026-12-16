"""Verify the production image on disposable storage without external access."""

import http.client
import importlib.util
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Generated per run: a literal here is a public value the production settings refuse.
SECRET_KEY = secrets.token_urlsafe(64)
PORT = 8000


def probe(path):
    connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
    try:
        connection.request("GET", path, headers={"Host": "127.0.0.1"})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def wait_until_healthy(child):
    # arm64 is emulated during a release build, so the startup budget scales there.
    attempts = int(120 * float(os.environ.get("TIMEOUT_SCALE", "1")))
    for _ in range(attempts):
        if child.poll() is not None:
            raise AssertionError(f"The production server exited with status {child.returncode}.")
        try:
            return probe("/healthz/")[0]
        except OSError:
            time.sleep(0.5)
    raise AssertionError("The production server did not become healthy.")


def verify_running_as_non_root():
    if os.geteuid() == 0:
        raise AssertionError("The production image must run as a non-root user.")


def verify_dev_tooling_absent():
    for module in ("pip", "pytest"):
        assert importlib.util.find_spec(module) is None, module


def verify_refuses_unsafe_secret():
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("VINKOLL_SECRET_KEY", "VINKOLL_DATA_DIR"))
    }
    result = subprocess.run(
        [sys.executable, "-c", "import vinkoll.settings.production"],
        env=env,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0, "The production image started without a secret key."
    assert b"VINKOLL_SECRET_KEY" in result.stderr, result.stderr


def verify_serving(data_directory):
    # vinkoll.server binds 0.0.0.0:8000 by design; nothing else runs in this check.
    child = subprocess.Popen(
        [sys.executable, "-m", "vinkoll.server"],
        env={
            **os.environ,
            "VINKOLL_SECRET_KEY": SECRET_KEY,
            "VINKOLL_ALLOWED_HOSTS": "127.0.0.1",
            "VINKOLL_CSRF_TRUSTED_ORIGINS": "https://wine.example.com",
            "VINKOLL_DATA_DIR": str(data_directory),
        },
    )
    try:
        assert wait_until_healthy(child) == 200
        # The command the image's HEALTHCHECK runs, so a broken import or a file missing from
        # the image fails here instead of in every deployment.
        checked = subprocess.run(
            [sys.executable, "-m", "tools.healthcheck"],
            env={**os.environ, "VINKOLL_ALLOWED_HOSTS": "127.0.0.1"},
            capture_output=True,
            check=False,
        )
        assert checked.returncode == 0, checked.stderr
        status, body = probe("/healthz/")
        assert json.loads(body)["status"] == "ok", body
        root, _ = probe("/")
        assert root in (301, 302, 303), "Anonymous root must not render records."
    finally:
        child.terminate()
        child.wait(timeout=30)
    database = Path(data_directory) / "vinkoll.sqlite3"
    with sqlite3.connect(database) as connection:
        migrated = connection.execute("SELECT COUNT(*) FROM django_migrations").fetchone()[0]
        journal = connection.execute("PRAGMA journal_mode").fetchone()[0]
    assert migrated > 0, migrated
    assert journal == "wal", journal


def main():
    verify_running_as_non_root()
    verify_dev_tooling_absent()
    verify_refuses_unsafe_secret()
    verify_serving(Path(tempfile.mkdtemp(prefix="vinkoll-production-check-")))
    print("Verified non-root startup, automatic migrations and HTTP serving.")


if __name__ == "__main__":
    main()
