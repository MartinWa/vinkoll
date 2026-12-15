import os
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from waitress import serve

from tools.check_runtime import check_runtime
from vinkoll.wsgi import application


def verify_data_directory():
    # An unwritable data directory would otherwise fail inside SQLite with a bare traceback.
    probe = Path(settings.DATA_DIR) / ".write-probe"
    try:
        probe.write_text("", encoding="utf-8")
        probe.unlink(missing_ok=True)
    except OSError as exc:
        raise RuntimeError(
            f"{settings.DATA_DIR} is not writable: {exc}. Check that the data volume is mounted "
            "and owned by the UID/GID the container runs as, for example "
            "`sudo chown -R 1000:1000 <APP_DATA_PATH>`."
        ) from exc


def main():
    check_runtime()
    if os.getuid() == 0:
        raise RuntimeError("Run Vinkoll as a non-root UID/GID.")
    verify_data_directory()
    call_command("migrate", interactive=False)
    call_command("migrate", check=True, interactive=False)
    serve(
        application,
        host="0.0.0.0",
        port=8000,
        threads=4,
        # Allow a supported 20 MB photo plus multipart and ordinary form fields.
        max_request_body_size=22 * 1024 * 1024,
        # The listener is private to Caddy's Docker network. Trust only the scheme header.
        trusted_proxy="*",
        trusted_proxy_headers={"x-forwarded-proto"},
    )


if __name__ == "__main__":
    main()
