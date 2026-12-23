import io
import unittest
from unittest.mock import patch

from streaming_top_series.bootstrap import build_services
from streaming_top_series.infrastructure.http_client import HttpError
from streaming_top_series.infrastructure.reviews import TraktReviews, merge_reviews
from streaming_top_series.infrastructure.site_details import SiteDetails
from streaming_top_series.observability import json_logger
from streaming_top_series.settings import Settings
from tests.support.fakes import FakeHttp
from tests.unit.infrastructure.test_site_details import item

TEXT = "A fotografia e a trilha sonora deixam cada momento de tensão mais intenso nesta série."
OTHER = "Gostei das atuações do elenco e da direção de arte durante toda a primeira temporada."
MOVIE = "/movies/tt7/comments/likes"
SHOW = "/shows/tt7/comments/likes"


class TraktReviewsTest(unittest.TestCase):
    def test_wiring_uses_only_the_application_id_for_public_requests(self):
        env = {"TMDB_API_KEY": "test", "SITE_DIR": "/tmp/unused", "TRAKT_CLIENT_ID": "client"}
        services = build_services(Settings.from_env(env), env, dry_run=True)
        details = services.site._enrich.__self__
        requests = []

        def respond(request, timeout):
            requests.append(request)
            return io.BytesIO(b"[]")

        with patch.object(details._trakt._http, "_opener", respond):
            details._trakt.lookup("movie", ["tt7"])
        (request,) = requests
        self.assertEqual(request.full_url, f"https://api.trakt.tv{MOVIE}?limit=40&page=1")
        self.assertEqual(request.get_header("Trakt-api-key"), "client")
        self.assertEqual(request.get_header("Trakt-api-version"), "2")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertFalse(request.has_header("Authorization"))

    def test_first_choice_trakt_supplement_tmdb_and_hide_profile_fields(self):
        trakt = FakeHttp(
            {
                ("GET", MOVIE): [
                    {
                        "comment": TEXT,
                        "user_rating": 8,
                        "user": {"name": "Ana", "username": "test", "ids": {"slug": "private"}},
                    },
                    {"comment": TEXT.upper().replace(" ", "   ")},
                    {"comment": "Final " + OTHER, "spoiler": True},
                    {"comment": "Muito bom!"},
                    {"comment": "[SPOILER] Final " + OTHER},
                ]
            }
        )
        mdb = FakeHttp(
            {
                ("POST", "/tmdb/movie"): [
                    {
                        "ids": {"tmdb": 7},
                        "reviews": [
                            {"provider_id": 1, "content": "Cópia " + OTHER},
                            {"provider_id": 2, "content": "Outra " + OTHER},
                        ],
                    }
                ]
            }
        )
        row = item()
        row["details"]["reviews"] = [{"author": "Nina", "content": TEXT}, {"author": "Bia", "content": OTHER}]
        SiteDetails(FakeHttp({}), mdb, trakt=TraktReviews(trakt)).enrich("movie", [row])
        first, second = row["details"]["reviews"]
        self.assertEqual(first, {"provider": "Trakt", "content": TEXT, "author": "Ana", "rating": 8, "via": "Trakt"})
        self.assertEqual((second["provider"], second["via"], second["content"]), ("TMDB", "TMDB", OTHER))

    def test_first_ten_distinct_comments_preserve_likes_order_and_leave_space_for_tmdb(self):
        rows = [{"comment": f"{TEXT} {i}", "user": {"username": str(i)}} for i in range(15)]
        http = FakeHttp({("GET", SHOW): [rows[0], *rows]})
        direct = TraktReviews(http).lookup("show", ["tt7"])["tt7"]
        result = merge_reviews(direct, [{"content": f"{OTHER} {i}"} for i in range(4)], [])
        self.assertEqual([r["author"] for r in result[:10]], [str(i) for i in range(10)])
        self.assertEqual([r["provider"] for r in result[10:]], ["TMDB", "TMDB"])

    def test_missing_or_filtered_trakt_uses_only_eligible_mirror_and_preserves_other_sources(self):
        self.assertEqual(len(TEXT.split()), 15)
        too_short = " ".join(TEXT.split()[:14])
        mirror = [
            {"provider_id": 1, "content": TEXT},
            {"provider_id": 1, "content": too_short},
            {"provider_id": 1, "content": "[spoiler] " + OTHER},
            {"provider_id": 2, "content": OTHER},
        ]
        for response in (
            [],
            {},
            None,
            [{"comment": too_short}],
            [{"comment": "Spoiler " + TEXT, "spoiler": True}],
            [None, {"comment": 123}, {"comment": ">! spoiler " + OTHER + "!<"}],
        ):
            with self.subTest(response=response):
                http = FakeHttp({("GET", SHOW): response})
                direct = TraktReviews(http).lookup("show", ["tt7"])["tt7"]
                result = merge_reviews(direct, [{"content": too_short}], mirror)
                self.assertEqual([r["via"] for r in result], ["MDBList", "MDBList"])
                self.assertEqual([r["content"] for r in result], [TEXT, OTHER])

    def test_mdblist_cannot_restore_a_spoiler_flagged_by_trakt(self):
        http = FakeHttp(
            {("GET", MOVIE): [{"comment": TEXT, "spoiler": True}, {"comment": "[spoiler]" + OTHER + "[/spoiler]"}]}
        )
        direct = TraktReviews(http).lookup("movie", ["tt7"])["tt7"]
        mirror = [{"provider_id": 1, "content": TEXT.upper()}, {"provider_id": 1, "content": OTHER}]
        self.assertEqual(merge_reviews(direct, [], mirror), [])

    def test_cache_includes_media_type_and_suppresses_duplicates_across_jobs(self):
        http = FakeHttp({("GET", MOVIE): [{"comment": TEXT}], ("GET", SHOW): [{"comment": OTHER}]})
        source = TraktReviews(http)
        self.assertEqual(source.lookup("movie", ["tt7", "tt7", "not-an-id"])["tt7"].reviews[0].content, TEXT)
        source.lookup("movie", ["tt7"])
        self.assertEqual(source.lookup("show", ["tt7"])["tt7"].reviews[0].content, OTHER)
        self.assertEqual(http.calls, [("GET", path, {"limit": 40, "page": 1}) for path in (MOVIE, SHOW)])

    def test_uses_trakt_id_from_mdblist_only_when_imdb_missing(self):
        path = "/shows/111/comments/likes"
        http = FakeHttp({("GET", path): [{"comment": TEXT, "user": None, "user_rating": None}]})
        mdb = FakeHttp({("POST", "/tmdb/show"): [{"ids": {"tmdb": 7, "trakt": 111}}]})
        rows = [item(), item(8)]
        for row in rows:
            row["links"]["imdb"] = None
        SiteDetails(FakeHttp({}), mdb, trakt=TraktReviews(http)).enrich("show", rows)
        self.assertEqual([call[1] for call in http.calls], [path])
        self.assertEqual(rows[0]["details"]["reviews"][0]["author"], "Anônimo")
        self.assertEqual(rows[1]["details"]["reviews"], [])

    def test_failure_isolated_and_quota_or_denied_credentials_pause_remaining_calls(self):
        for status in (401, 403, 404, 429, 503, None):
            with self.subTest(status=status):

                def fail(_, code=status):
                    if code is None:
                        raise TimeoutError()
                    raise HttpError("GET", MOVIE, code, "private response")

                log = io.StringIO()
                http = FakeHttp({("GET", MOVIE): fail, ("GET", SHOW): [{"comment": TEXT}]})
                source = TraktReviews(http, json_logger(log))
                self.assertFalse(source.lookup("movie", ["tt7"])["tt7"].reviews)
                self.assertNotIn("private response", log.getvalue())
                result = source.lookup("show", ["tt7"])
                self.assertEqual(bool(result["tt7"].reviews), status not in (401, 403, 429))
