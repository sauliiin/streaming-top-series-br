"""MDBList adapter implementing the ListRepository port (static lists of shows or movies).

Endpoints (api.mdblist.com, `apikey` query parameter):
  GET  /lists/user                      user's lists
  POST /lists/user/add                  create a static list
  GET  /lists/{id}/items?unified=false  items, movies and shows split
  POST /lists/{id}/items/add|remove     {"shows" | "movies": [{"tmdb": 123}, ...]}
  POST /lists/{id}/items/reorder       {"items": [{"mediatype": ..., "ids": {"tmdb": 123}}, ...]}
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from typing import Any, Literal, Protocol

from ..application.ports import ListRef

MDBLIST_BASE_URL = "https://api.mdblist.com"
MDBLIST_WEB_URL = "https://mdblist.com"
# Observed from AWS: MDBList sometimes never answers the first attempt, while an immediate retry
# succeeds in ~1 s. Give up early and retry instead of waiting on a stalled connection.
MDBLIST_TIMEOUT_SECONDS = 20.0
MDBLIST_MAX_RETRIES = 5
MDBLIST_REORDER_LIMIT = 1000
MediaType = Literal["shows", "movies"]


class HttpClient(Protocol):
    def get(self, path: str, params: dict[str, Any] | None = None) -> Any: ...

    def post(self, path: str, payload: dict[str, Any]) -> Any: ...


def slugify(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.lower()).strip("-")


def list_url(data: dict[str, Any]) -> str | None:
    user, slug = data.get("user_name"), data.get("slug")
    return f"{MDBLIST_WEB_URL}/lists/{user}/{slug}" if user and slug else None


def tmdb_id_of(item: dict[str, Any]) -> int | None:
    ids = item.get("ids") or {}
    value = ids.get("tmdb") or ids.get("tmdbid") or item.get("tmdb_id") or item.get("tmdb")
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


class MdblistWatchHistory:
    def __init__(self, http: HttpClient) -> None:
        self._http = http

    def watched_titles(self) -> list[tuple[str, int]]:
        entries: list[tuple[str, str, int]] = []
        params: dict[str, Any] = {"limit": 1000}
        cursors: set[str] = set()
        while True:
            page = self._http.get("/sync/watched", params)
            for kind in ("movie", "show"):
                for entry in page[kind + "s"]:
                    tmdb_id = tmdb_id_of(entry.get(kind) or {}) or tmdb_id_of(entry) or entry.get("id")
                    if tmdb_id:
                        entries.append((entry.get("last_watched_at") or "", kind, int(tmdb_id)))
            pagination = page.get("pagination") or {}
            if not pagination.get("has_more"):
                break
            cursor = pagination.get("next_cursor")
            if not cursor or cursor in cursors:
                raise ValueError("Incomplete MDBList watched history")
            cursors.add(cursor)
            params = {"limit": 1000, "cursor": cursor}

        entries.sort(key=lambda entry: entry[0], reverse=True)
        if not entries:
            raise ValueError("Empty MDBList watched history")
        return [(kind, tmdb_id) for _, kind, tmdb_id in entries]


class MdblistListRepository:
    def __init__(
        self,
        http: HttpClient,
        media_type: MediaType = "shows",
        *,
        batch_size: int = 100,
        page_size: int = 100,
        user_lists_cache: dict[str, Any] | None = None,
    ) -> None:
        self._http = http
        # Shared between the series and movie repositories: GET /lists/user once per run.
        self._user_lists_cache = user_lists_cache if user_lists_cache is not None else {}
        self._media_type = media_type
        self._batch_size = batch_size
        self._page_size = page_size

    def _user_lists(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        if refresh or "lists" not in self._user_lists_cache:
            self._user_lists_cache["lists"] = self._http.get("/lists/user") or []
        lists: list[dict[str, Any]] = self._user_lists_cache["lists"]
        return lists

    def find_list(self, name: str, *, refresh: bool = False) -> dict[str, Any] | None:
        slug = slugify(name)
        user_lists = self._user_lists(refresh=refresh)
        matches = [
            lst
            for lst in user_lists
            if lst.get("slug") == slug or (lst.get("name") or "").casefold() == name.casefold()
        ]
        # Prefer the static list: dynamic lists reject items/add.
        matches.sort(key=lambda lst: lst.get("type") != "static")
        return matches[0] if matches else None

    def ensure_list(self, name: str, *, dry_run: bool) -> ListRef:
        existing = self.find_list(name)
        if existing:
            return ListRef(
                id=int(existing["id"]),
                name=existing.get("name") or name,
                slug=existing.get("slug") or "",
                url=list_url(existing),
            )
        if dry_run:
            return ListRef(id=None, name=name, slug=slugify(name), created=True)
        created = self._http.post("/lists/user/add", {"name": name, "private": False}) or {}
        if "id" not in created:
            # Some API versions only return a status payload; read the list back to get its id.
            created = self.find_list(name, refresh=True) or {}
        if "id" not in created:
            raise RuntimeError(f"MDBList did not return an id when creating list {name!r}")
        return ListRef(
            id=int(created["id"]),
            name=name,
            slug=created.get("slug") or slugify(name),
            created=True,
            url=list_url(created) or list_url(self.find_list(name, refresh=True) or {}),
        )

    def current_items(self, ref: ListRef) -> set[int]:
        ids: set[int] = set()
        offset = 0
        while True:
            data = self._http.get(
                f"/lists/{ref.id}/items",
                {"unified": "false", "limit": self._page_size, "offset": offset},
            )
            payload = data if isinstance(data, dict) else {}
            batch = payload.get(self._media_type) or []
            ids.update(i for i in map(tmdb_id_of, batch) if i is not None)
            page_len = max((len(v) for v in payload.values() if isinstance(v, list)), default=0)
            if page_len < self._page_size:
                return ids
            offset += self._page_size

    def add(self, ref: ListRef, tmdb_ids: Iterable[int]) -> None:
        self._send(ref, "add", tmdb_ids)

    def remove(self, ref: ListRef, tmdb_ids: Iterable[int]) -> None:
        self._send(ref, "remove", tmdb_ids)

    def reorder(self, ref: ListRef, tmdb_ids: Sequence[int]) -> None:
        media = "movie" if self._media_type == "movies" else "show"
        items = [{"mediatype": media, "ids": {"tmdb": i}} for i in dict.fromkeys(tmdb_ids)]
        # Batches go to the top, so place the last batch first.
        for start in reversed(range(0, len(items), MDBLIST_REORDER_LIMIT)):
            result = self._http.post(
                f"/lists/{ref.id}/items/reorder", {"items": items[start : start + MDBLIST_REORDER_LIMIT]}
            )
            if not isinstance(result, dict) or "updated" not in result or result.get("not_found"):
                raise RuntimeError(f"MDBList could not reorder every item in list {ref.id}")

    def _send(self, ref: ListRef, action: str, tmdb_ids: Iterable[int]) -> None:
        payload = [{"tmdb": i} for i in sorted(tmdb_ids)]
        for start in range(0, len(payload), self._batch_size):
            self._http.post(
                f"/lists/{ref.id}/items/{action}", {self._media_type: payload[start : start + self._batch_size]}
            )


class OfflineListRepository:
    """Local dry-run without MDBLIST_API_KEY: behaves as an empty, not-yet-created list."""

    def ensure_list(self, name: str, *, dry_run: bool) -> ListRef:
        return ListRef(id=None, name=name, slug=slugify(name), created=True)

    def current_items(self, ref: ListRef) -> set[int]:
        return set()

    def add(self, ref: ListRef, tmdb_ids: Iterable[int]) -> None:
        raise RuntimeError("OfflineListRepository only supports dry-run")

    def remove(self, ref: ListRef, tmdb_ids: Iterable[int]) -> None:
        raise RuntimeError("OfflineListRepository only supports dry-run")

    def reorder(self, ref: ListRef, tmdb_ids: Sequence[int]) -> None:
        raise RuntimeError("OfflineListRepository only supports dry-run")
