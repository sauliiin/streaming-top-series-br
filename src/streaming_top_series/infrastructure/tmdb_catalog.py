"""TMDB adapters implementing the ShowCatalog and MovieCatalog ports.

1. JustWatch -> titles that joined the provider's subscription catalog inside the window,
   whatever their release date. For series, a new season counts as an arrival.
2. /tv/{id} or /movie/{id} -> IMDb id, score, genres, episodes and page details.
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import threading
from collections import Counter
from dataclasses import replace
from typing import Any, Protocol

from ..domain import Episode, Movie, MovieCriteria, Provider, SelectionCriteria, Show
from ..domain.models import CastMember, Review, TitleDetails
from .http_client import HttpError
from .justwatch_releases import JustWatchCatalog, MediaKind

TMDB_BASE_URL = "https://api.themoviedb.org/3"
DIGITAL_RELEASE_TYPE = 4


class HttpGetter(Protocol):
    def get(self, path: str, params: dict[str, Any] | None = None) -> Any: ...


def _parse_date(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def show_from_details(data: dict[str, Any]) -> Show:
    last = data.get("last_episode_to_air") or {}
    air_date = _parse_date(last.get("air_date"))
    episode = (
        Episode(int(last.get("season_number") or 0), int(last.get("episode_number") or 0), air_date)
        if air_date
        else None
    )
    ratings = (data.get("content_ratings") or {}).get("results") or []
    certification = next((r["rating"] for r in ratings if r.get("iso_3166_1") == "BR" and r.get("rating")), None)
    return Show(
        tmdb_id=int(data["id"]),
        name=data.get("name") or data.get("original_name") or "",
        original_name=data.get("original_name") or "",
        genre_ids=frozenset(int(g["id"]) for g in data.get("genres") or [] if "id" in g),
        vote_average=float(data.get("vote_average") or 0.0),
        vote_count=int(data.get("vote_count") or 0),
        last_episode=episode,
        next_episode_date=_parse_date((data.get("next_episode_to_air") or {}).get("air_date")),
        status=data.get("status") or "",
        imdb_id=(data.get("external_ids") or {}).get("imdb_id") or None,
        poster_path=data.get("poster_path") or None,
        details=_title_details(data, certification),
    )


def movie_from_details(data: dict[str, Any], region: str) -> Movie:
    regional_releases = [
        release
        for country in (data.get("release_dates") or {}).get("results") or []
        if country.get("iso_3166_1") == region
        for release in country.get("release_dates") or []
    ]
    digital_dates = [
        date
        for release in regional_releases
        if release.get("type") == DIGITAL_RELEASE_TYPE and (date := _parse_date(release.get("release_date")))
    ]
    return Movie(
        tmdb_id=int(data["id"]),
        title=data.get("title") or data.get("original_title") or "",
        genre_ids=frozenset(int(g["id"]) for g in data.get("genres") or [] if "id" in g),
        vote_average=float(data.get("vote_average") or 0.0),
        vote_count=int(data.get("vote_count") or 0),
        primary_release_date=_parse_date(data.get("release_date")),
        digital_release_date=max(digital_dates) if digital_dates else None,
        imdb_id=data.get("imdb_id") or None,
        poster_path=data.get("poster_path") or None,
        details=_title_details(
            data, next((r["certification"] for r in regional_releases if r.get("certification")), None)
        ),
        keywords=frozenset(
            k["name"].lower() for k in (data.get("keywords") or {}).get("keywords") or [] if k.get("name")
        ),
    )


def _title_details(data: dict[str, Any], certification: str | None) -> TitleDetails:
    credits = data.get("aggregate_credits") or data.get("credits") or {}
    logos = (data.get("images") or {}).get("logos") or []
    logo = next(
        (
            image["file_path"]
            for lang in ("pt", "en", None)
            for image in logos
            if image.get("iso_639_1") == lang and image.get("file_path")
        ),
        None,
    )
    reviews = []
    for row in (data.get("reviews") or {}).get("results") or []:
        author = row.get("author_details") or {}
        if content := (row.get("content") or "").strip():
            reviews.append(
                Review(row.get("author") or author.get("username") or "Anônimo", content, author.get("rating"), "TMDB")
            )
    runtimes = data.get("episode_run_time") or []
    directors = [
        person["name"]
        for person in credits.get("crew") or []
        if person.get("name")
        and (person.get("job") == "Director" or any(job.get("job") == "Director" for job in person.get("jobs") or []))
    ]
    trailers: list[dict[str, Any]] = [
        video
        for video in (data.get("videos") or {}).get("results") or []
        if video.get("site") == "YouTube" and video.get("type") in ("Trailer", "Teaser") and video.get("key")
    ]
    trailer = max(
        trailers,
        key=lambda v: (v.get("type") == "Trailer", bool(v.get("official")), v.get("iso_639_1") == "pt"),
        default={},
    )
    return TitleDetails(
        logo_path=logo,
        release_date=data.get("release_date") or data.get("first_air_date") or None,
        seasons=data.get("number_of_seasons"),
        tmdb_score=data.get("vote_average") or None,
        reviews=tuple(reviews[:10]),
        overview=data.get("overview") or "",
        backdrop_path=data.get("backdrop_path") or None,
        runtime=data.get("runtime") or (runtimes[0] if runtimes else None),
        certification=certification,
        genres=tuple(g["name"] for g in data.get("genres") or [] if g.get("name")),
        directors=tuple(dict.fromkeys(directors))[:3],
        studios=tuple(studio["name"] for studio in data.get("production_companies") or [] if studio.get("name"))[:4],
        cast=tuple(
            CastMember(
                member["name"],
                member.get("character")
                or next((r["character"] for r in member.get("roles") or [] if r.get("character")), ""),
                member.get("profile_path"),
                member.get("id"),
            )
            for member in (credits.get("cast") or [])[:24]
            if member.get("name")
        ),
        youtube_trailer=trailer.get("key"),
    )


class _TmdbBase:
    def __init__(
        self,
        http: HttpGetter,
        *,
        language: str = "pt-BR",
        workers: int = 8,
        justwatch: JustWatchCatalog | None = None,
    ) -> None:
        self._http = http
        self._language = language
        self._workers = workers
        self._justwatch = justwatch
        # Widening windows re-discover the same titles; details are fetched once per run.
        self._details_cache: dict[str, Any] = {}
        self._lock = threading.Lock()

    def _cached_get(self, path: str, append: str) -> Any:
        with self._lock:
            if path in self._details_cache:
                return self._details_cache[path]
        data = self._http.get(
            path,
            {
                "language": self._language,
                "append_to_response": f"{append},videos,images,reviews",
                "include_video_language": "pt,en,null",
                "include_image_language": "pt,en,null",
            },
        )
        # Do not retain entire image galleries or thousands of series guest stars
        # in Lambda memory while the discovery window grows.
        if data:
            images = data.get("images") or {}
            data["images"] = {"logos": images.get("logos")}
            credits = data.get("aggregate_credits") or data.get("credits")
            if credits:
                credits["cast"] = (credits.get("cast") or [])[:24]
        with self._lock:
            self._details_cache[path] = data
        return data

    def _parallel(self, fn: Any, items: list[Any]) -> list[Any]:
        with concurrent.futures.ThreadPoolExecutor(max_workers=self._workers) as pool:
            return list(pool.map(fn, items))

    def _catalog_details(
        self, provider: Provider, kind: MediaKind, region: str, start: dt.date, end: dt.date
    ) -> list[tuple[dict[str, Any], dt.date]]:
        if self._justwatch is None:
            raise RuntimeError("The JustWatch catalog is not configured")
        dates = self._justwatch.recent(provider.key, kind, region, start, end)
        details = self._parallel(self._details_if_found, list(dates))
        return [(data, date) for data, date in zip(details, dates.values(), strict=True) if data]

    def _details(self, tmdb_id: int) -> Any:
        raise NotImplementedError

    def _details_if_found(self, tmdb_id: int) -> Any:
        try:
            return self._details(tmdb_id)
        except HttpError as exc:
            if exc.status != 404:
                raise
            return None  # JustWatch and stored picks can still reference a title removed from TMDB.


class TmdbShowCatalog(_TmdbBase):
    def recent_shows(self, provider: Provider, criteria: SelectionCriteria, today: dt.date) -> list[Show]:
        start, end = criteria.window(today)
        return [
            replace(show_from_details(data), catalog_date=date)
            for data, date in self._catalog_details(provider, "tv", criteria.region, start, end)
        ]

    def _details(self, tmdb_id: int) -> Any:
        return self._cached_get(f"/tv/{tmdb_id}", "external_ids,content_ratings,aggregate_credits")


class TmdbMovieCatalog(_TmdbBase):
    def movie_neighbours(self, tmdb_id: int) -> list[int]:
        return [int(item["id"]) for item in self._neighbours(tmdb_id)]

    def related_movies(self, seeds: list[int], genres: frozenset[int], first_year: int) -> list[int]:
        def neighbours(seed: int) -> list[dict[str, Any]]:
            try:
                return self._neighbours(seed)
            except HttpError as exc:
                if exc.status != 404:
                    raise
                return []  # MDBList can still reference a title removed from TMDB.

        support = Counter(
            int(item["id"])
            for row in self._parallel(neighbours, seeds)
            for item in row
            if genres & set(item.get("genre_ids") or [])
            and (released := _parse_date(item.get("release_date")))
            and released.year >= first_year
        )
        return [tmdb_id for tmdb_id, _ in support.most_common()]

    def _neighbours(self, tmdb_id: int) -> list[dict[str, Any]]:
        # Match the app's first page from each endpoint, preferring recommendations.
        seen: set[int] = set()
        items = []
        for endpoint in ("recommendations", "similar"):
            page = self._http.get(f"/movie/{tmdb_id}/{endpoint}", {"language": self._language})
            for item in page["results"]:
                candidate = int(item["id"])
                if candidate in seen:
                    continue
                seen.add(candidate)
                if (item.get("poster_path") or "").strip() and item.get("media_type", "movie") == "movie":
                    items.append(item)
        return items

    def movie_details(self, ids: list[int]) -> list[Movie]:
        return [movie_from_details(data, "BR") for data in self._parallel(self._details_if_found, ids) if data]

    def recent_movies(self, provider: Provider, criteria: MovieCriteria, start: dt.date, end: dt.date) -> list[Movie]:
        return [
            replace(movie_from_details(data, criteria.region), catalog_date=date)
            for data, date in self._catalog_details(provider, "movie", criteria.region, start, end)
        ]

    def _details(self, tmdb_id: int) -> Any:
        return self._cached_get(f"/movie/{tmdb_id}", "release_dates,credits,keywords")
