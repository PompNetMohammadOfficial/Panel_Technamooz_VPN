# POMP NET MOHAMMAD · 3x-ui API integration

The Jinx service can use the existing 3x-ui panel as its configuration core through
the authenticated HTTP API. It does not read or modify the 3x-ui SQLite file.

## Required environment

Set these variables on the Jinx service only after the 3x-ui panel is reachable
from that service:

- `XUI_BASE_URL`: full base URL of the 3x-ui panel, including its configured web base path when present (for example, `https://panel.example/pomp-panel/`).
- `XUI_USERNAME`: an administrator account for that 3x-ui instance.
- `XUI_PASSWORD`: the matching administrator password.
- `XUI_INBOUND_ID`: numeric ID of the existing inbound that should receive new clients.

Do not put credentials in source code, commit history, or chat messages. Use the hosting
provider's encrypted environment-variable settings. Keep the existing persistent volume
and database unchanged.

## Protected API endpoints

All endpoints below require an authenticated POMP NET admin session:

- `GET /api/core/status` — authenticate to 3x-ui and report its real inbound list.
- `GET /api/core/clients` — read clients from the configured existing inbound.
- `POST /api/core/clients` — create a client through 3x-ui's `addClient` API.
  JSON fields: `label` (optional), `total_gb` (optional integer), `expiry_days`
  (optional integer), `limit_ip` (optional integer), and `flow` (optional string).
- `PATCH /api/core/clients/{uuid}` — update enabled state, quota, expiry, IP limit or flow through the native `updateClient` API.
- `GET /api/core/clients/{uuid}/traffic` — read the client's live traffic counters from the core.
- `POST /api/core/clients/{uuid}/reset-traffic` — reset that client's traffic through the core API.
- `DELETE /api/core/clients/{uuid}` — delete a client through the 3x-ui API.

When configuration is missing, endpoints return HTTP 503. If the core rejects an
operation or the API is unreachable, the service returns an error; it never reports
an unconfirmed create/delete as successful.

## Verification boundary

Unit tests use a mocked HTTP transport and validate the API contract only, including client update and traffic reset routes. These endpoints extend the core API bridge; the legacy `/api/links` and `/api/subs` handlers still use Jinx's local state and must not be represented as fully core-backed yet. They do
not prove connectivity to a live 3x-ui service. Before production use, configure the
four environment variables on a staging service and verify status, client creation,
listing, deletion, subscription output and an actual V2RayNG connection. The target
panel's live SQLite database must be backed up before any future migration.
