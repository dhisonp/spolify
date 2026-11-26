from collections import Counter
from collections.abc import AsyncIterator

from models import PreviewRequest, Track


def in_range(value: int | None, lower: int | None, upper: int | None) -> bool:
    if value is None:
        return lower is None and upper is None
    return (lower is None or lower <= value) and (upper is None or value <= upper)


async def select(candidates: AsyncIterator[Track], spec: PreviewRequest) -> list[Track]:
    tracks = []
    seen = set()
    per_artist = Counter()
    duration_min = None if spec.duration_min is None else spec.duration_min * 1000
    duration_max = None if spec.duration_max is None else spec.duration_max * 1000

    async for track in candidates:
        if track.id in seen:
            continue
        seen.add(track.id)
        if (
            track.explicit
            and not spec.allow_explicit
            or not in_range(track.year, spec.year_min, spec.year_max)
            or not in_range(track.duration_ms, duration_min, duration_max)
            or spec.artist_cap is not None
            and per_artist[track.primary_artist_id] >= spec.artist_cap
        ):
            continue
        tracks.append(track)
        per_artist[track.primary_artist_id] += 1
        if len(tracks) == spec.count:
            break
    return tracks
