import ipaddress
import os
import tempfile

from django.conf import settings
from django.core.management import call_command
from waitress import serve

from tools.check_runtime import check_runtime
from vinkoll.wsgi import application


def ownership_hint():
    # Read at failure time: os.getuid() is absent outside a Linux host, and this module is
    # imported by the deployment tests before any of it runs.
    return (
        "Check that the data volume is mounted and owned by the UID/GID the container runs as, "
        f"for example `sudo chown -R {os.getuid()}:{os.getgid()} <APP_DATA_PATH>`."
    )


def proxy_trust():
    """Which peer may assert the request scheme, and whether it may also name the client.

    Only a pinned proxy earns the forwarding address: any container on the shared proxy
    network could otherwise claim to be the client behind the sign-in throttle.
    """
    trusted = os.environ.get("VINKOLL_TRUSTED_PROXY", "").strip()
    headers = {"x-forwarded-proto"}
    if not trusted or trusted == "*":
        return "*", headers
    try:
        # Waitress compares the peer address as text, so a hostname or a range would trust
        # nobody and turn every page into a redirect loop of its own.
        address = ipaddress.ip_address(trusted)
    except ValueError as exc:
        raise RuntimeError(f"VINKOLL_TRUSTED_PROXY must be one IP address or '*': {exc}") from exc
    headers.add("x-forwarded-for")
    # It reports an IPv4 peer as 172.18.0.2, never as the mapped form that was written here.
    return str(getattr(address, "ipv4_mapped", None) or address), headers


def verify_data_directory():
    # An unwritable data directory would otherwise fail inside SQLite with a bare traceback.
    try:
        with tempfile.NamedTemporaryFile(dir=settings.DATA_DIR, prefix=".write-probe-"):
            pass
    except OSError as exc:
        raise RuntimeError(
            f"{settings.DATA_DIR} is not writable: {exc}. {ownership_hint()}"
        ) from exc


def migrate():
    import fcntl

    # Two containers sharing the data directory must not apply migrations at the same time.
    lock_path = settings.DATA_DIR / ".migrate.lock"
    try:
        lock = open(lock_path, "w")
    except OSError as exc:
        raise RuntimeError(f"{lock_path} cannot be written: {exc}. {ownership_hint()}") from exc
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        call_command("migrate", interactive=False)
        call_command("migrate", check=True, interactive=False)


def main():
    check_runtime()
    if os.getuid() == 0:
        raise RuntimeError("Run Vinkoll as a non-root UID/GID.")
    verify_data_directory()
    # Configuration is checked before the first write of the run.
    trusted_proxy, trusted_proxy_headers = proxy_trust()
    migrate()
    serve(
        application,
        host="0.0.0.0",
        port=8000,
        threads=4,
        # Allow a supported 20 MB photo plus multipart and ordinary form fields.
        max_request_body_size=22 * 1024 * 1024,
        # The listener is private to Caddy's Docker network.
        trusted_proxy=trusted_proxy,
        trusted_proxy_headers=trusted_proxy_headers,
    )


if __name__ == "__main__":
    main()
