import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles

from .mqtt_client import MqttPublisher
from .routes import RouteConfig, load_routes, slugify
from .settings import api_key_matches, load_settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("httpclient_mqtt_bridge")

settings = load_settings()
routes_config = load_routes(settings.routes_config_path)
mqtt_publisher = MqttPublisher(settings)

WATCH_ROUTE_TAG = "watch-route"


@asynccontextmanager
async def lifespan(app: FastAPI):
    mqtt_publisher.connect()
    connect_route_brokers()
    yield
    mqtt_publisher.disconnect()


app = FastAPI(title="HttpClient MQTT Bridge", lifespan=lifespan)


def require_api_key(request: Request) -> None:
    if not api_key_matches(request.headers.get("Authorization"), settings.api_key):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


def publish_route(route: RouteConfig) -> None:
    """Publish a publish-type route's payload. Raises RuntimeError if the
    publish fails. Shared by the watch endpoint and the admin test button."""
    assert route.payload is not None, (
        "publish routes are guaranteed a payload by RouteConfig validation"
    )
    mqtt_publisher.publish(
        topic=route.topic,
        payload=route.payload,
        qos=route.qos,
        retain=route.retain,
        broker=route.broker,
    )


def read_route_value(route: RouteConfig) -> str:
    """Current display value of a subscribe-type route, with json_path and
    unit applied. Raises LookupError if nothing was received yet, ValueError
    if the payload can't be evaluated. Shared by the watch endpoint and the
    admin test button."""
    raw_value = mqtt_publisher.latest_value(route.topic, broker=route.broker)
    if raw_value is None:
        raise LookupError("No value received for this topic yet")

    value = raw_value
    if route.json_path:
        try:
            value = _extract_json_path(raw_value, route.json_path)
        except (json.JSONDecodeError, KeyError) as exc:
            raise ValueError(str(exc)) from exc

    if route.unit:
        value = f"{value} {route.unit}"
    return value


def make_publish_handler(route: RouteConfig):
    async def handler(request: Request):
        require_api_key(request)

        try:
            publish_route(route)
        except RuntimeError as exc:
            logger.error("Publish failed for %s: %s", route.path, exc)
            raise HTTPException(status_code=502, detail="MQTT publish failed") from exc

        return {"status": "ok", "topic": route.topic}

    return handler


def _extract_json_path(payload: str, json_path: str) -> str:
    data = json.loads(payload)
    for key in json_path.split("."):
        if not isinstance(data, dict) or key not in data:
            raise KeyError(f"field '{json_path}' not found in payload")
        data = data[key]
    return str(data)


def make_subscribe_handler(route: RouteConfig):
    async def handler(request: Request):
        require_api_key(request)

        try:
            value = read_route_value(route)
        except LookupError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            logger.error("json_path evaluation failed for %s: %s", route.path, exc)
            raise HTTPException(
                status_code=502, detail="Value could not be evaluated"
            ) from exc

        return PlainTextResponse(value)

    return handler


def rebuild_watch_routes() -> None:
    """(Re-)register all watch routes from the current routes_config
    directly on the app's router. Safe to call repeatedly, e.g. after
    routes.json changed — existing watch routes are removed first so
    renamed/deleted paths don't linger."""
    app.router.routes[:] = [
        r
        for r in app.router.routes
        if not (isinstance(r, APIRoute) and WATCH_ROUTE_TAG in r.tags)
    ]
    for route in routes_config.routes:
        handler = (
            make_subscribe_handler(route)
            if route.type == "subscribe"
            else make_publish_handler(route)
        )
        app.add_api_route(
            route.path,
            handler,
            methods=["GET"] if route.type == "subscribe" else ["GET", "POST"],
            name=route.path.strip("/").replace("/", "_") or "root",
            tags=[WATCH_ROUTE_TAG],
        )


def reload_routes() -> None:
    """Reload routes.json from disk, apply it, and subscribe to any new
    subscribe-type topics. Raises on invalid config; caller must not
    swap in a config that failed to load/validate."""
    global routes_config
    new_config = load_routes(settings.routes_config_path)
    routes_config = new_config
    rebuild_watch_routes()
    connect_route_brokers()


def connect_route_brokers() -> None:
    """Connect every broker the routes use and subscribe all subscribe-type
    topics, and close connections to brokers no route uses anymore.
    Idempotent: existing connections and subscriptions are kept."""
    mqtt_publisher.close_unused([route.broker for route in routes_config.routes])
    for route in routes_config.routes:
        mqtt_publisher.ensure_connected(route.broker)
        if route.type == "subscribe":
            mqtt_publisher.subscribe(route.topic, qos=route.qos, broker=route.broker)


def reload_settings() -> None:
    """Reload config.json from disk (env overrides still apply) and
    reconnect the default MQTT broker if its settings changed."""
    global settings
    new_settings = load_settings()
    settings_changed = new_settings != settings
    settings = new_settings
    if settings_changed:
        mqtt_publisher.reconfigure(settings)


rebuild_watch_routes()


@app.get("/endpoints", response_class=PlainTextResponse)
async def endpoints(request: Request):
    require_api_key(request)

    groups: dict[str, list[RouteConfig]] = {}
    for route in routes_config.routes:
        groups.setdefault(route.group, []).append(route)

    lines = ["- all,All"]
    for group_name, group_routes in groups.items():
        group_id = slugify(group_name)
        lines.append(f"-- {group_id},{group_name}")
        for route in group_routes:
            route_id = f"{group_id}_{slugify(route.label)}"
            lines.append(f"--- {route_id},{route.label},{route.path}")

    return "\n".join(lines)


@app.get("/healthz")
async def healthz():
    # Always 200 while the app is up, even if a broker is unreachable:
    # the admin UI must stay reachable (e.g. through a reverse proxy that
    # drops unhealthy containers) to fix a broken MQTT config. Broker
    # state is reported as counts only, since this endpoint is
    # unauthenticated and shouldn't leak broker hostnames.
    brokers = mqtt_publisher.status()
    connected = sum(1 for b in brokers if b["connected"])
    return {
        "status": "ok" if connected == len(brokers) else "degraded",
        "routes": len(routes_config.routes),
        "mqtt": {"connected": connected, "total": len(brokers)},
    }


from . import admin

app.mount(
    "/admin/static",
    StaticFiles(directory=str(Path(__file__).parent / "static")),
    name="admin-static",
)
app.include_router(admin.router)
