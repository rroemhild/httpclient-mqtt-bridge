"""routes.json model, path generation and settings helpers."""

import json

import pytest
from pydantic import ValidationError

from app.routes import (
    BridgeConfig,
    RouteConfig,
    generate_path,
    load_routes,
    save_routes,
    slugify,
)
from app.settings import api_key_matches, load_settings


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Living Room", "living-room"),
        ("  Light ON!  ", "light-on"),
        ("a/b\\c", "a-b-c"),
        ("---", "x"),
        ("", "x"),
    ],
)
def test_slugify(value, expected):
    assert slugify(value) == expected


def test_generate_path_appends_suffix_on_collision():
    used = {"/r/living-room/light", "/r/living-room/light-2"}
    assert generate_path("Living Room", "Light", set()) == "/r/living-room/light"
    assert generate_path("Living Room", "Light", used) == "/r/living-room/light-3"


def test_missing_paths_are_generated_without_collisions():
    config = BridgeConfig.model_validate(
        {
            "routes": [
                {"label": "Light", "topic": "a", "group": "G", "payload": "1"},
                {"label": "Light", "topic": "b", "group": "G", "payload": "1"},
                {
                    "label": "X",
                    "topic": "c",
                    "group": "G",
                    "payload": "1",
                    "path": "/r/g/light-3",
                },
            ]
        }
    )
    assert [r.path for r in config.routes] == [
        "/r/g/light",
        "/r/g/light-2",
        "/r/g/light-3",
    ]


def test_duplicate_paths_are_rejected():
    route = {"label": "A", "topic": "t", "payload": "1", "path": "/same"}
    with pytest.raises(ValidationError, match="duplicate paths"):
        BridgeConfig.model_validate({"routes": [route, route]})


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"label": "A", "topic": "t"}, "payload is required"),
        (
            {"label": "A", "topic": "t", "type": "subscribe", "payload": "1"},
            "payload is not allowed",
        ),
        ({"label": "A", "topic": "t", "payload": "1", "qos": 3}, "qos must be"),
        ({"label": "A", "topic": "t", "payload": "1", "path": "r/x"}, "start with"),
    ],
)
def test_route_validation(data, message):
    with pytest.raises(ValidationError, match=message):
        RouteConfig.model_validate(data)


def test_save_and_load_roundtrip(tmp_path):
    path = tmp_path / "routes.json"
    config = BridgeConfig.model_validate(
        {"routes": [{"label": "A", "topic": "t", "payload": "1"}]}
    )
    save_routes(path, config)

    assert load_routes(path) == config
    # None fields are left out to keep hand-edited files tidy.
    assert "json_path" not in json.loads(path.read_text())["routes"][0]


def test_load_routes_creates_missing_file(tmp_path):
    path = tmp_path / "routes.json"
    assert load_routes(path).routes == []
    assert path.is_file()


@pytest.mark.parametrize(
    ("candidate", "expected"),
    [
        ("secret", True),
        ("Secret", False),
        ("secre", False),
        ("", False),
        (None, False),
        ("sécret", False),
    ],
)
def test_api_key_matches(candidate, expected):
    assert api_key_matches(candidate, "secret") is expected


def test_env_overrides_config_file(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"api_key": "from-file", "mqtt_port": 1883}))
    monkeypatch.setenv("API_KEY", "from-env")
    monkeypatch.setenv("MQTT_PORT", "8883")
    monkeypatch.setenv("MQTT_TLS", "true")

    settings = load_settings(path)

    assert settings.api_key == "from-env"
    assert settings.mqtt_port == 8883
    assert settings.mqtt_tls is True


def test_first_start_generates_config_with_api_key(tmp_path, monkeypatch):
    monkeypatch.delenv("API_KEY")
    path = tmp_path / "config.json"

    settings = load_settings(path)

    assert len(settings.api_key) >= 32
    assert json.loads(path.read_text())["api_key"] == settings.api_key
