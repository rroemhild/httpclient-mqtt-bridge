"""Endpoints the watch talks to: /endpoints, the routes themselves, /healthz."""

import pytest
from conftest import GARAGE, LIGHT, TEMP

import test_client as cli


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "wrong"}, {"Authorization": "test-këy".encode()}],
    ids=["missing", "wrong", "non-ascii"],
)
def test_endpoints_requires_api_key(client, headers):
    assert client.get("/endpoints", headers=headers).status_code == 401


def test_endpoints_lists_groups_and_relative_paths_in_order(bridge, client, auth):
    bridge.set_routes([GARAGE, LIGHT, TEMP])

    lines = client.get("/endpoints", headers=auth).text.splitlines()

    assert lines == [
        "- all,All",
        "-- outside,Outside",
        "--- outside_garage,Garage,/r/outside/garage",
        "-- living-room,Living Room",
        "--- living-room_light-on,Light on,/r/living-room/light-on",
        "--- living-room_temperature,Temperature,/r/living-room/temperature",
    ]


def test_endpoints_output_parses_with_test_client(bridge, client, auth):
    """test_client.py parses the definition the same way the watch app does."""
    bridge.set_routes([LIGHT, TEMP])

    root = cli.parse_endpoints(client.get("/endpoints", headers=auth).text)

    group = root.children[0]
    assert group.name == "Living Room"
    assert [(n.name, n.path) for n in group.children] == [
        ("Light on", "/r/living-room/light-on"),
        ("Temperature", "/r/living-room/temperature"),
    ]


def test_publish_route_publishes_payload(bridge, client, auth, mock_publish):
    bridge.set_routes([LIGHT])

    response = client.post("/r/living-room/light-on", headers=auth)

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "topic": "home/light/set"}
    mock_publish.assert_called_once_with("home/light/set", "ON", qos=0, retain=False)


def test_publish_route_accepts_get(bridge, client, auth, mock_publish):
    bridge.set_routes([LIGHT])
    assert client.get("/r/living-room/light-on", headers=auth).status_code == 200


def test_publish_route_requires_api_key(bridge, client, mock_publish):
    bridge.set_routes([LIGHT])
    assert client.post("/r/living-room/light-on").status_code == 401
    mock_publish.assert_not_called()


def test_publish_failure_returns_502(bridge, client, auth, mock_publish):
    bridge.set_routes([LIGHT])
    mock_publish.side_effect = RuntimeError("rc=4")

    assert client.post("/r/living-room/light-on", headers=auth).status_code == 502


def test_subscribe_route_without_value_returns_503(bridge, client, auth):
    bridge.set_routes([TEMP])
    assert client.get("/r/living-room/temperature", headers=auth).status_code == 503


def test_subscribe_route_applies_json_path_and_unit(bridge, client, auth):
    bridge.set_routes([TEMP])
    bridge.connections()[0]._values["home/sensor"] = '{"data": {"temp": 21.5}}'

    response = client.get("/r/living-room/temperature", headers=auth)

    assert response.status_code == 200
    assert response.text == "21.5 °C"


@pytest.mark.parametrize("payload", ["not json", '{"data": {}}', '{"data": 5}'])
def test_subscribe_route_with_unusable_payload_returns_502(
    bridge, client, auth, payload
):
    bridge.set_routes([TEMP])
    bridge.connections()[0]._values["home/sensor"] = payload

    assert client.get("/r/living-room/temperature", headers=auth).status_code == 502


def test_subscribe_route_is_get_only(bridge, client, auth):
    bridge.set_routes([TEMP])
    assert client.post("/r/living-room/temperature", headers=auth).status_code == 405


def test_removed_route_returns_404(bridge, client, auth):
    bridge.set_routes([LIGHT])
    bridge.set_routes([])
    assert client.post("/r/living-room/light-on", headers=auth).status_code == 404


def test_healthz_reports_mqtt_state_as_counts(bridge, client):
    bridge.set_routes([LIGHT, GARAGE])

    body = client.get("/healthz").json()
    assert body == {
        "status": "degraded",
        "routes": 2,
        "mqtt": {"connected": 0, "total": 2},
    }
    assert "garage.example" not in str(body)

    bridge.connect_all()
    body = client.get("/healthz").json()
    assert body["status"] == "ok"
    assert body["mqtt"] == {"connected": 2, "total": 2}
