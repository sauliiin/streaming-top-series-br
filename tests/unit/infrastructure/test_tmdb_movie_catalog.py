import datetime as dt
import unittest

from streaming_top_series.domain import PROVIDERS, MovieCriteria
from streaming_top_series.infrastructure.http_client import HttpError
from streaming_top_series.infrastructure.tmdb_catalog import TmdbMovieCatalog, movie_from_details, show_from_details
from tests.support.fakes import TODAY, FakeHttp

START = TODAY - dt.timedelta(days=30)


def movie_details(tmdb_id, *, release="2025-12-01", br_digital=("2026-11-10",), imdb="tt0000042"):
    return {
        "id": tmdb_id,
        "title": f"Movie {tmdb_id}",
        "release_date": release,
        "imdb_id": imdb,
        "genres": [{"id": 28}],
        "vote_average": 6.5,
        "vote_count": 99,
        "release_dates": {
            "results": [
                {"iso_3166_1": "US", "release_dates": [{"type": 4, "release_date": "2026-01-01T00:00:00.000Z"}]},
                {
                    "iso_3166_1": "BR",
                    "release_dates": [{"type": 4, "release_date": f"{d}T00:00:00.000Z"} for d in br_digital]
                    + [{"type": 3, "release_date": "2026-11-15T00:00:00.000Z"}],
                },
            ]
        },
    }


class TmdbMovieCatalogTest(unittest.TestCase):
    def test_maps_regional_digital_release_and_imdb_id(self):
        movie = movie_from_details(movie_details(7, br_digital=("2026-03-01", "2026-11-10")), "BR")
        self.assertEqual(movie.digital_release_date, dt.date(2026, 11, 10))
        self.assertEqual(movie.primary_release_date, dt.date(2025, 12, 1))
        self.assertEqual(movie.imdb_id, "tt0000042")

    def test_queries_digital_and_premiere_windows_and_caches_details(self):
        http = FakeHttp(
            {
                ("GET", "/discover/movie"): lambda p: {
                    "total_pages": 1,
                    "results": [{"id": 1, "genre_ids": [28]}, {"id": 2, "genre_ids": [35]}],
                },
                ("GET", "/movie/1"): movie_details(1),
            }
        )
        catalog = TmdbMovieCatalog(http)
        criteria = MovieCriteria()
        first = catalog.recent_movies(PROVIDERS["netflix"], criteria, START, TODAY)
        catalog.recent_movies(PROVIDERS["netflix"], criteria, START - dt.timedelta(days=30), TODAY)

        self.assertEqual([m.tmdb_id for m in first], [1])
        discover = [c[2] for c in http.calls if c[1] == "/discover/movie"]
        self.assertEqual(discover[0]["with_release_type"], 4)
        self.assertEqual(discover[0]["region"], "BR")
        self.assertEqual(discover[0]["without_genres"], "35")
        self.assertIn("primary_release_date.gte", discover[1])
        self.assertEqual(len([c for c in http.calls if c[1] == "/movie/1"]), 1, "details must be cached")
        self.assertFalse([c for c in http.calls if c[1] == "/movie/2"], "comedies must not be fetched")

    def test_show_imdb_id_comes_from_external_ids(self):
        show = show_from_details({"id": 1, "name": "X", "external_ids": {"imdb_id": "tt123"}})
        self.assertEqual(show.imdb_id, "tt123")

    def test_maps_movie_details_and_prefers_official_localized_trailers(self):
        movie = movie_from_details(
            {
                **movie_details(7),
                "overview": "Uma aventura",
                "runtime": 115,
                "backdrop_path": "/backdrop.jpg",
                "credits": {
                    "crew": [{"name": "Diretora", "job": "Director"}],
                    "cast": [{"name": "Atriz", "character": "Protagonista", "profile_path": "/portrait.jpg"}],
                },
                "videos": {
                    "results": [
                        dict(site="YouTube", type="Trailer", key=key, official=official, iso_639_1=lang)
                        for key, official, lang in [("fan", False, "pt"), ("en", True, "en"), ("pt", True, "pt")]
                    ]
                },
            },
            "BR",
        )
        self.assertEqual(movie.details.youtube_trailer, "pt")
        self.assertEqual(movie.details.runtime, 115)
        self.assertEqual(movie.details.directors, ("Diretora",))
        self.assertEqual(movie.details.cast[0].character, "Protagonista")

    def test_related_movies_filters_by_genre_and_year_and_ranks_by_number_of_seeds(self):
        def row(tmdb_id, genre=27, date="2016-01-01"):
            return {"id": tmdb_id, "poster_path": "/p", "genre_ids": [genre], "release_date": date}

        def gone(_):
            raise HttpError("GET", "/movie/3/recommendations", 404, "not found")

        empty = {"results": []}
        http = FakeHttp(
            {
                ("GET", "/movie/1/recommendations"): {
                    "results": [row(10), row(11, 878), row(12, 35), row(13, date="2015-12-31"), row(14, date="")]
                },
                ("GET", "/movie/1/similar"): {"results": [row(10)]},
                ("GET", "/movie/2/recommendations"): {"results": [row(11, 878)]},
                ("GET", "/movie/2/similar"): empty,
                ("GET", "/movie/3/recommendations"): gone,
            }
        )
        related = TmdbMovieCatalog(http).related_movies([1, 2, 3], frozenset({27, 878}), 2016)
        self.assertEqual(related, [11, 10])

    def test_movie_details_skips_titles_removed_from_tmdb(self):
        def gone(_):
            raise HttpError("GET", "/movie/8", 404, "not found")

        http = FakeHttp({("GET", "/movie/7"): movie_details(7), ("GET", "/movie/8"): gone})
        self.assertEqual([m.tmdb_id for m in TmdbMovieCatalog(http).movie_details([7, 8])], [7])


if __name__ == "__main__":
    unittest.main()
