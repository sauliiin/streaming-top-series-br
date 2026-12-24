import datetime as dt
import unittest

from streaming_top_series.application import SiteFeedPublisher
from streaming_top_series.domain import PROVIDERS
from streaming_top_series.infrastructure.justwatch_releases import MAX_CATALOG, JustWatchCatalog
from streaming_top_series.infrastructure.tmdb_catalog import TmdbMovieCatalog, TmdbShowCatalog
from tests.support.fakes import TODAY, FakeHttp, movie_service, series_service
from tests.unit.application.test_site_feed import InMemorySiteStore


def page(edges, cursor=None):
    return {"edges": edges, "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}}


def title(tmdb_id, *dates):
    return {
        "node": {
            "content": {"externalIds": {"tmdbId": str(tmdb_id)}},
            "offers": [{"dateCreated": date} for date in dates],
        }
    }


class JustWatchReleasesTest(unittest.TestCase):
    def test_apple_catalog_dates_reach_both_feeds(self):
        def catalog(payload):
            if payload["variables"]["type"] == "MOVIE":
                edges = [title(1, "2026-11-16"), title(2)]
            else:
                self.assertEqual(payload["variables"]["type"], "SHOW")
                edges = [title(3, "2026-11-15")]
            return {"data": {"popularTitles": page(edges)}}

        justwatch = FakeHttp({("POST", "/graphql"): catalog})
        releases = JustWatchCatalog(justwatch)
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
        movies = movie_service(TmdbMovieCatalog(tmdb, justwatch=releases)).run([apple], dry_run=True)
        series = series_service(TmdbShowCatalog(tmdb, justwatch=releases)).run([apple], dry_run=True)
        publisher = SiteFeedPublisher(InMemorySiteStore(), now=lambda: dt.datetime(2026, 11, 17, tzinfo=dt.UTC))

        (movie_item,) = publisher.publish(movies)["providers"][0]["items"]
        (show_item,) = publisher.publish(series)["providers"][0]["items"]
        self.assertEqual((movie_item["year"], movie_item["date"], movie_item["label"]), (2002, "2026-11-16", "catalog"))
        self.assertEqual((show_item["date"], show_item["label"]), ("2026-11-15", "No catálogo"))
        self.assertEqual([call[1] for call in tmdb.calls], ["/movie/1", "/tv/3"])
        self.assertEqual(len(justwatch.calls), 2)

    def test_full_catalog_is_cached_when_window_widens_and_future_offers_are_ignored(self):
        def catalog(payload):
            edges = [title(1, "2026-11-15"), title(3, "2026-06-10")]
            if payload["variables"]["after"]:
                return {"data": {"popularTitles": page(edges)}}
            edges = [title(1, "2026-11-15", "2026-11-16"), title(2, "2026-11-16"), title(4, "2027-01-01")]
            return {"data": {"popularTitles": page(edges, "more")}}

        http = FakeHttp({("POST", "/graphql"): catalog})
        releases = JustWatchCatalog(http)
        yesterday = TODAY - dt.timedelta(days=1)
        self.assertEqual(releases.recent("apple", "movie", "BR", yesterday, TODAY), {1: yesterday, 2: yesterday})
        self.assertEqual(len(releases.recent("apple", "movie", "BR", TODAY - dt.timedelta(days=180), TODAY)), 3)
        self.assertEqual(len(http.calls), 2)

    def test_large_services_read_the_daily_timeline_only_as_far_back_as_needed(self):
        def bucket(date, ids, cursor=None):
            seasons = [{"node": {"show": {"content": {"externalIds": {"tmdbId": str(i)}}}}} for i in ids]
            return {"key": {"date": date}, "node": page(seasons, cursor)}

        def timeline(payload):
            variables = payload["variables"]
            self.assertEqual((variables["packages"], variables["type"]), (["nfx"], "SHOW_SEASON"))
            if "date" in variables:  # the rest of a day with more arrivals than fit in its bucket
                self.assertEqual((variables["date"], variables["after"]), ("2026-11-16", "day"))
                return {"data": {"newTitles": page([bucket("", [3])["node"]["edges"][0]])}}
            if variables["after"]:
                return {
                    "data": {"newTitleBuckets": page([bucket("2026-10-25", [1, 4]), bucket("2026-10-01", [5])], "x")}
                }
            days = [bucket("2027-01-01", [9]), bucket("2026-11-16", [1, 2], "day"), bucket("2026-11-02", [6])]
            return {"data": {"newTitleBuckets": page(days, "older")}}

        http = FakeHttp({("POST", "/graphql"): timeline})
        catalog = JustWatchCatalog(http)
        newest = dt.date(2026, 11, 16)
        two_weeks = catalog.recent("netflix", "tv", "BR", TODAY - dt.timedelta(days=14), TODAY)
        self.assertEqual(two_weeks, {1: newest, 2: newest, 3: newest})
        self.assertEqual(len(http.calls), 2, "older days are not requested")
        month = catalog.recent("netflix", "tv", "BR", TODAY - dt.timedelta(days=30), TODAY)
        self.assertEqual(month, {**two_weeks, 6: dt.date(2026, 11, 2), 4: dt.date(2026, 10, 25)})
        calls = len(http.calls)
        catalog.recent("netflix", "tv", "BR", TODAY - dt.timedelta(days=20), TODAY)
        self.assertEqual(len(http.calls), calls, "a narrower window reuses the cache")

    def test_a_catalog_that_justwatch_would_truncate_is_an_error(self):
        edges = [title(i, "2026-11-16") for i in range(MAX_CATALOG + 1)]
        http = FakeHttp({("POST", "/graphql"): {"data": {"popularTitles": page(edges)}}})
        with self.assertRaisesRegex(RuntimeError, "too large"):
            JustWatchCatalog(http).recent("hbo", "tv", "BR", TODAY, TODAY)

    def test_fills_twenty_after_exclusions_including_older_arrivals(self):
        edges = [title(i, "2026-11-16") for i in range(20)] + [title(20, "2025-10-01"), title(21, "2025-09-01")]
        http = FakeHttp({("POST", "/graphql"): {"data": {"popularTitles": page(edges)}}})
        tmdb = FakeHttp(
            {("GET", f"/movie/{i}"): {"id": i, "title": str(i), "vote_average": 3 if i == 1 else 8} for i in range(22)}
        )
        catalog = TmdbMovieCatalog(tmdb, justwatch=JustWatchCatalog(http))
        report = movie_service(catalog).run([PROVIDERS["apple"]], dry_run=True)
        rows = report.providers[0].selected
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[-1]["tmdb_id"], 20)
        self.assertEqual(len(http.calls), 1)
