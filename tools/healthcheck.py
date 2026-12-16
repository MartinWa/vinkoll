"""Probe what the container health check watches: readiness and the proxy scheme."""

import http.client
import os
import sys

# Docker stops the check at 5 s, and both requests have to fit inside that.
TIMEOUT_SECONDS = 2.0
READY_PATH = "/healthz/"
LOGIN_PATH = "/accounts/login/"
DEFAULT_PORT = "8000"


def port():
    return os.environ.get("VINKOLL_PORT", "").strip() or DEFAULT_PORT


def target_url(path):
    return f"http://127.0.0.1:{port()}{path}"


def probe_host():
    hosts = [
        part.strip()
        for part in os.environ.get("VINKOLL_ALLOWED_HOSTS", "").split(",")
        if part.strip()
    ]
    if not hosts or hosts[0] in {"*", "."}:
        return "localhost"
    return hosts[0].lstrip(".")


def proxy_unpinned():
    trusted = os.environ.get("VINKOLL_TRUSTED_PROXY", "").strip()
    return trusted in {"", "*"}


def expectations():
    # With the whole proxy network trusted the scheme header is believed, so the login page
    # renders here and a 301 from this loopback peer means every page redirects. A pinned
    # proxy drops that header from every other peer on purpose, so this loopback redirect
    # says nothing about the real proxy and only readiness is asked for a page.
    wanted = [(READY_PATH, (200,))]
    if proxy_unpinned():
        wanted.append((LOGIN_PATH, (200,)))
    return tuple(wanted)


def probe(path):
    connection = http.client.HTTPConnection("127.0.0.1", port(), timeout=TIMEOUT_SECONDS)
    try:
        # The scheme header is what production trusts from the proxy. Without it every
        # page answers a 301, which is exactly the breakage this probe has to notice.
        connection.request(
            "GET", path, headers={"Host": probe_host(), "X-Forwarded-Proto": "https"}
        )
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def main():
    for path, expected in expectations():
        try:
            status = probe(path)
        except OSError as error:
            print(f"healthcheck: {target_url(path)} failed: {error}", file=sys.stderr)
            return 1
        if status not in expected:
            # /healthz/ answers 503 while the database cannot be read.
            wanted = " or ".join(str(code) for code in expected)
            print(
                f"healthcheck: {target_url(path)} answered {status}, expected {wanted}",
                file=sys.stderr,
            )
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
