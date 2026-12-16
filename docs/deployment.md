# Deployment

Vinkoll is deployed with a production Docker Compose configuration that connects
the application container to an existing Caddy network. Use a Linux Docker host
and an HTTPS reverse proxy; persistent state is stored in a host directory.

## Configure

Copy [.env.example](../.env.example) to `.env` and configure:

| Variable | Value |
| --- | --- |
| `VINKOLL_IMAGE` | Image tag or digest to run |
| `VINKOLL_SECRET_KEY` | Private random key of at least 50 characters |
| `VINKOLL_SECRET_KEY_FILE` | Optional path to a mounted file holding the key, read only when `VINKOLL_SECRET_KEY` is empty |
| `VINKOLL_ALLOWED_HOSTS` | Public hostname, without a scheme |
| `VINKOLL_CSRF_TRUSTED_ORIGINS` | Public HTTPS origin |
| `APP_UID`, `APP_GID` | Non-root UID/GID that own the data directory |
| `APP_DATA_PATH` | Host-local data directory, outside SMB/NFS or Windows mounts |
| `PROXY_NETWORK` | Existing Docker network shared with Caddy |
| `VINKOLL_TRUSTED_PROXY` | Optional direct peer allowed to assert the request scheme; `*` (default) trusts the whole proxy network |

Generate a secret key with `python -c "import secrets; print(secrets.token_urlsafe(64))"`.
Create the data directory and give the configured UID/GID ownership before
starting. `VINKOLL_SECRET_KEY` takes precedence: `VINKOLL_SECRET_KEY_FILE` is read
only when the key variable is empty, so clear it when moving to a mounted file.
The file is mounted by you: the Compose service mounts only the data directory, so
a Docker secret needs an extra read-only mount in an override of your own.

`VINKOLL_TRUSTED_PROXY` names the direct peer whose forwarding headers the
application believes. Every peer on the proxy network can assert the request
scheme by default. Setting it to Caddy's address on that network additionally
lets the application read the client address from `X-Forwarded-For`, so throttled
sign-ins count against one client rather than the proxy as a whole. It takes one
IP address; a hostname or a range stops the container at startup rather than
trusting nobody.

With an address pinned, the health check cannot see the proxy from inside, so
check the sign-in page from outside once. It must answer 200, not a redirect:

```sh
curl -sI https://wine.example.com/accounts/login/
```

A recreated Caddy gets a new address on that network; update the pinned value
when you replace it.

## Images

Released images are published to GHCR:

```sh
docker pull ghcr.io/martinwa/vinkoll:latest
```

Pin a version (`ghcr.io/martinwa/vinkoll:1.0.0`) or, better, a digest
(`ghcr.io/martinwa/vinkoll@sha256:...`) in `VINKOLL_IMAGE` for an installation you
do not want to change underneath you. The example file ships `latest` so that a
copied `.env` names a pullable image; pin it before entering real cellar data. To run
a build from a working copy instead, set `VINKOLL_IMAGE=vinkoll:local` in `.env` and
build through the override:

```sh
docker compose -f compose.yaml -f compose.local-build.yaml build
```

The override tags the build `vinkoll:local`, and `VINKOLL_IMAGE` stays required
because the base file interpolates it before the override replaces the image. Keep
the two in step: a plain `docker compose up -d` without the override, as used in
[backup-and-recovery.md](backup-and-recovery.md), runs whatever `VINKOLL_IMAGE`
names, so leaving a published tag there switches a local build back to that image.

The footer reports the version the running image was built from. Released images carry
their release tag; a local build reports `development` unless you pass `VINKOLL_VERSION`
as a build argument.

Each release is built from scratch, audited and published with attestations, so a
published image carries current OS packages; use `--no-cache` on the override
command above when deploying a local build. `latest` follows the newest stable
release, and `tools/audit_image.sh IMAGE` audits any image for HIGH and CRITICAL
vulnerabilities and optionally writes its SPDX SBOM.

## Initialize and start

Pull the image named in `VINKOLL_IMAGE` and start the service:

```sh
docker compose pull
docker compose up -d
```

To start a local build from a working copy instead, use the local build override:

```sh
docker compose -f compose.yaml -f compose.local-build.yaml up -d --build
```

That tag exists only on this host, so there is nothing to pull for a local build;
the override builds and starts it.

Confirm the container is healthy before going further. `STATUS` reports `healthy`
once the readiness endpoint answers and, while the whole proxy network is trusted,
the sign-in page renders instead of redirecting: a forwarding header the
application no longer trusts shows up as an unhealthy container rather than as a
redirect loop. A container that cannot start states the reason in the log:

```sh
docker compose ps
docker compose logs --tail=50 vinkoll
```

Then create the first account:

```sh
docker compose exec vinkoll python manage.py setup_account your-username
```

It prompts for the password on the terminal, so run it from an interactive
session: `docker compose exec` without a terminal attached cannot show the
prompt. To set the password unattended, pipe it in instead, from a file or a
secret rather than an inline string that would land in the shell history:

```sh
docker compose exec -T vinkoll python manage.py setup_account your-username --password-stdin \
  < /path/to/password-file
```

Attach Caddy to `PROXY_NETWORK` and configure the hostname:

```caddyfile
wine.example.invalid {
    @health path /healthz/
    respond @health 404
    reverse_proxy vinkoll:8000
}
```

The application listener stays on the private Docker network. Caddy supplies
HTTPS, and `/healthz/` is reserved for internal container checks.

## Production runtime

The production container runs as a non-root user with a read-only filesystem,
serves the application through Waitress, and applies migrations on startup. It
refuses to start if the data directory is not writable by the configured
UID/GID, and names the ownership fix. Persistent state is stored under `/data`:
the SQLite database and uploaded photos. Keep the data directory on storage
local to the application host, not on SMB/NFS or Windows mounts.

Do not publish the application port, and keep the installation on a private
LAN/VPN. See [SECURITY.md](../SECURITY.md) for the intended trust boundary.

## Account management

Signed-in users change their passwords in **Inställningar**. To reset a password
as the operator:

```sh
docker compose exec vinkoll python manage.py setup_account your-username --reset
```

A reset invalidates that account's existing sessions. Account creation and
recovery use the same `setup_account` command; there is no public registration.

Failed sign-ins are throttled per account, and per client address once
`VINKOLL_TRUSTED_PROXY` names the proxy. The counters expire on their own. List
them, or clear them when they block a sign-in that should work:

```sh
docker compose exec vinkoll python manage.py login_attempts
docker compose exec vinkoll python manage.py login_attempts --clear
docker compose exec vinkoll python manage.py login_attempts --clear --username your-username
```

Clearing one account keeps that account's address counter; `--clear` without
`--username` removes every counter.

## Upgrades

Before upgrading, back up the data directory as described in
[backup-and-recovery.md](backup-and-recovery.md) and retain the matching image
tag or digest with each backup. Pull the new image with `docker compose pull`, or
rebuild a local build through the override, then start it with
`docker compose up -d`, adding the local build override if you use one.
`docker compose restart` reuses the running container and would keep the old image;
migrations then apply on startup.

`latest` is moved to the new release in the last step of the publishing workflow,
so a pull taken while a release is being published can return the previous image.
The image carries the version it was built from in its
`org.opencontainers.image.version` label, and pinning a version tag or digest in
`VINKOLL_IMAGE` removes the ambiguity:

```sh
docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' IMAGE
```

A release is published only after its image passes CI and the production probe;
verify a local build with `python tools/smoke.py vinkoll:local` before deploying.