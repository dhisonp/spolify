import secrets
import time
from collections.abc import Callable
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, Field

from generate import select
from models import (
    Kind,
    Preview,
    PreviewRequest,
    Profile,
    Saved,
    SaveRequest,
    Seed,
    SeedResult,
)
from spotify import Library, Problem, Spotify

LOGIN_TTL = 600
SESSION_TTL = 7 * 24 * 3600
DRAFT_TTL = 1800


class Pending(BaseModel):
    state: str
    verifier: str
    expires: int


class Connection(BaseModel):
    profile: Profile
    access_token: str
    refresh_token: str
    access_expires: int
    expires: int


class Ready(BaseModel):
    status: Literal["ready"] = "ready"


class Creating(BaseModel):
    status: Literal["creating"] = "creating"


class Created(BaseModel):
    status: Literal["created"] = "created"
    playlist: Saved
    track_ids: list[str]


class Complete(BaseModel):
    status: Literal["complete"] = "complete"
    playlist: Saved
    track_ids: list[str]


SaveState = Annotated[
    Ready | Creating | Created | Complete, Field(discriminator="status")
]


class Draft(BaseModel):
    expires: int
    title: str
    description: str
    public: bool
    track_ids: set[str]
    save: SaveState = Field(default_factory=Ready)


class Storage(Protocol):
    async def get(self, key: str) -> str | None: ...
    async def put(self, key: str, value: str) -> None: ...
    async def delete(self, key: str) -> None: ...
    async def deleteAll(self) -> None: ...
    async def setAlarm(self, timestamp: int) -> None: ...


def disconnected() -> Problem:
    return Problem(401, "sign_in_required", "Connect your Spotify account.")


def unconfirmed() -> Problem:
    return Problem(
        502,
        "save_unconfirmed",
        "Check Spotify for the playlist before creating another.",
    )


class Session:
    def __init__(
        self, storage: Storage, spotify: Spotify, now: Callable[[], float] = time.time
    ):
        self.storage = storage
        self.spotify = spotify
        self.now = now

    async def write(self, key: str, value: BaseModel) -> None:
        await self.storage.put(key, value.model_dump_json())

    async def start(self, pending: Pending) -> None:
        await self.storage.setAlarm(pending.expires * 1000)
        await self.write("pending", pending)

    async def finish(self, state: str, code: str | None) -> None:
        raw = await self.storage.get("pending")
        if not raw:
            raise Problem(400, "oauth_state", "Sign in again to continue.")
        pending = Pending.model_validate_json(raw)
        if pending.expires <= self.now() or not secrets.compare_digest(
            state, pending.state
        ):
            raise Problem(400, "oauth_state", "Sign in again to continue.")
        await self.storage.delete("pending")
        if not code:
            raise Problem(403, "oauth_denied", "Spotify sign-in was declined.")
        tokens = await self.spotify.exchange(code, pending.verifier)
        if not tokens.refresh_token:
            raise Problem(
                502, "spotify_response", "Spotify returned an unexpected response."
            )
        profile = await self.spotify.catalog(tokens.access_token).profile()
        now = int(self.now())
        connection = Connection(
            profile=profile,
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            access_expires=now + tokens.expires_in,
            expires=now + SESSION_TTL,
        )
        await self.storage.setAlarm(connection.expires * 1000)
        await self.write("connection", connection)

    async def connection(self) -> Connection:
        raw = await self.storage.get("connection")
        if not raw:
            raise disconnected()
        connection = Connection.model_validate_json(raw)
        if connection.expires <= self.now():
            await self.clear()
            raise disconnected()
        return connection

    async def library(self, connection: Connection) -> Library:
        if connection.access_expires > self.now() + 30:
            return self.spotify.catalog(connection.access_token)
        try:
            tokens = await self.spotify.refresh(connection.refresh_token)
        except Problem as error:
            if error.code == "invalid_grant":
                await self.clear()
            raise
        connection.access_token = tokens.access_token
        connection.refresh_token = tokens.refresh_token or connection.refresh_token
        connection.access_expires = int(self.now()) + tokens.expires_in
        await self.write("connection", connection)
        return self.spotify.catalog(connection.access_token)

    async def profile(self) -> Profile:
        return (await self.connection()).profile

    async def lookup(self, query: str, kind: Kind) -> list[SeedResult]:
        return await (await self.library(await self.connection())).lookup(query, kind)

    async def resolve(self, seed: Seed) -> SeedResult:
        return await (await self.library(await self.connection())).resolve(seed)

    async def expire(self) -> None:
        raw_connection = await self.storage.get("connection")
        if (
            raw_connection
            and Connection.model_validate_json(raw_connection).expires > self.now()
        ):
            return
        raw_pending = await self.storage.get("pending")
        if (
            raw_pending
            and Pending.model_validate_json(raw_pending).expires > self.now()
        ):
            return
        await self.clear()

    async def clear(self) -> None:
        await self.storage.deleteAll()

    async def preview(self, spec: PreviewRequest) -> Preview:
        library = await self.library(await self.connection())
        tracks = await select(library.candidates(spec), spec)
        if not tracks:
            return Preview(draft_id=None, tracks=[])
        draft_id = secrets.token_urlsafe(24)
        await self.write(
            draft_id,
            Draft(
                expires=int(self.now()) + DRAFT_TTL,
                title=spec.title,
                description=spec.description,
                public=spec.public,
                track_ids={track.id for track in tracks},
            ),
        )
        return Preview(draft_id=draft_id, tracks=tracks)

    async def save(self, spec: SaveRequest) -> Saved:
        connection = await self.connection()
        raw = await self.storage.get(spec.draft_id)
        if not raw:
            raise Problem(404, "draft_missing", "Generate a new preview before saving.")
        draft = Draft.model_validate_json(raw)
        if draft.expires <= self.now():
            await self.storage.delete(spec.draft_id)
            raise Problem(
                404, "draft_missing", "This preview expired. Generate a new one."
            )
        if not draft.track_ids.issuperset(spec.track_ids):
            raise Problem(
                422, "draft_selection", "Choose only tracks from this preview."
            )

        match draft.save:
            case Creating():
                raise unconfirmed()
            case Complete(playlist=playlist, track_ids=track_ids):
                check_selection(track_ids, spec.track_ids)
                return playlist
            case Created(playlist=playlist, track_ids=track_ids):
                check_selection(track_ids, spec.track_ids)
                library = await self.library(connection)
            case Ready():
                library = await self.library(connection)
                draft.save = Creating()
                await self.write(spec.draft_id, draft)
                try:
                    playlist = await library.create(
                        connection.profile, draft.title, draft.description, draft.public
                    )
                except Problem as error:
                    if error.code != "save_unconfirmed":
                        draft.save = Ready()
                        await self.write(spec.draft_id, draft)
                    raise
                draft.save = Created(playlist=playlist, track_ids=spec.track_ids)
                await self.write(spec.draft_id, draft)

        try:
            await library.populate(playlist, spec.track_ids)
        except Problem as error:
            raise Problem(
                error.status,
                error.code,
                f"Playlist created. Retry Save to add its tracks. {error.message}",
                error.retry_after,
            ) from error
        draft.save = Complete(playlist=playlist, track_ids=spec.track_ids)
        await self.write(spec.draft_id, draft)
        return playlist


def check_selection(original: list[str], requested: list[str]) -> None:
    if original != requested:
        raise Problem(
            409,
            "save_selection_changed",
            "Retry with the original selection, or generate a new preview.",
        )
