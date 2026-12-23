"""Catalog dates for the active Brazilian Apple TV subscription offers."""

from __future__ import annotations

import datetime as dt
from typing import Literal

from .http_client import JsonHttpClient

JUSTWATCH_BASE_URL = "https://apis.justwatch.com"
type MediaKind = Literal["movie", "tv"]

# The "new titles" timeline stops after about three months, even when more
# dates exist. Page through the entire subscription (atp, not the rental store)
# and rank by offer date locally, independently of JustWatch's popularity sort.
_FIELDS = """
    content(country: $country, language: pt) { externalIds { tmdbId } }
    offers(country: $country, platform: WEB, filter: {packages: ["atp"], monetizationTypes: [FLATRATE]}) {
        dateCreated
    }
"""
_CATALOG_QUERY = f"""
    query AppleCatalog($country: Country!, $type: ObjectType!, $after: String!) {{
        popularTitles(country: $country, first: 80, after: $after,
            filter: {{packages: ["atp"], monetizationTypes: [FLATRATE], objectTypes: [$type]}}) {{
            pageInfo {{ endCursor hasNextPage }}
            edges {{ node {{
                ... on Movie {{ {_FIELDS} }}
                ... on Show {{ {_FIELDS} }}
            }} }}
        }}
    }}
"""


class JustWatchAppleReleases:
    def __init__(self, http: JsonHttpClient) -> None:
        self._http = http
        self._cache: dict[tuple[MediaKind, str, dt.date], dict[int, dt.date]] = {}

    def recent(self, kind: MediaKind, region: str, start: dt.date, end: dt.date) -> dict[int, dt.date]:
        key = (kind, region, end)
        if key not in self._cache:
            self._cache[key] = self._catalog(kind, region, end)
        return {tmdb_id: date for tmdb_id, date in self._cache[key].items() if date >= start}

    def _catalog(self, kind: MediaKind, region: str, end: dt.date) -> dict[int, dt.date]:
        variables = {"country": region, "type": "MOVIE" if kind == "movie" else "SHOW", "after": ""}
        dates: dict[int, dt.date] = {}
        seen: set[str] = set()
        while True:
            response = self._http.post("/graphql", {"query": _CATALOG_QUERY, "variables": variables.copy()})
            data = response.get("data") if isinstance(response, dict) else None
            if not data or response.get("errors"):
                raise RuntimeError("JustWatch returned no usable Apple TV catalog")
            page = data["popularTitles"]
            for edge in page["edges"]:
                node = edge["node"]
                tmdb_id = (node["content"]["externalIds"] or {}).get("tmdbId")
                if not tmdb_id:
                    continue
                # SD, HD and UHD can each have a separate offer.
                for offer in node["offers"]:
                    if not offer.get("dateCreated"):
                        continue
                    date = dt.date.fromisoformat(offer["dateCreated"])
                    if date <= end:
                        key = int(tmdb_id)
                        dates[key] = max(date, dates.get(key, date))
            info = page["pageInfo"]
            if not info["hasNextPage"]:
                return dates
            cursor = info["endCursor"]
            if not cursor or cursor in seen:
                raise RuntimeError("JustWatch returned an invalid Apple TV cursor")
            variables["after"] = cursor
            seen.add(cursor)
