"""Composition root: the only module that knows every concrete adapter."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass

from .application import (
    ListRepository,
    MovieListSyncService,
    RatingsProvider,
    SeriesListSyncService,
    SiteFeedPublisher,
    SiteStore,
    SnapshotStore,
)
from .application.genre_picks import GenrePicks
from .application.recommendations import RecommendationsSyncService
from .infrastructure.http_client import JsonHttpClient
from .infrastructure.imdb_ratings import ImdbDatasetRatings
from .infrastructure.justwatch_releases import JUSTWATCH_BASE_URL, JustWatchAppleReleases
from .infrastructure.mdblist_repository import (
    MDBLIST_BASE_URL,
    MDBLIST_MAX_RETRIES,
    MDBLIST_TIMEOUT_SECONDS,
    MdblistListRepository,
    MdblistWatchHistory,
    MediaType,
    OfflineListRepository,
)
from .infrastructure.reviews import TRAKT_BASE_URL, TraktReviews
from .infrastructure.secrets import resolve_secrets
from .infrastructure.site_details import IMDB_SUGGESTIONS, WIKIDATA, SiteDetails
from .infrastructure.site_stores import LocalSiteStore, S3SiteStore
from .infrastructure.snapshot_stores import LocalSnapshotStore, NullSnapshotStore, S3SnapshotStore
from .infrastructure.tmdb_catalog import TMDB_BASE_URL, TmdbMovieCatalog, TmdbShowCatalog
from .observability import Logger, null_logger
from .settings import Settings, today_in_brazil

SECRET_NAMES = ["TMDB_API_KEY", "TMDB_READ_TOKEN", "MDBLIST_API_KEY", "TRAKT_CLIENT_ID"]


class ConfigurationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Services:
    series: SeriesListSyncService
    movies: MovieListSyncService
    site: SiteFeedPublisher | None = None
    recommendations: RecommendationsSyncService | None = None


def build_services(
    settings: Settings,
    env: Mapping[str, str],
    *,
    dry_run: bool,
    log: Logger = null_logger,
) -> Services:
    credentials = resolve_secrets(env, SECRET_NAMES)

    def observe(event: str, method: str, path: str, details: dict[str, object]) -> None:
        log(event, level="WARNING", method=method, path=path, **details)

    if credentials.get("TMDB_READ_TOKEN"):
        tmdb_http = JsonHttpClient(
            TMDB_BASE_URL, headers={"Authorization": f"Bearer {credentials['TMDB_READ_TOKEN']}"}, observer=observe
        )
    elif credentials.get("TMDB_API_KEY"):
        tmdb_http = JsonHttpClient(
            TMDB_BASE_URL, default_params={"api_key": credentials["TMDB_API_KEY"]}, observer=observe
        )
    else:
        raise ConfigurationError("Set TMDB_API_KEY or TMDB_READ_TOKEN (or the *_PARAM variant pointing to SSM).")

    mdblist_http: JsonHttpClient | None = None
    if credentials.get("MDBLIST_API_KEY"):
        mdblist_http = JsonHttpClient(
            MDBLIST_BASE_URL,
            default_params={"apikey": credentials["MDBLIST_API_KEY"]},
            timeout=MDBLIST_TIMEOUT_SECONDS,
            max_retries=MDBLIST_MAX_RETRIES,
            observer=observe,
        )
    user_lists_cache: dict[str, object] = {}

    def list_repository(media_type: MediaType) -> ListRepository:
        if mdblist_http:
            return MdblistListRepository(mdblist_http, media_type, user_lists_cache=user_lists_cache)
        if dry_run:
            log("mdblist_offline", level="WARNING", reason="MDBLIST_API_KEY not set; dry-run against empty lists")
            return OfflineListRepository()
        raise ConfigurationError("Set MDBLIST_API_KEY (or MDBLIST_API_KEY_PARAM) to run a real sync.")

    snapshots: SnapshotStore
    if settings.snapshot_bucket:
        snapshots = S3SnapshotStore(settings.snapshot_bucket)
    elif settings.snapshot_dir:
        snapshots = LocalSnapshotStore(settings.snapshot_dir)
    else:
        snapshots = NullSnapshotStore()

    ratings: RatingsProvider | None = ImdbDatasetRatings(settings.imdb_cache_dir) if settings.imdb_ratings else None

    site_store: SiteStore | None = None
    if settings.site_bucket:
        site_store = S3SiteStore(settings.site_bucket)
    elif settings.site_dir:
        site_store = LocalSiteStore(settings.site_dir)
    site = None
    if site_store:
        wiki = JsonHttpClient(
            WIKIDATA,
            timeout=6,
            max_retries=0,
            headers={"User-Agent": "Streammy/1.0 (https://sauliiin.github.io/streaming-top-series-br/)"},
        )
        trakt = None
        if client_id := credentials.get("TRAKT_CLIENT_ID", "").strip():
            trakt = TraktReviews(
                JsonHttpClient(
                    TRAKT_BASE_URL,
                    headers={
                        "Content-Type": "application/json",
                        "trakt-api-version": "2",
                        "trakt-api-key": client_id,
                        "User-Agent": "Streammy/1.0 (https://sauliiin.github.io/streaming-top-series-br/)",
                    },
                    timeout=4,
                    max_retries=0,
                    observer=observe,
                ),
                log,
            )
        details = SiteDetails(
            JsonHttpClient(IMDB_SUGGESTIONS, timeout=4, max_retries=0), mdblist_http, log, wikidata=wiki, trakt=trakt
        )
        site = SiteFeedPublisher(site_store, now=lambda: dt.datetime.now(dt.UTC), log=log, enrich=details.enrich)

    common = {"today": today_in_brazil, "safety_min_selected": settings.safety_min_selected, "log": log}
    apple_releases = JustWatchAppleReleases(JsonHttpClient(JUSTWATCH_BASE_URL, observer=observe))
    movies = TmdbMovieCatalog(tmdb_http, apple_releases=apple_releases, workers=16)
    recommendations = None
    if mdblist_http and ratings:
        movie_lists = list_repository("movies")
        recommendations = RecommendationsSyncService(
            MdblistWatchHistory(mdblist_http),
            movies,
            ratings,
            movie_lists,
            snapshots,
            genre_picks=GenrePicks(movie_lists, movies, ratings, site_store, today=today_in_brazil, log=log),
            **common,
        )
    return Services(
        series=SeriesListSyncService(
            TmdbShowCatalog(tmdb_http, apple_releases=apple_releases),
            list_repository("shows"),
            snapshots,
            criteria=settings.criteria,
            ratings=ratings,
            list_name=settings.series_list_name,
            **common,
        ),
        movies=MovieListSyncService(
            movies,
            list_repository("movies"),
            snapshots,
            criteria=settings.movie_criteria,
            ratings=ratings,
            list_name=settings.movie_list_name,
            **common,
        ),
        site=site,
        recommendations=recommendations,
    )
