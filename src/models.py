from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, StringConstraints, model_validator

SpotifyId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]{22}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Year = Annotated[int, Field(ge=1900, le=2100)]
Seconds = Annotated[int, Field(ge=0, le=86400)]
Kind = Literal["track", "artist", "album"]


class Seed(BaseModel):
    kind: Kind
    id: SpotifyId


class SeedResult(Seed):
    name: str
    detail: str = ""


class Catalog(BaseModel):
    kind: Literal["catalog"]
    keywords: Text = ""
    genre: Text = ""
    seeds: list[Seed] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if not (self.keywords or self.genre or self.seeds):
            raise ValueError("Enter a keyword, genre, or Spotify seed.")
        if len({(seed.kind, seed.id) for seed in self.seeds}) != len(self.seeds):
            raise ValueError("Remove duplicate seeds.")
        return self


class Top(BaseModel):
    kind: Literal["top"]
    window: Literal["short_term", "medium_term", "long_term"] = "medium_term"


class Liked(BaseModel):
    kind: Literal["liked"]


class PreviewRequest(BaseModel):
    source: Annotated[Catalog | Top | Liked, Field(discriminator="kind")]
    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=300)
    ] = ""
    public: bool = False
    count: int = Field(20, ge=1, le=50)
    year_min: Year | None = None
    year_max: Year | None = None
    duration_min: Seconds | None = None
    duration_max: Seconds | None = None
    allow_explicit: bool = True
    artist_cap: int | None = Field(None, ge=1, le=50)

    @model_validator(mode="after")
    def validate_ranges(self) -> Self:
        for lower, upper, name in (
            (self.year_min, self.year_max, "release year"),
            (self.duration_min, self.duration_max, "duration"),
        ):
            if lower is not None and upper is not None and lower > upper:
                raise ValueError(f"The minimum {name} must be at most the maximum.")
        return self


class Track(BaseModel):
    id: SpotifyId
    name: str
    artist: str
    primary_artist_id: SpotifyId
    duration_ms: int
    explicit: bool
    year: int | None = None


DraftId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{32}$")]


class Preview(BaseModel):
    draft_id: DraftId | None
    tracks: list[Track]


class SaveRequest(BaseModel):
    draft_id: DraftId
    track_ids: list[SpotifyId] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def validate_ids(self) -> Self:
        if len(set(self.track_ids)) != len(self.track_ids):
            raise ValueError("Playlist tracks must be unique.")
        return self


class Profile(BaseModel):
    id: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    display_name: str | None = None


class Saved(BaseModel):
    id: SpotifyId


def release_year(value: str) -> int | None:
    year = value.split("-", 1)[0]
    return int(year) if len(year) == 4 and year.isascii() and year.isdecimal() else None
