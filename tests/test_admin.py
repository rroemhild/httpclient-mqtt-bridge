"""Admin web UI under /admin."""

import json
from unittest.mock import patch

import pytest
from conftest import API_KEY, GARAGE, LIGHT, TEMP
from fastapi.testclient import TestClient

# --- Login & session ---


def test_login_with_wrong_key_fails(client):
    response = client.post("/admin/login", data={"api_key": "wrong"})
    assert response.status_code == 401
    assert "Invalid API key" in response.text


def test_login_is_rate_limited(client):
    for _ in range(5):
        client.post("/admin/login", data={"api_key": "wrong"})
    response = client.post("/admin/login", data={"api_key": API_KEY})
    assert response.status_code == 429


def test_login_sets_httponly_cookie_without_secure_over_http(client):
    response = client.post(
        "/admin/login", data={"api_key": API_KEY}, follow_redirects=False
    )
    cookie = response.headers["set-cookie"].lower()
    assert response.status_code == 303
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "secure" not in cookie


@pytest.mark.parametrize(
    ("base_url", "headers"),
    [
        ("https://testserver", {}),
        ("http://testserver", {"X-Forwarded-Proto": "https"}),
    ],
    ids=["direct-https", "behind-tls-proxy"],
)
def test_login_cookie_is_secure_over_https(bridge, base_url, headers):
    client = TestClient(bridge.main.app, base_url=base_url)
    response = client.post(
        "/admin/login",
        data={"api_key": API_KEY},
        headers=headers,
        follow_redirects=False,
    )
    assert "secure" in response.headers["set-cookie"].lower()


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("get", "/admin/"),
        ("get", "/admin/settings"),
        ("get", "/admin/routes/new"),
        ("get", "/admin/routes/export"),
        ("get", "/admin/routes/import"),
        ("post", "/admin/routes/delete"),
    ],
)
def test_pages_require_login(bridge, client, method, url):
    bridge.set_routes([LIGHT])
    if method == "post":
        response = client.post(
            url, data={"path": "/r/living-room/light-on"}, follow_redirects=False
        )
    else:
        response = client.get(url, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login"
    assert len(bridge.read_routes()) == 1


def test_logout_clears_session(admin_client):
    admin_client.post("/admin/logout")
    response = admin_client.get("/admin/", follow_redirects=False)
    assert response.status_code == 303


# --- Dashboard ---


def test_dashboard_lists_routes_and_broker_status(bridge, admin_client):
    bridge.set_routes([LIGHT, GARAGE])
    bridge.connections()[0]._on_connect(None, None, None, 0, None)

    html = admin_client.get("/admin/").text

    assert "Light on" in html and "Garage" in html
    assert 'class="chip up"' in html
    assert 'class="chip down"' in html
    assert "garage.example:1884" in html


def test_dashboard_escapes_label_in_delete_confirmation(bridge, admin_client):
    bridge.set_routes([{**LIGHT, "label": "Kid's Room');alert(1);//"}])

    html = admin_client.get("/admin/").text
    line = next(line for line in html.splitlines() if "data-confirm" in line)

    assert "Kid&#39;s Room&#39;);alert(1);//" in line
    assert 'onsubmit="return confirm(this.dataset.confirm);"' in line


# --- Create / edit / delete ---


def _form(**overrides):
    data = {
        "type": "publish",
        "label": "Light on",
        "group": "Living Room",
        "topic": "home/light/set",
        "payload": "ON",
        "qos": "0",
    }
    data.update(overrides)
    return data


def test_create_route(bridge, admin_client, auth, mock_publish):
    response = admin_client.post(
        "/admin/routes/new", data=_form(), follow_redirects=False
    )

    assert response.status_code == 303
    assert bridge.read_routes()[0]["path"] == "/r/living-room/light-on"
    # The new route is live without a restart.
    assert admin_client.post("/r/living-room/light-on", headers=auth).status_code == 200


@pytest.mark.parametrize("field", ["label", "topic"])
def test_create_route_requires_label_and_topic(bridge, admin_client, field):
    response = admin_client.post("/admin/routes/new", data=_form(**{field: " "}))

    assert response.status_code == 422
    assert "required" in response.text
    assert bridge.read_routes() == []


def test_create_route_with_invalid_qos_shows_error(bridge, admin_client):
    response = admin_client.post("/admin/routes/new", data=_form(qos="5"))
    assert response.status_code == 422
    assert bridge.read_routes() == []


def test_edit_renames_path_and_keeps_broker_password(bridge, admin_client, auth):
    bridge.set_routes([GARAGE])

    response = admin_client.post(
        "/admin/routes/edit",
        data=_form(
            original_path="/r/outside/garage",
            label="Garage door",
            group="Outside",
            broker_host="garage.example",
            broker_port="1884",
            broker_username="u",
            broker_password="",
        ),
        follow_redirects=False,
    )

    route = bridge.read_routes()[0]
    assert response.status_code == 303
    assert route["path"] == "/r/outside/garage-door"
    assert route["broker"]["password"] == "s3cret"
    assert admin_client.post("/r/outside/garage", headers=auth).status_code == 404


def test_edit_form_never_contains_broker_password(bridge, admin_client):
    bridge.set_routes([GARAGE])
    html = admin_client.get("/admin/routes/edit?path=/r/outside/garage").text
    assert "s3cret" not in html


def test_delete_route(bridge, admin_client, auth):
    bridge.set_routes([LIGHT, TEMP])

    admin_client.post("/admin/routes/delete", data={"path": "/r/living-room/light-on"})

    assert [r["label"] for r in bridge.read_routes()] == ["Temperature"]
    assert admin_client.post("/r/living-room/light-on", headers=auth).status_code == 404


def test_type_switch_partial(admin_client):
    subscribe = admin_client.get("/admin/routes/form-fields?type=subscribe").text
    publish = admin_client.get("/admin/routes/form-fields?type=publish").text
    assert 'name="json_path"' in subscribe and 'name="payload"' not in subscribe
    assert 'name="payload"' in publish and 'name="json_path"' not in publish


def test_type_switch_does_not_send_whole_form(bridge, admin_client):
    """The type radios fetch the partial themselves, without hx-include, so
    the broker password isn't put into a GET query string."""
    html = admin_client.get("/admin/routes/new").text
    assert html.count('hx-get="/admin/routes/form-fields"') == 2
    assert "hx-include" not in html


# --- Duplicate ---


def test_duplicate_form_is_prefilled_without_password(bridge, admin_client):
    bridge.set_routes([GARAGE])

    html = admin_client.get("/admin/routes/duplicate?path=/r/outside/garage").text

    assert "Duplicate route" in html
    assert 'value="Garage (copy)"' in html
    assert 'name="duplicate_of" value="/r/outside/garage"' in html
    assert "s3cret" not in html


def test_duplicate_keeps_password_and_is_placed_after_original(bridge, admin_client):
    bridge.set_routes([GARAGE, LIGHT])

    admin_client.post(
        "/admin/routes/new",
        data=_form(
            duplicate_of="/r/outside/garage",
            label="Garage (copy)",
            group="Outside",
            broker_host="garage.example",
            broker_port="1884",
            broker_password="",
        ),
    )

    routes = bridge.read_routes()
    assert [r["label"] for r in routes] == ["Garage", "Garage (copy)", "Light on"]
    assert routes[1]["broker"]["password"] == "s3cret"


# --- Reorder ---


def test_reorder_saves_new_order(bridge, admin_client, auth):
    bridge.set_routes([LIGHT, TEMP, GARAGE])
    order = [
        "/r/outside/garage",
        "/r/living-room/temperature",
        "/r/living-room/light-on",
    ]

    response = admin_client.post("/admin/routes/reorder", data={"path": order})

    assert response.status_code == 204
    assert [r["path"] for r in bridge.read_routes()] == order
    lines = admin_client.get("/endpoints", headers=auth).text.splitlines()
    assert lines[1] == "-- outside,Outside"


@pytest.mark.parametrize(
    "order",
    [
        ["/r/living-room/light-on"],
        ["/r/living-room/light-on", "/r/living-room/temperature", "/r/x/y"],
        ["/r/living-room/light-on", "/r/living-room/light-on"],
    ],
    ids=["missing", "extra", "duplicate"],
)
def test_reorder_rejects_stale_order(bridge, admin_client, order):
    bridge.set_routes([LIGHT, TEMP])

    response = admin_client.post("/admin/routes/reorder", data={"path": order})

    assert response.status_code == 409
    assert [r["label"] for r in bridge.read_routes()] == ["Light on", "Temperature"]


def test_reorder_requires_login(bridge, client):
    bridge.set_routes([LIGHT])
    response = client.post(
        "/admin/routes/reorder", data={"path": ["/r/living-room/light-on"]}
    )
    assert response.status_code == 401


# --- Test button ---


def test_test_button_publishes(bridge, admin_client, mock_publish):
    bridge.set_routes([LIGHT])

    html = admin_client.post(
        "/admin/routes/test", data={"path": "/r/living-room/light-on"}
    ).text

    assert "Published</span>" in html and "ok" in html
    mock_publish.assert_called_once()


def test_test_button_shows_publish_error(bridge, admin_client, mock_publish):
    bridge.set_routes([LIGHT])
    mock_publish.side_effect = RuntimeError("rc=4")

    html = admin_client.post(
        "/admin/routes/test", data={"path": "/r/living-room/light-on"}
    ).text

    assert "fail" in html and "rc=4" in html


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "No value received yet"),
        ('{"data": {"temp": 21.5}}', "21.5 °C"),
        ("garbage", "Could not evaluate value"),
    ],
)
def test_test_button_shows_subscribe_value(bridge, admin_client, value, expected):
    bridge.set_routes([TEMP])
    if value is not None:
        bridge.connections()[0]._values["home/sensor"] = value

    html = admin_client.post(
        "/admin/routes/test", data={"path": "/r/living-room/temperature"}
    ).text

    assert expected in html


def test_test_button_requires_login(bridge, client, mock_publish):
    bridge.set_routes([LIGHT])
    html = client.post(
        "/admin/routes/test", data={"path": "/r/living-room/light-on"}
    ).text
    assert "Not logged in" in html
    mock_publish.assert_not_called()


def test_publish_test_asks_for_confirmation_subscribe_does_not(bridge, admin_client):
    bridge.set_routes([LIGHT, TEMP])
    assert admin_client.get("/admin/").text.count("hx-confirm=") == 1


# --- Export / import ---


def test_export_downloads_routes(bridge, admin_client):
    bridge.set_routes([LIGHT, GARAGE])

    response = admin_client.get("/admin/routes/export")

    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    assert len(json.loads(response.content)["routes"]) == 2


def _upload(client, content: bytes):
    return client.post(
        "/admin/routes/import",
        files={"file": ("routes.json", content, "application/json")},
        follow_redirects=False,
    )


def test_import_replaces_routes_and_keeps_backup(bridge, admin_client, auth):
    bridge.set_routes([LIGHT, TEMP])
    new = {"routes": [{"label": "Only", "topic": "x", "group": "G", "payload": "1"}]}

    response = _upload(admin_client, json.dumps(new).encode())

    assert response.status_code == 303
    assert [r["label"] for r in bridge.read_routes()] == ["Only"]
    backup = json.loads((bridge.routes_path.parent / "routes.json.bak").read_text())
    assert len(backup["routes"]) == 2
    assert admin_client.post("/r/g/only", headers=auth).status_code != 404
    assert admin_client.post("/r/living-room/light-on", headers=auth).status_code == 404


def test_export_import_roundtrip(bridge, admin_client):
    bridge.set_routes([LIGHT, TEMP, GARAGE])
    exported = admin_client.get("/admin/routes/export").content

    bridge.set_routes([])
    _upload(admin_client, exported)

    assert bridge.read_routes() == json.loads(exported)["routes"]
    assert admin_client.get("/admin/routes/export").content == exported


@pytest.mark.parametrize(
    ("content", "error"),
    [
        (b"{nope", "not valid JSON"),
        (b"\xff\xfe\x00", "not UTF-8"),
        (json.dumps({"routes": [{"label": "x"}]}).encode(), "not a valid routes file"),
        (
            json.dumps(
                {
                    "routes": [
                        {"label": "a", "topic": "t", "payload": "1", "path": "/a"},
                        {"label": "b", "topic": "t", "payload": "1", "path": "/a"},
                    ]
                }
            ).encode(),
            "duplicate paths",
        ),
        (b" " * (1024 * 1024 + 1), "too large"),
    ],
    ids=["bad-json", "not-utf8", "invalid-schema", "duplicate-paths", "too-large"],
)
def test_import_rejects_invalid_file_and_changes_nothing(
    bridge, admin_client, content, error
):
    bridge.set_routes([LIGHT])

    response = _upload(admin_client, content)

    assert response.status_code == 422
    assert error in response.text
    assert [r["label"] for r in bridge.read_routes()] == ["Light on"]


def test_import_requires_login(bridge, client):
    bridge.set_routes([LIGHT])
    assert _upload(client, b'{"routes": []}').status_code == 303
    assert len(bridge.read_routes()) == 1


# --- Settings ---


def test_settings_page_never_contains_secrets(bridge, admin_client, monkeypatch):
    html = admin_client.get("/admin/settings").text
    assert API_KEY not in html


def test_settings_update_saves_and_reconnects(bridge, admin_client):
    with patch.object(bridge.main.mqtt_publisher, "reconfigure") as reconfigure:
        response = admin_client.post(
            "/admin/settings",
            data={
                "mqtt_host": "broker.example",
                "mqtt_port": "8883",
                "mqtt_username": "bridge",
                "mqtt_password": "pw",
                "mqtt_tls": "true",
                "mqtt_client_id": "",
            },
            follow_redirects=False,
        )

    saved = json.loads(bridge.config_path.read_text())
    assert response.status_code == 303
    assert saved["mqtt_host"] == "broker.example"
    assert saved["mqtt_port"] == 8883
    assert saved["mqtt_tls"] is True
    assert saved["mqtt_client_id"] == "httpclient-mqtt-bridge"
    assert "api_key" not in saved
    reconfigure.assert_called_once()


def test_settings_update_keeps_password_when_left_empty(bridge, admin_client):
    form = {"mqtt_host": "h", "mqtt_port": "1883", "mqtt_password": "pw"}
    with patch.object(bridge.main.mqtt_publisher, "reconfigure"):
        admin_client.post("/admin/settings", data=form)
        admin_client.post("/admin/settings", data={**form, "mqtt_password": ""})

    assert json.loads(bridge.config_path.read_text())["mqtt_password"] == "pw"
