"""Broker connection bookkeeping in app.mqtt_client (no network involved)."""

from types import SimpleNamespace
from unittest.mock import patch

import paho.mqtt.client as mqtt
import pytest

from app.mqtt_client import MqttPublisher, _BrokerConnection
from app.routes import BrokerConfig
from app.settings import Settings

OTHER = BrokerConfig(host="other.example", port=1884)


@pytest.fixture
def publisher():
    publisher = MqttPublisher(Settings(api_key="k", mqtt_host="default.example"))
    publisher.connect()
    return publisher


def test_status_tracks_connect_and_disconnect(publisher):
    conn = next(iter(publisher._connections.values()))
    assert publisher.status()[0]["connected"] is False

    conn._on_connect(conn._client, None, None, 0, None)
    assert publisher.status()[0] == {
        "host": "default.example",
        "port": 1883,
        "connected": True,
        "last_error": None,
        "default": True,
    }

    conn._on_disconnect(conn._client, None, None, 7, None)
    status = publisher.status()[0]
    assert status["connected"] is False
    assert status["last_error"] == "7"


def test_failed_connect_is_reported(publisher):
    conn = next(iter(publisher._connections.values()))
    conn._on_connect(conn._client, None, None, 5, None)
    assert publisher.status()[0]["connected"] is False
    assert publisher.status()[0]["last_error"] == "5"


def test_default_broker_is_listed_first(publisher):
    publisher.ensure_connected(OTHER)
    assert [s["default"] for s in publisher.status()] == [True, False]


def test_close_unused_keeps_default_broker(publisher):
    publisher.ensure_connected(OTHER)

    publisher.close_unused([None])

    assert [s["host"] for s in publisher.status()] == ["default.example"]


def test_close_unused_keeps_brokers_still_in_use(publisher):
    publisher.ensure_connected(OTHER)
    publisher.close_unused([OTHER])
    assert len(publisher.status()) == 2


def test_subscribe_is_deduplicated_and_renewed_on_reconnect(publisher):
    conn = next(iter(publisher._connections.values()))
    with patch.object(conn._client, "subscribe") as subscribe:
        publisher.subscribe("a/b", qos=1)
        publisher.subscribe("a/b", qos=1)
        assert subscribe.call_count == 1

        conn._on_connect(conn._client, None, None, 0, None)
        assert subscribe.call_count == 2


def test_latest_value_comes_from_received_messages(publisher):
    conn = next(iter(publisher._connections.values()))
    message = SimpleNamespace(topic="a/b", payload="21.5 \xb0C".encode())

    conn._on_message(None, None, message)

    assert publisher.latest_value("a/b") == "21.5 °C"
    assert publisher.latest_value("other") is None


def test_publish_raises_on_failure():
    conn = _BrokerConnection(BrokerConfig(host="h"), "client")
    result = SimpleNamespace(
        rc=mqtt.MQTT_ERR_NO_CONN, wait_for_publish=lambda timeout: None
    )
    with (
        patch.object(conn._client, "publish", return_value=result),
        pytest.raises(RuntimeError, match="publish failed"),
    ):
        conn.publish("a/b", "1")


def test_reconfigure_replaces_default_connection(publisher):
    old = next(iter(publisher._connections.values()))
    publisher.ensure_connected(OTHER)

    publisher.reconfigure(Settings(api_key="k", mqtt_host="new.example"))

    hosts = sorted(s["host"] for s in publisher.status())
    assert hosts == ["new.example", "other.example"]
    assert old not in publisher._connections.values()
