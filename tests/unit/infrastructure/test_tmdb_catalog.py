import datetime as dt
import unittest
from unittest.mock import Mock

from streaming_top_series.domain import PROVIDERS, SelectionCriteria
from streaming_top_series.infrastructure.tmdb_catalog import TmdbShowCatalog, show_from_details
from tests.support.fakes import TODAY, FakeHttp


def tv_details(tmdb_id, name, air_date="2026-11-15", vote=8.1):
    return {
        "id": tmdb_id,
        "name": name,
        "original_name": name,
        "genres": [{"id": 18, "name": "Drama"}],
        "vote_average": vote,
        "vote_count": 321,
        "status": "Returning Series",
        "last_episode_to_air": {"air_date": air_date, "season_number": 2, "episode_number": 5},
        "next_episode_to_air": {"air_date": "2026-11-22"},
    }


class TmdbShowCatalogTest(unittest.TestCase):
    def test_uses_the_catalog_date_instead_of_the_latest_episode(self):
        arrival = TODAY - dt.timedelta(days=2)
        justwatch = Mock()
        justwatch.recent.return_value = {1: arrival}
        http = FakeHttp({("GET", "/tv/1"): tv_details(1, "Old show", air_date="2009-01-01")})
        catalog = TmdbShowCatalog(http, justwatch=justwatch)
        (show,) = catalog.recent_shows(PROVIDERS["hbo"], SelectionCriteria(), TODAY)
        self.assertEqual(show.recent_date, arrival)
        justwatch.recent.assert_called_once_with("hbo", "tv", "BR", TODAY - dt.timedelta(days=14), TODAY)

    def test_maps_details_to_domain(self):
        show = show_from_details(tv_details(42, "DOC"))
        self.assertEqual(show.last_episode.code, "S02E05")
        self.assertEqual(show.next_episode_date.isoformat(), "2026-11-22")
        self.assertEqual(show.genre_ids, {18})

    def test_show_without_aired_episode(self):
        self.assertIsNone(show_from_details({"id": 1, "name": "X", "last_episode_to_air": None}).last_episode)

    def test_details_are_fetched_once_across_widening_windows(self):
        justwatch = Mock()
        justwatch.recent.return_value = {1: TODAY}
        http = FakeHttp({("GET", "/tv/1"): tv_details(1, "Kept")})
        catalog = TmdbShowCatalog(http, justwatch=justwatch)
        for days in (14, 21, 30):
            catalog.recent_shows(PROVIDERS["prime"], SelectionCriteria(window_days=days), TODAY)
        self.assertEqual(len(http.calls), 1)


if __name__ == "__main__":
    unittest.main()
