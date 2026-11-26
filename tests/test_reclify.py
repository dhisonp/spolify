import asyncio
import hashlib
import json
from base64 import urlsafe_b64encode
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.responses import HTMLResponse

from api import Settings, create_app
from models import PreviewRequest, SaveRequest
from session import Pending, Session
from spotify import Problem, Reply, Spotify

ARTIST = "a" * 22
SECOND_ARTIST = "b" * 22
TRACKS = ["A" * 22, "B" * 22, "C" * 22, "D" * 22]
PLAYLIST = "p" * 22
ORIGIN = "http://127.0.0.1:8787"


def track(id, artist=ARTIST, *, year="2005-01", duration=180000, explicit=False):
    return {
        "id": id,
        "artists": [{"id": artist, "name": "Artist"}],
        "name": f"Track {id[0]}",
        "album": {"release_date": year},
        "duration_ms": duration,
        "explicit": explicit,
    }


class Memory:
    def __init__(self):
        self.values = {}
        self.alarm = None

    async def get(self, key):
        return self.values.get(key)

    async def put(self, key, value):
        self.values[key] = value

    async def delete(self, key):
        self.values.pop(key, None)

    async def deleteAll(self):
        self.values.clear()

    async def setAlarm(self, timestamp):
        self.alarm = timestamp


class SpotifyStub:
    def __init__(self):
        self.requests = []
        self.fail_populate = False
        self.legacy = False
        self.fail_create = False
        self.token_lifetime = 3600
        self.tracks = [
            track(TRACKS[0]),
            track(TRACKS[0]),
            track(TRACKS[1], duration=180999),
            track(TRACKS[2], SECOND_ARTIST),
            track(TRACKS[3], explicit=True),
        ]

    async def __call__(self, method, url, headers, body):
        url = urlsplit(url)
        self.requests.append((method, url.path, parse_qs(url.query), body))
        match method, url.path:
            case "POST", "/api/token":
                await asyncio.sleep(0)
                return Reply(
                    200,
                    {
                        "access_token": "access",
                        "refresh_token": "refresh",
                        "expires_in": self.token_lifetime,
                    },
                )
            case "GET", "/v1/me":
                return Reply(
                    200, {"id": "spotify-username", "display_name": "Listener"}
                )
            case "GET", "/v1/me/top/tracks":
                return Reply(200, {"items": self.tracks})
            case "GET", "/v1/me/tracks":
                return Reply(
                    200,
                    {
                        "items": [
                            {"track": None},
                            *[{"track": item} for item in self.tracks],
                        ]
                    },
                )
            case "GET", "/v1/search":
                return Reply(200, {"tracks": {"items": self.tracks}})
            case "POST", "/v1/me/playlists":
                if self.fail_create:
                    return Reply(503, None)
                return Reply(404, None) if self.legacy else Reply(201, {"id": PLAYLIST})
            case "POST", "/v1/users/spotify-username/playlists":
                return Reply(201, {"id": PLAYLIST})
            case "PUT", path if path.endswith("/items"):
                if self.legacy:
                    return Reply(405, None)
                if self.fail_populate:
                    self.fail_populate = False
                    return Reply(429, None, "12")
                return Reply(200, {"snapshot_id": "snapshot"})
            case "PUT", path if path.endswith("/tracks"):
                return Reply(200, {"snapshot_id": "snapshot"})
        raise AssertionError((method, url.path))


def make_session(transport, clock=lambda: 1000):
    return Session(
        Memory(),
        Spotify(transport, "test-client", ORIGIN + "/api/auth/callback"),
        clock,
    )


async def connect(session):
    await session.start(Pending(state="state", verifier="verifier", expires=2000))
    await session.finish("state", "code")


def spec(source, **fields):
    return PreviewRequest(source=source, title="Test playlist", **fields)


@pytest.mark.parametrize(
    ("source", "expected_path"),
    [
        ({"kind": "catalog", "keywords": "test"}, "/v1/search"),
        ({"kind": "top", "window": "short_term"}, "/v1/me/top/tracks"),
        ({"kind": "liked"}, "/v1/me/tracks"),
    ],
)
def test_sources_and_strict_filters(source, expected_path):
    async def run():
        provider = SpotifyStub()
        session = make_session(provider)
        await connect(session)
        preview = await session.preview(
            spec(
                source,
                count=10,
                year_min=2005,
                year_max=2005,
                duration_min=180,
                duration_max=180,
                artist_cap=1,
                allow_explicit=False,
            )
        )
        assert [item.id for item in preview.tracks] == [TRACKS[0], TRACKS[2]]
        assert provider.requests[-1][1] == expected_path
        if source["kind"] == "top":
            assert provider.requests[-1][2]["time_range"] == ["short_term"]

    asyncio.run(run())


def test_save_retries_same_playlist_and_returns_same_result():
    async def run():
        provider = SpotifyStub()
        provider.fail_populate = True
        session = make_session(provider)
        await connect(session)
        preview = await session.preview(spec({"kind": "liked"}, count=2, public=True))
        save = SaveRequest(draft_id=preview.draft_id, track_ids=[TRACKS[1], TRACKS[0]])
        with pytest.raises(Problem) as limited:
            await session.save(save)
        assert (limited.value.status, limited.value.retry_after) == (429, "12")
        with pytest.raises(Problem, match="original selection"):
            await session.save(
                SaveRequest(draft_id=preview.draft_id, track_ids=[TRACKS[0]])
            )
        assert (await session.save(save)).id == PLAYLIST
        assert (await session.save(save)).id == PLAYLIST
        creates = [
            body
            for method, path, _, body in provider.requests
            if method == "POST" and path.endswith("/playlists")
        ]
        assert len(creates) == 1
        assert json.loads(creates[0])["public"] is True
        writes = [
            json.loads(body)
            for method, _, _, body in provider.requests
            if method == "PUT"
        ]
        expected = {
            "uris": [f"spotify:track:{TRACKS[1]}", f"spotify:track:{TRACKS[0]}"]
        }
        assert writes == [expected, expected]

    asyncio.run(run())


def test_ambiguous_create_is_never_retried():
    async def run():
        provider = SpotifyStub()
        provider.fail_create = True
        session = make_session(provider)
        await connect(session)
        preview = await session.preview(spec({"kind": "top"}, count=1))
        save = SaveRequest(draft_id=preview.draft_id, track_ids=[TRACKS[0]])
        for _ in range(2):
            with pytest.raises(Problem) as error:
                await session.save(save)
            assert error.value.code == "save_unconfirmed"
        assert (
            sum(path == "/v1/me/playlists" for _, path, _, _ in provider.requests) == 1
        )

    asyncio.run(run())


def test_legacy_playlist_routes_are_used_after_definitive_rejection():
    async def run():
        provider = SpotifyStub()
        provider.legacy = True
        session = make_session(provider)
        await connect(session)
        preview = await session.preview(spec({"kind": "top"}, count=1))
        assert (
            await session.save(
                SaveRequest(draft_id=preview.draft_id, track_ids=[TRACKS[0]])
            )
        ).id == PLAYLIST
        assert [path for _, path, _, _ in provider.requests[-4:]] == [
            "/v1/me/playlists",
            "/v1/users/spotify-username/playlists",
            f"/v1/playlists/{PLAYLIST}/items",
            f"/v1/playlists/{PLAYLIST}/tracks",
        ]

    asyncio.run(run())


def test_refresh_preserves_refresh_token_when_spotify_does_not_rotate():
    class RefreshStub(SpotifyStub):
        async def __call__(self, method, url, headers, body):
            if body and "grant_type=refresh_token" in body:
                assert parse_qs(body)["refresh_token"] == ["refresh"]
                return Reply(200, {"access_token": "new", "expires_in": 3600})
            return await super().__call__(method, url, headers, body)

    async def run():
        provider = RefreshStub()
        provider.token_lifetime = 1
        session = make_session(provider)
        await connect(session)
        await session.preview(spec({"kind": "top"}, count=1))
        connection = await session.connection()
        assert (connection.access_token, connection.refresh_token) == ("new", "refresh")

    asyncio.run(run())


def test_expired_pending_alarm_keeps_new_connection():
    async def run():
        clock = [1000]
        session = make_session(SpotifyStub(), lambda: clock[0])
        await connect(session)
        clock[0] = 2000
        await session.expire()
        assert (await session.profile()).id == "spotify-username"
        clock[0] += 7 * 24 * 3600
        await session.expire()
        with pytest.raises(Problem) as missing:
            await session.profile()
        assert missing.value.code == "sign_in_required"

    asyncio.run(run())


def test_album_seed_uses_later_pages_and_original_release_year():
    class AlbumStub(SpotifyStub):
        async def __call__(self, method, url, headers, body):
            target = urlsplit(url)
            if target.path == "/v1/albums/" + "x" * 22:
                first = track(TRACKS[0], explicit=True)
                first.pop("album")
                return Reply(
                    200,
                    {
                        "release_date": "1992-12",
                        "tracks": {"items": [first], "next": "next-page"},
                    },
                )
            if target.path == "/v1/albums/" + "x" * 22 + "/tracks":
                assert parse_qs(target.query)["offset"] == ["1"]
                next_track = track(TRACKS[1])
                next_track.pop("album")
                return Reply(200, {"items": [next_track]})
            return await super().__call__(method, url, headers, body)

    async def run():
        session = make_session(AlbumStub())
        await connect(session)
        source = {"kind": "catalog", "seeds": [{"kind": "album", "id": "x" * 22}]}
        result = await session.preview(
            spec(source, year_max=1992, allow_explicit=False)
        )
        assert [(item.id, item.year) for item in result.tracks] == [(TRACKS[1], 1992)]

    asyncio.run(run())


def test_oauth_and_same_origin_api():
    config = Settings(
        client_id="test-client", redirect_uri=ORIGIN + "/api/auth/callback"
    )
    provider = SpotifyStub()
    sessions = {}

    async def invoke(id, action, payload):
        session = sessions.setdefault(id, make_session(provider, clock=lambda: 0))
        match action:
            case "start":
                await session.start(Pending.model_validate(payload))
            case "finish":
                await session.finish(**payload)
            case "profile":
                return (await session.profile()).model_dump()
            case "preview":
                return (
                    await session.preview(PreviewRequest.model_validate(payload))
                ).model_dump()
            case "save":
                return (
                    await session.save(SaveRequest.model_validate(payload))
                ).model_dump()
            case "clear":
                await session.clear()

    async def asset():
        return HTMLResponse("Solid app")

    app = create_app(lambda _: config, lambda _: invoke, lambda _: asset)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            assert (await client.get("/api/session")).json() is None
            refused = await client.get("/api/auth/login")
            assert refused.status_code == 303
            wrong = await client.get(
                "/api/auth/callback", params={"state": "z" * 32, "code": "bad"}
            )
            assert wrong.headers["location"] == "/?auth=oauth_state"
            assert not provider.requests

            login = await client.get("/api/auth/login")
            assert "HttpOnly" in login.headers["set-cookie"]
            assert "SameSite=lax" in login.headers["set-cookie"]
            query = parse_qs(urlsplit(login.headers["location"]).query)
            assert query["code_challenge_method"] == ["S256"]
            callback = await client.get(
                "/api/auth/callback",
                params={"state": query["state"][0], "code": "code"},
            )
            assert callback.headers["location"] == "/"
            verifier = parse_qs(provider.requests[0][3])["code_verifier"][0]
            assert query["code_challenge"] == [
                urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                .decode()
                .rstrip("=")
            ]
            assert (await client.get("/api/session")).json()["id"] == "spotify-username"
            assert (await client.get("/api/session")).headers[
                "cache-control"
            ] == "no-store"
            replay = await client.get(
                "/api/auth/callback",
                params={"state": query["state"][0], "code": "code"},
            )
            assert replay.headers["location"] == "/?auth=sign_in_required"
            assert (await client.post("/api/auth/logout")).status_code == 403

            request = spec({"kind": "liked"}, count=2).model_dump()
            preview = (
                await client.post(
                    "/api/playlists/preview", headers={"Origin": ORIGIN}, json=request
                )
            ).json()
            payload = {"draft_id": preview["draft_id"], "track_ids": [TRACKS[0]]}
            saved = await client.post(
                "/api/playlists/save", headers={"Origin": ORIGIN}, json=payload
            )
            assert saved.json() == {"id": PLAYLIST}
            logout = await client.post("/api/auth/logout", headers={"Origin": ORIGIN})
            assert logout.status_code == 204
            assert (await client.get("/api/session")).json() is None

    asyncio.run(run())
