import datetime as dt
import unittest

from streaming_top_series.application import SiteFeedPublisher
from streaming_top_series.domain import PROVIDERS
from streaming_top_series.infrastructure.justwatch_releases import JustWatchAppleReleases
from streaming_top_series.infrastructure.tmdb_catalog import TmdbMovieCatalog, TmdbShowCatalog
from tests.support.fakes import TODAY, FakeHttp, movie_service, series_service
from tests.unit.application.test_site_feed import InMemorySiteStore


def page(edges, cursor=None):
    return {"edges": edges, "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}}


def title(tmdb_id, *, show=False, available=True):
    node = {"content": {"externalIds": {"tmdbId": str(tmdb_id)}}}
    if show:
        node = {"show": node}
    return {"node": {**node, "offers": [{"monetizationType": "FLATRATE"}] if available else []}}


def bucket(date, *titles, cursor=None):
    return {"key": {"date": date}, "node": page(list(titles), cursor)}


class JustWatchReleasesTest(unittest.TestCase):
    def test_apple_catalog_dates_reach_both_feeds(self):
        def timeline(payload):
            if payload["variables"]["type"] == "MOVIE":
                edges = [bucket("2026-11-16", title(1), title(2, available=False))]
            else:
                edges = [bucket("2026-11-15", title(3, show=True))]
            return {"data": {"newTitleBuckets": page(edges)}}

        justwatch = FakeHttp({("POST", "/graphql"): timeline})
        releases = JustWatchAppleReleases(justwatch)
        tmdb = FakeHttp(
            {
                ("GET", "/movie/1"): {
                    "id": 1,
                    "title": "Filme licenciado",
                    "release_date": "2002-06-21",
                    "vote_average": 8,
                },
                ("GET", "/tv/3"): {"id": 3, "name": "Série no catálogo", "vote_average": 7},
            }
        )
        apple = PROVIDERS["apple"]
        movies = movie_service(TmdbMovieCatalog(tmdb, apple_releases=releases)).run([apple], dry_run=True)
        series = series_service(TmdbShowCatalog(tmdb, apple_releases=releases)).run([apple], dry_run=True)
        publisher = SiteFeedPublisher(InMemorySiteStore(), now=lambda: dt.datetime(2026, 11, 17, tzinfo=dt.UTC))

        (movie_item,) = publisher.publish(movies)["providers"][0]["items"]
        (show_item,) = publisher.publish(series)["providers"][0]["items"]
        self.assertEqual((movie_item["year"], movie_item["date"], movie_item["label"]), (2002, "2026-11-16", "catalog"))
        self.assertEqual((show_item["date"], show_item["label"]), ("2026-11-15", "No catálogo"))
        self.assertEqual([call[1] for call in tmdb.calls], ["/movie/1", "/tv/3"])
        self.assertEqual(len(justwatch.calls), 2)

    def test_paginates_dates_and_titles_and_keeps_most_recent_catalog_date(self):
        def timeline(payload):
            after = payload["variables"]["after"]
            if after == "titles":
                return {"data": {"newTitles": page([title(2)])}}
            if after == "dates":
                return {"data": {"newTitleBuckets": page([bucket("2026-11-15", title(1), title(3))])}}
            return {"data": {"newTitleBuckets": page([bucket("2026-11-16", title(1), cursor="titles")], "dates")}}

        releases = JustWatchAppleReleases(FakeHttp({("POST", "/graphql"): timeline}))
        yesterday = TODAY - dt.timedelta(days=1)
        self.assertEqual(releases.recent("movie", "BR", yesterday, TODAY), {1: yesterday, 2: yesterday})
        self.assertEqual(len(releases.recent("movie", "BR", yesterday - dt.timedelta(days=1), TODAY)), 3)
