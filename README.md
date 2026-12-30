<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/wordmark-on-dark.png">
    <img src="docs/images/wordmark-on-light.png" alt="Vinkoll" width="260">
  </picture>
</p>

[![CI](https://github.com/MartinWa/vinkoll/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/MartinWa/vinkoll/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/MartinWa/vinkoll?label=release)](https://github.com/MartinWa/vinkoll/releases/latest)
[![Container image on GHCR](https://img.shields.io/badge/ghcr.io-vinkoll%3Alatest-2496ED?logo=docker&logoColor=white)](https://github.com/MartinWa/vinkoll/pkgs/container/vinkoll)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/MartinWa/vinkoll/badge)](https://securityscorecards.dev/viewer/?uri=github.com/MartinWa/vinkoll)
[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-blue)](LICENSE)
[![Python 3.14.11](https://img.shields.io/badge/python-3.14.11-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Django 5.2 LTS](https://img.shields.io/badge/django-5.2%20LTS-092E20?logo=django&logoColor=white)](https://docs.djangoproject.com/en/5.2/)

A self-hosted wine cellar for a household or small group. Keep track of your wines, where each bottle is stored, what you paid, and what you have consumed.

The interface is Swedish and works on phones and desktops. Every active account shares the same catalogue and inventory. Wine details can be searched and imported from Systembolaget or entered manually, and all cellar data is stored locally.

## Deployment boundary

Vinkoll is intended for private, trusted use behind an HTTPS reverse proxy, with accounts only for the household or small group sharing the cellar. Search and import need outbound internet access; every cellar screen keeps working without it. An imported product image is a local copy fetched once from Systembolaget, and no licence to redistribute supplier images has been reviewed, so nothing exports or republishes it. Released images are published to GHCR for `linux/amd64` and `linux/arm64`, with a stable version tag and `latest`.

## Requirements

- A Linux Docker host (Windows with Docker Desktop and Linux containers works for development and testing).
- Docker with Compose.
- For production: an existing Caddy instance (or similar HTTPS reverse proxy) and a host-local data directory.

## Quick start

```sh
docker compose -f compose.development.yaml up -d --build
docker compose -f compose.development.yaml exec vinkoll python manage.py setup_account your-username
```

Open <http://localhost:8003> and sign in. The account setup command prompts for a password; run it again with another username to create additional accounts.

To try the application with sample data:

```sh
docker compose -f compose.development.yaml exec vinkoll python manage.py seed_demo
```

Sign in with `demo` / `demo`. This optional command is available only in development and creates three example wines and six bottles. Running it again resets the demo account to these credentials.

## Documentation

- [Usage](docs/usage.md) — screens, bottle workflows, photos, reviews, Markdown snapshots, save retries and sign-in.
- [Deployment](docs/deployment.md) — production Compose configuration, Caddy, runtime and account management.
- [Development](docs/development.md) — container checks, smoke tests, browser suite, translations, CI and dependency updates.
- [Backup and recovery](docs/backup-and-recovery.md) — manual backup, verification and restore of the data directory.
- [API](docs/api.md) — the JSON API at `/api/v1/`, tokens, endpoints and idempotency.
- [Security](SECURITY.md) — private vulnerability reporting and the intended deployment boundary.
- `integrations/systembolaget/VALIDATION.md` — recorded Systembolaget integration contracts and the adapter choice.

## Project layout

- `api/` — the bearer-token JSON API mounted at `/api/v1/`.
- `cellar/` — wines, bottles, locations, history, services and views.
- `core/` — accounts, settings, operational and management commands.
- `vinkoll/` — project settings and the Waitress production server.
- `integrations/` — recorded external integration contracts and validation notes.
- `tools/` — smoke tests, browser check scripts and live diagnostics.
- `tests/` — database and web tests.

## Security

Vinkoll is intended for private LAN/VPN access through HTTPS. Report vulnerabilities privately; see [SECURITY.md](SECURITY.md).

## License

[PolyForm Noncommercial License 1.0.0](LICENSE) — source-available software, not OSI open source. See [NOTICE](NOTICE) for attribution details.
