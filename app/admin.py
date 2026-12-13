import hashlib
import json
import os
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, Form, Request, UploadFile
from fastapi.responses import (
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import ValidationError

from . import main as app_module
from .routes import BridgeConfig, RouteConfig, generate_path, save_routes
from .settings import (
    Settings,
    api_key_matches,
    default_config_path,
    save_settings,
)

SESSION_COOKIE = "admin_session"
SESSION_MAX_AGE = 60 * 60 * 12  # 12 hours

LOGIN_RATE_LIMIT = 5
LOGIN_RATE_WINDOW = 60  # seconds

router = APIRouter(prefix="/admin")

# client IP -> (window_start_timestamp, attempt_count). Process-local by
# design: a restart resetting counters is an acceptable tradeoff for
# avoiding a new dependency/store.
_login_attempts: dict[str, tuple[float, int]] = {}


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _check_login_rate_limit(request: Request) -> bool:
    """Returns True if the request is within the rate limit and records the
    attempt; False if the limit is already exceeded (attempt not recorded,
    so the window doesn't keep extending itself)."""
    ip = _client_ip(request)
    now = time.monotonic()
    window_start, count = _login_attempts.get(ip, (now, 0))
    if now - window_start > LOGIN_RATE_WINDOW:
        window_start, count = now, 0
    if count >= LOGIN_RATE_LIMIT:
        return False
    _login_attempts[ip] = (window_start, count + 1)
    return True


def _reset_login_rate_limit(request: Request) -> None:
    _login_attempts.pop(_client_ip(request), None)


def _is_https(request: Request) -> bool:
    """Whether the browser reached us over HTTPS, directly or via a reverse
    proxy that terminates TLS. X-Forwarded-Proto is trusted here even
    without a trusted-proxy list: a spoofed value can only make the cookie
    stricter (Secure), never weaker."""
    if request.url.scheme == "https":
        return True
    forwarded = request.headers.get("x-forwarded-proto", "")
    return forwarded.split(",")[0].strip().lower() == "https"


def _serializer() -> URLSafeTimedSerializer:
    # Derived from the current api_key so it changes if the key rotates,
    # without requiring a separate secret to manage.
    secret = hashlib.sha256(app_module.settings.api_key.encode("utf-8")).hexdigest()
    return URLSafeTimedSerializer(secret, salt="admin-session")


def _is_authenticated(request: Request) -> bool:
    cookie = request.cookies.get(SESSION_COOKIE)
    if not cookie:
        return False
    try:
        _serializer().loads(cookie, max_age=SESSION_MAX_AGE)
    except BadSignature:
        return False
    return True


def _context_processor(request: Request) -> dict:
    path = request.url.path
    if path == "/admin/settings":
        active_nav = "settings"
    elif path.startswith("/admin/routes") or path == "/admin/":
        active_nav = "routes"
    else:
        active_nav = None
    return {"authenticated": _is_authenticated(request), "active_nav": active_nav}


templates = Jinja2Templates(
    directory=str(Path(__file__).parent / "templates"),
    context_processors=[_context_processor],
)


def require_admin_session(request: Request) -> RedirectResponse | None:
    """Return a redirect response if unauthenticated, otherwise None.
    Call at the top of every protected handler."""
    if not _is_authenticated(request):
        return RedirectResponse(url="/admin/login", status_code=303)
    return None


def _grouped_routes() -> dict[str, list[RouteConfig]]:
    groups: dict[str, list[RouteConfig]] = {}
    for route in app_module.routes_config.routes:
        groups.setdefault(route.group, []).append(route)
    return groups


def _find_route(path: str) -> RouteConfig | None:
    return next((r for r in app_module.routes_config.routes if r.path == path), None)


# --- Auth ---


@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request):
    if _is_authenticated(request):
        return RedirectResponse(url="/admin/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"error": None})


@router.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request, api_key: str = Form(...)):
    if not _check_login_rate_limit(request):
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": "Too many login attempts. Try again in a minute."},
            status_code=429,
        )

    if not api_key_matches(api_key, app_module.settings.api_key):
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": "Invalid API key"},
            status_code=401,
        )

    _reset_login_rate_limit(request)
    token = _serializer().dumps({"authenticated": True})
    response = RedirectResponse(url="/admin/", status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
    )
    return response


@router.post("/logout")
async def logout():
    response = RedirectResponse(url="/admin/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response


# --- Route list ---


@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, message: str | None = None):
    redirect = require_admin_session(request)
    if redirect:
        return redirect
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "groups": _grouped_routes(),
            "message": message,
            "mqtt_status": app_module.mqtt_publisher.status(),
        },
    )


# --- Route type fields partial (used by htmx when switching type) ---


@router.get("/routes/form-fields", response_class=HTMLResponse)
async def route_form_fields(request: Request, type: str = "publish"):
    redirect = require_admin_session(request)
    if redirect:
        return redirect
    return templates.TemplateResponse(
        request,
        "partials/route_type_fields.html",
        {"selected_type": type, "route": None},
    )


# --- Route create ---


@router.get("/routes/new", response_class=HTMLResponse)
async def route_new_form(request: Request):
    redirect = require_admin_session(request)
    if redirect:
        return redirect
    return templates.TemplateResponse(
        request,
        "route_form.html",
        {"is_edit": False, "route": None, "selected_type": "publish", "error": None},
    )


def _route_from_form(
    form: dict, existing_password: str | None, existing_paths: set[str]
) -> tuple[RouteConfig | None, str | None]:
    """Build a RouteConfig from raw form fields. The path is generated from
    group+label rather than taken from the form — users never see or edit
    it directly. Returns (route, error)."""
    route_type = form.get("type", "publish")
    group = form.get("group", "").strip() or "General"
    label = form.get("label", "").strip()
    data = {
        "path": generate_path(group, label, existing_paths),
        "topic": form.get("topic", "").strip(),
        "label": label,
        "group": group,
        "type": route_type,
        "qos": int(form.get("qos", 0)),
        "retain": form.get("retain") == "true",
    }

    if not label or not data["topic"]:
        return None, "Label and MQTT topic are required"

    if route_type == "subscribe":
        data["json_path"] = form.get("json_path", "").strip() or None
        data["unit"] = form.get("unit", "").strip() or None
    else:
        data["payload"] = form.get("payload", "")

    broker_host = form.get("broker_host", "").strip()
    if broker_host:
        broker_password = form.get("broker_password", "").strip() or existing_password
        data["broker"] = {
            "host": broker_host,
            "port": int(form.get("broker_port") or 1883),
            "username": form.get("broker_username", "").strip() or None,
            "password": broker_password,
            "tls": form.get("broker_tls") == "true",
        }

    try:
        return RouteConfig.model_validate(data), None
    except ValidationError as exc:
        return None, "; ".join(e["msg"] for e in exc.errors())


def _form_to_display(form: dict) -> SimpleNamespace:
    """Wrap raw form fields so the template's `route.field` access works
    the same way it does for a real RouteConfig, for re-displaying invalid
    input after a validation error."""
    broker = None
    if form.get("broker_host", "").strip():
        broker = SimpleNamespace(
            host=form.get("broker_host", ""),
            port=form.get("broker_port", 1883),
            username=form.get("broker_username", ""),
            password=form.get("broker_password", ""),
            tls=form.get("broker_tls") == "true",
        )
    return SimpleNamespace(
        topic=form.get("topic", ""),
        label=form.get("label", ""),
        group=form.get("group", "General"),
        type=form.get("type", "publish"),
        payload=form.get("payload", ""),
        json_path=form.get("json_path", ""),
        unit=form.get("unit", ""),
        qos=int(form.get("qos") or 0),
        retain=form.get("retain") == "true",
        broker=broker,
    )


@router.post("/routes/new", response_class=HTMLResponse)
async def route_create(request: Request):
    redirect = require_admin_session(request)
    if redirect:
        return redirect

    form = dict(await request.form())
    existing_paths = {r.path for r in app_module.routes_config.routes}

    # When duplicating, the broker password isn't sent to the browser, so
    # an empty password field means "keep the original's password".
    source = _find_route(form.get("duplicate_of", ""))
    source_password = source.broker.password if source and source.broker else None

    new_route, error = _route_from_form(
        form, existing_password=source_password, existing_paths=existing_paths
    )

    if error:
        return templates.TemplateResponse(
            request,
            "route_form.html",
            {
                "is_edit": False,
                "route": _form_to_display(form),
                "selected_type": form.get("type", "publish"),
                "duplicate_of": source.path if source else None,
                "error": error,
            },
            status_code=422,
        )

    routes = list(app_module.routes_config.routes)
    if source is not None:
        # Place the copy right below its original instead of at the end.
        routes.insert(routes.index(source) + 1, new_route)
    else:
        routes.append(new_route)
    save_routes(app_module.settings.routes_config_path, BridgeConfig(routes=routes))
    app_module.reload_routes()
    return RedirectResponse(url="/admin/?message=Route+created", status_code=303)


# --- Route duplicate ---


@router.get("/routes/duplicate", response_class=HTMLResponse)
async def route_duplicate_form(request: Request, path: str):
    redirect = require_admin_session(request)
    if redirect:
        return redirect

    source = _find_route(path)
    if source is None:
        return RedirectResponse(url="/admin/?message=Route+not+found", status_code=303)

    copy = source.model_copy(update={"label": f"{source.label} (copy)"})
    return templates.TemplateResponse(
        request,
        "route_form.html",
        {
            "is_edit": False,
            "route": copy,
            "selected_type": copy.type,
            "duplicate_of": source.path,
            "error": None,
        },
    )


# --- Route test (admin "Test" button, htmx) ---


@router.post("/routes/test", response_class=HTMLResponse)
async def route_test(request: Request, path: str = Form(...)):
    if not _is_authenticated(request):
        return templates.TemplateResponse(
            request,
            "partials/test_result.html",
            {"ok": False, "text": "Not logged in, please reload the page."},
        )

    route = _find_route(path)
    if route is None:
        ok, text = False, "Route not found, please reload the page."
    elif route.type == "subscribe":
        try:
            ok, text = True, app_module.read_route_value(route)
        except LookupError:
            ok, text = False, "No value received yet"
        except ValueError as exc:
            ok, text = False, f"Could not evaluate value: {exc}"
    else:
        try:
            app_module.publish_route(route)
            ok, text = True, "Published"
        except RuntimeError as exc:
            ok, text = False, f"Publish failed: {exc}"

    return templates.TemplateResponse(
        request, "partials/test_result.html", {"ok": ok, "text": text}
    )


# --- Route edit ---


@router.get("/routes/edit", response_class=HTMLResponse)
async def route_edit_form(request: Request, path: str):
    redirect = require_admin_session(request)
    if redirect:
        return redirect

    route = _find_route(path)
    if route is None:
        return RedirectResponse(url="/admin/?message=Route+not+found", status_code=303)

    return templates.TemplateResponse(
        request,
        "route_form.html",
        {
            "is_edit": True,
            "route": route,
            "original_path": route.path,
            "selected_type": route.type,
            "error": None,
        },
    )


@router.post("/routes/edit", response_class=HTMLResponse)
async def route_update(request: Request):
    redirect = require_admin_session(request)
    if redirect:
        return redirect

    form = dict(await request.form())
    original_path = form.get("original_path", "")
    original = _find_route(original_path)
    if original is None:
        return RedirectResponse(url="/admin/?message=Route+not+found", status_code=303)

    existing_password = original.broker.password if original.broker else None
    other_paths = {
        r.path for r in app_module.routes_config.routes if r.path != original_path
    }
    updated_route, error = _route_from_form(
        form, existing_password=existing_password, existing_paths=other_paths
    )

    if error:
        return templates.TemplateResponse(
            request,
            "route_form.html",
            {
                "is_edit": True,
                "route": _form_to_display(form),
                "original_path": original_path,
                "selected_type": form.get("type", "publish"),
                "error": error,
            },
            status_code=422,
        )

    new_routes = [
        updated_route if r.path == original_path else r
        for r in app_module.routes_config.routes
    ]
    updated_config = BridgeConfig(routes=new_routes)
    save_routes(app_module.settings.routes_config_path, updated_config)
    app_module.reload_routes()
    return RedirectResponse(url="/admin/?message=Route+updated", status_code=303)


# --- Route delete ---


@router.post("/routes/delete")
async def route_delete(request: Request, path: str = Form(...)):
    redirect = require_admin_session(request)
    if redirect:
        return redirect

    remaining = [r for r in app_module.routes_config.routes if r.path != path]
    updated_config = BridgeConfig(routes=remaining)
    save_routes(app_module.settings.routes_config_path, updated_config)
    app_module.reload_routes()
    return RedirectResponse(url="/admin/?message=Route+deleted", status_code=303)


# --- Ordering ---
#
# Order is purely the order of the list in routes.json: groups appear in
# the order of their first route, routes in list order within a group.
# The dashboard sends the complete new order after every drag & drop;
# paths stay the same, so watch URLs keep working and only the
# /endpoints menu order changes.


@router.post("/routes/reorder")
async def routes_reorder(request: Request):
    if not _is_authenticated(request):
        return PlainTextResponse("Not logged in", status_code=401)

    form = await request.form()
    new_order = form.getlist("path")
    by_path = {r.path: r for r in app_module.routes_config.routes}

    # The submitted order must contain every current route exactly once.
    # Anything else means the page is stale (e.g. a route was added or
    # deleted in another tab), so refuse instead of guessing.
    if sorted(new_order) != sorted(by_path):
        return PlainTextResponse(
            "Routes changed in the meantime, please reload the page.",
            status_code=409,
        )

    routes = [by_path[path] for path in new_order]
    save_routes(app_module.settings.routes_config_path, BridgeConfig(routes=routes))
    app_module.reload_routes()
    return Response(status_code=204)


# --- Export / import ---

MAX_IMPORT_BYTES = 1024 * 1024


@router.get("/routes/export")
async def routes_export(request: Request):
    redirect = require_admin_session(request)
    if redirect:
        return redirect

    payload = app_module.routes_config.model_dump_json(indent=2, exclude_none=True)
    filename = f"routes-{date.today().isoformat()}.json"
    return Response(
        content=payload + "\n",
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/routes/import", response_class=HTMLResponse)
async def routes_import_form(request: Request):
    redirect = require_admin_session(request)
    if redirect:
        return redirect
    return templates.TemplateResponse(
        request,
        "import.html",
        {"error": None, "route_count": len(app_module.routes_config.routes)},
    )


@router.post("/routes/import", response_class=HTMLResponse)
async def routes_import(request: Request, file: UploadFile):
    redirect = require_admin_session(request)
    if redirect:
        return redirect

    def fail(error: str):
        return templates.TemplateResponse(
            request,
            "import.html",
            {"error": error, "route_count": len(app_module.routes_config.routes)},
            status_code=422,
        )

    raw = await file.read(MAX_IMPORT_BYTES + 1)
    if len(raw) > MAX_IMPORT_BYTES:
        return fail("File is too large (max. 1 MB).")
    try:
        new_config = BridgeConfig.model_validate(json.loads(raw.decode("utf-8")))
    except UnicodeDecodeError:
        return fail("File is not UTF-8 text.")
    except json.JSONDecodeError as exc:
        return fail(f"File is not valid JSON: {exc}")
    except ValidationError as exc:
        return fail(
            "File is not a valid routes file: "
            + "; ".join(e["msg"] for e in exc.errors())
        )

    # Keep the previous routes next to the file in case the import was a
    # mistake; a single backup is enough to undo the last import.
    routes_path = Path(app_module.settings.routes_config_path)
    if routes_path.is_file():
        backup_path = routes_path.with_suffix(routes_path.suffix + ".bak")
        backup_path.write_bytes(routes_path.read_bytes())
        os.chmod(backup_path, routes_path.stat().st_mode & 0o777)

    save_routes(routes_path, new_config)
    app_module.reload_routes()
    count = len(new_config.routes)
    return RedirectResponse(
        url=f"/admin/?message=Imported+{count}+routes", status_code=303
    )


# --- Settings ---


@router.get("/settings", response_class=HTMLResponse)
async def settings_form(request: Request, message: str | None = None):
    redirect = require_admin_session(request)
    if redirect:
        return redirect
    return templates.TemplateResponse(
        request,
        "settings.html",
        {"settings": app_module.settings, "error": None, "message": message},
    )


@router.post("/settings", response_class=HTMLResponse)
async def settings_update(request: Request):
    redirect = require_admin_session(request)
    if redirect:
        return redirect

    form = dict(await request.form())
    data = app_module.settings.model_dump()
    data["mqtt_host"] = form.get("mqtt_host", "").strip()
    data["mqtt_port"] = int(form.get("mqtt_port") or 1883)
    data["mqtt_username"] = form.get("mqtt_username", "").strip() or None
    new_password = form.get("mqtt_password", "").strip()
    if new_password:
        data["mqtt_password"] = new_password
    data["mqtt_tls"] = form.get("mqtt_tls") == "true"
    data["mqtt_client_id"] = (
        form.get("mqtt_client_id", "").strip() or "httpclient-mqtt-bridge"
    )

    try:
        new_settings = Settings.model_validate(data)
    except ValidationError as exc:
        return templates.TemplateResponse(
            request,
            "settings.html",
            {
                "settings": app_module.settings,
                "error": "; ".join(e["msg"] for e in exc.errors()),
                "message": None,
            },
            status_code=422,
        )

    save_settings(default_config_path(), new_settings)
    app_module.reload_settings()
    return RedirectResponse(
        url="/admin/settings?message=Settings+saved", status_code=303
    )
