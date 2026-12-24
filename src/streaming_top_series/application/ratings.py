"""Enrich catalog titles with IMDb ratings (the domain decides how to use them)."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence

from ..domain import Movie, Rating, Show
from .ports import RatingsProvider

FIRST_YEAR = 2016


def with_imdb_ratings[TitleT: (Show, Movie)](titles: Sequence[TitleT], ratings: RatingsProvider | None) -> list[TitleT]:
    """Without an IMDb rating a title counts as unrated: TMDB scores often rest on one or two votes."""
    if ratings is None:
        return list(titles)
    found = ratings.lookup(t.imdb_id for t in titles if t.imdb_id)
    enriched: list[TitleT] = []
    for title in titles:
        hit = found.get(title.imdb_id) if title.imdb_id else None
        if hit:
            enriched.append(dataclasses.replace(title, imdb_rating=hit[0], imdb_votes=hit[1]))
        else:
            enriched.append(dataclasses.replace(title, vote_average=0.0, vote_count=0))
    return enriched


def recommendable(movies: Sequence[Movie], ratings: RatingsProvider) -> list[Movie]:
    """Movies from FIRST_YEAR on, rated above 5 on IMDb, best first and without duplicate IMDb ids."""
    recent = [m for m in movies if m.primary_release_date and m.primary_release_date.year >= FIRST_YEAR]
    unique: dict[str, Movie] = {}
    for movie in sorted(with_imdb_ratings(recent, ratings), key=lambda m: m.imdb_rating or 0, reverse=True):
        if movie.imdb_id and movie.imdb_rating is not None and movie.imdb_rating > 5:
            unique.setdefault(movie.imdb_id, movie)
    return list(unique.values())


def rating_fields(rating: Rating | None) -> dict[str, object]:
    if rating is None:
        return {"score": None, "votes": 0, "score_source": None}
    return {"score": rating.value, "votes": rating.votes, "score_source": rating.source}
