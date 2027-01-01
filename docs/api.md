# API

Vinkoll serves a JSON HTTP API at `/api/v1/` for scripts and integrations that
work with the same cellar the web interface shows. Every active account shares
one catalogue and inventory, and an API token acts as its owner: a write through
the API is attributed to that user in the timeline, exactly like a web save.

## Tokens and authentication

Mint a token in the web interface under **Inställningar → API-token** (Settings
→ API tokens, the **Hantera token** button). The secret is shown once, at creation; only its SHA-256 hash and
an 8-character prefix are stored. Revoke a token from the same page to cut off
access immediately. A revoked token, or one whose owner account is deactivated,
is rejected. The token model has an `expires_at` column reserved for future
use — nothing sets it yet, so tokens currently never expire.

Send the secret as a bearer token on every request:

```sh
curl -H "Authorization: Bearer <secret>" https://your-host/api/v1/me
```

Authentication failures answer `401` with a JSON body and a
`WWW-Authenticate: Bearer` header — never an HTML login page. Interactive API
documentation (Swagger UI) lives at `/api/v1/docs` and the OpenAPI schema at
`/api/v1/openapi.json`; both accept the bearer token or a logged-in browser
session.

## Envelope and errors

Every response, success or error, carries the same envelope:

```json
{
  "contract_version": "1.0",
  "generated_at": "2026-01-15T10:30:00Z",
  ...
}
```

Errors replace the payload with an `error` object. The stable,
machine-readable part is `error.code`; `error.message` is a plain English
string for a human reader and may change between versions. No translation is
involved: API responses never consult the Swedish catalogue, whatever the
request's `Accept-Language`, so a Swedish string can never appear in an API
response.

```json
{
  "contract_version": "1.0",
  "generated_at": "2026-01-15T10:30:00Z",
  "error": {"code": "validation_error", "message": "Validation failed", "details": [...]}
}
```

| Status | Code | Meaning |
| --- | --- | --- |
| 400 | `bad_request` | Malformed JSON body |
| 400 | `invalid_idempotency_key` | The `Idempotency-Key` header is not a UUID |
| 401 | `invalid_credentials` | Missing, malformed or revoked token, or a deactivated owner |
| 404 | `not_found` | Unknown wine, bottle or article number |
| 405 | `method_not_allowed` | The path exists but not for that method |
| 409 | `conflict` | The save raced a uniqueness constraint (for example two concurrent creates of the same article number); review and retry |
| 409 | `stale_bottle` | The bottle's `version` no longer matches; reload it first |
| 409 | `choose_bottle_group` | Several bottle groups match a consume; `details` lists the groups with their `bottle_ids` — retry with one `bottle_id` |
| 409 | `database_busy` | SQLite was busy with another writer; retry the request |
| 409 | `already_imported` | The Systembolaget article is already in the catalogue; `details.wine_id` names it |
| 409 | `idempotency_key_reused` | The `Idempotency-Key` was already used with a different body, by a different user, or for a different operation kind; nothing was written |
| 413 | `payload_too_large` | Request body over the server limit (2 MB) |
| 422 | `validation_error` | Input failed validation; `details` lists the offending fields |
| 422 | `invalid_article` | The article number is not digits only |
| 429 | `provider_error` | Systembolaget is rate-limiting; `details.reason` is `rate_limited` |
| 502 | `provider_error` | Systembolaget could not be reached or answered unreadably; `details.reason` says which |
| 500 | `internal_error` | Unexpected server error |

All responses carry `Cache-Control: no-store`.

## Endpoints

Base URL `https://your-host/api/v1`. List endpoints take `limit` (1–100,
default 50) and `offset` (≥ 0) and answer with `count` (total matching),
`limit`, `offset` and `items`. Decimals (prices, scores) serialize as strings.

| Method and path | Purpose |
| --- | --- |
| `GET /me` | Token owner's username and the token's name and prefix |
| `GET /wines` | List wines; filters `q` (searches name, producer, origin, grapes, article number), `archived` (default false) |
| `GET /wines/{id}` | One wine with its full profile plus its bottles and reviews, each capped at the 100 most recent (use `GET /bottles` and `GET /reviews` for the full history) |
| `GET /wines/{id}/image/{variant}` | The wine's photo derivative (`display` or `thumbnail`, WebP); 404 when the wine has no photo. Original files are never served |
| `POST /wines` | Create a wine (see limitations below) |
| `POST /wines/import` | Import a Systembolaget wine by `article_number` |
| `GET /bottles` | List bottles; filters `wine_id`, `state` (available/consumed/removed), `location_id` |
| `PATCH /bottles/{id}` | Replace a bottle's editable fields. **All** of `version`, `location_id`, `vintage_year`, `purchase_price` must be sent (the nullable ones may be null); an omitted field answers 422 — this is a replace, not a partial update |
| `POST /bottles/{id}/remove` | Remove a bottle with `reason` gift/loss/adjustment, its `version`, and optional `location_scope` (`all`, `unassigned` or a location id; the bottle must be inside that scope) |
| `POST /wines/{id}/bottles` | Add bottles (`location_id`, `quantity` 1–1000, `vintage_year`, `purchase_price`) |
| `POST /wines/{id}/consume` | Consume one bottle; optional `bottle_id` and `location_scope` (`all`, `unassigned` or a location id) |
| `GET /reviews` | List reviews, newest first; filter `wine_id` |
| `POST /wines/{id}/reviews` | Add the token owner's review (`date`, `score`, `notes`); one review per owner and wine, so a second answers 422 `validation_error` |
| `GET /locations` | List locations with their archived flag |
| `GET /timeline` | Inventory events, newest first, with operation kind, actor, reason and previous/current snapshots |

A bottle's `vintage_year` is an integer from 1800 to 2200; `null` means unknown. It may be
omitted when adding bottles, but must be sent (possibly as `null`) when replacing a bottle.
Wine responses also include the profile's optional `vintage_year` in the same range, and
`POST /wines` accepts it when creating a profile.

Examples:

```sh
# Identity
curl -H "Authorization: Bearer <secret>" https://your-host/api/v1/me

# Search the catalogue
curl -H "Authorization: Bearer <secret>" "https://your-host/api/v1/wines?q=rioja&limit=10"

# Import a Systembolaget wine by full article number
curl -X POST -H "Authorization: Bearer <secret>" -H "Content-Type: application/json" \
  -d '{"article_number": "1234567"}' https://your-host/api/v1/wines/import

# Add two bottles of vintage 2021 to location 3
curl -X POST -H "Authorization: Bearer <secret>" -H "Content-Type: application/json" \
  -d '{"location_id": 3, "quantity": 2, "vintage_year": 2021, "purchase_price": "129.50"}' \
  https://your-host/api/v1/wines/42/bottles

# Consume one bottle, choosing the group the 409 answer listed
curl -X POST -H "Authorization: Bearer <secret>" -H "Content-Type: application/json" \
  -d '{"bottle_id": 17}' https://your-host/api/v1/wines/42/consume

# Correct a bottle; version must match the current one
curl -X PATCH -H "Authorization: Bearer <secret>" -H "Content-Type: application/json" \
  -d '{"version": 2, "location_id": 3, "vintage_year": 2021, "purchase_price": "119.00"}' \
  https://your-host/api/v1/bottles/17

# Review a wine
curl -X POST -H "Authorization: Bearer <secret>" -H "Content-Type: application/json" \
  -d '{"date": "2026-01-15", "score": 4.5, "notes": "Bra längd"}' \
  https://your-host/api/v1/wines/42/reviews

# Read a wine's photo derivative
curl -H "Authorization: Bearer <secret>" -O https://your-host/api/v1/wines/42/image/display
```

Write endpoints answer with the operation receipt:

```json
{
  "contract_version": "1.0",
  "generated_at": "2026-01-15T10:30:00Z",
  "operation": {"token": "example-0000-0000-0000-0000", "kind": "add", "created_at": "..."},
  "bottle_ids": [17, 18]
}
```

## Idempotency

Write endpoints accept an optional `Idempotency-Key` header containing a UUID.
The key is bound to the token owner, the operation kind and a fingerprint of
the request body:

- Same key + identical body: a clean replay — the original operation is
  returned and nothing changes, so a lost response is safe to retry.
- Same key + different body: `409 idempotency_key_reused` and nothing is
  written. The web forms deliberately derive a fresh operation for edited
  drafts; the API instead rejects the reuse so a retry can never double-write.
- Same key used by a different user token or for a different operation kind
  (for example add-bottles then review): `409 idempotency_key_reused`.

Without the header each request gets a fresh key. Wine creation (`POST /wines`,
`POST /wines/import`) is not operation-receipt-backed — same as the web UI wine
form — and does not take an idempotency key; the import is naturally retried
safely because the article number is unique — a second attempt answers
`409 already_imported`.

## Systembolaget import and reviews

`POST /wines/import` mirrors the web import: the provider lookup, the profile
fields Systembolaget publishes (vintage, price, alcohol, sugar, taste group,
packaging, colour, taste, serving, taste scales, organic/discontinued flags), the
product image and the aroma sentence. Systembolaget exposes **no customer
ratings** — the API cannot import them, and none are stored. Review `score`
values are the household's own tasting notes on a 1–5 scale in half-star steps
(1, 1.5, … 5); a review may carry a note without a score, but not an empty both.
Each token owner can add one review per wine. Correct any imported provider field
afterwards in the web interface.

## Limitations

- **No photo upload over JSON.** `POST /wines` accepts the profile fields but
  not a photo; add photos in the web interface. The import endpoint fetches the
  provider's product image itself. Photos can be read back through
  `GET /wines/{id}/image/{variant}`.
- Request bodies are JSON only, up to the server's 2 MB limit.
- API error messages are plain English strings; no translation is involved,
  even though the web interface is Swedish. Rely on `error.code` in client
  logic.
