import json
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

from pydantic import BaseModel, ValidationError

from models import (
    Catalog,
    Kind,
    Liked,
    PreviewRequest,
    Profile,
    Saved,
    Seed,
    SeedResult,
    SpotifyId,
    Top,
    Track,
    release_year,
)

ACCOUNTS = "https://accounts.spotify.com"
API = "https://api.spotify.com/v1"
SCOPES = (
    "user-top-read user-library-read playlist-modify-private playlist-modify-public"
)


@dataclass
class Problem(Exception):
    status: int
    code: str
    message: str
    retry_after: str | None = None


@dataclass
class Reply:
    status: int
    data: Any
    retry_after: str | None = None


Transport = Callable[[str, str, dict[str, str], str | None], Awaitable[Reply]]


class Tokens(BaseModel):
    access_token: str
    expires_in: int
    refresh_token: str | None = None


class Artist(BaseModel):
    id: SpotifyId
    name: str


class Album(BaseModel):
    release_date: str = ""


class Page(BaseModel):
    items: list[Any]
    next: str | None = None


class AlbumWithTracks(Album):
    tracks: Page


class TrackSeed(BaseModel):
    artists: list[Artist]


class SpotifyTrack(BaseModel):
    id: SpotifyId
    name: str
    artists: list[Artist]
    duration_ms: int
    explicit: bool
    album: Album | None = None
    is_local: bool = False
    is_playable: bool = True
    restrictions: dict[str, str] | None = None

    def as_track(self, album_year: int | None = None) -> Track | None:
        if (
            not self.artists
            or self.is_local
            or not self.is_playable
            or self.restrictions
        ):
            return None
        return Track(
            id=self.id,
            name=self.name,
            artist=", ".join(artist.name for artist in self.artists),
            primary_artist_id=self.artists[0].id,
            duration_ms=self.duration_ms,
            explicit=self.explicit,
            year=release_year(self.album.release_date) if self.album else album_year,
        )


def bad_response() -> Problem:
    return Problem(502, "spotify_response", "Spotify returned an unexpected response.")


def decode[T: BaseModel](model: type[T], data: Any) -> T:
    try:
        return model.model_validate(data)
    except ValidationError as error:
        raise bad_response() from error


def failure(reply: Reply) -> Problem:
    if reply.status == 401:
        return Problem(401, "spotify_unauthorized", "Reconnect your Spotify account.")
    if reply.status == 403:
        return Problem(
            403,
            "spotify_forbidden",
            "Spotify denied access. Check the app’s invite list and permissions.",
        )
    if reply.status == 429:
        wait = (
            reply.retry_after
            if reply.retry_after
            and reply.retry_after.isascii()
            and reply.retry_after.isdigit()
            else None
        )
        detail = f" Try again in {wait} seconds." if wait else " Try again shortly."
        return Problem(
            429,
            "spotify_rate_limit",
            "Spotify is rate limiting requests." + detail,
            wait,
        )
    if reply.status == 404:
        return Problem(404, "spotify_not_found", "Spotify could not find this item.")
    return Problem(502, "spotify_response", "Spotify could not complete the request.")


class Spotify:
    def __init__(self, transport: Transport, client_id: str, redirect_uri: str):
        self.transport = transport
        self.client_id = client_id
        self.redirect_uri = redirect_uri

    async def token(self, **parameters: str) -> Tokens:
        reply = await self.transport(
            "POST",
            f"{ACCOUNTS}/api/token",
            {"Content-Type": "application/x-www-form-urlencoded"},
            urlencode({"client_id": self.client_id, **parameters}),
        )
        if (
            reply.status == 400
            and isinstance(reply.data, dict)
            and reply.data.get("error") == "invalid_grant"
        ):
            raise Problem(401, "invalid_grant", "Reconnect your Spotify account.")
        if reply.status != 200:
            raise failure(reply)
        return decode(Tokens, reply.data)

    async def exchange(self, code: str, verifier: str) -> Tokens:
        return await self.token(
            grant_type="authorization_code",
            code=code,
            redirect_uri=self.redirect_uri,
            code_verifier=verifier,
        )

    async def refresh(self, refresh_token: str) -> Tokens:
        return await self.token(grant_type="refresh_token", refresh_token=refresh_token)

    def catalog(self, token: str):
        return Library(self.transport, token)


class Library:
    def __init__(self, transport: Transport, token: str):
        self.transport = transport
        self.token = token

    async def request(
        self,
        method: str,
        path: str,
        *,
        query: dict | None = None,
        body: dict | None = None,
    ) -> Reply:
        url = f"{API}{path}"
        if query:
            url += "?" + urlencode(query)
        headers = {"Authorization": f"Bearer {self.token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        return await self.transport(
            method, url, headers, json.dumps(body) if body is not None else None
        )

    async def get(self, path: str, **query: str | int) -> dict:
        reply = await self.request("GET", path, query=query)
        if reply.status != 200:
            raise failure(reply)
        if not isinstance(reply.data, dict):
            raise bad_response()
        return reply.data

    async def profile(self) -> Profile:
        return decode(Profile, await self.get("/me"))

    async def search(self, query: str, kind: Kind, offset: int = 0) -> Page:
        data = await self.get("/search", q=query, type=kind, limit=10, offset=offset)
        return decode(Page, data.get(f"{kind}s"))

    async def lookup(self, query: str, kind: Kind) -> list[SeedResult]:
        return [to_seed(kind, item) for item in (await self.search(query, kind)).items]

    async def resolve(self, seed: Seed) -> SeedResult:
        return to_seed(seed.kind, await self.get(f"/{seed.kind}s/{seed.id}"))

    async def create(
        self, profile: Profile, title: str, description: str, public: bool
    ) -> Saved:
        body = {"name": title, "description": description, "public": public}
        try:
            reply = await self.request("POST", "/me/playlists", body=body)
            if reply.status in (404, 405):
                user_id = quote(profile.id, safe="")
                reply = await self.request(
                    "POST", f"/users/{user_id}/playlists", body=body
                )
        except Problem as error:
            raise Problem(
                502,
                "save_unconfirmed",
                "Check Spotify for the playlist before creating another.",
            ) from error
        if reply.status != 201:
            if 400 <= reply.status < 500:
                raise failure(reply)
            raise Problem(
                502,
                "save_unconfirmed",
                "Check Spotify for the playlist before creating another.",
            )
        try:
            return decode(Saved, reply.data)
        except Problem as error:
            raise Problem(
                502,
                "save_unconfirmed",
                "Check Spotify for the playlist before creating another.",
            ) from error

    async def populate(self, playlist: Saved, track_ids: list[str]) -> None:
        body = {"uris": [f"spotify:track:{track_id}" for track_id in track_ids]}
        reply = await self.request("PUT", f"/playlists/{playlist.id}/items", body=body)
        if reply.status in (404, 405):
            reply = await self.request(
                "PUT", f"/playlists/{playlist.id}/tracks", body=body
            )
        if reply.status != 200:
            raise failure(reply)

    async def candidates(self, spec: PreviewRequest) -> AsyncIterator[Track]:
        match spec.source:
            case Catalog() as source:
                async for track in self.catalog_tracks(source):
                    yield track
            case Top(window=window):
                async for track in self.library_tracks(
                    "/me/top/tracks", {"time_range": window}
                ):
                    yield track
            case Liked():
                async for track in self.library_tracks("/me/tracks", {}, saved=True):
                    yield track

    async def library_tracks(
        self, path: str, query: dict, *, saved: bool = False
    ) -> AsyncIterator[Track]:
        for offset in range(0, 200, 50):
            page = decode(Page, await self.get(path, limit=50, offset=offset, **query))
            for raw in page.items:
                track = parse_track(
                    raw.get("track") if saved and isinstance(raw, dict) else raw
                )
                if track:
                    yield track
            if not page.next:
                return

    async def album_tracks(
        self, album_id: str, page: Page, year: int | None
    ) -> AsyncIterator[Track]:
        offset = 0
        for page_number in range(4):
            if page_number:
                page = decode(
                    Page,
                    await self.get(
                        f"/albums/{album_id}/tracks", limit=50, offset=offset
                    ),
                )
            for raw in page.items:
                track = parse_track(raw, year)
                if track:
                    yield track
            if not page.next or not page.items:
                break
            offset += len(page.items)

    async def catalog_tracks(self, source: Catalog) -> AsyncIterator[Track]:
        query = " ".join(
            part for part in (source.keywords, field("genre", source.genre)) if part
        )
        queries = deque([(query, None, 0)] if query and not source.seeds else [])
        artist_ids = set()
        for seed in source.seeds:
            entity = await self.get(f"/{seed.kind}s/{seed.id}")
            if seed.kind == "album":
                album = decode(AlbumWithTracks, entity)
                year = release_year(album.release_date)
                async for track in self.album_tracks(seed.id, album.tracks, year):
                    yield track
                continue
            if seed.kind == "artist":
                artist = decode(Artist, entity)
            else:
                artists = decode(TrackSeed, entity).artists
                if not artists:
                    raise bad_response()
                artist = artists[0]
            if artist.id not in artist_ids:
                artist_ids.add(artist.id)
                queries.append(
                    (
                        " ".join(filter(None, (field("artist", artist.name), query))),
                        artist.id,
                        0,
                    )
                )
        if query and source.seeds:
            queries.append((query, None, 0))

        while queries:
            search, artist_id, offset = queries.popleft()
            page = await self.search(search, "track", offset)
            for raw in page.items:
                item = decode_track(raw)
                if (
                    item is None
                    or artist_id
                    and not any(artist.id == artist_id for artist in item.artists)
                ):
                    continue
                track = item.as_track()
                if track:
                    yield track
            if page.next and offset < 50:
                queries.append((search, artist_id, offset + 10))


def field(key: str, text: str) -> str:
    return f'{key}:"{text.replace(chr(34), "").replace(chr(92), "")}"' if text else ""


class SeedEntity(Artist):
    artists: list[Artist] = []


def to_seed(kind: Kind, item: Any) -> SeedResult:
    entity = decode(SeedEntity, item)
    return SeedResult(
        kind=kind,
        id=entity.id,
        name=entity.name,
        detail=", ".join(artist.name for artist in entity.artists),
    )


def parse_track(data: Any, album_year: int | None = None) -> Track | None:
    item = decode_track(data)
    return item.as_track(album_year) if item else None


def decode_track(data: Any) -> SpotifyTrack | None:
    if not isinstance(data, dict) or not data.get("id") or data.get("is_local"):
        return None
    return decode(SpotifyTrack, data)
