import hmac
import json
import logging
import os
import secrets
from pathlib import Path

from pydantic import BaseModel

logger = logging.getLogger("httpclient_mqtt_bridge")


class Settings(BaseModel):
    api_key: str
    routes_config_path: str = "routes.json"
    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    mqtt_username: str | None = None
    mqtt_password: str | None = None
    mqtt_tls: bool = False
    mqtt_client_id: str = "httpclient-mqtt-bridge"


def _read_config_file(path: str | Path) -> dict:
    config_path = Path(path)
    if not config_path.is_file():
        return {}
    return json.loads(config_path.read_text(encoding="utf-8"))


def _create_default_config_file(config_path: Path) -> dict:
    """First-run bootstrap: generate a random api_key and persist a minimal
    config so the file (and a stable key) exist on every subsequent start,
    without requiring any file to be seeded from outside the container."""
    api_key = secrets.token_urlsafe(32)
    data = {"api_key": api_key}
    payload = json.dumps(data, indent=2)
    tmp_path = config_path.with_suffix(config_path.suffix + ".tmp")
    tmp_path.write_text(payload + "\n", encoding="utf-8")
    os.replace(tmp_path, config_path)
    logger.warning(
        "No config file found at %s — generated one with a new API key: %s "
        "(save this, it won't be shown again)",
        config_path,
        api_key,
    )
    return data


_ENV_OVERRIDES = {
    "api_key": ("API_KEY", str),
    "routes_config_path": ("ROUTES_CONFIG_PATH", str),
    "mqtt_host": ("MQTT_HOST", str),
    "mqtt_port": ("MQTT_PORT", int),
    "mqtt_username": ("MQTT_USERNAME", str),
    "mqtt_password": ("MQTT_PASSWORD", str),
    "mqtt_tls": ("MQTT_TLS", lambda v: v.lower() == "true"),
    "mqtt_client_id": ("MQTT_CLIENT_ID", str),
}


def default_config_path() -> str:
    return os.environ.get("CONFIG_PATH", "config.json")


def load_settings(path: str | Path | None = None) -> Settings:
    resolved_path = Path(path or default_config_path())
    data = _read_config_file(resolved_path)

    if not data and os.environ.get("API_KEY") is None:
        data = _create_default_config_file(resolved_path)

    for field, (env_var, cast) in _ENV_OVERRIDES.items():
        raw_value = os.environ.get(env_var)
        if raw_value is not None:
            data[field] = cast(raw_value)

    return Settings.model_validate(data)


def save_settings(path: str | Path, settings: Settings) -> None:
    """Persist settings to disk. The api_key is never overwritten via this
    path — it must only ever change through the config file or environment
    directly, to avoid the web UI locking itself out."""
    config_path = Path(path)
    data = _read_config_file(config_path)
    updates = settings.model_dump(exclude={"api_key"})
    data.update(updates)

    payload = json.dumps(data, indent=2)
    tmp_path = config_path.with_suffix(config_path.suffix + ".tmp")
    tmp_path.write_text(payload + "\n", encoding="utf-8")
    os.replace(tmp_path, config_path)


def api_key_matches(candidate: str | None, expected: str) -> bool:
    """Constant-time comparison so response timing doesn't leak how much
    of the key was right. Compares bytes, since compare_digest only
    accepts ASCII-only str."""
    if candidate is None:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))
