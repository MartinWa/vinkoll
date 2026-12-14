"""The readiness probe's target and the production probe's startup wait."""

import pytest

from tools import check_production, healthcheck


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    monkeypatch.delenv("VINKOLL_PORT", raising=False)
    monkeypatch.delenv("VINKOLL_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("TIMEOUT_SCALE", raising=False)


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


class FakeChild:
    """A started server, with the two methods the startup wait uses."""

    def __init__(self, exit_status=None):
        self.returncode = exit_status
        self.polls = 0

    def poll(self):
        self.polls += 1
        return self.returncode


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(check_production.time, "sleep", lambda seconds: None)


def test_a_running_server_that_answers_is_healthy(monkeypatch, no_sleep):
    monkeypatch.setattr(check_production, "probe", lambda path: (200, b"{}"))
    assert check_production.wait_until_healthy(FakeChild()) == 200


def test_an_exited_server_fails_at_once_instead_of_waiting(monkeypatch, no_sleep):
    # A scaled budget would otherwise wait far too long on a server that already died.
    monkeypatch.setattr(check_production, "probe", lambda path: (503, b"{}"))
    child = FakeChild(exit_status=1)
    with pytest.raises(AssertionError, match="exited with status 1"):
        check_production.wait_until_healthy(child)
    assert child.polls == 1


def test_a_server_that_never_answers_gives_up(monkeypatch, no_sleep):
    def refuse(path):
        raise OSError("connection refused")

    monkeypatch.setattr(check_production, "probe", refuse)
    with pytest.raises(AssertionError, match="did not become healthy"):
        check_production.wait_until_healthy(FakeChild())
