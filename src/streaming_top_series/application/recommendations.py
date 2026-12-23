"""Build one movie list from the app's ten most recent "Porque você assistiu" rows."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from .list_sync import ListSync, ListSyncReport, ProviderSelection
from .ports import RatingsProvider, RecommendationCatalog, WatchHistory
from .ratings import with_imdb_ratings

SEED_ROWS = 10
PER_ROW = 20
MIN_ROW_SIZE = 4


def recommendation_ids(history: WatchHistory, catalog: RecommendationCatalog) -> list[int]:
    watched = history.watched_titles()
    watched_movies = {tmdb_id for kind, tmdb_id in watched if kind == "movie"}
    unique: dict[int, None] = {}
    # Shows occupy slots in the app, but their rows only contain shows.
    for kind, seed in watched[:SEED_ROWS]:
        if kind != "movie":
            continue
        row = [i for i in catalog.movie_neighbours(seed) if i not in watched_movies][:PER_ROW]
        if len(row) >= MIN_ROW_SIZE:
            unique.update(dict.fromkeys(row))
    return list(unique)


class RecommendationsSyncService(ListSync):
    job = "recommendations"

    def __init__(
        self,
        history: WatchHistory,
        catalog: RecommendationCatalog,
        ratings: RatingsProvider,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, list_name="Recomendados", **kwargs)
        self._history = history
        self._catalog = catalog
        self._ratings = ratings

    def run(self, *, dry_run: bool = False) -> ListSyncReport:
        report = ListSyncReport(self.job, self._today().isoformat(), dry_run, self.list_name)
        entry = ProviderSelection(provider=self.job)
        report.providers.append(entry)
        ids = recommendation_ids(self._history, self._catalog)
        movies = self._catalog.movie_details(ids)
        eligible = [m for m in movies if m.primary_release_date and m.primary_release_date.year >= 2016]
        rated = with_imdb_ratings(eligible, self._ratings)
        seen: set[str] = set()
        selected: list[int] = []
        for movie in sorted(rated, key=lambda m: m.imdb_rating or 0, reverse=True):
            if movie.imdb_rating is None or movie.imdb_rating <= 5 or not movie.imdb_id or movie.imdb_id in seen:
                continue
            seen.add(movie.imdb_id)
            selected.append(movie.tmdb_id)
            entry.selected.append(
                {
                    "rank": len(selected),
                    "tmdb_id": movie.tmdb_id,
                    "imdb_id": movie.imdb_id,
                    "title": movie.title,
                    "year": movie.primary_release_date.year if movie.primary_release_date else None,
                    "details": asdict(movie.details) if movie.details else None,
                    "poster_path": movie.poster_path,
                    "release_date": movie.primary_release_date.isoformat() if movie.primary_release_date else None,
                    "release_kind": "premiere",
                    "score": movie.imdb_rating,
                    "score_source": "imdb",
                    "votes": movie.imdb_votes,
                }
            )
        self._log("selection_completed", job=self.job, candidates=len(ids), selected=len(selected))
        return self._finish(report, selected, healthy=True)
