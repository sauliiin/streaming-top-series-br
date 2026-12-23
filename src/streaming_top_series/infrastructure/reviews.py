"""Public title reviews from Trakt and TMDB, with MDBList as a per-source fallback."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from http.client import HTTPException
from typing import Any

from ..domain.models import Review
from ..observability import Logger, null_logger
from .http_client import HttpError, JsonHttpClient

TRAKT_BASE_URL = "https://api.trakt.tv"
COMMENT_LIMIT = 40
MIN_WORDS = 15
MAX_TRAKT_REVIEWS = 10
MAX_REVIEWS = 12
_SPOILER = re.compile(r"\[/?spoiler\b[^\]]*\]|>!|!<|</?spoiler\b[^>]*>", re.IGNORECASE)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _fingerprint(content: str) -> str:
    return " ".join(_SPOILER.sub("", content).casefold().split())


@dataclass(frozen=True)
class TraktResult:
    reviews: tuple[Review, ...] = ()
    spoilers: frozenset[str] = frozenset()


def _rating(value: Any) -> float | None:
    return value if type(value) in (int, float) and 0 <= value <= 10 else None


def _comments(rows: Any) -> TraktResult:
    reviews = []
    spoilers = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not (content := _text(row.get("comment"))):
            continue
        if row.get("spoiler") or _SPOILER.search(content):
            # A mirror can omit the flag or inline tags. Keep the text out of the feed either way.
            spoilers.add(_fingerprint(content))
            continue
        if len(content.split()) < MIN_WORDS:
            continue
        user = row["user"] if isinstance(row.get("user"), dict) else {}
        author = _text(user.get("name")) or _text(user.get("username")) or "Anônimo"
        reviews.append(Review(author, content, _rating(row.get("user_rating")), "Trakt"))
    return TraktResult(tuple(reviews), frozenset(spoilers))


def merge_reviews(
    direct: TraktResult | None, local: Iterable[dict[str, Any]], extra: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Prefer each original source over its MDBList mirror; retain only public review fields."""
    reviews: list[dict[str, Any]] = []
    seen = set(direct.spoilers) if direct else set()

    def add(review: Review, via: str) -> None:
        fingerprint = _fingerprint(review.content)
        if fingerprint not in seen:
            seen.add(fingerprint)
            reviews.append({**asdict(review), "via": via})

    def add_rows(rows: Iterable[dict[str, Any]], provider: str, via: str, limit: int) -> None:
        for row in rows:
            if not isinstance(row, dict) or not (content := _text(row.get("content"))):
                continue
            if row.get("spoiler") or _SPOILER.search(content) or len(content.split()) < MIN_WORDS:
                continue
            add(Review(_text(row.get("author")) or "Anônimo", content, _rating(row.get("rating")), provider), via)
            if len(reviews) >= limit:
                return

    def mirrored(provider_id: str) -> Iterable[dict[str, Any]]:
        return (r for r in extra if isinstance(r, dict) and str(r.get("provider_id")) == provider_id)

    for review in direct.reviews if direct else ():
        add(review, "Trakt")
        if len(reviews) >= MAX_TRAKT_REVIEWS:
            break
    if not reviews:
        add_rows(mirrored("1"), "Trakt", "MDBList", MAX_TRAKT_REVIEWS)
    trakt_count = len(reviews)
    add_rows(local, "TMDB", "TMDB", MAX_REVIEWS)
    if len(reviews) == trakt_count:
        add_rows(mirrored("2"), "TMDB", "MDBList", MAX_REVIEWS)
    return reviews


class TraktReviews:
    def __init__(self, http: JsonHttpClient, log: Logger = null_logger) -> None:
        self._http = http
        self._log = log
        self._cache: dict[tuple[str, str], TraktResult] = {}
        self._paused = threading.Event()

    def _lookup(self, key: tuple[str, str]) -> TraktResult:
        kind, title_id = key
        if self._paused.is_set():
            return TraktResult()
        path = f"/{kind}s/{title_id}/comments/likes"
        try:
            return _comments(self._http.get(path, {"limit": COMMENT_LIMIT, "page": 1}))
        except (HttpError, OSError, HTTPException, UnicodeError) as exc:
            status = exc.status if isinstance(exc, HttpError) else None
            if status in (401, 403, 429):
                # Do not keep querying with denied credentials or an exhausted quota.
                self._paused.set()
            self._log("trakt_comments_failed", level="WARNING", path=path, status=status)
            return TraktResult()

    def lookup(self, kind: str, ids: Iterable[str]) -> dict[str, TraktResult]:
        # Only native Trakt IDs or IMDb IDs are accepted here, never bare TMDB IDs.
        keys = sorted({(kind, value) for value in ids if re.fullmatch(r"(?:tt)?[0-9]+", value)})
        missing = [key for key in keys if key not in self._cache]
        with ThreadPoolExecutor(max_workers=4) as pool:
            self._cache.update(zip(missing, pool.map(self._lookup, missing), strict=True))
        return {title_id: self._cache[(kind, title_id)] for _, title_id in keys}
