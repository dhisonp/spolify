import asyncio
import json
import logging

from fastapi import Request
from fastapi.responses import Response
from workers import DurableObject, asgi, fetch

from api import Settings, create_app
from models import PreviewRequest, SaveRequest, Seed
from session import Pending, Session
from spotify import Problem, Reply, Spotify

LOGGER = logging.getLogger(__name__)


def settings(env) -> Settings:
    return Settings(
        client_id=getattr(env, "SPOTIFY_CLIENT_ID", None) or "",
        redirect_uri=getattr(env, "SPOTIFY_REDIRECT_URI", None)
        or "http://127.0.0.1:8787/api/auth/callback",
    )


async def spotify_fetch(
    method: str, url: str, headers: dict[str, str], body: str | None
) -> Reply:
    try:
        async with asyncio.timeout(8):
            response = await fetch(
                url, method=method, headers=headers, body=body, redirect="manual"
            )
            try:
                data = await response.json()
            except ValueError:
                data = None
    except (OSError, TimeoutError) as error:
        raise Problem(
            502, "spotify_network", "Could not reach Spotify. Try again."
        ) from error
    return Reply(response.status, data, response.headers.get("Retry-After"))


class SessionObject(DurableObject):
    def __init__(self, ctx, env):
        super().__init__(ctx, env)
        config = settings(self.env)
        self.session = Session(
            self.ctx.storage,
            Spotify(spotify_fetch, config.client_id, config.redirect_uri),
        )
        self.lock = asyncio.Lock()

    async def dispatch(self, action: str, payload: str) -> str:
        async with self.lock:
            try:
                result = await self.run(action, json.loads(payload))
            except Problem as error:
                return json.dumps({"problem": vars(error)})
        return json.dumps({"value": result})

    async def run(self, action: str, data: dict):
        match action:
            case "start":
                await self.session.start(Pending.model_validate(data))
            case "finish":
                await self.session.finish(data["state"], data["code"])
            case "clear":
                await self.session.clear()
            case "profile":
                return (await self.session.profile()).model_dump()
            case "lookup":
                return [
                    item.model_dump()
                    for item in await self.session.lookup(data["query"], data["kind"])
                ]
            case "resolve":
                return (
                    await self.session.resolve(Seed.model_validate(data))
                ).model_dump()
            case "preview":
                return (
                    await self.session.preview(PreviewRequest.model_validate(data))
                ).model_dump()
            case "save":
                return (
                    await self.session.save(SaveRequest.model_validate(data))
                ).model_dump()
            case _:
                raise ValueError("Unknown session operation")

    async def alarm(self):
        async with self.lock:
            await self.session.expire()


def invoke_for(request: Request):
    binding = request.scope["env"].SESSIONS

    async def invoke(session_id: str, action: str, payload: dict):
        session = binding.get(binding.idFromName(session_id))
        try:
            result = json.loads(await session.dispatch(action, json.dumps(payload)))
        except Exception as error:
            LOGGER.error(
                "Session operation failed (%s): %s", action, type(error).__name__
            )
            if action == "save":
                raise Problem(
                    502,
                    "save_unconfirmed",
                    "Save could not be confirmed. Retry this preview to check its status.",
                ) from error
            raise Problem(
                503,
                "session_unavailable",
                "The session is temporarily unavailable. Try again.",
            ) from error
        if "problem" in result:
            raise Problem(**result["problem"])
        return result["value"]

    return invoke


def asset_for(request: Request):
    async def asset():
        response = await request.scope["env"].ASSETS.fetch("https://assets.local/")
        return Response(
            await response.bytes(),
            status_code=response.status,
            headers=response.headers,
        )

    return asset


app = create_app(lambda request: settings(request.scope["env"]), invoke_for, asset_for)
Default = asgi.entrypoint(app)
