"""Catalog dates from the public JustWatch Apple TV release timeline."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from typing import Any, Literal

from .http_client import JsonHttpClient

JUSTWATCH_BASE_URL = "https://apis.justwatch.com"
type MediaKind = Literal["movie", "tv"]

# atp is the subscription. The Apple TV Store catalog uses a different package.
_FILTER = 'filter: {packages: ["atp"], monetizationTypes: [FLATRATE], objectTypes: [$type]}'
_OFFER_FIELDS = """
    offers(country: $country, platform: WEB, filter: {packages: ["atp"], monetizationTypes: [FLATRATE]}) {
        monetizationType
    }
"""
_CONTENT_FIELDS = "content(country: $country, language: pt) { externalIds { tmdbId } }"
_TITLES = f"""
    pageInfo {{ endCursor hasNextPage }}
    edges {{ node {{
        ... on Movie {{ {_CONTENT_FIELDS} {_OFFER_FIELDS} }}
        ... on Season {{ show {{ {_CONTENT_FIELDS} }} {_OFFER_FIELDS} }}
    }} }}
"""
_BUCKETS_QUERY = f"""
    query AppleReleases($country: Country!, $type: ObjectType!, $after: String!) {{
        newTitleBuckets(country: $country, first: 16, bucketSize: 20, after: $after,
                        groupBy: DATE_PACKAGE, pageType: NEW, {_FILTER}) {{
            pageInfo {{ endCursor hasNextPage }}
            edges {{ key {{ ... on DatePackageAggregationKey {{ date }} }} node {{ {_TITLES} }} }}
        }}
    }}
"""
_TITLES_QUERY = f"""
    query AppleReleasesOnDate($country: Country!, $type: ObjectType!, $date: Date!, $after: String!) {{
        newTitles(country: $country, date: $date, first: 20, after: $after, pageType: NEW, {_FILTER}) {{ {_TITLES} }}
    }}
"""


class JustWatchAppleReleases:
    def __init__(self, http: JsonHttpClient) -> None:
        self._http = http
        self._cache: dict[tuple[MediaKind, str, dt.date], dict[int, dt.date]] = {}

    def recent(self, kind: MediaKind, region: str, start: dt.date, end: dt.date) -> dict[int, dt.date]:
        key = (kind, region, end)
        if key not in self._cache:
            self._cache[key] = self._timeline(kind, region, end)
        return {tmdb_id: date for tmdb_id, date in self._cache[key].items() if date >= start}

    def _timeline(self, kind: MediaKind, region: str, end: dt.date) -> dict[int, dt.date]:
        variables = {"country": region, "type": "MOVIE" if kind == "movie" else "SHOW_SEASON"}
        dates: dict[int, dt.date] = {}
        for bucket in self._edges("newTitleBuckets", _BUCKETS_QUERY, variables):
            date = dt.date.fromisoformat(bucket["key"]["date"])
            if date > end:
                continue
            for edge in self._edges(
                "newTitles", _TITLES_QUERY, {**variables, "date": date.isoformat()}, bucket["node"]
            ):
                node = edge["node"]
                if not node["offers"]:
                    continue
                title = node if kind == "movie" else node["show"]
                tmdb_id = (title["content"]["externalIds"] or {}).get("tmdbId")
                if tmdb_id:
                    key = int(tmdb_id)
                    dates[key] = max(date, dates.get(key, date))
        return dates

    def _edges(
        self, field: str, query: str, variables: dict[str, str], page: dict[str, Any] | None = None
    ) -> Iterator[dict[str, Any]]:
        cursor = ""
        while True:
            if page is None:
                response = self._http.post("/graphql", {"query": query, "variables": {**variables, "after": cursor}})
                data = response.get("data") if isinstance(response, dict) else None
                if not data or response.get("errors"):
                    raise RuntimeError("The JustWatch Apple TV timeline returned no usable data")
                page = data[field]
            yield from page["edges"]
            info = page["pageInfo"]
            if not info["hasNextPage"]:
                return
            next_cursor = info["endCursor"]
            if not next_cursor or next_cursor == cursor:
                raise RuntimeError("The JustWatch Apple TV timeline returned an invalid cursor")
            cursor, page = next_cursor, None
