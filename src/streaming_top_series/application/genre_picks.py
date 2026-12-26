"""Horror and science fiction picks added to the recommendations list, partly renewed every week.

The owner's two genre lists play both roles: their titles seed the search (a movie related to
many of them ranks first) and are never suggested back. The picks are stored between runs because
the daily job reconciles the whole list and would otherwise evict them the next morning.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Collection
from typing import Any

from ..domain import Movie
from ..observability import Logger, null_logger
from .ports import ListRepository, RatingsProvider, RecommendationCatalog, SiteStore
from .ratings import FIRST_YEAR, recommendable

SOURCE_LISTS = ("horror", "science-fiction")
GENRES = frozenset({27, 878})  # TMDB: horror, science fiction
MAX_PICKS = 50
MAX_SWAPS = 25  # titles a renewal may replace; the rest stay for another round
REFRESH_DAYS = 7
MIN_SCORE = 5.5  # IMDb only
MIN_VOTES = 100  # a handful of votes puts obscure titles at the top
MIN_RUNTIME = 50  # exclusive, in minutes: no shorts
POOL_SIZE = 1000  # bounds the detail requests; two lists of ~350 titles yield ~750 candidates
STATE = "genre-picks.json"


def _is_superhero(movie: Movie) -> bool:
    # Neither signal is complete: Sony's Spider-Man lacks the studio, Black Widow lacks the keyword.
    studios = movie.details.studios if movie.details else ()
    return any("superhero" in keyword for keyword in movie.keywords) or any(
        studio == "DC" or studio.startswith(("DC ", "Marvel")) for studio in studios
    )


def _is_pick(movie: Movie) -> bool:
    runtime = movie.details.runtime if movie.details else None
    good = (movie.imdb_rating or 0) >= MIN_SCORE and movie.imdb_votes >= MIN_VOTES and (runtime or 0) > MIN_RUNTIME
    return good and not _is_superhero(movie)


class GenrePicks:
    def __init__(
        self,
        lists: ListRepository,
        catalog: RecommendationCatalog,
        ratings: RatingsProvider,
        store: SiteStore | None,
        *,
        today: Callable[[], dt.date],
        log: Logger = null_logger,
    ) -> None:
        self._lists = lists
        self._catalog = catalog
        self._ratings = ratings
        self._store = store
        self._today = today
        self._log = log

    def current(self, watched: Collection[int], already_listed: Collection[int], *, dry_run: bool) -> list[int]:
        """Today's picks. Watched titles and titles added to the source lists leave immediately."""
        today = self._today()
        state = (self._store.load(STATE) if self._store else None) or {}
        source = self._source_titles()
        blocked = source | set(watched)
        stored = [i for i in state.get("selected", []) if i not in blocked]
        if state and (today - dt.date.fromisoformat(state["refreshed"])).days < REFRESH_DAYS:
            return stored

        suggested: dict[str, str] = state.get("suggested", {})
        kept = [i for i in stored if i not in already_listed]
        ranked = self._ranked(sorted(source), blocked | set(already_listed) | set(kept), suggested)
        # Fill the slots left by watched titles, then swap out the ones listed the longest.
        new = ranked[: max(MAX_SWAPS, MAX_PICKS - len(kept))]
        if not new:
            # Keep the previous round and try again tomorrow.
            self._log("genre_picks_empty", level="WARNING", kept=len(stored))
            return stored
        picks = new + kept[: MAX_PICKS - len(new)]  # newest first, so the oldest are cut
        if self._store and not dry_run:
            document: dict[str, Any] = {
                "refreshed": today.isoformat(),
                "selected": picks,
                "suggested": suggested | {str(i): today.isoformat() for i in new},
            }
            self._store.publish(STATE, document)
        self._log("genre_picks_refreshed", seeds=len(source), candidates=len(ranked), selected=len(picks), new=len(new))
        return picks

    def _source_titles(self) -> set[int]:
        titles: set[int] = set()
        for name in SOURCE_LISTS:
            ref = self._lists.ensure_list(name, dry_run=True)  # dry_run: look it up, never create it
            items = self._lists.current_items(ref) if ref.id is not None else set()
            if not items:
                raise ValueError(f"MDBList list {name!r} is missing or empty")
            titles |= items
        return titles

    def _ranked(self, seeds: list[int], excluded: set[int], suggested: dict[str, str]) -> list[int]:
        related = self._catalog.related_movies(seeds, GENRES, FIRST_YEAR)
        pool = [i for i in related if i not in excluded][:POOL_SIZE]
        movies = recommendable(self._catalog.movie_details(pool), self._ratings)
        eligible = {m.tmdb_id for m in movies if _is_pick(m)}
        # Never suggested first, then the ones suggested longest ago; ties keep the relevance order.
        return sorted((i for i in pool if i in eligible), key=lambda i: suggested.get(str(i), ""))
