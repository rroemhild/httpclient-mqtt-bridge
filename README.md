# HttpClient MQTT Bridge

[![CI](https://github.com/rroemhild/httpclient-mqtt-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/rroemhild/httpclient-mqtt-bridge/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A simple HTTP-to-MQTT bridge for the smartwatch app **HttpClient**. Routes
(path, topic, payload) are configured via a JSON file; each configured
path either publishes a payload to an MQTT topic, or returns the latest
value received on an MQTT topic as plain text. Access is protected by a
system-wide API key sent in the `Authorization` header.

HttpClient is available for both [Garmin](https://apps.garmin.com/de-DE/apps/da241207-e929-4cdf-9662-11ab17ffd70d) smartwatches and [Wear OS](https://github.com/cmader/HttpClient-WearOS):

Both variants speak the same endpoint definition format, so this bridge
works identically with either. It also serves this endpoint definition
under `/endpoints`, so all configured routes are directly browsable on
the watch without maintaining URLs manually in the app.

A web UI at `/admin/` lets you add, edit, and delete routes and edit the
MQTT connection settings without touching the JSON files by hand — see
[Web UI](#web-ui) below.

## Project layout

```
app/                  Python package with the application
├── main.py           FastAPI app, route registration, /endpoints, /healthz
├── settings.py       App-wide settings (config.json + env override)
├── routes.py         Route config (routes.json)
├── mqtt_client.py    MQTT publisher/subscriber (paho-mqtt)
├── admin.py          Web UI: login, route/settings CRUD
├── templates/        Jinja2 templates for the web UI
└── static/           htmx and SortableJS (vendored, no CDN dependency)
tests/                pytest suite (no MQTT broker needed)
test_client.py        Interactive CLI client, see below
config.json.example   Template for config.json (app settings, secrets)
routes.json.example   Example routes, including an alternate broker
Dockerfile            Container build
```

`config.json` and `routes.json` live in the project root by default, not
inside the `app/` package — they are runtime configuration, not code. In
Docker, they instead live under `/data` (a mounted volume), see
[Docker](#docker) below.

## Setup

```bash
uv sync
cp config.json.example config.json
cp routes.json.example routes.json
```

Then fill in `config.json` with a real `api_key` and your MQTT
credentials.

## Configuration

There are two config files:

- `config.json`: app-wide settings (API key, MQTT connection, base URL,
  path to the route config). See `app/settings.py`.
- `routes.json`: the actual routes (path, topic, payload). See
  `app/routes.py`.

Every value in `config.json` can be overridden by an environment variable
of the same name (e.g. `API_KEY`, `MQTT_HOST`) — useful for container
deployments where secrets are injected via env instead of a file. If
`config.json` is missing entirely, only environment variables and the
built-in defaults apply; only `api_key` has no default and must be set
via file or env.

### App configuration (`config.json`)

```json
{
  "api_key": "changeme-please-generate-a-real-secret",
  "routes_config_path": "routes.json",
  "mqtt_host": "localhost",
  "mqtt_port": 1883,
  "mqtt_username": null,
  "mqtt_password": null,
  "mqtt_tls": false,
  "mqtt_client_id": "httpclient-mqtt-bridge"
}
```

| Field                 | Env override         | Default                  | Description                                |
|-----------------------|-----------------------|---------------------------|---------------------------------------------|
| `api_key`             | `API_KEY`             | – (required)              | System-wide API key, see below              |
| `routes_config_path`  | `ROUTES_CONFIG_PATH`  | `routes.json`             | Path to the route config                    |
| `mqtt_host`           | `MQTT_HOST`            | `localhost`               | Broker hostname                             |
| `mqtt_port`           | `MQTT_PORT`            | `1883`                    | Broker port                                 |
| `mqtt_username`       | `MQTT_USERNAME`        | –                         | Optional MQTT username                      |
| `mqtt_password`       | `MQTT_PASSWORD`        | –                         | Optional MQTT password                      |
| `mqtt_tls`            | `MQTT_TLS`             | `false`                   | `true` enables TLS                          |
| `mqtt_client_id`      | `MQTT_CLIENT_ID`       | `httpclient-mqtt-bridge`  | MQTT client ID                              |

The path to the app config itself can be overridden via `CONFIG_PATH`
(default: `config.json` in the working directory).

### Routes (`routes.json`)

There are two route types, controlled via `type`:

- `publish` (default): an HTTP call triggers an MQTT publish (the
  original behavior).
- `subscribe`: an HTTP call returns the last value received on an MQTT
  topic, e.g. for sensor data that HttpClient displays.

```json
{
  "routes": [
    {
      "topic": "garmin/checkin",
      "payload": "{\"event\": \"checkin\"}",
      "label": "Check-in",
      "group": "Garmin",
      "qos": 0,
      "retain": false
    }
  ]
}
```

- `path` (optional): the HTTP path the route is reachable under. If
  omitted, it's generated automatically from `group`+`label` the next
  time `routes.json` is loaded (e.g. `Garmin` + `Check-in` →
  `/r/garmin/check-in`), with a `-2`, `-3`, ... suffix appended on
  collision with another route's path. Once generated, the path is
  written back to `routes.json` and stays fixed — editing `group` or
  `label` afterward by hand does *not* regenerate it; only the [Web
  UI](#web-ui) recomputes the path on every edit. You can also set an
  explicit `path` yourself (must start with `/` and be unique) if you
  want a specific, stable URL.
- `topic`: the MQTT topic (publish target, or subscribe source).
- `label`: display name for the route, e.g. on the watch in HttpClient.
- `type` (optional, default `publish`): `publish` or `subscribe`.
- `payload`: static payload string for `type: publish`, sent as-is. Must
  not be set for `type: subscribe`.
- `group` (optional, default `General`): group name the route is filed
  under in HttpClient.
- `qos` (optional, default `0`): MQTT QoS (0, 1, or 2). For `subscribe`,
  this is the QoS level of the subscription.
- `retain` (optional, default `false`): MQTT retain flag, only relevant
  for `publish`.
- `broker` (optional): an alternate MQTT broker for this route only, see
  below. If omitted, the default broker from `config.json` is used.

The path to the route config can be overridden via `routes_config_path`
in `config.json`, or the `ROUTES_CONFIG_PATH` environment variable
(default: `routes.json` in the working directory).

### Displaying sensor data (`type: subscribe`)

According to its documentation, HttpClient can display a plain text
response (`text/plain`, status 200) directly on the watch. With
`type: subscribe`, a route returns the last value received on the given
`topic` as plain text:

```json
{
  "topic": "home/tasmota/tele/tasmota_XXXXXX/STATE",
  "label": "TV Status",
  "group": "Living Room",
  "type": "subscribe"
}
```

If the payload on the topic is JSON, `json_path` (dot notation, e.g.
`data.temperature`) selects the field to display. `unit` appends a unit
to the displayed value:

```json
{
  "topic": "home/sensors/garden/state",
  "label": "Outside Temperature",
  "group": "Garden",
  "type": "subscribe",
  "json_path": "data.temperature",
  "unit": "°C"
}
```

Given a payload like `{"data": {"temperature": 21.4}}`, the route
returns the text `21.4 °C`.

- `json_path` (optional): dot-separated path into a JSON payload (e.g.
  `data.temperature`). If omitted, the raw payload is returned as text
  (useful for plain string payloads).
- `unit` (optional): appended to the value with a space (e.g. `°C`, `%`,
  `kWh`).

The bridge subscribes to all `subscribe` topics on startup and keeps the
last received value in memory — the HTTP call returns it immediately,
without waiting for a new MQTT message. If no message has been received
on the topic yet since startup (e.g. right after a restart, before the
sensor sends its next value), the route responds with `503`. For values
that should be available immediately after a restart, the publisher
should use MQTT retain (`retain: true`).

### Alternate broker per route (`broker`)

By default, all routes use the broker configured in `config.json`. For
individual routes, an alternate broker can be specified, e.g. when a
device is connected to a different MQTT server:

```json
{
  "topic": "gate/cmnd/open",
  "payload": "1",
  "label": "Open Gate",
  "group": "Outside",
  "broker": {
    "host": "mqtt.another-server.local",
    "port": 1883,
    "username": "gate-user",
    "password": "secret",
    "tls": false
  }
}
```

- `host` (required if `broker` is set): hostname of the alternate broker.
- `port` (optional, default `1883`).
- `username` / `password` (optional).
- `tls` (optional, default `false`).
- `client_id` (optional): a dedicated MQTT client ID for this broker; if
  omitted, the global `mqtt_client_id` from `config.json` is used.

For each unique broker configuration (host/port/username/TLS/client ID),
exactly one connection is established and reused — multiple routes
sharing the same alternate broker share a single connection. The
connection to a route-specific broker is established on the first call
to that route (not at app startup), so a rarely used, currently
unreachable secondary broker doesn't block the bridge from starting.

### Authentication

The API key (`api_key`/`API_KEY`, see above) applies system-wide to all
routes (no per-route key) and is expected in the `Authorization` header,
without a `Bearer` prefix:

```
Authorization: <API_KEY>
```

### HttpClient integration (Garmin & Wear OS)

`GET /endpoints` generates the endpoint definition from `routes.json` in
the HttpClient format (see the app documentation for the respective
platform). Routes are grouped by `group` and labeled with `label`, and
listed with their relative path (e.g. `/r/living-room/light-on`) — the
app resolves each route against the Base URL it's already configured
with. This endpoint is also protected by the `Authorization` header. The
format is identical on Garmin and Wear OS, so the following steps apply
to both.

Configure the auth header once, globally, in HttpClient
(`Authorization: <API_KEY>`), so it is sent automatically both when
fetching `/endpoints` and on every individual request.

In the HttpClient app, set "Base URL" to `https://bridge.example.net/`
(the app automatically appends `/endpoints`) and set "Endpoint Definition
Location" to "Base URL (+ /endpoints)".

## Running

```bash
uv run uvicorn app.main:app --host 0.0.0.0 --port 8100
```

Requires `config.json` to exist with `api_key` set (or the `API_KEY`
environment variable to be set).

## Calling a route

```bash
curl -H "Authorization: changeme-please-generate-a-real-secret" \
  "http://localhost:8100/garmin/checkin"
```

Health check without auth: `GET /healthz`. It answers 200 as long as
the app is running, e.g.
`{"status": "ok", "routes": 12, "mqtt": {"connected": 2, "total": 2}}`.
If a broker is unreachable, `status` is `degraded` but the response is
still 200: the web UI must stay reachable (also behind proxies that
drop unhealthy containers) so a broken MQTT config can be fixed. Broker
state is reported as counts only, so the unauthenticated endpoint
doesn't reveal broker hostnames. The Docker image's `HEALTHCHECK` uses
this endpoint.

## Web UI

A small web UI at `/admin/` lets you manage routes and connection
settings without editing `routes.json`/`config.json` by hand:

```
http://localhost:8100/admin/
```

Log in with the same API key used everywhere else (see
[Authentication](#authentication)). The session is a signed cookie valid
for 12 hours; there's no separate user/password system, since the API
key is already the single source of truth for access.

- **Routes** (`/admin/`): list, add, edit, and delete routes, including
  the `subscribe`-specific fields (`json_path`, `unit`) and the optional
  per-route `broker` override. The `path` isn't a form field — it's
  generated automatically from `group` and `label` (e.g. `Living Room` +
  `Light On` → `/r/living-room/light-on`), with a `-2`, `-3`, ... suffix
  appended on collision. Renaming a route's label or moving it to a
  different group changes its path immediately, since the exact path
  otherwise has no meaning of its own — the endpoint definition served
  under `/endpoints` always reflects the current paths, so watches pick
  up the change the next time they refresh it.
- **Order**: drag the grip handle (⋮⋮) next to a route to move it within its
  group, or the one next to a group heading to move the whole group. The
  new order is saved immediately; it's simply the order of the list in
  `routes.json` and is used as-is for the menu under `/endpoints`. Paths
  don't change when reordering, so watch URLs keep working. To move a
  route to a different group, change its group in the edit form.
- **Test**: the *Test* button next to a route runs it from the browser,
  so you can check a route without the watch. For `publish` routes it
  sends the payload (after a confirmation, since it triggers the real
  action); for `subscribe` routes it shows the current value, with
  `json_path` and `unit` applied, exactly as the watch would get it.
- **Duplicate**: opens the add form prefilled with a copy of the route
  (label suffixed with "(copy)"). A broker password of the original is
  kept unless you enter a new one. The copy is placed right below the
  original.
- **MQTT status**: the top of the route list shows every broker in use
  (the default one and any per-route `broker`) and whether it is
  connected. Brokers are connected at startup and whenever routes
  change, so a per-route broker is ready before its first request;
  connections to brokers no route uses anymore are closed.
- **Export / Import**: *Export* downloads the current routes as
  `routes-YYYY-MM-DD.json`. Note that it contains per-route broker
  passwords, if any. *Import* uploads such a file and **replaces all
  routes**; the file is validated first and rejected as a whole if
  anything is wrong. The previous routes are kept as `routes.json.bak`
  next to `routes.json`, so the last import can be undone on the server.
  Watches keep their current menu until the endpoint definition is
  reloaded on the watch.
- **Settings** (`/admin/settings`): edit the default MQTT connection
  (host, port, username, password, TLS, client ID). The
  `api_key` itself is shown but not editable here — change it via
  `config.json` or the `API_KEY` environment variable directly, so the
  UI can't lock you out of itself.

Saving either page writes the underlying JSON file atomically and
reloads it in the running process immediately — added/changed/removed
routes take effect right away, and a changed default MQTT connection is
reconnected on the spot. No restart is needed. Route-specific broker
connections opened before a settings change are left alone; the reload
only affects the default broker connection used when a route has no
`broker` override.

The UI is server-rendered with [htmx](https://htmx.org) (vendored under
`app/static/`, no CDN dependency, no separate frontend build). It's
served over plain HTTP by the bridge itself — put it behind the same
HTTPS reverse proxy as the rest of the bridge (see
[HTTPS](#https)) before exposing it beyond `localhost`, since the
session cookie and form submissions include the API key.

## Tests

```bash
uv run pytest
```

The suite covers the watch API (`/endpoints`, publish/subscribe routes,
`/healthz`), the web UI (login, route CRUD, reorder, test button,
duplicate, import/export, settings), the routes/settings models and the
MQTT connection bookkeeping. It needs no MQTT broker: paho's network
calls are patched out and connection state is simulated. Each test
works on its own temporary `config.json`/`routes.json`, so your local
files are never touched. CI runs the suite on every pull request, and
before every Docker image build on pushes to `main` and `v*` tags: if
lint or tests fail, no image is built or pushed.

## Test client

`test_client.py` is a small interactive terminal client that mimics the
HttpClient watch app on the desktop, without needing an actual watch. It
fetches `/endpoints`, lets you navigate the group/route hierarchy with
number keys, and calls the selected route the same way the watch would:

```bash
uv run python test_client.py --base-url http://localhost:8100 --api-key changeme-please-generate-a-real-secret
```

Useful for verifying route configuration and MQTT connectivity end to
end before pointing an actual watch at the bridge.

## Docker

The image expects `config.json` and `routes.json` under `/data` (a
declared volume, `CONFIG_PATH`/`ROUTES_CONFIG_PATH` are set accordingly in
the image), so a single volume covers both files, including the
auto-generated `config.json` from first start (see [Setup](#setup)) and
any routes/settings changes made via the [Web UI](#web-ui):

```bash
docker build -t httpclient-mqtt-bridge .

docker run -d -p 8100:8100 --name=httpclient-mqtt-bridge -v bridge-data:/data httpclient-mqtt-bridge
```

Or with Docker Compose (see `docker-compose.yml`):

```bash
docker compose up -d
```

Config changes made outside the container (e.g. editing the files
directly on the volume) don't require a rebuild, and secrets don't end up
in an image layer. Alternatively, all values can be set entirely via
`-e API_KEY=...` (Docker env variables) instead of `config.json`.

A prebuilt image is published to the GitHub Container Registry on every
push to `main` and rebuilt weekly to pick up upstream base image security
patches (see `.github/workflows/docker.yml`):

```bash
docker pull ghcr.io/rroemhild/httpclient-mqtt-bridge:latest
```

## HTTPS

Garmin devices only accept HTTPS connections for HttpClient (except to
`localhost`); the same should be verified for the Wear OS variant, see
its documentation. The bridge itself only speaks HTTP; TLS is terminated
by a reverse proxy in front of it (e.g. Caddy, Traefik, nginx) with a
publicly trusted certificate (e.g. Let's Encrypt). According to Garmin's
docs, self-signed certificates don't work.

## License

[MIT](LICENSE)
