"""Build one movie list from the app's ten most recent "Porque você assistiu" rows plus the genre picks."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from .genre_picks import GenrePicks
from .list_sync import ListSync, ListSyncReport, ProviderSelection
from .ports import RatingsProvider, RecommendationCatalog, WatchHistory
from .ratings import recommendable

SEED_ROWS = 10
PER_ROW = 20
MIN_ROW_SIZE = 4


def recommendation_ids(watched: list[tuple[str, int]], catalog: RecommendationCatalog) -> list[int]:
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
    shuffle = True

    def __init__(
        self,
        history: WatchHistory,
        catalog: RecommendationCatalog,
        ratings: RatingsProvider,
        *args: Any,
        genre_picks: GenrePicks | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, list_name="Recomendados", **kwargs)
        self._history = history
        self._catalog = catalog
        self._ratings = ratings
        self._genre_picks = genre_picks

    def run(self, *, dry_run: bool = False) -> ListSyncReport:
        report = ListSyncReport(self.job, self._today().isoformat(), dry_run, self.list_name)
        entry = ProviderSelection(provider=self.job)
        report.providers.append(entry)
        watched = self._history.watched_titles()
        ids = recommendation_ids(watched, self._catalog)
        if self._genre_picks:
            watched_movies = {tmdb_id for kind, tmdb_id in watched if kind == "movie"}
            ids = list(dict.fromkeys(ids + self._genre_picks.current(watched_movies, ids, dry_run=dry_run)))
        movies = self._catalog.movie_details(ids)
        selected: list[int] = []
        for movie in recommendable(movies, self._ratings):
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
        report = self._finish(report, selected, healthy=True)
        # The website shows the same daily shuffle as MDBList; the snapshot keeps the ranking.
        position = {tmdb_id: index for index, tmdb_id in enumerate(report.order)}
        entry.selected.sort(key=lambda row: position.get(row["tmdb_id"], len(position)))
        return report
