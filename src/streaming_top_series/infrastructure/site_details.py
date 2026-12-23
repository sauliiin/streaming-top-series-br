"""Look up public trailer links, ratings and reviews only for the selected titles."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from itertools import batched
from typing import Any

from ..observability import Logger, null_logger
from .http_client import HttpError, JsonHttpClient
from .mdblist_repository import tmdb_id_of
from .reviews import TraktReviews, merge_reviews

WIKIDATA = "https://query.wikidata.org"
IMDB_SUGGESTIONS = "https://v3.sg.media-imdb.com"


def _trailer_id(response: dict[str, Any], imdb_id: str) -> str | None:
    # An IMDb title ID (or even a nonempty video gallery) does not imply a trailer.
    for entry in response.get("d") or []:
        if entry.get("id") != imdb_id:
            continue
        for video in entry.get("v") or []:
            label = video.get("l") or ""
            if re.search(r"\btrailer\b", label, re.I) and re.fullmatch(r"vi\d+", video.get("id") or ""):
                return str(video["id"])
    return None


class SiteDetails:
    def __init__(
        self,
        imdb: JsonHttpClient,
        mdblist: JsonHttpClient | None,
        log: Logger = null_logger,
        *,
        wikidata: JsonHttpClient | None = None,
        trakt: TraktReviews | None = None,
    ) -> None:
        self._imdb = imdb
        self._mdblist = mdblist
        self._log = log
        self._wikidata = wikidata
        self._trakt = trakt
        self._trailers: dict[str, str | None] = {}

    def _lookup(self, imdb_id: str) -> str | None:
        try:
            result = self._imdb.get(f"/suggestion/t/{imdb_id}.json", {"includeVideos": 1})
            return _trailer_id(result or {}, imdb_id)
        except (HttpError, OSError, AttributeError, TypeError):
            self._log("trailer_lookup_failed", level="WARNING", imdb_id=imdb_id)
            return None

    def _media(self, kind: str, ids: list[int]) -> dict[int, dict[str, Any]]:
        result: dict[int, dict[str, Any]] = {}
        if self._mdblist:
            for group in batched(ids, 200):
                try:
                    rows = self._mdblist.post(
                        f"/tmdb/{kind}",
                        {
                            "ids": list(group),
                            "region": "BR",
                            "append_to_response": ["review"],
                        },
                    )
                    for row in rows or []:
                        if isinstance(row, dict) and (tmdb_id := tmdb_id_of(row)):
                            result[tmdb_id] = row
                except (HttpError, OSError, TypeError) as exc:
                    self._log("reviews_lookup_failed", level="WARNING", error=type(exc).__name__)
        return result

    def _wikipedia(self, items: list[dict[str, Any]]) -> None:
        if self._wikidata is None:
            return
        cast = [person for item in items for person in (item.get("details") or {}).get("cast") or []]
        ids = sorted({p["tmdb_id"] for p in cast if isinstance(p.get("tmdb_id"), int)})
        articles: dict[str, str] = {}
        # P4985 is the TMDB person ID. Never infer an article from an ambiguous name.
        for group in batched(ids, 100):
            values = " ".join(f'"{person_id}"' for person_id in group)
            query = f"""SELECT ?id ?article WHERE {{
                VALUES ?id {{ {values} }}
                ?person wdt:P4985 ?id .
                VALUES ?site {{ <https://pt.wikipedia.org/> <https://en.wikipedia.org/> }}
                ?article schema:about ?person; schema:isPartOf ?site .
            }}"""
            try:
                data = self._wikidata.get("/sparql", {"query": query, "format": "json"})
                for row in data["results"]["bindings"]:
                    person_id, url = row["id"]["value"], row["article"]["value"]
                    if url.startswith("https://pt.wikipedia.org/wiki/"):
                        articles[person_id] = url
                    elif url.startswith("https://en.wikipedia.org/wiki/"):
                        articles.setdefault(person_id, url)
            except (HttpError, OSError, KeyError, TypeError):
                self._log("wikipedia_lookup_failed", level="WARNING")
                break  # Leave the name search available, including when rate limited.
        for member in cast:
            if url := articles.get(str(member.get("tmdb_id"))):
                member["wikipedia"] = url

    def enrich(self, kind: str, items: list[dict[str, Any]]) -> None:
        self._wikipedia(items)
        ids = list(dict.fromkeys(item["tmdb_id"] for item in items))
        media = self._media(kind, ids)
        imdb_ids = {
            item["tmdb_id"]: match[1]
            for item in items
            if (match := re.fullmatch(r"https://www\.imdb\.com/title/(tt\d+)/", item["links"]["imdb"] or ""))
        }
        comment_ids = dict(imdb_ids)
        for tmdb_id in ids:
            info = media.get(tmdb_id, {})
            # The two catalogs use different integer IDs.
            native_id = (info.get("ids") or {}).get("trakt")
            if isinstance(native_id, (int, str)) and str(native_id).isdigit():
                comment_ids.setdefault(tmdb_id, str(native_id))
        direct = self._trakt.lookup(kind, comment_ids.values()) if self._trakt else {}
        self._log(
            "trakt_comments", kind=kind, titles=len(direct), with_reviews=sum(bool(v.reviews) for v in direct.values())
        )
        missing = sorted(set(imdb_ids.values()) - self._trailers.keys())
        with ThreadPoolExecutor(max_workers=6) as pool:
            self._trailers.update(zip(missing, pool.map(self._lookup, missing), strict=True))
        for item in items:
            tmdb_id = item["tmdb_id"]
            info = media.get(tmdb_id, {})
            details = item.get("details") or {}
            details["imdb_trailer"] = self._trailers.get(imdb_ids.get(tmdb_id, ""))
            details["ratings"] = {
                r["source"]: r["value"]
                for r in info.get("ratings") or []
                if r.get("source") and isinstance(r.get("value"), (int, float))
            }
            details["reviews"] = merge_reviews(
                direct.get(comment_ids.get(tmdb_id, "")), details.get("reviews") or [], info.get("reviews") or []
            )
            item["details"] = details
