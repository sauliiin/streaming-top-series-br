"""TMDB adapters implementing the ShowCatalog and MovieCatalog ports.

Series:
  1. /discover/tv  -> provider's flat-rate series in the region with at least one
     episode aired inside the window, excluding blocked genres, by popularity.
  2. /tv/{id}?append_to_response=external_ids -> episodes, score, genres, IMDb id.
Movies (TMDB availability is approximated by release dates):
  1. /discover/movie with a regional DIGITAL release (type 4) inside the window, plus
     /discover/movie with the primary release inside the window (streaming originals).
  2. /movie/{id}?append_to_response=release_dates -> IMDb id, regional digital date.

Apple TV uses the JustWatch release timeline and TMDB title details for both media types.
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import threading
from collections import Counter
from dataclasses import replace
from typing import Any, Protocol

from ..domain import Episode, Movie, MovieCriteria, Provider, SelectionCriteria, Show, matches_excluded_term
from ..domain.models import CastMember, Review, TitleDetails
from .http_client import HttpError
from .justwatch_releases import JustWatchAppleReleases, MediaKind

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
        max_pages: int = 10,
        workers: int = 8,
        apple_releases: JustWatchAppleReleases | None = None,
    ) -> None:
        self._http = http
        self._language = language
        self._max_pages = max_pages
        self._workers = workers
        self._apple_releases = apple_releases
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

    def _discover(self, kind: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        page, total_pages = 1, 1
        while page <= min(total_pages, self._max_pages):
            data = self._http.get(f"/discover/{kind}", {**params, "page": page}) or {}
            total_pages = int(data.get("total_pages") or 1)
            results.extend(data.get("results") or [])
            page += 1
        return results

    def _parallel(self, fn: Any, items: list[Any]) -> list[Any]:
        with concurrent.futures.ThreadPoolExecutor(max_workers=self._workers) as pool:
            return list(pool.map(fn, items))

    def _apple_details(
        self, kind: MediaKind, region: str, start: dt.date, end: dt.date
    ) -> list[tuple[dict[str, Any], dt.date]]:
        if self._apple_releases is None:
            raise RuntimeError("The Apple TV release timeline is not configured")
        dates = self._apple_releases.recent(kind, region, start, end)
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
    def discover(self, provider: Provider, criteria: SelectionCriteria, today: dt.date) -> list[dict[str, Any]]:
        start, end = criteria.window(today)
        params: dict[str, Any] = {
            "watch_region": criteria.region,
            "with_watch_providers": provider.tmdb_id,
            "with_watch_monetization_types": "flatrate",
            "air_date.gte": start.isoformat(),
            "air_date.lte": end.isoformat(),
            "sort_by": "popularity.desc",
            "language": self._language,
        }
        if criteria.excluded_genres:
            params["without_genres"] = "|".join(str(g) for g in sorted(criteria.excluded_genres))
        return self._discover("tv", params)

    def recent_shows(self, provider: Provider, criteria: SelectionCriteria, today: dt.date) -> list[Show]:
        if provider.key == "apple":
            start, end = criteria.window(today)
            return [
                replace(show_from_details(data), catalog_date=date)
                for data, date in self._apple_details("tv", criteria.region, start, end)
            ]
        candidates = [
            raw
            for raw in self.discover(provider, criteria, today)
            # Drop early what the domain would reject anyway: fewer /tv/{id} calls.
            if not matches_excluded_term(raw.get("name") or "", raw.get("original_name") or "", criteria.excluded_terms)
        ]
        ids = list(dict.fromkeys(int(raw["id"]) for raw in candidates))
        details = self._parallel(self._details, ids)
        return [show_from_details(d) for d in details if d]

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
        if provider.key == "apple":
            return [
                replace(movie_from_details(data, criteria.region), catalog_date=date)
                for data, date in self._apple_details("movie", criteria.region, start, end)
            ]
        base: dict[str, Any] = {
            "watch_region": criteria.region,
            "with_watch_providers": provider.tmdb_id,
            "with_watch_monetization_types": "flatrate",
            "sort_by": "primary_release_date.desc",
            "language": self._language,
        }
        if criteria.excluded_genres:
            base["without_genres"] = "|".join(str(g) for g in sorted(criteria.excluded_genres))
        digital = self._discover(
            "movie",
            {
                **base,
                "region": criteria.region,
                "with_release_type": DIGITAL_RELEASE_TYPE,
                "release_date.gte": start.isoformat(),
                "release_date.lte": end.isoformat(),
            },
        )
        premieres = self._discover(
            "movie",
            {**base, "primary_release_date.gte": start.isoformat(), "primary_release_date.lte": end.isoformat()},
        )
        ids = list(
            dict.fromkeys(
                int(raw["id"])
                for raw in digital + premieres
                if not set(raw.get("genre_ids") or []) & criteria.excluded_genres
            )
        )
        details = self._parallel(self._details, ids)
        return [movie_from_details(d, criteria.region) for d in details if d]

    def _details(self, tmdb_id: int) -> Any:
        return self._cached_get(f"/movie/{tmdb_id}", "release_dates,credits")
