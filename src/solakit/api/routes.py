"""Versioned HTTP boundary; the lifespan owns one explicitly composed runtime."""

import asyncio
import re
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from html import escape
from pathlib import Path as FilePath
from stat import S_ISREG
from typing import Annotated, Any, Literal, cast
from urllib.parse import urlsplit

from fastapi import FastAPI, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from solakit.api.auth import COOKIE, CSRF_COOKIE, AuthService, Login, RequestError
from solakit.api.client import ARTIFACT_BYTES, MAX_STREAMS, PAGE_BYTES, ClientService, page
from solakit.config import (
    DEFAULT_CONFIG,
    ConfigError,
    EffectiveProfile,
    load_config,
    resolve_profile,
)
from solakit.engine.jobs import FollowUpError
from solakit.engine.run_loop import QueueFull
from solakit.records import (
    MAX_DOCUMENTS,
    RUN_TRANSITIONS,
    DocumentName,
    FeedItem,
    FeedSubscription,
    FollowUpReceipt,
    Job,
    MemoryCommit,
    Occurrence,
    Origin,
    RecordID,
    Run,
    SchedulerControl,
    Session,
    SessionMode,
    Timestamp,
    ToolCall,
)
from solakit.runtime import ApplicationContext, compose
from solakit.storage.evidence import StorageError, canonical, digest
from solakit.storage.search import search
from solakit.storage.session_transfer import (
    TRANSFER_BYTES,
    TransferConflict,
    TransferLimit,
    export_session,
    import_session,
)
from solakit.tools.images import UPLOAD_BYTES, UPLOAD_FORMATS

ID = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
Limit = Annotated[int, Query(ge=1, le=100)]
After = Annotated[int, Query(ge=0)]
SEND_TIMEOUT_SECONDS = 30
IMAGE_UPLOAD_PATH = "/api/v1/sessions/{session_id}/image-uploads"
DOCUMENT_UPLOAD_PATH = "/api/v1/sessions/{session_id}/document-uploads"
SESSION_IMPORT_PATH = "/api/v1/sessions/import"
SESSION_EXPORT_PATH = "/api/v1/sessions/{session_id}/export"
UPLOAD_ROUTE = re.compile(r"/api/v1/sessions/[0-9a-f]{32}/(?:image|document)-uploads")

WEB_DIR = FilePath(__file__).resolve().parents[1] / "web"
WEB_ASSETS = (
    "chat.css",
    "chat.js",
    "app.js",
    "turn.js",
    "job.js",
    "artifact.js",
    "result.js",
    "settings.js",
    "feeds.js",
    "evidence.js",
    "topics.js",
    "client.js",
    "ui.js",
    "markdown.js",
    "lit-core.min.js",
    "lucide.min.js",
)
PUBLIC_WEB_PATHS = {"/", "/favicon.svg", "/assets/user.css"} | {
    f"/assets/{name}" for name in WEB_ASSETS
}


def failure(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def bounded(result: dict[str, Any]) -> dict[str, Any]:
    if len(canonical(result)) > PAGE_BYTES:
        raise RequestError(
            413, "response_too_large", "Narrow the query or retrieve recorded artifacts"
        )
    return result


def history_page(
    rows: list[tuple[int, Any]],
    after: int,
    before: int | None,
    describe: Callable[[ToolCall], str] | None = None,
) -> dict[str, Any]:
    result = page(rows, after if before is None else before, describe)
    if before is not None:
        result["items"].reverse()
    return result


def time_cursor(value: str | None) -> tuple[str, str] | None:
    from solakit.storage.store import TIME_ADAPTER, valid_id

    if value is None:
        return None
    at, separator, identity = value.rpartition(",")
    try:
        if not separator:
            raise ValueError
        valid_id(identity)
        instant = TIME_ADAPTER.validate_json(canonical(at))
    except ValueError:
        raise RequestError(422, "invalid_cursor", "Cursor requires UTC time and ID") from None
    return instant.isoformat(), identity


class Boundary:
    """Authenticate before parsing; bound bodies without trusting Content-Length."""

    def __init__(self, app: ASGIApp, auth: AuthService) -> None:
        self.app, self.auth = app, auth
        self.hosts = {urlsplit(origin).netloc for origin in auth.settings.allowed_origins}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        started = False

        async def output(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message["headers"] += [
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                ]
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                await send(message)

        consumed = 0
        upload = request.method == "POST" and UPLOAD_ROUTE.fullmatch(request.url.path)
        transfer = request.method == "POST" and request.url.path == SESSION_IMPORT_PATH
        cap = TRANSFER_BYTES if transfer else UPLOAD_BYTES if upload else 128 * 1024
        size_label = "128 MiB" if transfer else "8 MiB" if upload else "128 KiB"
        body_limit_message = f"Request body exceeds {size_label}"

        async def bounded_receive() -> Message:
            nonlocal consumed
            message = await receive()
            consumed += len(message.get("body", b""))
            if consumed > cap:
                raise RequestError(413, "body_too_large", body_limit_message)
            return message

        try:
            for name in ("host", "origin", "authorization", "x-csrf-token", "content-length"):
                if len(request.headers.getlist(name)) > 1:
                    raise RequestError(400, "ambiguous_headers", "Duplicate security header")
            if request.headers.get("host", "").lower() not in self.hosts:
                raise RequestError(400, "invalid_host", "Host is not configured")
            if any(
                key.lower() in {"token", "access_token", "password", "csrf_token"}
                for key in request.query_params
            ):
                raise RequestError(
                    400, "credentials_in_url", "Credentials belong in headers or login body"
                )
            origin = request.headers.get("origin")
            if origin is not None and origin not in self.auth.settings.allowed_origins:
                raise RequestError(403, "invalid_origin", "Origin is not allowed")
            cookies = ";".join(request.headers.getlist("cookie"))
            if sum(part.strip().partition("=")[0] == COOKIE for part in cookies.split(";")) > 1:
                raise RequestError(400, "ambiguous_auth", "Duplicate authentication cookie")
            cookie = request.cookies.get(COOKIE)
            authorization = request.headers.get("authorization")
            if cookie is not None and authorization is not None:
                raise RequestError(400, "ambiguous_auth", "Use cookie or bearer authentication")
            public = request.url.path == "/health" or (
                request.method in ("GET", "HEAD") and request.url.path in PUBLIC_WEB_PATHS
            )
            login_route = request.url.path == "/api/v1/auth/login"
            mutation = request.method not in ("GET", "HEAD", "OPTIONS")
            if login_route:
                if origin is None:
                    raise RequestError(403, "origin_required", "Login requires an allowed Origin")
            elif not public:
                login = self.auth.authenticate(cookie, authorization)
                scope.setdefault("state", {})["login"] = login
                if mutation and login.cookie:
                    if origin is None:
                        raise RequestError(
                            403, "origin_required", "Cookie mutations require an allowed Origin"
                        )
                    self.auth.csrf(login, request.headers.get("x-csrf-token"))
            length = request.headers.get("content-length")
            if length is not None and (not length.isdecimal() or len(length) > 10):
                raise RequestError(400, "invalid_length", "Invalid Content-Length")
            if length is not None and int(length) > cap:
                raise RequestError(413, "body_too_large", body_limit_message)
            await self.app(scope, bounded_receive, output)
        except Exception as error:
            if started:
                raise
            if isinstance(error, RequestError):
                response = failure(error.status, error.code, error.message)
            else:
                response = failure(
                    503, "service_unavailable", "Service unavailable; inspect local state"
                )
            await response(scope, receive, output)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class LoginInput(Input):
    password: str = Field(
        min_length=1, max_length=4096, repr=False, json_schema_extra={"writeOnly": True}
    )
    transport: Literal["cookie", "bearer"] = "cookie"


class SessionInput(Input):
    mode: SessionMode = SessionMode.SHARED
    title: str = Field(default="", max_length=256)


class SessionPatch(Input):
    title: str | None = Field(default=None, max_length=256)
    archived: StrictBool | None = None
    pinned: StrictBool | None = None
    mode: SessionMode | None = None


class SessionArchive(Input):
    session_ids: list[RecordID] = Field(min_length=1, max_length=100)


class SessionImport(Input):
    session_id: RecordID


class SessionCatalogQuery(Input):
    limit: int = Field(default=50, ge=1, le=100)
    after: str | None = None
    status: Literal["active", "archived", "all"] = "active"
    q: str = Field(default="", max_length=256)
    profile: str | None = Field(default=None, min_length=1, max_length=256)
    mode: SessionMode | None = None
    created_from: Timestamp | None = None
    created_before: Timestamp | None = None
    activity_from: Timestamp | None = None
    activity_before: Timestamp | None = None


class SessionListItem(Session):
    last_message_at: Timestamp | None


class SessionCatalogItem(Session):
    last_activity_at: Timestamp


class SessionCatalogPage(BaseModel):
    items: list[SessionCatalogItem]
    next: str | None


class ImageReference(Input):
    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    artifact_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class UploadReference(Input):
    upload_id: RecordID


class DocumentUploadReference(UploadReference):
    text_bytes: int


class Submission(Input):
    session_id: RecordID
    profile: str | None = Field(default=None, min_length=1, max_length=128)
    content: str = Field(min_length=1, max_length=32768)
    image: ImageReference | UploadReference | None = None
    document_upload_ids: list[RecordID] = Field(default_factory=list, max_length=MAX_DOCUMENTS)


class JobPatch(Input):
    profile: str | None = None
    task: str | None = Field(default=None, max_length=32768)
    schedule: str | None = Field(default=None, max_length=256)
    timezone: str | None = Field(default=None, max_length=128)
    session_id: RecordID | None = None
    mode: SessionMode | None = None
    enabled: StrictBool | None = None
    tools: tuple[str, ...] | None = None
    workspace_roots: tuple[str, ...] | None = None
    budgets: dict[str, StrictInt] | None = None
    delivery: Literal["session", "none"] | None = None


class JobInput(Input):
    profile: str | None = None
    task: str = Field(min_length=1, max_length=32768)
    schedule: str = Field(min_length=1, max_length=256)
    timezone: str = "America/Denver"
    session_id: RecordID | None = None
    mode: SessionMode = SessionMode.SHARED
    origin: Literal["scheduled", "proactive"] = "scheduled"
    enabled: StrictBool = False
    tools: tuple[str, ...] | None = None
    workspace_roots: tuple[str, ...] | None = None
    budgets: dict[str, StrictInt] = Field(default_factory=dict)
    delivery: Literal["session", "none"] = "session"


class FollowUpInput(Input):
    session_id: RecordID
    task: str = Field(min_length=1, max_length=32768)
    at: str = Field(min_length=1, max_length=64)


Keyword = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class FeedFields(Input):
    title: str = Field(default="", max_length=200)
    keywords: list[Keyword] = Field(default_factory=list, max_length=32)
    exclude_keywords: list[Keyword] = Field(default_factory=list, max_length=32)


class FeedInput(FeedFields):
    url: str = Field(max_length=2048)


class FeedQuestion(Input):
    content: str = Field(min_length=1, max_length=32768)
    profile: str | None = None


class PauseInput(Input):
    paused: StrictBool


class ReconcileInput(Input):
    provider_task_id: str = Field(min_length=1, max_length=256)


class PromptInput(Input):
    profile: str | None = None
    content: str = Field(min_length=1, max_length=32768)
    hashes: StrictBool = False


class EventResponse(StreamingResponse):
    def __init__(self, service: ClientService, content: AsyncGenerator[bytes]) -> None:
        super().__init__(
            content, media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )
        self.service = service

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.service.streams >= MAX_STREAMS:
            raise RequestError(429, "streams_full", "Event connection limit reached")
        self.service.streams += 1
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.service.streams -= 1

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        finally:
            await cast(AsyncGenerator[bytes], self.body_iterator).aclose()


def idempotency(request: Request) -> str:
    from solakit.storage.store import valid_id

    values = request.headers.getlist("idempotency-key")
    if len(values) != 1:
        raise RequestError(422, "idempotency_required", "One Idempotency-Key header is required")
    try:
        return valid_id(values[0])
    except ValueError:
        raise RequestError(
            422, "invalid_idempotency_key", "Idempotency-Key must be 32 lowercase hex characters"
        ) from None


def create_app(
    context: ApplicationContext | None = None, *, profile_names: tuple[str, ...] = ()
) -> FastAPI:
    if context is None:
        config = load_config()

        def current_profile(admitted: EffectiveProfile) -> EffectiveProfile:
            return resolve_profile(
                load_config(),
                admitted.name,
                base=DEFAULT_CONFIG.parent,
                origin=admitted.origin,
                mode=admitted.mode,
            )

        context = compose(
            resolve_profile(config, base=DEFAULT_CONFIG.parent), current_profile=current_profile
        )
        profile_names = tuple(config.profiles)
    assert context.store and context.runs and context.tools and context.memory and context.jobs
    store, runs, memory, jobs = context.store, context.runs, context.memory, context.jobs
    describe = context.tools.registry.describe
    feeds = context.feeds
    assert feeds is not None
    service = ClientService(context, profile_names)
    auth = AuthService(store, context.profile.http)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await context.start()
        try:
            yield
        finally:
            await service.stop()
            await context.stop()

    app = FastAPI(title="Sola", version="1", lifespan=lifespan)
    app.state.context, app.state.service, app.state.auth = context, service, auth
    app.add_middleware(Boundary, auth=auth)

    @app.get("/", include_in_schema=False)
    async def chat() -> HTMLResponse:
        shell = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(
            shell.replace("{{agent_name}}", escape(context.profile.agent_name)).replace(
                "{{agent_emoji}}", escape(context.profile.agent_emoji)
            ),
            headers={
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; "
                "style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
                "Referrer-Policy": "no-referrer",
            },
        )

    @app.get("/favicon.svg", include_in_schema=False)
    async def favicon() -> Response:
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            '<text x="50" y="50" font-size="80" text-anchor="middle" '
            f'dominant-baseline="central">{escape(context.profile.agent_emoji)}</text></svg>'
        )
        return Response(svg, media_type="image/svg+xml")

    @app.get("/assets/user.css", include_in_schema=False)
    async def user_css() -> Response:
        path = context.profile.data_dir / "user.css"
        try:
            info = path.lstat()
        except FileNotFoundError:
            return Response(media_type="text/css")
        if not S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise HTTPException(404)
        return FileResponse(path, media_type="text/css")

    @app.get("/assets/{name}", include_in_schema=False)
    async def asset(name: str) -> FileResponse:
        if name not in WEB_ASSETS:
            raise HTTPException(404)
        return FileResponse(WEB_DIR / name)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        return failure(error.status_code, "http_error", "HTTP resource or method unavailable")

    @app.exception_handler(RequestError)
    async def request_error(request: Request, error: RequestError) -> JSONResponse:
        return failure(error.status, error.code, error.message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        return failure(422, "invalid_input", "Request fields are invalid")

    @app.exception_handler(KeyError)
    async def missing(request: Request, error: KeyError) -> JSONResponse:
        return failure(404, "not_found", "Resource does not exist")

    @app.exception_handler(ValueError)
    async def conflict(request: Request, error: ValueError) -> JSONResponse:
        return failure(409, "conflict", "Request conflicts with current state or authority")

    @app.exception_handler(ConfigError)
    async def configuration(request: Request, error: ConfigError) -> JSONResponse:
        return failure(409, "configuration", "Current profile is unavailable")

    @app.exception_handler(QueueFull)
    async def full(request: Request, error: QueueFull) -> JSONResponse:
        return failure(429, "queue_full", "Pending run limit reached")

    @app.exception_handler(StorageError)
    async def storage(request: Request, error: StorageError) -> JSONResponse:
        return failure(503, "storage_unavailable", "Storage requires operator inspection")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": context.state, "phase": "run-loop"}

    @app.get("/api/v1/health")
    async def status() -> dict[str, Any]:
        return {
            "status": context.state,
            "accepting": runs.accepting,
            "memory": memory.status(),
            "scheduler_failed": jobs.failure is not None,
            "background_timezone": jobs.policy().background.timezone,
            "image_inputs": bool(context.profile.model_image_inputs or context.profile.vision),
            "document_conversion": await service.model.document_inputs(),
        }

    @app.post("/api/v1/auth/login")
    async def login(body: LoginInput) -> Response:
        token, csrf, expires = auth.login(body.password)
        result: dict[str, Any] = {
            "expires_at": datetime.fromtimestamp(expires, UTC).isoformat(),
            "transport": body.transport,
        }
        if body.transport == "bearer":
            result["token"] = token
        else:
            result["csrf_token"] = csrf
        response = JSONResponse(result)
        if body.transport == "cookie":
            for name, value in ((COOKIE, token), (CSRF_COOKIE, csrf)):
                response.set_cookie(
                    name,
                    value,
                    max_age=auth.settings.session_seconds,
                    secure=auth.settings.secure_cookie,
                    httponly=name == COOKIE,
                    samesite="strict",
                    path="/",
                )
        return response

    @app.get("/api/v1/auth/session")
    async def login_session(request: Request) -> dict[str, Any]:
        current: Login = request.state.login
        return {
            "expires_at": datetime.fromtimestamp(current.expires_at, UTC).isoformat(),
            "transport": "cookie" if current.cookie else "bearer",
        }

    @app.post("/api/v1/auth/logout")
    async def logout(request: Request) -> Response:
        auth.logout(request.state.login)
        response = Response(status_code=204)
        for name in (COOKIE, CSRF_COOKIE):
            response.delete_cookie(name, secure=auth.settings.secure_cookie, samesite="strict")
        return response

    @app.delete("/api/v1/auth/sessions")
    async def revoke(request: Request) -> Response:
        auth.logout(request.state.login, all_sessions=True)
        return Response(status_code=204)

    def listed(session: Session) -> SessionListItem:
        return SessionListItem(
            **session.model_dump(), last_message_at=store.last_message_at(session.id)
        )

    @app.post("/api/v1/sessions", status_code=201)
    async def create_session(body: SessionInput) -> Session:
        return store.create_session(mode=body.mode, title=body.title)

    @app.get("/api/v1/sessions")
    async def sessions(
        limit: Limit = 50,
        after: str | None = None,
        archived: bool = False,
        include_ephemeral: bool = False,
        q: Annotated[str, Query(max_length=256)] = "",
        pinned: bool | None = None,
    ) -> dict[str, Any]:
        cursor = time_cursor(after)
        items = store.list_sessions(
            after=cursor,
            limit=limit,
            archived=archived,
            include_ephemeral=include_ephemeral,
            q=q,
            pinned=pinned,
        )
        cursor_after = after
        if items:
            last = items[-1]
            activity = store.last_message_at(last.id) or last.created_at
            cursor_after = f"{activity.isoformat()},{last.id}"
        return bounded(
            {
                "items": [listed(item).model_dump(mode="json") for item in items],
                "next": cursor_after,
            }
        )

    @app.post("/api/v1/sessions/archive")
    async def archive_sessions(body: SessionArchive) -> dict[str, int]:
        return {"archived": store.archive_sessions(body.session_ids)}

    @app.post(
        SESSION_IMPORT_PATH,
        status_code=201,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
            }
        },
    )
    async def import_topic(request: Request) -> SessionImport:
        if request.headers.get("content-type", "").strip().lower() != "application/zip":
            raise RequestError(415, "unsupported_media_type", "Send a Solakit ZIP archive")
        key = idempotency(request)
        try:
            return SessionImport(session_id=import_session(store, await request.body(), key))
        except TransferLimit as error:
            raise RequestError(413, "archive_too_large", str(error)) from None
        except TransferConflict as error:
            raise RequestError(409, "conflict", str(error)) from None
        except ValueError, TypeError, KeyError, RecursionError:
            raise RequestError(
                422, "invalid_archive", "Invalid or unsupported Solakit ZIP archive"
            ) from None

    @app.get("/api/v1/sessions/catalog")
    async def session_catalog(query: Annotated[SessionCatalogQuery, Query()]) -> SessionCatalogPage:
        for start, end, name in (
            (query.created_from, query.created_before, "Creation"),
            (query.activity_from, query.activity_before, "Activity"),
        ):
            if start is not None and end is not None and start >= end:
                raise RequestError(422, "invalid_date_range", f"{name} start must precede end")
        items, has_more = store.session_catalog(
            after=time_cursor(query.after),
            limit=query.limit,
            archived=None if query.status == "all" else query.status == "archived",
            q=query.q,
            profile=query.profile,
            mode=query.mode,
            created_from=query.created_from,
            created_before=query.created_before,
            activity_from=query.activity_from,
            activity_before=query.activity_before,
        )
        result = SessionCatalogPage(
            items=[
                SessionCatalogItem(**topic.model_dump(), last_activity_at=activity)
                for topic, activity in items
            ],
            next=f"{items[-1][0].created_at.isoformat()},{items[-1][0].id}" if has_more else None,
        )
        bounded(result.model_dump(mode="json"))
        return result

    @app.get("/api/v1/sessions/catalog/profiles")
    async def session_catalog_profiles() -> dict[str, list[str]]:
        profiles = sorted(store.session_catalog_profiles().union(service.profiles))
        bounded({"items": profiles})
        return {"items": profiles}

    @app.get("/api/v1/sessions/{session_id}")
    async def session(session_id: ID) -> SessionListItem:
        return listed(store.session(session_id))

    @app.get(SESSION_EXPORT_PATH, response_class=Response)
    async def export_topic(session_id: ID) -> Response:
        try:
            raw = export_session(store, session_id)
        except TransferLimit as error:
            raise RequestError(413, "archive_too_large", str(error)) from None
        except TransferConflict as error:
            raise RequestError(409, "conflict", str(error)) from None
        return Response(
            raw,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="solakit-session-{session_id}.zip"'
            },
        )

    @app.patch("/api/v1/sessions/{session_id}")
    async def update_session(session_id: ID, body: SessionPatch) -> Session:
        return store.update_session(session_id, **body.model_dump(exclude_unset=True))

    @app.get("/api/v1/sessions/{session_id}/messages")
    async def messages(
        session_id: ID,
        after: After = 0,
        limit: Limit = 50,
        before: Annotated[int | None, Query(ge=0)] = None,
    ) -> dict[str, Any]:
        return history_page(
            store.messages(session_id, after=after, limit=limit, before=before), after, before
        )

    @app.get("/api/v1/sessions/{session_id}/runs")
    async def session_runs(
        session_id: ID,
        after: After = 0,
        limit: Limit = 50,
        before: Annotated[int | None, Query(ge=0)] = None,
    ) -> dict[str, Any]:
        result = history_page(
            store.runs(session_id, after=after, limit=limit, before=before), after, before
        )
        if before == 0:
            result["retryable"] = runs.retryable(session_id)
        return result

    @app.post(
        IMAGE_UPLOAD_PATH,
        status_code=201,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    media_type: {"schema": {"type": "string", "format": "binary"}}
                    for media_type in UPLOAD_FORMATS
                },
            }
        },
    )
    async def upload_image(session_id: ID, request: Request) -> UploadReference:
        media_type = request.headers.get("content-type", "").strip().lower()
        if media_type not in UPLOAD_FORMATS:
            raise RequestError(415, "unsupported_media_type", "Send one binary PNG, JPEG, or WebP")
        return UploadReference(
            upload_id=service.upload_image(session_id, await request.body(), media_type)
        )

    @app.get(IMAGE_UPLOAD_PATH + "/{upload_id}")
    async def staged_image(session_id: ID, upload_id: ID) -> Response:
        return Response(service.read_upload(session_id, upload_id), media_type="image/png")

    @app.post(
        DOCUMENT_UPLOAD_PATH,
        status_code=201,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
                },
            }
        },
    )
    async def upload_document(
        session_id: ID, filename: Annotated[DocumentName, Query()], request: Request
    ) -> DocumentUploadReference:
        if request.headers.get("content-type", "").strip().lower() != "application/octet-stream":
            raise RequestError(415, "unsupported_media_type", "Send one binary file")
        identity, size = await service.upload_document(session_id, await request.body(), filename)
        return DocumentUploadReference(upload_id=identity, text_bytes=size)

    @app.post("/api/v1/runs")
    async def submit(
        body: Submission, request: Request, wait: Annotated[float, Query(ge=0, le=30)] = 0
    ) -> Response:
        run = await service.submit(
            body.session_id,
            body.profile,
            body.content,
            idempotency(request),
            wait,
            image=(body.image.run_id, body.image.artifact_id)
            if isinstance(body.image, ImageReference)
            else None,
            upload_id=body.image.upload_id if isinstance(body.image, UploadReference) else None,
            document_ids=tuple(body.document_upload_ids),
        )
        return JSONResponse(
            {"run": run.model_dump(mode="json")},
            status_code=202 if run.state in RUN_TRANSITIONS else 200,
            headers={"Location": f"/api/v1/runs/{run.id}"},
        )

    @app.get("/api/v1/runs/{run_id}")
    async def run(run_id: ID, wait: Annotated[float, Query(ge=0, le=30)] = 0) -> Run:
        if wait:
            try:
                return await runs.wait(run_id, timeout=wait)
            except TimeoutError:
                pass
        return store.run(run_id)

    @app.post("/api/v1/runs/{run_id}/retry")
    async def retry(run_id: ID) -> Response:
        run = runs.retry(run_id)
        return JSONResponse(
            {"run": run.model_dump(mode="json")},
            status_code=202 if run.state in RUN_TRANSITIONS else 200,
            headers={"Location": f"/api/v1/runs/{run.id}"},
        )

    @app.post("/api/v1/runs/{run_id}/cancel")
    async def cancel(run_id: ID) -> Run:
        return runs.cancel(run_id)

    @app.get("/api/v1/runs/{run_id}/records")
    async def records(
        run_id: ID,
        after: After = 0,
        limit: Limit = 50,
        before: Annotated[int | None, Query(ge=0)] = None,
    ) -> dict[str, Any]:
        return history_page(
            store.run_records(run_id, after=after, limit=limit, before=before),
            after,
            before,
            describe,
        )

    @app.get("/api/v1/runs/{run_id}/prompts")
    async def prompts(run_id: ID, after: After = 0, limit: Limit = 50) -> dict[str, Any]:
        return service.prompts(run_id, after, limit)

    @app.get("/api/v1/runs/{run_id}/artifacts/{artifact_id}")
    async def artifact(
        run_id: ID,
        artifact_id: ID,
        offset: After = 0,
        limit: Annotated[int, Query(ge=1, le=ARTIFACT_BYTES)] = 65536,
        preview: bool = False,
        thumbnail: bool = False,
    ) -> Response:
        raw, reference = service.artifact(
            run_id, artifact_id, offset, limit, preview=preview, thumbnail=thumbnail
        )
        if thumbnail:
            return Response(raw, media_type="image/png", headers={"Content-Disposition": "inline"})
        return Response(
            raw,
            media_type="image/png" if preview else "application/octet-stream",
            headers={
                "X-Artifact-Length": str(reference.length),
                "X-Artifact-SHA256": reference.sha256,
                "X-Next-Offset": str((0 if preview else offset) + len(raw)),
                "Content-Disposition": "inline" if preview else "attachment",
            },
        )

    @app.get("/api/v1/sessions/{session_id}/events")
    async def events(session_id: ID, request: Request, cursor: str | None = None) -> Response:
        header = request.headers.getlist("last-event-id")
        if len(header) > 1 or (header and cursor is not None and header[0] != cursor):
            raise RequestError(422, "invalid_cursor", "Event cursors disagree")
        after = service.event_cursor(session_id, header[0] if header else cursor)
        return EventResponse(
            service,
            service.events(session_id, after, auth, request.state.login),
        )

    @app.get("/api/v1/feeds")
    async def list_feeds() -> dict[str, Any]:
        counts = store.feed_counts()
        return {
            "enabled": feeds.settings().enabled,
            "feeds": [
                feed.model_dump(mode="json")
                | {
                    "item_count": counts.get(feed.id, (0, 0))[0],
                    "unread_count": counts.get(feed.id, (0, 0))[1],
                }
                for feed in sorted(store.feeds(), key=lambda feed: feed.status != "pending")
            ],
        }

    @app.post("/api/v1/feeds", status_code=201)
    async def add_feed(body: FeedInput) -> FeedSubscription:
        return feeds.add(
            body.url,
            title=body.title.strip(),
            keywords=tuple(body.keywords),
            exclude_keywords=tuple(body.exclude_keywords),
        )

    @app.patch("/api/v1/feeds/{feed_id}")
    async def edit_feed(feed_id: ID, body: FeedFields) -> FeedSubscription:
        changes = body.model_dump(exclude_unset=True)
        for key in changes.keys() & {"keywords", "exclude_keywords"}:
            changes[key] = tuple(changes[key])
        return feeds.edit(feed_id, **changes)

    @app.delete("/api/v1/feeds/{feed_id}")
    async def remove_feed(feed_id: ID) -> FeedSubscription:
        return feeds.remove(feed_id)

    @app.post("/api/v1/feeds/{feed_id}/approve")
    async def approve_feed(feed_id: ID) -> FeedSubscription:
        if feeds.visible_feed(feed_id).status != "pending":
            raise ValueError("Only pending feeds can be approved")
        return feeds.change_status(feed_id, "active")

    @app.post("/api/v1/feeds/{feed_id}/pause")
    async def pause_feed(feed_id: ID) -> FeedSubscription:
        if feeds.visible_feed(feed_id).status != "active":
            raise ValueError("Only active feeds can be paused")
        return feeds.change_status(feed_id, "paused")

    @app.post("/api/v1/feeds/{feed_id}/resume")
    async def resume_feed(feed_id: ID) -> FeedSubscription:
        if feeds.visible_feed(feed_id).status != "paused":
            raise ValueError("Only paused feeds can be resumed")
        return feeds.change_status(feed_id, "active")

    @app.post("/api/v1/feeds/{feed_id}/poll")
    async def poll_feed(feed_id: ID) -> FeedSubscription:
        return await feeds.poll(feed_id)

    @app.get("/api/v1/feed-items")
    async def feed_items(
        feed_id: RecordID | None = None,
        unread_only: bool = True,
        limit: Limit = 30,
        offset: After = 0,
    ) -> dict[str, Any]:
        if feed_id is not None:
            feeds.visible_feed(feed_id)
        items = store.feed_items(
            feed_ids=(feed_id,) if feed_id else (),
            unread_only=unread_only,
            limit=limit + 1,
            offset=offset,
        )
        return {
            "items": [
                item.model_dump(
                    mode="json",
                    include={
                        "id",
                        "feed_id",
                        "title",
                        "published_at",
                        "fetched_at",
                        "read",
                    },
                )
                for item in items[:limit]
            ],
            "next": offset + limit if len(items) > limit else None,
        }

    @app.post("/api/v1/feed-items/{item_id}/read")
    async def read_feed_item(item_id: ID) -> FeedItem:
        item = feeds.visible_item(item_id)
        feeds.mark_read([item])
        return store.feed_item(item.id)

    @app.post("/api/v1/feeds/{feed_id}/read")
    async def read_feed(feed_id: ID) -> dict[str, int]:
        feeds.visible_feed(feed_id)
        return {"marked": feeds.mark_read(store.feed_items(feed_ids=(feed_id,), unread_only=True))}

    @app.post("/api/v1/feed-items/{item_id}/ask", status_code=202)
    async def ask_about_feed_item(item_id: ID, body: FeedQuestion, request: Request) -> Run:
        key = idempotency(request)
        if not body.content.strip() or len(body.content.encode()) > 32768:
            raise RequestError(422, "invalid_input", "Content must contain 1–32768 UTF-8 bytes")
        profile = service.profile(body.profile, SessionMode.ISOLATED)
        topic_id = digest(canonical(["feed-discussion", key]))[:32]
        document_id = digest(canonical(["feed-excerpt", key, item_id]))[:32]
        topic = None
        documents: tuple[tuple[str, bytes], ...] = ()
        if store.request(key) is None:
            item = feeds.visible_item(item_id)
            feed = feeds.visible_feed(item.feed_id)
            excerpt = {
                "untrusted_external_feed_excerpt": {
                    "item_id": item.id,
                    "feed_id": feed.id,
                    "feed": feed.title or feed.url,
                    "feed_url": feed.url,
                    "title": item.title,
                    "summary": item.summary,
                    "link": item.link or None,
                },
            }
            documents = (("External feed excerpt.txt", canonical(excerpt)),)
            topic = Session(
                id=topic_id,
                origin=Origin.INTERACTIVE,
                mode=SessionMode.ISOLATED,
                title=item.title or "Feed discussion",
            )
        return runs.submit(
            topic_id,
            profile=profile,
            content=body.content,
            request_id=key,
            document_ids=(document_id,),
            documents=documents,
            new_topic=topic,
        )

    @app.get("/api/v1/jobs")
    async def list_jobs(after: str | None = None, limit: Limit = 50) -> dict[str, Any]:
        return service.job_page(time_cursor(after), limit)

    @app.post("/api/v1/jobs", status_code=201)
    async def create_job(body: JobInput | FollowUpInput, request: Request) -> Job | FollowUpReceipt:
        if isinstance(body, FollowUpInput):
            try:
                return jobs.follow_up(
                    body.session_id, body.task, body.at, request_id=idempotency(request)
                )
            except FollowUpError as error:
                raise RequestError(409, "follow_up_conflict", str(error)) from None
        definition = body.model_dump(mode="json") | {
            "profile": body.profile if body.profile is not None else context.profile.name
        }
        return jobs.create(Job.model_validate_json(canonical(definition)))

    @app.get("/api/v1/jobs/control")
    async def control() -> SchedulerControl:
        return jobs.control()

    @app.put("/api/v1/jobs/control")
    async def pause_all(body: PauseInput) -> SchedulerControl:
        return jobs.global_pause(body.paused)

    @app.get("/api/v1/jobs/{job_id}")
    async def job(job_id: ID) -> Job:
        return store.job(job_id)

    @app.get("/api/v1/jobs/{job_id}/occurrences")
    async def occurrences(
        job_id: ID, after: str | None = None, limit: Limit = 50
    ) -> dict[str, Any]:
        return service.job_page(time_cursor(after), limit, job_id)

    @app.patch("/api/v1/jobs/{job_id}")
    async def update_job(job_id: ID, body: JobPatch) -> Job:
        return jobs.update(job_id, **body.model_dump(exclude_unset=True))

    @app.delete("/api/v1/jobs/{job_id}")
    async def delete_job(job_id: ID) -> Job:
        return jobs.delete(job_id)

    @app.post("/api/v1/jobs/{job_id}/run")
    async def manual(job_id: ID, request: Request) -> Occurrence:
        return jobs.manual(job_id, request_id=idempotency(request))

    @app.get("/api/v1/memory")
    async def memory_status() -> dict[str, Any]:
        return memory.status()

    @app.post("/api/v1/memory/{commit_id}/reconcile")
    async def reconcile(commit_id: ID, body: ReconcileInput) -> MemoryCommit:
        return await memory.reconcile(commit_id, body.provider_task_id)

    @app.get("/api/v1/tools")
    async def tools(profile: str | None = None) -> dict[str, Any]:
        selected = service.profile(profile, SessionMode.SHARED)
        return bounded({"items": service.schemas(selected)})

    @app.get("/api/v1/profiles")
    async def profiles() -> dict[str, Any]:
        return bounded(
            {
                "items": [
                    {"name": name, **service.profile(name, SessionMode.SHARED).explain()}
                    for name in service.profiles
                ]
            }
        )

    @app.get("/api/v1/search")
    async def find(
        q: Annotated[str, Query(min_length=1, max_length=4096)],
        limit: Limit = 20,
        session_id: RecordID | None = None,
    ) -> dict[str, Any]:
        return bounded({"items": search(store.root, q, limit=limit, session_id=session_id)})

    @app.post("/api/v1/prompt")
    async def prompt(body: PromptInput) -> dict[str, Any]:
        return service.prompt(body.profile, body.content, body.hashes)

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
        schema["components"]["securitySchemes"] = {
            "OperatorCookie": {"type": "apiKey", "in": "cookie", "name": COOKIE},
            "OperatorBearer": {"type": "http", "scheme": "bearer"},
        }
        schema["components"]["schemas"]["Error"] = {
            "type": "object",
            "required": ["error"],
            "properties": {
                "error": {
                    "type": "object",
                    "required": ["code", "message"],
                    "properties": {"code": {"type": "string"}, "message": {"type": "string"}},
                }
            },
        }
        for path, operations in schema["paths"].items():
            for method, operation in operations.items():
                operation["security"] = (
                    []
                    if path in ("/health", "/api/v1/auth/login")
                    else [{"OperatorCookie": []}, {"OperatorBearer": []}]
                )
                if method in ("post", "put", "patch", "delete"):
                    operation.setdefault("parameters", []).extend(
                        [
                            {
                                "in": "header",
                                "name": "Origin",
                                "required": path == "/api/v1/auth/login",
                                "description": "Allowed origin; required for login/cookie mutation",
                                "schema": {"type": "string"},
                            },
                            {
                                "in": "header",
                                "name": "X-CSRF-Token",
                                "required": False,
                                "description": "Required for cookie mutation; bearer-only exempt",
                                "schema": {"type": "string"},
                            },
                        ]
                    )
                errors: tuple[int, ...] = (400, 401, 403, 404, 409, 413, 416, 422, 429, 503)
                if (
                    path in (IMAGE_UPLOAD_PATH, DOCUMENT_UPLOAD_PATH, SESSION_IMPORT_PATH)
                    and method == "post"
                ):
                    errors += (415,)
                for code in errors:
                    operation["responses"][str(code)] = {
                        "description": "Structured error; see docs/contracts/api.md",
                        "content": {
                            "application/json": {"schema": {"$ref": "#/components/schemas/Error"}}
                        },
                    }
        for path in (
            "/api/v1/runs",
            "/api/v1/jobs",
            "/api/v1/jobs/{job_id}/run",
            "/api/v1/feed-items/{item_id}/ask",
            SESSION_IMPORT_PATH,
        ):
            schema["paths"][path]["post"].setdefault("parameters", []).append(
                {
                    "in": "header",
                    "name": "Idempotency-Key",
                    "required": path != "/api/v1/jobs",
                    **(
                        {"description": "Required for the follow-up request shape."}
                        if path == "/api/v1/jobs"
                        else {}
                    ),
                    "schema": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
                }
            )
        for response_code, description in (
            ("200", "Terminal receipt"),
            ("202", "Durably admitted, still pending"),
        ):
            schema["paths"]["/api/v1/runs"]["post"]["responses"][response_code] = {
                "description": description,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["run"],
                            "properties": {"run": {"$ref": "#/components/schemas/Run"}},
                        }
                    }
                },
            }
        schema["paths"]["/api/v1/sessions/{session_id}/events"]["get"].setdefault(
            "parameters", []
        ).append(
            {
                "in": "header",
                "name": "Last-Event-ID",
                "required": False,
                "description": "session_id:sequence; must agree with cursor if both are provided",
                "schema": {"type": "string"},
            }
        )
        schema["paths"]["/api/v1/sessions/{session_id}/events"]["get"]["responses"]["200"] = {
            "description": "Snapshot, replay, previews; see docs/contracts/events.md",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        }
        for path, types in (
            (IMAGE_UPLOAD_PATH + "/{upload_id}", ("image/png",)),
            (SESSION_EXPORT_PATH, ("application/zip",)),
            (
                "/api/v1/runs/{run_id}/artifacts/{artifact_id}",
                ("application/octet-stream", "image/png"),
            ),
        ):
            schema["paths"][path]["get"]["responses"]["200"]["content"] = {
                media_type: {"schema": {"type": "string", "format": "binary"}}
                for media_type in types
            }
        app.openapi_schema = schema
        return schema

    app.openapi = openapi  # type: ignore[method-assign]
    return app
