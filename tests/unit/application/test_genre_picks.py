import datetime as dt
import unittest

from streaming_top_series.application.genre_picks import MAX_PICKS, STATE, GenrePicks
from streaming_top_series.application.recommendations import RecommendationsSyncService
from streaming_top_series.infrastructure.tmdb_catalog import movie_from_details
from tests.support.fakes import TODAY, FakeRatings, InMemoryListRepository, InMemorySnapshotStore


class FakeCatalog:
    def __init__(self, related, years=None):
        self.related = list(related)
        self.years = years or {}
        self.overrides = {}
        self.seeds = []

    def related_movies(self, seeds, genres, first_year):
        self.seeds.append(seeds)
        return self.related

    def movie_neighbours(self, tmdb_id):
        return []

    def movie_details(self, ids):
        return [
            movie_from_details(
                {
                    "id": i,
                    "title": str(i),
                    "imdb_id": f"tt{i}",
                    "release_date": f"{self.years.get(i, 2020)}-01-01",
                    "runtime": 90,
                    "genres": [{"id": 878}],
                    **self.overrides.get(i, {}),
                },
                "BR",
            )
            for i in ids
        ]


class MemoryStore:
    def __init__(self):
        self.documents = {}

    def load(self, name):
        return self.documents.get(name)

    def publish(self, name, document):
        self.documents[name] = document


class GenrePicksTest(unittest.TestCase):
    def setUp(self):
        self.today = TODAY
        self.lists = InMemoryListRepository()
        for name, items in (("horror", {1, 2}), ("science-fiction", {2, 3})):
            self.lists.ensure_list(name, dry_run=False)
            self.lists.items_of(name).update(items)
        self.catalog = FakeCatalog(range(1, 101))
        self.ratings = FakeRatings({f"tt{i}": (7.0, 1000) for i in range(1, 201)})
        self.store = MemoryStore()
        self.picks = GenrePicks(self.lists, self.catalog, self.ratings, self.store, today=lambda: self.today)

    def current(self, watched=(), listed=(), dry_run=False):
        return self.picks.current(watched, listed, dry_run=dry_run)

    def test_excludes_listed_watched_old_poorly_rated_and_short_titles(self):
        self.catalog.years[6] = 2015
        self.ratings.ratings.update({"tt7": (5.4, 5000), "tt10": (9.0, 99), "tt11": (5.5, 100)})
        self.catalog.overrides.update({8: {"runtime": 50}, 9: {"runtime": None}, 11: {"runtime": 51}})
        picks = self.current(watched={4}, listed={5})
        self.assertEqual(self.catalog.seeds, [[1, 2, 3]])
        self.assertEqual(picks, list(range(11, 11 + MAX_PICKS)))

    def test_excludes_superheroes_by_keyword_or_studio(self):
        self.catalog.overrides.update(
            {
                4: {"keywords": {"keywords": [{"id": 9715, "name": "Superhero"}]}},
                5: {"production_companies": [{"name": "Marvel Studios"}]},
                6: {"production_companies": [{"name": "DC"}]},
                7: {"keywords": {"keywords": [{"id": 1, "name": "supernatural"}]}},
            }
        )
        self.assertEqual(self.current()[0], 7)

    def test_renews_weekly_replacing_at_most_25_of_the_oldest_titles(self):
        first = self.current()
        self.assertEqual(first, list(range(4, 54)))
        self.today = TODAY + dt.timedelta(days=6)
        self.assertEqual(self.current(), first)
        self.assertEqual(len(self.catalog.seeds), 1)
        self.today = TODAY + dt.timedelta(days=7)
        second = self.current()
        self.assertEqual(second, [*range(54, 79), *first[:25]])
        self.today = TODAY + dt.timedelta(days=14)
        # 22 titles were never suggested; the 3 suggested longest ago complete the swap.
        self.assertEqual(self.current(), [*range(79, 101), *first[25:28], *second[:25]])

    def test_replaces_fewer_titles_when_candidates_are_scarce(self):
        first = self.current()
        self.catalog.related = [*first, 200, 199]
        self.today = TODAY + dt.timedelta(days=7)
        self.assertEqual(self.current(), [200, 199, *first[:48]])

    def test_slots_of_watched_titles_are_refilled_on_renewal(self):
        first = self.current()
        self.today = TODAY + dt.timedelta(days=7)
        few = self.current(watched=first[:10], dry_run=True)
        self.assertEqual((len(few), len(set(few) - set(first))), (MAX_PICKS, 25))
        many = self.current(watched=first[:30], dry_run=True)
        self.assertEqual((len(many), len(set(many) - set(first))), (MAX_PICKS, 30))

    def test_watched_and_newly_listed_titles_leave_between_refreshes(self):
        first = self.current()
        self.lists.items_of("horror").add(first[0])
        self.assertEqual(self.current(watched={first[1]}), first[2:])

    def test_dry_run_does_not_store_the_picks(self):
        self.assertEqual(len(self.current(dry_run=True)), MAX_PICKS)
        self.assertEqual(self.store.documents, {})

    def test_empty_refresh_keeps_the_previous_picks_and_retries_next_day(self):
        first = self.current()
        self.catalog.related = []
        self.today = TODAY + dt.timedelta(days=7)
        self.assertEqual(self.current(), first)
        self.assertEqual(self.store.documents[STATE]["refreshed"], TODAY.isoformat())

    def test_missing_source_list_stops_and_is_never_created(self):
        del self.lists.lists["horror"]
        with self.assertRaisesRegex(ValueError, "horror"):
            self.current()
        self.assertNotIn("horror", self.lists.lists)

    def test_daily_job_keeps_the_picks_in_the_recommendations_list(self):
        class History:
            def watched_titles(self):
                return [("show", 9), ("movie", 10)]

        service = RecommendationsSyncService(
            History(),
            self.catalog,
            self.ratings,
            self.lists,
            InMemorySnapshotStore(),
            today=lambda: self.today,
            genre_picks=self.picks,
        )
        added = service.run().added
        self.assertEqual(len(added), MAX_PICKS)
        self.assertIn(9, added)  # show 9 was watched, not movie 9
        self.assertNotIn(10, added)
        first_order = self.lists.orders["Recomendados"]
        self.today = TODAY + dt.timedelta(days=1)
        report = service.run()
        self.assertEqual((report.added, report.removed), ([], []))
        self.assertNotEqual(self.lists.orders["Recomendados"], first_order)


if __name__ == "__main__":
    unittest.main()
