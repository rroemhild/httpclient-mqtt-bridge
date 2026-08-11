import json
import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class BrokerConfig(BaseModel):
    host: str
    port: int = 1883
    username: str | None = None
    password: str | None = None
    tls: bool = False
    client_id: str | None = None


class RouteConfig(BaseModel):
    path: str | None = None
    topic: str
    label: str
    type: Literal["publish", "subscribe"] = "publish"
    payload: str | None = None
    json_path: str | None = None
    unit: str | None = None
    group: str = "General"
    qos: int = 0
    retain: bool = False
    broker: BrokerConfig | None = None

    @field_validator("path")
    @classmethod
    def path_must_start_with_slash(cls, v: str | None) -> str | None:
        if v is not None and not v.startswith("/"):
            raise ValueError("path must start with '/'")
        return v

    @field_validator("qos")
    @classmethod
    def qos_must_be_valid(cls, v: int) -> int:
        if v not in (0, 1, 2):
            raise ValueError("qos must be 0, 1, or 2")
        return v

    @model_validator(mode="after")
    def fields_match_type(self) -> "RouteConfig":
        if self.type == "publish" and self.payload is None:
            raise ValueError(
                f"Route '{self.path}': payload is required for type=publish"
            )
        if self.type == "subscribe" and self.payload is not None:
            raise ValueError(
                f"Route '{self.path}': payload is not allowed for type=subscribe"
            )
        return self


class BridgeConfig(BaseModel):
    routes: list[RouteConfig] = Field(default_factory=list)

    @field_validator("routes")
    @classmethod
    def fill_missing_paths(cls, v: list[RouteConfig]) -> list[RouteConfig]:
        """Routes loaded without a path (e.g. hand-edited routes.json, or
        routes created before path auto-generation existed) get one
        generated from their group+label, resolving collisions against
        every path already used in this list."""
        used_paths = {r.path for r in v if r.path is not None}
        for route in v:
            if route.path is None:
                route.path = generate_path(route.group, route.label, used_paths)
                used_paths.add(route.path)
        return v

    @field_validator("routes")
    @classmethod
    def paths_must_be_unique(cls, v: list[RouteConfig]) -> list[RouteConfig]:
        paths = [r.path for r in v]
        duplicates = {p for p in paths if paths.count(p) > 1}
        if duplicates:
            raise ValueError(f"duplicate paths in config: {duplicates}")
        return v


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "x"


def generate_path(group: str, label: str, existing_paths: set[str]) -> str:
    """Build a short, stable path from group+label, e.g. /r/living-room/light-on.
    Appends -2, -3, ... on collision with an already-used path."""
    base = f"/r/{slugify(group)}/{slugify(label)}"
    if base not in existing_paths:
        return base
    suffix = 2
    while f"{base}-{suffix}" in existing_paths:
        suffix += 1
    return f"{base}-{suffix}"


def load_routes(path: str | Path) -> BridgeConfig:
    config_path = Path(path)
    if not config_path.is_file():
        config = BridgeConfig(routes=[])
        save_routes(config_path, config)
        return config
    data = json.loads(config_path.read_text(encoding="utf-8"))
    return BridgeConfig.model_validate(data)


def save_routes(path: str | Path, config: BridgeConfig) -> None:
    config_path = Path(path)
    payload = config.model_dump_json(indent=2, exclude_none=True)
    tmp_path = config_path.with_suffix(config_path.suffix + ".tmp")
    tmp_path.write_text(payload + "\n", encoding="utf-8")
    os.replace(tmp_path, config_path)
