import base64
import hashlib
import secrets
import time
from collections.abc import Awaitable, Callable
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from models import (
    DraftId,
    Kind,
    Preview,
    PreviewRequest,
    Profile,
    Saved,
    SaveRequest,
    Seed,
    SeedResult,
)
from session import LOGIN_TTL, SESSION_TTL, Pending, disconnected
from spotify import ACCOUNTS, SCOPES, Problem

Invoke = Callable[[str, str, dict], Awaitable[dict | list | None]]
Asset = Callable[[], Awaitable[Response]]
SESSION_COOKIE = "reclify_session"
LOGIN_COOKIE = "reclify_login"
CALLBACK = "/api/auth/callback"


class Settings(BaseModel):
    client_id: str
    redirect_uri: str

    @property
    def origin(self) -> str:
        parts = urlsplit(self.redirect_uri)
        return f"{parts.scheme}://{parts.netloc}"

    @property
    def secure(self) -> bool:
        return self.redirect_uri.startswith("https://")


def problem_response(error: Problem) -> JSONResponse:
    headers = {"Retry-After": error.retry_after} if error.retry_after else {}
    return JSONResponse(
        {"code": error.code, "message": error.message},
        status_code=error.status,
        headers=headers,
    )


def cookie_id(request: Request, name: str = SESSION_COOKIE) -> str:
    value = request.cookies.get(name, "")
    if len(value) != 32 or not all(
        char.isascii() and (char.isalnum() or char in "_-") for char in value
    ):
        raise disconnected()
    return value


def set_cookie(
    response: Response, settings: Settings, name: str, value: str, ttl: int
) -> None:
    response.set_cookie(
        name,
        value,
        max_age=ttl,
        httponly=True,
        secure=settings.secure,
        samesite="lax",
        path="/",
    )


def create_app(
    settings_for: Callable[[Request], Settings],
    invoke_for: Callable[[Request], Invoke],
    asset_for: Callable[[Request], Asset],
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def privacy(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(Problem)
    async def handle_problem(request: Request, error: Problem):
        return problem_response(error)

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, error: RequestValidationError):
        first = error.errors()[0]
        field = first["loc"][-1]
        label = (
            field.replace("_", " ").capitalize() if isinstance(field, str) else "Field"
        )
        return problem_response(Problem(422, "validation", f"{label}. {first['msg']}"))

    def require_origin(request: Request) -> None:
        if request.headers.get("origin") != settings_for(request).origin:
            raise Problem(403, "origin", "Submit this request from Reclify.")

    async def call(
        request: Request, action: str, payload: BaseModel | dict | None = None
    ):
        values = (
            payload.model_dump(mode="json")
            if isinstance(payload, BaseModel)
            else payload
        )
        return await invoke_for(request)(cookie_id(request), action, values or {})

    @app.get("/api/health")
    async def health():
        return {"status": "ok"}

    @app.get("/api/auth/login")
    async def login(request: Request):
        settings = settings_for(request)
        if not settings.client_id:
            raise Problem(
                503, "spotify_config", "Spotify sign-in has not been configured."
            )
        login_id = secrets.token_urlsafe(24)
        pending = Pending(
            state=secrets.token_urlsafe(24),
            verifier=secrets.token_urlsafe(48),
            expires=int(time.time()) + LOGIN_TTL,
        )
        await invoke_for(request)(login_id, "start", pending.model_dump())
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(pending.verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        query = urlencode(
            {
                "client_id": settings.client_id,
                "response_type": "code",
                "redirect_uri": settings.redirect_uri,
                "scope": SCOPES,
                "state": pending.state,
                "code_challenge_method": "S256",
                "code_challenge": challenge,
            }
        )
        response = RedirectResponse(f"{ACCOUNTS}/authorize?{query}", status_code=303)
        set_cookie(response, settings, LOGIN_COOKIE, login_id, LOGIN_TTL)
        return response

    @app.get(CALLBACK)
    async def callback(
        request: Request,
        state: DraftId | None = None,
        code: str | None = Query(None, max_length=2048),
        error: str | None = None,
    ):
        settings = settings_for(request)
        response = RedirectResponse("/", status_code=303)
        try:
            login_id = cookie_id(request, LOGIN_COOKIE)
            if state is None:
                raise Problem(400, "oauth_state", "Sign in again to continue.")
            await invoke_for(request)(
                login_id, "finish", {"state": state, "code": None if error else code}
            )
            set_cookie(response, settings, SESSION_COOKIE, login_id, SESSION_TTL)
        except Problem as failure:
            response.headers["location"] = "/?" + urlencode({"auth": failure.code})
        response.delete_cookie(
            LOGIN_COOKIE,
            path="/",
            secure=settings.secure,
            httponly=True,
            samesite="lax",
        )
        return response

    @app.get("/api/session", response_model=Profile | None)
    async def profile(request: Request):
        try:
            return await call(request, "profile")
        except Problem as error:
            if error.code == "sign_in_required":
                return None
            raise

    @app.post("/api/auth/logout", status_code=204)
    async def logout(request: Request):
        require_origin(request)
        try:
            await call(request, "clear")
        except Problem as error:
            if error.code != "sign_in_required":
                raise
        response = Response(status_code=204)
        response.delete_cookie(
            SESSION_COOKIE,
            path="/",
            secure=settings_for(request).secure,
            httponly=True,
            samesite="lax",
        )
        return response

    @app.get("/api/catalog", response_model=list[SeedResult])
    async def lookup(
        request: Request,
        q: str = Query(min_length=1, max_length=100),
        kind: Kind = "track",
    ):
        return await call(request, "lookup", {"query": q, "kind": kind})

    @app.post("/api/catalog/resolve", response_model=SeedResult)
    async def resolve(request: Request, seed: Seed):
        require_origin(request)
        return await call(request, "resolve", seed)

    @app.post("/api/playlists/preview", response_model=Preview)
    async def preview(request: Request, spec: PreviewRequest):
        require_origin(request)
        return await call(request, "preview", spec)

    @app.post("/api/playlists/save", response_model=Saved)
    async def save(request: Request, spec: SaveRequest):
        require_origin(request)
        return await call(request, "save", spec)

    @app.get("/")
    async def frontend(request: Request):
        return await asset_for(request)()

    return app
