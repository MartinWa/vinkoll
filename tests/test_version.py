import subprocess
from unittest.mock import Mock

import pytest

from core import version
from core.version import app_version, checkout_version


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("1.0.4\n", "1.0.4"),
        ("1.0.4-dirty\n", "1.0.4-dirty"),
        ("1.0.4-2-gabc1234\n", "1.0.4-2-gabc1234"),
        ("abc1234\n", "dev-abc1234"),
        ("abc1234-dirty\n", "dev-abc1234-dirty"),
        ("1.0.4-rc.1\n", "development"),
        ("unexpected\n", "development"),
    ],
)
def test_checkout_version_reports_the_source_identity_without_claiming_a_release(
    monkeypatch, tmp_path, description, expected
):
    run = Mock(return_value=subprocess.CompletedProcess([], 0, stdout=description))
    monkeypatch.setattr("core.version.subprocess.run", run)

    assert checkout_version(tmp_path) == expected
    assert run.call_args.kwargs["cwd"] == tmp_path
    assert run.call_args.kwargs["timeout"] == 5


@pytest.mark.parametrize("error", [FileNotFoundError(), subprocess.TimeoutExpired("git", 2)])
def test_checkout_version_falls_back_to_development_without_usable_git(
    monkeypatch, tmp_path, error
):
    monkeypatch.setattr("core.version.subprocess.run", Mock(side_effect=error))

    assert checkout_version(tmp_path) == "development"


@pytest.fixture
def uncached_version():
    app_version.cache_clear()
    yield
    app_version.cache_clear()


def test_app_version_prefers_the_environment_over_the_checkout(monkeypatch, uncached_version):
    monkeypatch.setenv("VINKOLL_VERSION", "9.9.9")
    monkeypatch.setattr("core.version.checkout_version", Mock(side_effect=AssertionError))

    assert app_version() == "9.9.9"


def test_app_version_reads_the_checkout_when_the_environment_is_empty(
    monkeypatch, uncached_version
):
    monkeypatch.setenv("VINKOLL_VERSION", "")
    checkout = Mock(return_value="1.0.4")
    monkeypatch.setattr("core.version.checkout_version", checkout)

    assert app_version() == "1.0.4"
    assert checkout.call_args.args[0] == version.CHECKOUT_DIRECTORY
