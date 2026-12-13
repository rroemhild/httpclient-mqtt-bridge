"""Shared fixtures.

app.main loads settings and routes at import time, so the environment has
to point at throwaway files *before* the first import. Each test then gets
its own config/routes files via the `bridge` fixture, which swaps them in
and rebuilds the module-level state.

paho's network calls are patched out for the whole session: no test ever
talks to a real broker. Connection state is driven by calling the
connection's on_connect/on_disconnect callbacks directly.
"""

import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

API_KEY = "test-key"

_SESSION_DIR = Path(tempfile.mkdtemp(prefix="bridge-tests-"))
os.environ["API_KEY"] = API_KEY
os.environ["CONFIG_PATH"] = str(_SESSION_DIR / "config.json")
os.environ["ROUTES_CONFIG_PATH"] = str(_SESSION_DIR / "routes.json")
for _var in (
    "MQTT_HOST",
    "MQTT_PORT",
    "MQTT_USERNAME",
    "MQTT_PASSWORD",
    "MQTT_TLS",
    "MQTT_CLIENT_ID",
):
    os.environ.pop(_var, None)

for _method in ("connect_async", "loop_start", "loop_stop", "disconnect", "subscribe"):
    patch(f"paho.mqtt.client.Client.{_method}").start()


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    """Fresh app state backed by files in tmp_path.

    Returns a namespace with the app module, file paths and helpers to set
    and read routes.
    """
    # main must be imported before admin: admin imports main, and main
    # imports admin at its end (the same order uvicorn uses).
    from app import main  # isort: skip
    from app import admin  # isort: skip
    from app.mqtt_client import MqttPublisher
    from app.settings import load_settings

    routes_path = tmp_path / "routes.json"
    config_path = tmp_path / "config.json"
    monkeypatch.setenv("ROUTES_CONFIG_PATH", str(routes_path))
    monkeypatch.setenv("CONFIG_PATH", str(config_path))

    main.mqtt_publisher.disconnect()
    main.settings = load_settings()
    main.mqtt_publisher = MqttPublisher(main.settings)
    main.mqtt_publisher.connect()
    admin._login_attempts.clear()

    def set_routes(routes: list[dict]) -> None:
        routes_path.write_text(json.dumps({"routes": routes}), encoding="utf-8")
        main.reload_routes()

    def read_routes() -> list[dict]:
        return json.loads(routes_path.read_text(encoding="utf-8"))["routes"]

    def connections():
        return list(main.mqtt_publisher._connections.values())

    def connect_all() -> None:
        for conn in connections():
            conn._on_connect(conn._client, None, None, 0, None)

    set_routes([])
    return SimpleNamespace(
        main=main,
        routes_path=routes_path,
        config_path=config_path,
        set_routes=set_routes,
        read_routes=read_routes,
        connections=connections,
        connect_all=connect_all,
    )


@pytest.fixture
def client(bridge):
    from fastapi.testclient import TestClient

    return TestClient(bridge.main.app)


@pytest.fixture
def admin_client(bridge):
    """A TestClient with a valid admin session cookie."""
    from fastapi.testclient import TestClient

    client = TestClient(bridge.main.app)
    response = client.post(
        "/admin/login", data={"api_key": API_KEY}, follow_redirects=False
    )
    assert response.status_code == 303
    return client


@pytest.fixture
def auth():
    """Header for the watch-facing endpoints."""
    return {"Authorization": API_KEY}


@pytest.fixture
def mock_publish():
    from app.mqtt_client import _BrokerConnection

    with patch.object(_BrokerConnection, "publish") as publish:
        yield publish


LIGHT = {
    "label": "Light on",
    "topic": "home/light/set",
    "group": "Living Room",
    "payload": "ON",
}
TEMP = {
    "label": "Temperature",
    "topic": "home/sensor",
    "group": "Living Room",
    "type": "subscribe",
    "json_path": "data.temp",
    "unit": "°C",
}
GARAGE = {
    "label": "Garage",
    "topic": "garage/set",
    "group": "Outside",
    "payload": "OPEN",
    "broker": {
        "host": "garage.example",
        "port": 1884,
        "username": "u",
        "password": "s3cret",
    },
}
