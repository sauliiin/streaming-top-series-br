"""Dates on which titles joined a subscription catalog, read from JustWatch.

JustWatch rate limits bursts (HTTP 429), so each catalog uses the cheapest source that covers it:
  - newTitleBuckets: arrivals grouped by day, newest first. A month takes about four requests, but
    the timeline ends after about three months. Enough for services that add titles every day.
  - popularTitles: the whole catalog with its offer dates, 80 titles per request. For Apple TV,
    which is small and needs arrivals from up to two years ago, and for HBO Max series: on days
    when hundreds of seasons arrive together, the timeline leaves some shows out.
A new season counts as an arrival of its show.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from typing import Any, Literal

from .http_client import JsonHttpClient

JUSTWATCH_BASE_URL = "https://apis.justwatch.com"
type MediaKind = Literal["movie", "tv"]

# Provider key => JustWatch package. Apple TV is the subscription (atp), not the rental store.
PACKAGES = {"netflix": "nfx", "hbo": "mxx", "prime": "prv", "apple": "atp"}
FULL_CATALOG: frozenset[tuple[str, MediaKind]] = frozenset({("apple", "movie"), ("apple", "tv"), ("hbo", "tv")})
MAX_CATALOG = 1900  # popularTitles silently stops at about 1,920 titles

_FILTER = "filter: {packages: $packages, monetizationTypes: [FLATRATE], objectTypes: [$type]}"
_VARIABLES = "$country: Country!, $packages: [String!]!, $type: ObjectType!, $after: String!"
_CONTENT = "content(country: $country, language: pt) { externalIds { tmdbId } }"
_OFFERS = """
    offers(country: $country, platform: WEB, filter: {packages: $packages, monetizationTypes: [FLATRATE]}) {
        dateCreated
    }
"""
_CATALOG_QUERY = f"""
    query Catalog({_VARIABLES}) {{
        popularTitles(country: $country, first: 80, after: $after, {_FILTER}) {{
            pageInfo {{ endCursor hasNextPage }}
            edges {{ node {{
                ... on Movie {{ {_CONTENT} {_OFFERS} }}
                ... on Show {{ {_CONTENT} {_OFFERS} }}
            }} }}
        }}
    }}
"""
_ARRIVALS = f"""
    pageInfo {{ endCursor hasNextPage }}
    edges {{ node {{
        ... on Movie {{ {_CONTENT} }}
        ... on Season {{ show {{ {_CONTENT} }} }}
    }} }}
"""
# Larger pages exceed the complexity JustWatch accepts per query.
_TIMELINE_QUERY = f"""
    query Timeline({_VARIABLES}) {{
        newTitleBuckets(country: $country, first: 8, bucketSize: 100, after: $after,
                        groupBy: DATE_PACKAGE, pageType: NEW, {_FILTER}) {{
            pageInfo {{ endCursor hasNextPage }}
            edges {{ key {{ ... on DatePackageAggregationKey {{ date }} }} node {{ {_ARRIVALS} }} }}
        }}
    }}
"""
_DAY_QUERY = f"""
    query Day({_VARIABLES}, $date: Date!) {{
        newTitles(country: $country, date: $date, first: 100, after: $after, pageType: NEW, {_FILTER}) {{ {_ARRIVALS} }}
    }}
"""


class JustWatchCatalog:
    def __init__(self, http: JsonHttpClient) -> None:
        self._http = http
        # Dates known per catalog, and how far back they reach.
        self._cache: dict[tuple[str, MediaKind, str, dt.date], tuple[dt.date, dict[int, dt.date]]] = {}

    def recent(self, provider: str, kind: MediaKind, region: str, start: dt.date, end: dt.date) -> dict[int, dt.date]:
        """TMDB ids of the titles that joined the provider's catalog inside the window, with the date."""
        key = (provider, kind, region, end)
        if key not in self._cache or start < self._cache[key][0]:
            variables = {"country": region, "packages": [PACKAGES[provider]]}
            if (provider, kind) in FULL_CATALOG:
                self._cache[key] = (dt.date.min, self._catalog(variables, kind, end))
            else:
                self._cache[key] = (start, self._timeline(variables, kind, start, end))
        return {tmdb_id: date for tmdb_id, date in self._cache[key][1].items() if date >= start}

    def _catalog(self, variables: dict[str, Any], kind: MediaKind, end: dt.date) -> dict[int, dt.date]:
        variables = {**variables, "type": "MOVIE" if kind == "movie" else "SHOW"}
        dates: dict[int, dt.date] = {}
        for count, edge in enumerate(self._edges("popularTitles", _CATALOG_QUERY, variables), 1):
            if count > MAX_CATALOG:
                raise RuntimeError("The JustWatch catalog is too large to be read whole")
            # SD, HD and UHD can each have a separate offer. A show takes the date of its newest season.
            for offer in edge["node"]["offers"]:
                if offer.get("dateCreated"):
                    _record(dates, edge["node"], dt.date.fromisoformat(offer["dateCreated"]), end)
        return dates

    def _timeline(self, variables: dict[str, Any], kind: MediaKind, start: dt.date, end: dt.date) -> dict[int, dt.date]:
        variables = {**variables, "type": "MOVIE" if kind == "movie" else "SHOW_SEASON"}
        dates: dict[int, dt.date] = {}
        for bucket in self._edges("newTitleBuckets", _TIMELINE_QUERY, variables):
            date = dt.date.fromisoformat(bucket["key"]["date"])
            if date < start:
                break  # newest first
            day = {**variables, "date": date.isoformat()}
            for edge in self._edges("newTitles", _DAY_QUERY, day, bucket["node"]):
                _record(dates, edge["node"] if kind == "movie" else edge["node"]["show"], date, end)
        return dates

    def _edges(
        self, field: str, query: str, variables: dict[str, Any], page: dict[str, Any] | None = None
    ) -> Iterator[dict[str, Any]]:
        """Every edge of a connection, optionally continuing from a page already fetched."""
        after = ""
        seen: set[str] = set()
        while True:
            if page is None:
                response = self._http.post("/graphql", {"query": query, "variables": {**variables, "after": after}})
                data = response.get("data") if isinstance(response, dict) else None
                if not data or response.get("errors"):
                    raise RuntimeError("JustWatch returned no usable catalog")
                page = data[field]
            yield from page["edges"]
            info = page["pageInfo"]
            if not info["hasNextPage"]:
                return
            after, page = info["endCursor"], None
            if not after or after in seen:
                raise RuntimeError("JustWatch returned an invalid cursor")
            seen.add(after)


def _record(dates: dict[int, dt.date], title: dict[str, Any], date: dt.date, end: dt.date) -> None:
    tmdb_id = (title["content"]["externalIds"] or {}).get("tmdbId")
    if tmdb_id and date <= end:
        dates[int(tmdb_id)] = max(date, dates.get(int(tmdb_id), date))
