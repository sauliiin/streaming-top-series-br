import datetime as dt
import unittest
from unittest.mock import Mock

from streaming_top_series.application.recommendations import RecommendationsSyncService, recommendation_ids
from streaming_top_series.application.site_feed import SiteFeedPublisher
from streaming_top_series.domain import Movie
from streaming_top_series.infrastructure.mdblist_repository import MdblistWatchHistory
from streaming_top_series.infrastructure.tmdb_catalog import TmdbMovieCatalog
from tests.support.fakes import TODAY, FakeHttp, FakeRatings, InMemoryListRepository, InMemorySnapshotStore


class RecommendationsTest(unittest.TestCase):
    def test_combines_only_visible_movie_rows_and_excludes_all_watched_pages(self):
        def watched(params):
            if params.get("cursor") == "next":
                return {"movies": [{"movie": {"ids": {"tmdb": 99}}}], "shows": []}
            return {
                "movies": [{"id": i, "last_watched_at": "2026-01-01"} for i in range(1, 11)],
                "shows": [{"id": 100, "last_watched_at": "2026-02-01"}],
                "pagination": {"has_more": True, "next_cursor": "next"},
            }

        def page(ids):
            return {"results": [{"id": i, "poster_path": "/p"} for i in ids]}

        routes = {("GET", "/sync/watched"): watched}
        for seed in range(1, 10):
            routes["GET", f"/movie/{seed}/recommendations"] = page([99, 10, 100, 101, 102])
            routes["GET", f"/movie/{seed}/similar"] = page([])
        routes["GET", "/movie/1/similar"] = page(range(101, 130))
        routes["GET", "/movie/2/similar"] = page([130])
        routes["GET", "/movie/3/recommendations"] = page([201, 202, 203])
        http = FakeHttp(routes)
        ids = recommendation_ids(MdblistWatchHistory(http).watched_titles(), TmdbMovieCatalog(http))
        self.assertEqual(ids, [*range(100, 120), 130])

    def test_sync_and_feed_use_strict_imdb_and_inclusive_year_without_duplicates(self):
        lists = InMemoryListRepository()
        lists.ensure_list("Recomendados", dry_run=False)
        lists.items_of("Recomendados").add(99)
        history = Mock()
        history.watched_titles.return_value = [("movie", 42)]
        catalog = Mock()
        catalog.movie_neighbours.return_value = list(range(1, 8))
        catalog.movie_details.return_value = [
            Movie(i, str(i), imdb_id=imdb, primary_release_date=dt.date(year, 1, 1) if year else None, vote_average=9)
            for i, imdb, year in [
                (1, "tt1", 2016),
                (2, "tt2", 2020),
                (3, "tt3", 2015),
                (4, "tt4", 2018),
                (5, "tt5", 2024),
                (6, "tt5", 2024),
                (7, "tt1", None),
            ]
        ]
        ratings = FakeRatings({"tt1": (5.1, 1), "tt2": (5.0, 500), "tt3": (9.0, 100), "tt5": (8.0, 10)})
        service = RecommendationsSyncService(
            history, catalog, ratings, lists, InMemorySnapshotStore(), today=lambda: TODAY
        )
        report = service.run()
        self.assertEqual(lists.items_of("Recomendados"), {1, 5})
        self.assertEqual(service.run().added, [])
        store = Mock()
        store.load.return_value = None
        feed = SiteFeedPublisher(store, now=lambda: dt.datetime.now(dt.UTC)).publish(report)
        store.publish.assert_called_once_with("recommendations.json", feed)
        items = feed["providers"][0]["items"]
        self.assertEqual([(i["tmdb_id"], i["score_source"]) for i in items], [(5, "imdb"), (1, "imdb")])

    def test_the_website_shows_the_daily_shuffle_of_the_list(self):
        lists = InMemoryListRepository()
        history, catalog = Mock(), Mock()
        history.watched_titles.return_value = [("movie", 42)]
        catalog.movie_neighbours.return_value = list(range(1, 21))
        catalog.movie_details.return_value = [
            Movie(i, str(i), imdb_id=f"tt{i}", primary_release_date=dt.date(2020, 1, 1)) for i in range(1, 21)
        ]
        ratings = FakeRatings({f"tt{i}": (9.9 - i / 10, 500) for i in range(1, 21)})
        service = RecommendationsSyncService(
            history, catalog, ratings, lists, InMemorySnapshotStore(), today=lambda: TODAY
        )
        store = Mock()
        store.load.return_value = None
        publisher = SiteFeedPublisher(store, now=lambda: dt.datetime.now(dt.UTC))

        def site_order(dry_run):
            feed = publisher.publish(service.run(dry_run=dry_run))
            return [item["tmdb_id"] for item in feed["providers"][0]["items"]]

        order = site_order(dry_run=False)
        self.assertEqual(order, lists.orders["Recomendados"])
        self.assertCountEqual(order, range(1, 21))
        self.assertNotEqual(order, list(range(1, 21)))
        self.assertEqual(site_order(dry_run=True), order)  # the smoke test publishes from a dry run

    def test_incomplete_history_stops_before_replacing_the_list(self):
        http = FakeHttp({("GET", "/sync/watched"): {"movies": [], "shows": [], "pagination": {"has_more": True}}})
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            MdblistWatchHistory(http).watched_titles()
