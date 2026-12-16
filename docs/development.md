# Development

Vinkoll uses Python 3.14, Django 5.2 LTS, server-rendered forms, and SQLite.
The application and its checks run in a Linux development container; the Windows
host is for editing. Dependencies and container bases are pinned, and the image
build verifies Python 3.14.11 and its linked SQLite 3.51.3. Rebuild after
changing dependencies or the Dockerfile; `uv sync --locked` installs local Python
tooling.

## Start the development container

```sh
docker compose -f compose.development.yaml up -d --build
```

Open <http://localhost:8003> and create an account:

```sh
docker compose -f compose.development.yaml exec vinkoll python manage.py setup_account your-username
```

The database is stored in a Linux named volume that survives container
replacement. Stop with `docker compose -f compose.development.yaml down`; adding
`-v` deletes its data.

Optional sample data is available in development only. Running it again resets
the demo account to these credentials:

```sh
docker compose -f compose.development.yaml exec vinkoll python manage.py seed_demo
```

Sign in with `demo` / `demo`.

## Checks

Run lint, formatting, migration and test checks in the container:

```sh
docker compose -f compose.development.yaml exec -T vinkoll python -m ruff check .
docker compose -f compose.development.yaml exec -T vinkoll python -m ruff format --check .
docker compose -f compose.development.yaml exec -T vinkoll python manage.py check --database default
docker compose -f compose.development.yaml exec -T vinkoll python manage.py makemigrations --check --dry-run
docker compose -f compose.development.yaml exec -T vinkoll python tools/compile_translations.py --check
docker compose -f compose.development.yaml exec -T vinkoll python -m pytest
```

The repository hygiene scan reads the git index, so it runs against the checkout
through the development service:

```sh
docker compose -f compose.development.yaml run --rm vinkoll python tools/check_no_private_data.py
```

Leave `DJANGO_SETTINGS_MODULE` unset so pytest uses `vinkoll.settings.test`,
which uses a file-backed SQLite database for the concurrency tests. Setting it
to development while testing can switch to an in-memory test database and
invalidate concurrency checks.

## Production smoke test

Build and smoke-test the production image with temporary containers and a
data volume:

```sh
docker build --target production -t vinkoll:local .
python tools/smoke.py vinkoll:local
```

`tools/smoke.py` uses the Python 3.14 syntax the formatter enforces; run it with
Python 3.14 (`uv run --no-project --python 3.14.10 python tools/smoke.py …` if
the host default is older). CI pins the same interpreter.

The smoke test checks HTTP authentication, CSRF, inventory retries, private
photos, reviews, store settings, Markdown and persistence across container
replacement.

## Browser checks

Seed the development demo first, then use the Playwright CLI against a
disposable instance — these scripts change synthetic inventory:

```sh
playwright-cli -s=vinkoll open http://localhost:8003 --mobile
playwright-cli -s=vinkoll run-code --filename=tools/browser_smoke.js
playwright-cli -s=vinkoll run-code --filename=tools/browser_stage2_smoke.js
playwright-cli -s=vinkoll run-code --filename=tools/browser_stage3_smoke.js
playwright-cli -s=vinkoll run-code --filename=tools/browser_nojs_smoke.js
playwright-cli -s=vinkoll close
```

They check phone layouts at 390/320 px, form recovery, photo uploads, local
search, bottle operations, archive/restore, reviews, Markdown scopes,
copying/fallback, the Systembolaget search entry point, and operation without
external requests. The stage 3 script also succeeds when the provider is
unreachable, because it only checks the screen and the fallback. The final script
verifies search, Markdown and location forms with JavaScript disabled.
Screenshots are written to `test-results/`. Real-phone photo selection and
NAS/Caddy verification remain release checks.

## Translations

Application strings use English gettext messages and a Swedish `.po`/`.mo`
catalogue. Swedish is the interface language regardless of browser preferences.
GNU gettext is not installed, so `tools/compile_translations.py` does both jobs:
it rejects an untranslated entry or a placeholder that does not match its source,
and writes the binary catalogue Django reads. Recompile after editing
translations:

```sh
docker compose -f compose.development.yaml exec -T vinkoll python tools/compile_translations.py
```

CI runs the same tool with `--check`, which reports problems and writes nothing. It
also fails when a `.mo` file does not match its `.po`, so an edited catalogue that
was never recompiled cannot ship stale strings.

## CI and dependency updates

GitHub Actions runs on every pull request and push to `main`, plus a weekly
scheduled run, and additionally audits workflow security (zizmor), dependency
changes on pull requests (dependency review) and locked Python dependencies for
known vulnerabilities (pip-audit across all locked dependencies including dev).
See [.github/workflows/ci.yml](../.github/workflows/ci.yml) for the current job
set: **Checks (Linux)** builds the development image and runs lint, formatting,
Django and migration checks, the hygiene scan, the translation check, the tests
and a clean startup with its healthcheck; **Container (Linux)** validates
workflow syntax, audits locked dependencies, builds the production image, verifies
non-root startup with automatic migrations and hardened serving, audits the image
for fixable HIGH and CRITICAL vulnerabilities and runs the HTTP and persistence
smoke test.

Dependabot opens weekly update pull requests for Python (`uv`), GitHub Actions
and Docker base images, with a cooldown for non-security updates and automatic
merge for Dependabot-committed patch updates that pass the required checks.
Steer dependency changes through `uv` and keep `uv.lock` consistent; stay on
Django 5.2 LTS.

## Releases

A release is a stable numeric `X.Y.Z` Git tag on a `main` commit whose CI push run
passed. Tag it with `tools/tag_release.ps1`, or push the tag yourself; the
[release workflow](../.github/workflows/release.yml) waits up to fifteen minutes
for CI on that commit instead of failing when the tag lands first.

The workflow builds `linux/amd64` and `linux/arm64` separately by digest, runs the
production probe on each platform, audits each one and writes one SPDX SBOM per
platform. Only the checked digests are joined into the published image index, which
carries the provenance attestation; each platform manifest carries its own SBOM
attestation. An existing version tag is never overwritten, and `latest` advances
only for the current stable release and points at the attested index.

The image takes `VINKOLL_VERSION` as a build argument (`core/version.py`) and the
footer reports it. A working copy with no value set reads its own
`git describe --tags`, so a modified or untagged checkout never claims to be a
release.

`tools/publish_release.py` creates the GitHub Release and refuses a tag that is not
new, not `X.Y.Z`, not on a tested `main` commit, or already published as a
prerelease. `tools/check_release_image.sh` is what a release run uses per platform:
it needs `IMAGE` (by digest), `VERSION`, `REVISION`, `SBOM` and `PLATFORM`, and
`TIMEOUT_SCALE` raises the startup budget on emulated hardware.

## Live integration diagnostics

`tools/probe_systembolaget.py` is an explicit live diagnostic against the
Systembolaget backend and never runs in CI. It must not be run against
production credentials or a production installation. See
[integrations/systembolaget/VALIDATION.md](../integrations/systembolaget/VALIDATION.md)
for the recorded contracts, and `compose.systembolaget.example.yaml` for the
optional standalone helper diagnostic.
