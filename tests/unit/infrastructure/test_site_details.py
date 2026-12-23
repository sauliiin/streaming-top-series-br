import unittest
from dataclasses import asdict

from streaming_top_series.infrastructure.http_client import HttpError
from streaming_top_series.infrastructure.site_details import SiteDetails
from streaming_top_series.infrastructure.tmdb_catalog import show_from_details
from tests.support.fakes import FakeHttp


def item(tmdb_id=7):
    return {
        "tmdb_id": tmdb_id,
        "links": {"imdb": f"https://www.imdb.com/title/tt{tmdb_id}/"},
        "details": {"youtube_trailer": "z2GG7kWp5P8"},
    }


class SiteDetailsTest(unittest.TestCase):
    def test_exact_imdb_match_and_trailer_label_required_once_per_title(self):
        imdb = FakeHttp(
            {
                ("GET", "/suggestion/t/tt7.json"): {
                    "d": [
                        {"id": "tt8", "v": [{"id": "vi8", "l": "Trailer"}]},
                        {"id": "tt7", "v": [{"id": "vi5", "l": "Interview"}, {"id": "vi7", "l": "Official Trailer"}]},
                    ]
                }
            }
        )
        items = [item(), item()]
        SiteDetails(imdb, None).enrich("movie", items)
        self.assertEqual([row["details"]["imdb_trailer"] for row in items], ["vi7", "vi7"])
        self.assertEqual(imdb.calls, [("GET", "/suggestion/t/tt7.json", {"includeVideos": 1})])

    def test_clips_bad_ids_and_failed_lookups_leave_youtube_available(self):
        def offline(_):
            raise HttpError("GET", "/suggestion", 503, "unavailable")

        imdb = FakeHttp(
            {
                ("GET", "/suggestion/t/tt7.json"): {
                    "d": [{"id": "tt7", "v": [{"id": "vi1", "l": "Clip"}, {"id": "vi2/path", "l": "Trailer"}]}]
                },
                ("GET", "/suggestion/t/tt8.json"): offline,
            }
        )
        items = [item(), item(8), item(9)]
        items[2]["links"]["imdb"] = None
        SiteDetails(imdb, None).enrich("movie", items)
        self.assertEqual(len(imdb.calls), 2)
        for row in items:
            self.assertIsNone(row["details"]["imdb_trailer"])
            self.assertEqual(row["details"]["youtube_trailer"], "z2GG7kWp5P8")

    def test_combines_local_reviews_and_trakt_once_without_exposing_private_data(self):
        local = "A fotografia e a trilha sonora deixam cada momento de tensão mais intenso nesta série."
        extra = "Gostei das atuações do elenco e da direção de arte durante toda a primeira temporada."
        mdblist = FakeHttp(
            {
                ("POST", "/tmdb/show"): [
                    {
                        "ids": {"tmdb": 7},
                        "ratings": [{"source": "tomatoes", "value": 87}],
                        "reviews": [
                            {"provider_id": 2, "content": local},
                            {"provider_id": 1, "content": extra, "author": "Ana", "rating": 9},
                            {"provider_id": 1, "content": "[spoiler]"},
                        ],
                        "watchlist": True,
                    },
                ]
            }
        )
        row = item()
        row["details"]["reviews"] = [{"provider": "TMDB", "content": local}]
        SiteDetails(FakeHttp({}), mdblist).enrich("show", [row])
        self.assertEqual(mdblist.calls[0][2]["append_to_response"], ["review"])
        self.assertEqual(row["details"]["ratings"], {"tomatoes": 87})
        self.assertNotIn("watchlist", row["details"])
        self.assertEqual([r["provider"] for r in row["details"]["reviews"]], ["Trakt", "TMDB"])

    def test_series_details_include_localized_logo_roles_and_reviews(self):
        show = show_from_details(
            {
                "id": 7,
                "first_air_date": "2024-09-05",
                "number_of_seasons": 2,
                "images": {
                    "logos": [{"iso_639_1": "en", "file_path": "/en.png"}, {"iso_639_1": "pt", "file_path": "/pt.png"}]
                },
                "aggregate_credits": {"cast": [{"name": "Ana", "roles": [{"character": "Lia"}]}]},
                "content_ratings": {"results": [{"iso_3166_1": "BR", "rating": "12"}]},
                "reviews": {"results": [{"author": "Bia", "content": "Ótima", "author_details": {"rating": 9}}]},
            }
        )
        details = asdict(show.details)
        self.assertEqual(details["logo_path"], "/pt.png")
        self.assertEqual(details["seasons"], 2)
        self.assertEqual(details["cast"][0]["character"], "Lia")
        self.assertEqual(details["certification"], "12")
        self.assertEqual(details["reviews"][0]["rating"], 9)

    def test_wikipedia_uses_tmdb_identity_and_prefers_portuguese(self):
        wiki = FakeHttp(
            {
                ("GET", "/sparql"): {
                    "results": {
                        "bindings": [
                            {
                                "id": {"value": "31"},
                                "article": {"value": f"https://{lang}.wikipedia.org/wiki/Tom_Hanks"},
                            }
                            for lang in ("pt", "en")
                        ]
                    }
                }
            }
        )
        row = item()
        row["details"]["cast"] = [{"tmdb_id": 31}, {"tmdb_id": 50}, {"tmdb_id": None}]
        SiteDetails(FakeHttp({}), None, wikidata=wiki).enrich("movie", [row])
        cast = row["details"]["cast"]
        self.assertEqual(cast[0]["wikipedia"], "https://pt.wikipedia.org/wiki/Tom_Hanks")
        self.assertNotIn("wikipedia", cast[1])
        self.assertNotIn("wikipedia", cast[2])
