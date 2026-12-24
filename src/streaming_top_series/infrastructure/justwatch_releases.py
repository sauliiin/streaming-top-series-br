"""Dates on which titles joined a subscription catalog, read from JustWatch's active offers."""

from __future__ import annotations

import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

from .http_client import JsonHttpClient

JUSTWATCH_BASE_URL = "https://apis.justwatch.com"
type MediaKind = Literal["movie", "tv"]
type Years = tuple[int, int]

# Provider key => JustWatch package. Apple TV is the subscription (atp), not the rental store.
PACKAGES = {"netflix": "nfx", "hbo": "mxx", "prime": "prv", "apple": "atp"}
PAGE_SIZE = 80
# A query stops at about 1,920 titles without an error. Release years only partition the
# catalog into queries below that limit; they never decide which titles are recent.
MAX_TITLES = 1900
YEARS: tuple[Years, ...] = (
    (1870, 1989),
    (1990, 2004),
    (2005, 2012),
    (2013, 2016),
    (2017, 2019),
    (2020, 2022),
    (2023, 2024),
    (2025, 2100),
)

# The "new titles" timeline stops after about three months, even when more
# dates exist. Page through the entire subscription and rank by offer date
# locally, independently of JustWatch's popularity sort.
_FIELDS = """
    content(country: $country, language: pt) { externalIds { tmdbId } }
    offers(country: $country, platform: WEB, filter: {packages: $packages, monetizationTypes: [FLATRATE]}) {
        dateCreated
    }
"""
_CATALOG_QUERY = f"""
    query Catalog($country: Country!, $packages: [String!]!, $type: ObjectType!, $years: IntFilter, $after: String!) {{
        popularTitles(country: $country, first: {PAGE_SIZE}, after: $after, filter: {{
            packages: $packages, monetizationTypes: [FLATRATE], objectTypes: [$type], releaseYear: $years
        }}) {{
            pageInfo {{ endCursor hasNextPage }}
            edges {{ node {{
                ... on Movie {{ {_FIELDS} }}
                ... on Show {{ {_FIELDS} }}
            }} }}
        }}
    }}
"""


class JustWatchCatalog:
    def __init__(self, http: JsonHttpClient, *, workers: int = 4) -> None:
        self._http = http
        self._workers = workers
        self._cache: dict[tuple[str, MediaKind, str, dt.date], dict[int, dt.date]] = {}

    def recent(self, provider: str, kind: MediaKind, region: str, start: dt.date, end: dt.date) -> dict[int, dt.date]:
        """TMDB ids of the titles that joined the provider's catalog inside the window, with the date."""
        key = (provider, kind, region, end)
        if key not in self._cache:
            self._cache[key] = self._catalog(PACKAGES[provider], kind, region, end)
        return {tmdb_id: date for tmdb_id, date in self._cache[key].items() if date >= start}

    def _catalog(self, package: str, kind: MediaKind, region: str, end: dt.date) -> dict[int, dt.date]:
        variables = {"country": region, "packages": [package], "type": "MOVIE" if kind == "movie" else "SHOW"}
        with ThreadPoolExecutor(max_workers=self._workers) as pool:
            parts = list(pool.map(lambda years: self._titles(variables, years), YEARS))
        dates: dict[int, dt.date] = {}
        for node in (node for part in parts for node in part):
            tmdb_id = (node["content"]["externalIds"] or {}).get("tmdbId")
            if not tmdb_id:
                continue
            # SD, HD and UHD can each have a separate offer. A show takes the date of its newest season.
            for offer in node["offers"]:
                if not offer.get("dateCreated"):
                    continue
                date = dt.date.fromisoformat(offer["dateCreated"])
                if date <= end:
                    dates[int(tmdb_id)] = max(date, dates.get(int(tmdb_id), date))
        return dates

    def _titles(self, variables: dict[str, Any], years: Years) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []
        seen: set[str] = set()
        after = ""
        while True:
            payload = {
                "query": _CATALOG_QUERY,
                "variables": {**variables, "years": {"min": years[0], "max": years[1]}, "after": after},
            }
            response = self._http.post("/graphql", payload)
            data = response.get("data") if isinstance(response, dict) else None
            if not data or response.get("errors"):
                raise RuntimeError("JustWatch returned no usable catalog")
            page = data["popularTitles"]
            nodes += [edge["node"] for edge in page["edges"]]
            if len(nodes) >= MAX_TITLES:
                if years[0] >= years[1]:
                    raise RuntimeError("JustWatch truncated the catalog")
                middle = (years[0] + min(years[1], dt.date.today().year + 1)) // 2
                middle = max(years[0], min(middle, years[1] - 1))
                return self._titles(variables, (years[0], middle)) + self._titles(variables, (middle + 1, years[1]))
            if not page["pageInfo"]["hasNextPage"]:
                return nodes
            after = page["pageInfo"]["endCursor"]
            if not after or after in seen:
                raise RuntimeError("JustWatch returned an invalid cursor")
            seen.add(after)
