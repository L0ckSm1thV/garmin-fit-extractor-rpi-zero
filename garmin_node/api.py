import os
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .audit import write_audit
from .auth import AuthManager, PinError
from .database import Database
from .downloads import DownloadError, DownloadTracker
from .node_status import NETWORK_STATE, build_status
from .network import BootGPIO, NetworkController, ProfileValidationError, WifiProfile
from .network_settings import NetworkSettingsStore
from .notifications import FileTestSecretStore, NotificationQueue, TestProvider
from .production_network import NetworkBackendError, NetworkManagerBackend
from .secrets import ProductionSecretStore
from .storage import Storage, UnsafePath

ALLOWED_ORIGINS = frozenset({"http://127.0.0.1:8088", "http://localhost:8088"})
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'; object-src 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
    "Cache-Control": "no-store",
}


class Login(BaseModel):
    pin: str


class PinChange(BaseModel):
    current_pin: str
    new_pin: str
    confirm_pin: str


class NotificationSettings(BaseModel):
    enabled: bool
    events: dict[str, bool] | None = None
    webhook_secret: str | None = None
    remove_webhook: bool = False
    current_pin: str | None = None


class WifiProfileInput(BaseModel):
    name: str
    ssid: str
    password: str
    priority: int


class WifiProfilesInput(BaseModel):
    profiles: list[WifiProfileInput]


class DownloadClientInput(BaseModel):
    name: str


class WatchDeleteInput(BaseModel):
    enabled: bool


class FileSelection(BaseModel):
    file_ids: list[str] = Field(max_length=5000)


class CurrentPin(BaseModel):
    current_pin: str


class APSecretInput(CurrentPin):
    password: str


def _wifi_profile(body: WifiProfileInput) -> WifiProfile:
    return WifiProfile(body.name, body.ssid, body.password, body.priority)

def create_app(data_root: Path, database_path: Path, secure_cookie=False, *, mode="test", network_backend=None, allowed_origins=None, secret_store=None, local_addresses=None, network_state_file=NETWORK_STATE):
    if mode not in {"test", "production"}:
        raise ValueError("unknown application mode")
    production = mode == "production"
    allowed_origins = frozenset(ALLOWED_ORIGINS if allowed_origins is None else allowed_origins)
    app = FastAPI(docs_url=None, redoc_url=None)
    db = Database(database_path)
    auth = AuthManager(db)
    auth.initialize()
    storage = Storage(db, data_root)
    storage.initialize()
    queue_store = secret_store or (ProductionSecretStore() if production else FileTestSecretStore(Path(data_root) / "runtime" / "test-secrets"))
    queue = NotificationQueue(db, TestProvider(), secret_store=queue_store)
    queue.initialize()
    network_settings = NetworkSettingsStore(db)
    backend = network_backend if production else None
    if production and backend is None:
        backend = NetworkManagerBackend()
    # C1's simulated boot has no physical GPIO or radio access. The plan is
    # intentionally fixed at app startup and profile edits are reboot-queued.
    network_controller = NetworkController(network_settings.profiles(), BootGPIO([True, True, True]))
    network_controller.boot()
    downloads = DownloadTracker(db, storage)
    app.state.auth, app.state.storage, app.state.queue, app.state.downloads = auth, storage, queue, downloads
    app.state.network_settings, app.state.network_controller, app.state.network_backend = network_settings, network_controller, backend
    app.state.allowed_origins = allowed_origins
    local_addresses = None if local_addresses is None else frozenset(local_addresses)
    web = Path(__file__).parent / "web"
    app.mount("/static", StaticFiles(directory=web), name="static")

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        # The production server binds the wildcard address; serve only
        # connections that arrived on an approved local address (loopback for
        # tailscale serve, the USB service link, the jumper AP).
        server = request.scope.get("server")
        if local_addresses is not None and (not server or server[0] not in local_addresses):
            return PlainTextResponse("not available on this network", status_code=403)
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    def identity(request: Request, csrf=False):
        token = request.cookies.get("gn_session")
        header = request.headers.get("X-CSRF-Token") if csrf else None
        if csrf and not header:
            raise HTTPException(403, "csrf token required")
        if csrf and request.headers.get("origin") not in allowed_origins:
            raise HTTPException(403, "origin refused")
        row = auth.session(token, header)
        if not row:
            raise HTTPException(403 if csrf and token else 401, "authentication required")
        return token, row

    @app.get("/sw.js")
    def service_worker():
        return FileResponse(web / "sw.js", media_type="text/javascript", headers={"Service-Worker-Allowed": "/"})

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (web / "index.html").read_text(encoding="utf-8")

    @app.post("/api/auth/login")
    async def login(body: Login, request: Request, response: Response):
        session = auth.login(request.client.host if request.client else "unknown", body.pin)
        if not session:
            raise HTTPException(401, "invalid credentials or temporarily locked")
        https = (request.headers.get("origin") or "").startswith("https://")
        response.set_cookie("gn_session", session.token, httponly=True, samesite="strict", secure=secure_cookie or https, path="/")
        return {"csrf_token": session.csrf_token, "expires_at": session.expires_at}

    @app.post("/api/auth/pin")
    def change_pin(body: PinChange, request: Request, response: Response):
        _token, _row = identity(request, True)
        try:
            if body.new_pin != body.confirm_pin:
                raise PinError("new PIN confirmation does not match")
            auth.change_pin(body.current_pin, body.new_pin)
        except PinError as exc:
            raise HTTPException(400, str(exc)) from exc
        response.delete_cookie("gn_session", path="/")
        return {"ok": True}

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response):
        token, _ = identity(request, True)
        auth.logout(token, request.client.host if request.client else None)
        response.delete_cookie("gn_session", path="/")
        return {"ok": True}

    @app.get("/api/auth/session")
    def session(request: Request):
        identity(request)
        return {"authenticated": True}

    @app.get("/api/status")
    def status(request: Request):
        identity(request)
        server = request.scope.get("server")
        return build_status(db, storage, Path(data_root), local_address=server[0] if server else None,
                            network_file=network_state_file)

    @app.get("/api/network")
    def network_status(request: Request):
        identity(request)
        if production:
            try:
                return {"profiles": backend.list_profiles(), "queued_on_reboot": True, "mock_only": False}
            except NetworkBackendError as exc:
                raise HTTPException(503, str(exc)) from exc
        return {"status": network_controller.status().public(), "profiles": network_settings.public_profiles(), "queued_on_reboot": True, "mock_only": True}

    @app.put("/api/network/profiles")
    def replace_network_profiles(body: WifiProfilesInput, request: Request):
        identity(request, True)
        if production:
            raise HTTPException(405, "bulk profile replacement is unavailable in production")
        try:
            return network_settings.replace(_wifi_profile(profile) for profile in body.profiles)
        except ProfileValidationError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/network/profiles")
    def create_network_profile(body: WifiProfileInput, request: Request):
        identity(request, True)
        try:
            profile = _wifi_profile(body)
            if production:
                return backend.create_profile({"name": profile.name, "ssid": profile.ssid, "password": profile.password, "priority": profile.priority})
            return network_settings.save(profile)
        except (ProfileValidationError, NetworkBackendError) as exc:
            raise HTTPException(422 if isinstance(exc, ProfileValidationError) else 503, str(exc)) from exc

    @app.put("/api/network/profiles/{profile_name}")
    def update_network_profile(profile_name: str, body: WifiProfileInput, request: Request):
        identity(request, True)
        if profile_name != body.name:
            raise HTTPException(422, "profile name cannot be changed")
        try:
            profile = _wifi_profile(body)
            if production:
                return backend.update_profile({"name": profile.name, "ssid": profile.ssid, "password": profile.password, "priority": profile.priority})
            return network_settings.save(profile)
        except (ProfileValidationError, NetworkBackendError) as exc:
            raise HTTPException(422 if isinstance(exc, ProfileValidationError) else 503, str(exc)) from exc

    @app.delete("/api/network/profiles/{profile_name}")
    def delete_network_profile(profile_name: str, request: Request):
        identity(request, True)
        try:
            if production:
                backend.delete_profile(profile_name)
                return {"ok": True}
            return network_settings.remove(profile_name)
        except (KeyError, NetworkBackendError) as exc:
            raise HTTPException(404 if isinstance(exc, KeyError) else 503, "profile not found" if isinstance(exc, KeyError) else str(exc)) from exc

    def require_current_pin(current_pin: str) -> None:
        if not auth.verify_pin(current_pin):
            raise HTTPException(422, "current PIN is required")

    @app.post("/api/network/profiles/{profile_name}/reveal")
    def reveal_network_profile(profile_name: str, body: CurrentPin, request: Request):
        identity(request, True)
        if not production:
            raise HTTPException(404, "secret reveal is unavailable in test mode")
        require_current_pin(body.current_pin)
        try:
            return backend.reveal_profile(profile_name)
        except NetworkBackendError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.post("/api/network/ap-secret/reveal")
    def reveal_ap_secret(body: CurrentPin, request: Request):
        identity(request, True)
        if not production:
            raise HTTPException(404, "AP secret reveal is unavailable in test mode")
        require_current_pin(body.current_pin)
        try:
            return backend.reveal_ap_secret()
        except NetworkBackendError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.put("/api/network/ap-secret")
    def update_ap_secret(body: APSecretInput, request: Request):
        identity(request, True)
        if not production:
            raise HTTPException(404, "AP secret update is unavailable in test mode")
        require_current_pin(body.current_pin)
        try:
            return backend.set_ap_secret(body.password)
        except NetworkBackendError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/api/sessions")
    def sessions(request: Request):
        identity(request)
        rows = storage.list_sessions()
        with db.connect() as c:
            summary: dict[str, dict] = {}
            for row in c.execute("SELECT session_id, source_relative_path, original_relative_path FROM files WHERE state='active'"):
                entry = summary.setdefault(row["session_id"], {"file_count": 0, "folders": set()})
                entry["file_count"] += 1
                source = row["source_relative_path"]
                if source and "/" in source:
                    entry["folders"].add(source.split("/", 1)[0])
        for row in rows:
            entry = summary.get(row["id"], {"file_count": 0, "folders": set()})
            row["file_count"], row["folders"] = entry["file_count"], sorted(entry["folders"])
        return rows

    @app.get("/api/sessions/{session_id}")
    def detail(session_id: str, request: Request):
        identity(request)
        return {"id": session_id, "files": storage.files_for_session(session_id)}

    @app.get("/api/files/{file_id}/download")
    def download(file_id: str, request: Request):
        identity(request)
        try:
            path = storage.open_file(file_id)
        except (FileNotFoundError, UnsafePath):
            raise HTTPException(404, "file not found")
        return FileResponse(path, filename=path.name, media_type="application/octet-stream")

    @app.post("/api/sessions/{session_id}/archive")
    def archive(session_id: str, request: Request):
        identity(request, True)
        try:
            return FileResponse(storage.create_zip(session_id), filename=f"session-{session_id}.zip", media_type="application/zip")
        except ValueError:
            raise HTTPException(413, "archive too large")

    # -- F4: delete from the watch toggle ---------------------------------
    delete_flag = Path(data_root).resolve() / "runtime" / "watch-delete.enabled"

    def watch_delete_state():
        with db.connect() as c:
            deleted = c.execute("SELECT COUNT(*) FROM watch_seen WHERE deleted_at IS NOT NULL").fetchone()[0]
        return {"enabled": delete_flag.is_file() and not delete_flag.is_symlink(), "deleted_total": deleted,
                "folders": ["Activity", "Location"]}

    @app.get("/api/settings/watch-delete")
    def get_watch_delete(request: Request):
        identity(request)
        return watch_delete_state()

    @app.put("/api/settings/watch-delete")
    def put_watch_delete(body: WatchDeleteInput, request: Request):
        identity(request, True)
        delete_flag.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if delete_flag.is_symlink():
            delete_flag.unlink()
        if body.enabled:
            delete_flag.write_text("enabled\n", encoding="utf-8")
            os.chmod(delete_flag, 0o600)
        else:
            delete_flag.unlink(missing_ok=True)
        write_audit(db, "watch_delete_toggle", "on" if body.enabled else "off",
                    source_ip=request.client.host if request.client else None)
        return watch_delete_state()

    # -- F3: per-device downloads ----------------------------------------
    @app.get("/api/downloads/clients")
    def download_clients(request: Request):
        identity(request)
        return downloads.clients()

    @app.post("/api/downloads/clients")
    def add_download_client(body: DownloadClientInput, request: Request):
        identity(request, True)
        try:
            return downloads.register_client(body.name)
        except DownloadError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/downloads/clients/{client_id}/pending")
    def download_pending(client_id: str, request: Request):
        identity(request)
        try:
            client = downloads.client(client_id)
            files = downloads.pending(client_id)
        except DownloadError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"client": client, "files": files, "total_bytes": sum(item["size"] for item in files),
                "zip_limit_bytes": storage.max_zip_bytes}

    @app.post("/api/downloads/clients/{client_id}/zip")
    def download_zip(client_id: str, body: FileSelection, request: Request):
        identity(request, True)
        try:
            archive = downloads.build_zip(client_id, body.file_ids)
        except DownloadError as exc:
            raise HTTPException(422, str(exc)) from exc
        return FileResponse(archive, filename=f"garmin-{time.strftime('%Y-%m-%d_%H%M')}.zip", media_type="application/zip")

    @app.post("/api/downloads/clients/{client_id}/ack")
    def download_ack(client_id: str, body: FileSelection, request: Request):
        identity(request, True)
        try:
            return {"acknowledged": downloads.acknowledge(client_id, body.file_ids)}
        except DownloadError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/files/{file_id}/export")
    def export(file_id: str, request: Request):
        identity(request, True)
        try:
            return {"path": storage.export_file(file_id).name}
        except (FileNotFoundError, UnsafePath):
            raise HTTPException(404, "file not found")

    @app.post("/api/files/{file_id}/trash")
    def trash(file_id: str, request: Request):
        identity(request, True)
        storage.trash_file(file_id)
        return {"ok": True}

    @app.post("/api/files/{file_id}/restore")
    def restore(file_id: str, request: Request):
        identity(request, True)
        storage.restore_file(file_id)
        return {"ok": True}

    @app.get("/api/settings/notifications")
    def settings(request: Request):
        identity(request)
        return queue.settings()

    @app.put("/api/settings/notifications")
    def update_settings(body: NotificationSettings, request: Request):
        identity(request, True)
        if body.webhook_secret is not None or body.remove_webhook:
            if not body.current_pin or not auth.verify_pin(body.current_pin):
                raise HTTPException(422, "current PIN is required for webhook changes")
        try:
            return queue.update_settings(body.enabled, body.events, body.webhook_secret, body.remove_webhook)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/settings/notifications/test")
    def notification_test(request: Request):
        identity(request, True)
        return {"event_id": queue.enqueue("system_error", {"source": "offline-test-only"}), "mock": True}

    @app.get("/api/audit")
    def audit(request: Request):
        identity(request)
        with db.connect() as c:
            return [dict(r) for r in c.execute("SELECT occurred_at,action,source_ip,object_type,object_id,result,detail FROM audit_log ORDER BY id DESC LIMIT 50")]

    return app


from .config import RuntimeWebConfig, Settings
_settings = Settings.from_env()
_runtime = RuntimeWebConfig.from_file(_settings.runtime_web_env) if _settings.mode == "production" else None
app = create_app(
    _settings.data_root,
    _settings.database_path,
    secure_cookie=_settings.secure_cookie,
    mode=_settings.mode,
    allowed_origins=(set(_runtime.origins) | set(_settings.extra_origins)) if _runtime else ALLOWED_ORIGINS,
    local_addresses=_runtime.local_addresses if _runtime else None,
)
