import unittest

import requests

from fhir_viewer.client import FhirClient
from fhir_viewer.errors import (FhirFormatError, FhirHttpError, FhirInputError,
                                FhirNetworkError, friendly_message)

from .fakes import FakeResponse, FakeSession, bundle, patient

BASE = "https://example.org/fhir"


def client_for(handler):
    session = FakeSession(handler)
    return FhirClient(BASE, session=session), session


def pages_handler(pages):
    """Serve `pages` (list of lists of resources) with next links; page 1 is the search URL."""
    def handler(url, params):
        index = 0 if url == f"{BASE}/Patient" else int(url.rsplit("page", 1)[1])
        resources = pages[index]
        nxt = f"{BASE}?page{index + 1}" if index + 1 < len(pages) else None
        return FakeResponse(bundle(resources, next_url=nxt))
    return handler


def many(start, count):
    return [patient(i) for i in range(start, start + count)]


class CollectTests(unittest.TestCase):
    def test_follows_next_links_until_the_limit(self):
        client, session = client_for(pages_handler([many(0, 100), many(100, 100), many(200, 100)]))
        found = client.collect("Patient", limit=250)
        self.assertEqual(len(found.matches), 250)
        self.assertFalse(found.complete)           # more exist beyond 250
        self.assertEqual(found.pages, 3)

    def test_exactly_limit_results_and_no_next_link_is_complete(self):
        """The boundary case: n results exist and n were requested."""
        client, _ = client_for(pages_handler([many(0, 50)]))
        found = client.collect("Patient", limit=50)
        self.assertEqual(len(found.matches), 50)
        self.assertTrue(found.complete)

    def test_exactly_limit_results_but_server_has_more_is_not_complete(self):
        client, _ = client_for(pages_handler([many(0, 50), many(50, 10)]))
        found = client.collect("Patient", limit=50)
        self.assertEqual(len(found.matches), 50)
        self.assertFalse(found.complete)

    def test_fewer_than_limit_is_complete(self):
        client, _ = client_for(pages_handler([many(0, 3)]))
        found = client.collect("Patient", limit=100)
        self.assertEqual((len(found.matches), found.complete), (3, True))

    def test_overshoot_is_trimmed_and_marked_incomplete(self):
        client, _ = client_for(pages_handler([many(0, 100), many(100, 100)]))
        found = client.collect("Patient", limit=150)
        self.assertEqual(len(found.matches), 150)
        self.assertFalse(found.complete)

    def test_max_pages_stops_paging_and_is_incomplete(self):
        client, session = client_for(pages_handler([many(i * 10, 10) for i in range(10)]))
        found = client.collect("Patient", limit=1000, max_pages=3)
        self.assertEqual((found.pages, len(found.matches), found.complete), (3, 30, False))
        self.assertEqual(len(session.calls), 3)

    def test_duplicates_across_pages_are_removed(self):
        client, _ = client_for(pages_handler([many(0, 5), many(3, 5)]))
        found = client.collect("Patient", limit=100)
        self.assertEqual(len(found.matches), 8)

    def test_empty_result(self):
        client, _ = client_for(lambda url, params: FakeResponse(bundle()))
        found = client.collect("Patient", limit=10)
        self.assertEqual((found.matches, found.complete), ([], True))

    def test_count_param_is_capped_at_the_page_size(self):
        client, session = client_for(pages_handler([many(0, 1)]))
        client.collect("Patient", limit=500)
        self.assertEqual(session.calls[0][1]["_count"], 100)
        client.collect("Patient", limit=20)
        self.assertEqual(session.calls[1][1]["_count"], 20)

    def test_matches_and_included_are_separated(self):
        resources = {"match": [{"resourceType": "Condition", "id": "c1"}],
                     "include": [patient("p1")]}
        client, _ = client_for(lambda url, params: FakeResponse(
            bundle(resources["match"], included=resources["include"])))
        found = client.collect("Condition", limit=10)
        self.assertEqual([m["id"] for m in found.matches], ["c1"])
        self.assertEqual([i["id"] for i in found.included], ["p1"])


class OversizedAndMisbehavingServerTests(unittest.TestCase):
    """Servers that ignore _count, send enormous bodies, or page in circles."""

    def test_a_server_that_ignores_count_and_sends_everything_in_one_page(self):
        client, session = client_for(lambda url, params: FakeResponse(bundle(many(0, 5000))))
        found = client.collect("Patient", limit=100)
        self.assertEqual(len(found.matches), 100)
        self.assertFalse(found.complete)          # we know 4900 more exist, even with no next link
        self.assertEqual(len(session.calls), 1)

    def test_oversized_page_that_is_exactly_the_limit_is_complete(self):
        client, _ = client_for(lambda url, params: FakeResponse(bundle(many(0, 100))))
        found = client.collect("Patient", limit=100)
        self.assertEqual((len(found.matches), found.complete), (100, True))

    def test_one_more_than_the_limit_and_no_next_link_is_incomplete(self):
        client, _ = client_for(lambda url, params: FakeResponse(bundle(many(0, 101))))
        found = client.collect("Patient", limit=100)
        self.assertEqual((len(found.matches), found.complete), (100, False))

    def test_duplicates_do_not_make_a_short_result_look_oversized(self):
        client, _ = client_for(lambda url, params: FakeResponse(bundle(many(0, 3) + many(0, 3))))
        found = client.collect("Patient", limit=5)
        self.assertEqual((len(found.matches), found.complete), (3, True))

    def test_an_oversized_response_is_refused_before_parsing(self):
        session = FakeSession(lambda url, params: FakeResponse(raw=b"x" * 5000))
        client = FhirClient(BASE, session=session, max_response_bytes=1000)
        with self.assertRaises(FhirFormatError) as ctx:
            client.get_json(f"{BASE}/Patient")
        self.assertIn("larger than", str(ctx.exception))

    def test_a_large_declared_content_length_is_refused_without_reading_the_body(self):
        class Unreadable(FakeResponse):
            def iter_content(self, chunk_size=1):
                raise AssertionError("the body should not have been read")
        session = FakeSession(lambda url, params: Unreadable({}, headers={"Content-Length": "999999999"}))
        client = FhirClient(BASE, session=session, max_response_bytes=1000)
        with self.assertRaises(FhirFormatError):
            client.get_json(f"{BASE}/Patient")

    def test_a_garbage_content_length_falls_back_to_counting_bytes(self):
        session = FakeSession(lambda url, params: FakeResponse(raw=b"x" * 5000,
                                                               headers={"Content-Length": "lots"}))
        client = FhirClient(BASE, session=session, max_response_bytes=1000)
        with self.assertRaises(FhirFormatError):
            client.get_json(f"{BASE}/Patient")

    def test_a_response_just_under_the_limit_is_read(self):
        payload = {"resourceType": "Bundle", "entry": []}
        raw = __import__("json").dumps(payload).encode()
        client = FhirClient(BASE, session=FakeSession(lambda u, p: FakeResponse(raw=raw)),
                            max_response_bytes=len(raw))
        self.assertEqual(client.get_json(f"{BASE}/Patient"), payload)

    def test_a_huge_error_body_does_not_hide_the_http_status(self):
        session = FakeSession(lambda url, params: FakeResponse(raw=b"y" * 500_000, status=500))
        error = None
        try:
            FhirClient(BASE, session=session).get_json(f"{BASE}/Patient")
        except FhirHttpError as e:
            error = e
        self.assertEqual((error.status, error.detail), (500, ""))

    def test_a_connection_that_drops_midstream_is_a_network_error(self):
        resp = FakeResponse(raw=b"{" + b" " * 200000, fail_midstream=requests.exceptions.ChunkedEncodingError())
        client, _ = client_for(lambda url, params: resp)
        with self.assertRaises(FhirNetworkError):
            client.get_json(f"{BASE}/Patient")

    def test_the_response_is_streamed_and_always_closed(self):
        client, session = client_for(lambda url, params: FakeResponse({"resourceType": "Bundle"}))
        client.get_json(f"{BASE}/Patient")
        self.assertEqual(session.streams, [True])
        self.assertTrue(session.responses[0].closed)
        client, session = client_for(lambda url, params: FakeResponse({}, status=500))
        with self.assertRaises(FhirHttpError):
            client.get_json(f"{BASE}/Patient")

    def test_failed_responses_are_closed_too(self):
        bad = FakeResponse({}, status=503)
        client, _ = client_for(lambda url, params: bad)
        with self.assertRaises(FhirHttpError):
            client.get_json(f"{BASE}/Patient")
        self.assertTrue(bad.closed)

    def test_a_next_link_pointing_back_at_itself_is_detected(self):
        loop = bundle(many(0, 2), next_url=f"{BASE}?same")
        client, session = client_for(lambda url, params: FakeResponse(loop))
        with self.assertRaises(FhirFormatError) as ctx:
            client.collect("Patient", limit=100000)
        self.assertIn("loop", str(ctx.exception))
        self.assertLessEqual(len(session.calls), 3)            # gave up at once, not after 50 pages

    def test_a_two_page_cycle_is_detected(self):
        def handler(url, params):
            nxt = f"{BASE}?b" if not url.endswith("?b") else f"{BASE}?a"
            return FakeResponse(bundle(many(0, 1), next_url=nxt))
        client, _ = client_for(handler)
        with self.assertRaises(FhirFormatError):
            client.collect("Patient", limit=100000)

    def test_a_long_legitimate_chain_of_pages_is_not_mistaken_for_a_loop(self):
        client, _ = client_for(pages_handler([many(i * 10, 10) for i in range(30)]))
        found = client.collect("Patient", limit=1000)
        self.assertEqual((len(found.matches), found.complete), (300, True))

    def test_limit_must_be_positive(self):
        client, session = client_for(lambda url, params: FakeResponse(bundle()))
        for bad in (0, -5):
            with self.assertRaises(ValueError):
                client.collect("Patient", limit=bad)
        self.assertEqual(session.calls, [])

    def test_resources_with_malformed_ids_do_not_crash_deduplication(self):
        odd = [{"resourceType": "Patient", "id": ["x"]}, {"resourceType": "Patient", "id": {"a": 1}},
               {"resourceType": "Patient", "id": True}, {"resourceType": "Patient"},
               {"resourceType": "Patient", "id": None}]
        client, _ = client_for(lambda url, params: FakeResponse(bundle(odd)))
        self.assertEqual(len(client.collect("Patient", limit=50).matches), 5)   # all kept: all differ

    def test_a_repeated_page_of_id_less_records_is_deduplicated_by_content(self):
        anon = lambda n: {"resourceType": "Condition", "code": {"text": f"C{n}"}}      # no id at all
        pages = [[anon(1), anon(2)], [anon(1), anon(2), anon(3)]]
        def handler(url, params):
            n = 0 if url.endswith("/Condition") else 1
            return FakeResponse(bundle(pages[n], next_url=f"{BASE}?page1" if n == 0 else None))
        client, _ = client_for(handler)
        found = client.collect("Condition", limit=50)
        self.assertEqual(sorted(r["code"]["text"] for r in found.matches), ["C1", "C2", "C3"])

    def test_id_less_resources_with_different_content_are_not_merged(self):
        a = {"resourceType": "Patient", "name": [{"family": "A"}]}
        b = {"resourceType": "Patient", "name": [{"family": "B"}]}
        client, _ = client_for(lambda url, params: FakeResponse(bundle([a, b, a])))
        self.assertEqual(len(client.collect("Patient", limit=50).matches), 2)

    def test_the_same_id_on_different_resource_types_is_not_a_duplicate(self):
        from fhir_viewer.client import resource_identity
        self.assertNotEqual(resource_identity({"resourceType": "Patient", "id": "1"}),
                            resource_identity({"resourceType": "Condition", "id": "1"}))

    def test_identity_ignores_key_order_for_id_less_resources(self):
        from fhir_viewer.client import resource_identity
        self.assertEqual(resource_identity({"resourceType": "X", "a": 1, "b": 2}),
                         resource_identity({"b": 2, "a": 1, "resourceType": "X"}))

    def test_numeric_and_string_ids_still_deduplicate(self):
        dupes = [{"resourceType": "Patient", "id": 5}, {"resourceType": "Patient", "id": 5},
                 {"resourceType": "Patient", "id": "5"}]
        client, _ = client_for(lambda url, params: FakeResponse(bundle(dupes)))
        self.assertEqual(len(client.collect("Patient", limit=50).matches), 2)


class IdValidationTests(unittest.TestCase):
    def test_ids_with_paths_or_odd_characters_are_rejected_without_a_request(self):
        client, session = client_for(lambda url, params: FakeResponse({"resourceType": "Patient"}))
        for bad in ["1/_history/2", "../Condition/1", "1?x=y", "", "a b", "x" * 65, "ا", "1#frag"]:
            with self.assertRaises(FhirInputError, msg=bad):
                client.read("Patient", bad)
        self.assertEqual(session.calls, [])

    def test_valid_ids_are_accepted(self):
        client, session = client_for(lambda url, params: FakeResponse({"resourceType": "Patient"}))
        for good in ["1", "abc-1.2", "A" * 64, "123e4567-e89b-12d3-a456-426614174000"]:
            self.assertEqual(client.read("Patient", good), {"resourceType": "Patient"})


class SafetyTests(unittest.TestCase):
    def test_next_link_to_another_host_is_refused(self):
        evil = bundle(many(0, 1), next_url="https://evil.example.net/fhir?x=1")
        client, session = client_for(lambda url, params: FakeResponse(evil))
        with self.assertRaises(FhirFormatError):
            client.collect("Patient", limit=500)
        self.assertEqual(len(session.calls), 1)     # never fetched the foreign URL

    def test_http_next_link_is_upgraded_to_https(self):
        seen = []

        def handler(url, params):
            seen.append(url)
            if url == f"{BASE}/Patient":
                return FakeResponse(bundle(many(0, 1), next_url="http://example.org/fhir?page1"))
            return FakeResponse(bundle(many(1, 1)))
        client, _ = client_for(handler)
        client.collect("Patient", limit=500)
        self.assertTrue(seen[1].startswith("https://"))

    def test_non_bundle_response_is_a_format_error(self):
        client, _ = client_for(lambda url, params: FakeResponse({"resourceType": "Patient"}))
        with self.assertRaises(FhirFormatError):
            client.collect("Patient", limit=10)


class ErrorMappingTests(unittest.TestCase):
    def raises(self, response, exc_type):
        client, _ = client_for(lambda url, params: response)
        with self.assertRaises(exc_type) as ctx:
            client.get_json(f"{BASE}/Patient")
        return ctx.exception

    def test_timeout_and_connection_errors(self):
        self.assertIn("timed out", str(self.raises(requests.Timeout(), FhirNetworkError)))
        self.assertIn("connect", str(self.raises(requests.ConnectionError(), FhirNetworkError)))
        self.raises(requests.RequestException(), FhirNetworkError)

    def test_http_status_errors(self):
        error = self.raises(FakeResponse({}, status=429), FhirHttpError)
        self.assertEqual(error.status, 429)
        self.assertIn("rate-limiting", friendly_message(error))
        self.assertIn("problem", friendly_message(self.raises(FakeResponse({}, status=503), FhirHttpError)))

    def test_operation_outcome_detail_is_surfaced(self):
        outcome = {"resourceType": "OperationOutcome",
                   "issue": [{"diagnostics": "Unknown search parameter 'foo'"}]}
        error = self.raises(FakeResponse(outcome, status=400), FhirHttpError)
        self.assertIn("Unknown search parameter", friendly_message(error))

    def test_invalid_json_and_wrong_shape(self):
        self.raises(FakeResponse(bad_json=True), FhirFormatError)
        self.raises(FakeResponse([1, 2, 3]), FhirFormatError)

    def test_read_returns_none_for_404_and_410_but_raises_others(self):
        client, _ = client_for(lambda url, params: FakeResponse({}, status=404))
        self.assertIsNone(client.read("Patient", "1"))
        client, _ = client_for(lambda url, params: FakeResponse({}, status=410))
        self.assertIsNone(client.read("Patient", "1"))
        client, _ = client_for(lambda url, params: FakeResponse({}, status=500))
        with self.assertRaises(FhirHttpError):
            client.read("Patient", "1")

    def test_read_rejects_the_wrong_resource_type(self):
        client, _ = client_for(lambda url, params: FakeResponse({"resourceType": "Condition"}))
        with self.assertRaises(FhirFormatError):
            client.read("Patient", "1")

    def test_friendly_message_punctuation(self):
        detail = FhirHttpError(400, "The server returned HTTP 400", detail="Bad parameter.")
        self.assertEqual(friendly_message(detail),
                         "The server returned HTTP 400: Bad parameter. "
                         "The server rejected the query. Try a simpler search.")
        self.assertEqual(friendly_message(FhirHttpError(418, "Teapot")), "Teapot.")
        self.assertEqual(friendly_message(FhirFormatError("Odd...")).count("..."), 0)

    def test_friendly_message_for_unexpected_errors(self):
        self.assertIn("Unexpected error (KeyError)", friendly_message(KeyError("x")))


if __name__ == "__main__":
    unittest.main()
