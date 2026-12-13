import logging
import threading

import paho.mqtt.client as mqtt

from .routes import BrokerConfig
from .settings import Settings

logger = logging.getLogger("httpclient_mqtt_bridge.mqtt")


def _default_broker(settings: Settings) -> BrokerConfig:
    return BrokerConfig(
        host=settings.mqtt_host,
        port=settings.mqtt_port,
        username=settings.mqtt_username,
        password=settings.mqtt_password,
        tls=settings.mqtt_tls,
        client_id=settings.mqtt_client_id,
    )


def _broker_key(broker: BrokerConfig) -> tuple:
    return (broker.host, broker.port, broker.username, broker.tls, broker.client_id)


class _BrokerConnection:
    def __init__(self, broker: BrokerConfig, default_client_id: str) -> None:
        self._client = mqtt.Client(
            client_id=broker.client_id or default_client_id,
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        )
        if broker.username:
            self._client.username_pw_set(broker.username, broker.password)
        if broker.tls:
            self._client.tls_set()

        self._client.on_message = self._on_message
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect

        self._host = broker.host
        self._port = broker.port
        self._lock = threading.Lock()
        self._values: dict[str, str] = {}
        self._subscribed_topics: dict[str, int] = {}
        self._connected = False
        self._last_error: str | None = None

    def _on_message(self, _client, _userdata, message: mqtt.MQTTMessage) -> None:
        with self._lock:
            self._values[message.topic] = message.payload.decode(
                "utf-8", errors="replace"
            )

    def _on_connect(self, client, _userdata, _flags, reason_code, _properties) -> None:
        if reason_code != 0:
            logger.error(
                "MQTT connect failed (%s:%s): %s", self._host, self._port, reason_code
            )
            with self._lock:
                self._connected = False
                self._last_error = str(reason_code)
            return
        logger.info("MQTT connected to %s:%s", self._host, self._port)
        with self._lock:
            self._connected = True
            self._last_error = None
            topics = dict(self._subscribed_topics)
        # (Re-)subscribe on every connect, since a broker restart/reconnect
        # drops any subscriptions that were only ever sent once at startup.
        for topic, qos in topics.items():
            client.subscribe(topic, qos=qos)
            logger.info("MQTT subscribed to %s (%s:%s)", topic, self._host, self._port)

    def _on_disconnect(
        self, _client, _userdata, _flags, reason_code, _properties
    ) -> None:
        with self._lock:
            self._connected = False
            if reason_code != 0:
                self._last_error = str(reason_code)
        if reason_code != 0:
            logger.warning(
                "MQTT disconnected (%s:%s): %s", self._host, self._port, reason_code
            )

    def status(self) -> dict:
        with self._lock:
            return {
                "host": self._host,
                "port": self._port,
                "connected": self._connected,
                "last_error": self._last_error,
            }

    def connect(self) -> None:
        # connect_async + loop_start: the client connects in the background
        # and paho retries automatically on failure/disconnect, so a broker
        # that's unreachable at startup (e.g. no MQTT config set up yet)
        # doesn't block or crash app startup.
        self._client.connect_async(self._host, self._port)
        self._client.loop_start()
        logger.info("MQTT connecting to %s:%s (async)", self._host, self._port)

    def disconnect(self) -> None:
        self._client.loop_stop()
        self._client.disconnect()

    def subscribe(self, topic: str, qos: int = 0) -> None:
        with self._lock:
            if topic in self._subscribed_topics:
                return
            self._subscribed_topics[topic] = qos
        self._client.subscribe(topic, qos=qos)
        logger.info("MQTT subscribed to %s (%s:%s)", topic, self._host, self._port)

    def latest_value(self, topic: str) -> str | None:
        with self._lock:
            return self._values.get(topic)

    def publish(
        self, topic: str, payload: str, qos: int = 0, retain: bool = False
    ) -> None:
        result = self._client.publish(topic, payload, qos=qos, retain=retain)
        result.wait_for_publish(timeout=5)
        if result.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(
                f"MQTT publish failed (rc={result.rc}) on topic '{topic}'"
            )


class MqttPublisher:
    def __init__(self, settings: Settings) -> None:
        self._default_broker = _default_broker(settings)
        self._default_client_id = settings.mqtt_client_id
        self._connections: dict[tuple, _BrokerConnection] = {}

    def _connection_for(self, broker: BrokerConfig | None) -> _BrokerConnection:
        broker = broker or self._default_broker
        key = _broker_key(broker)
        connection = self._connections.get(key)
        if connection is None:
            connection = _BrokerConnection(broker, self._default_client_id)
            connection.connect()
            self._connections[key] = connection
        return connection

    def connect(self) -> None:
        self._connection_for(None)

    def close_unused(self, brokers_in_use: list[BrokerConfig | None]) -> None:
        """Disconnect route-specific brokers no route refers to anymore
        (e.g. after deleting the last route using them). The default
        broker is always kept."""
        keep = {_broker_key(b or self._default_broker) for b in brokers_in_use}
        keep.add(_broker_key(self._default_broker))
        for key in [k for k in self._connections if k not in keep]:
            self._connections.pop(key).disconnect()

    def ensure_connected(self, broker: BrokerConfig | None) -> None:
        """Open the connection to a broker ahead of its first use, so the
        first request to a route doesn't race the initial connect and so
        the broker shows up in status()."""
        self._connection_for(broker)

    def status(self) -> list[dict]:
        """Connection state of every broker currently in use, default
        broker first."""
        default_key = _broker_key(self._default_broker)
        result = []
        for key, connection in self._connections.items():
            entry = connection.status()
            entry["default"] = key == default_key
            result.append(entry)
        result.sort(key=lambda e: not e["default"])
        return result

    def disconnect(self) -> None:
        for connection in self._connections.values():
            connection.disconnect()
        self._connections.clear()

    def reconfigure(self, settings: Settings) -> None:
        """Replace the default broker connection with a new one built from
        updated settings. Route-specific broker connections are left
        untouched, since they don't depend on Settings."""
        default_key = _broker_key(self._default_broker)
        old_connection = self._connections.pop(default_key, None)
        if old_connection is not None:
            old_connection.disconnect()

        self._default_broker = _default_broker(settings)
        self._default_client_id = settings.mqtt_client_id
        self.connect()

    def publish(
        self,
        topic: str,
        payload: str,
        qos: int = 0,
        retain: bool = False,
        broker: BrokerConfig | None = None,
    ) -> None:
        connection = self._connection_for(broker)
        connection.publish(topic, payload, qos=qos, retain=retain)

    def subscribe(
        self, topic: str, qos: int = 0, broker: BrokerConfig | None = None
    ) -> None:
        connection = self._connection_for(broker)
        connection.subscribe(topic, qos=qos)

    def latest_value(
        self, topic: str, broker: BrokerConfig | None = None
    ) -> str | None:
        connection = self._connection_for(broker)
        return connection.latest_value(topic)
