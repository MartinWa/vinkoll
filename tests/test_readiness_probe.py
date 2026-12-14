"""The readiness probe's target, without starting a server."""

import pytest

from tools import healthcheck


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    monkeypatch.delenv("VINKOLL_PORT", raising=False)
    monkeypatch.delenv("VINKOLL_ALLOWED_HOSTS", raising=False)


def test_the_probe_targets_the_application_health_path(monkeypatch):
    monkeypatch.setenv("VINKOLL_PORT", "8123")
    assert healthcheck.target_url() == "http://127.0.0.1:8123/healthz/"


def test_the_listener_default_matches_the_container():
    assert healthcheck.target_url() == "http://127.0.0.1:8000/healthz/"


@pytest.mark.parametrize(
    ("allowed_hosts", "host_header"),
    [
        ("wine.example.invalid", "wine.example.invalid"),
        (".wine.example.invalid", "wine.example.invalid"),
        ("first.invalid,second.invalid", "first.invalid"),
        ("*", "localhost"),
        ("", "localhost"),
    ],
)
def test_the_host_header_comes_from_the_first_configured_host(
    monkeypatch, allowed_hosts, host_header
):
    monkeypatch.setenv("VINKOLL_ALLOWED_HOSTS", allowed_hosts)
    assert healthcheck.probe_host() == host_header
