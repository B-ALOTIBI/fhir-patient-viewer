import unittest

from fhir_viewer import services
from fhir_viewer.errors import FhirHttpError, FhirInputError

from .fakes import FakeResponse, FakeSession, bundle, patient
from fhir_viewer.client import FhirClient

BASE = "https://example.org/fhir"


def client_for(handler):
    session = FakeSession(handler)
    return FhirClient(BASE, session=session), session


def condition(cid, pid):
    return {"resourceType": "Condition", "id": str(cid), "subject": {"reference": f"Patient/{pid}"}}


class ReferenceTests(unittest.TestCase):
    def test_subject_and_patient_fields_and_url_forms(self):
        ref = services.referenced_patient_id
        self.assertEqual(ref({"subject": {"reference": "Patient/12"}}), "12")
        self.assertEqual(ref({"patient": {"reference": "Patient/34"}}), "34")   # AllergyIntolerance
        self.assertEqual(ref({"subject": {"reference": "https://x.org/fhir/Patient/56"}}), "56")
        self.assertEqual(ref({"subject": {"reference": "Patient/78/_history/2"}}), "78")
        self.assertIsNone(ref({"subject": {"reference": "Group/9"}}))
        self.assertIsNone(ref({}))
        self.assertIsNone(ref({"subject": "Patient/1"}))


def full_patient(pid, given="Test", family="Person"):
    """A patient with enough information to not be flagged."""
    return patient(pid, given, family, gender="male", birthDate="1980-01-01")


def serve(pages, included=(), by_id=None, record_type="Condition"):
    """Serve `pages` of clinical records. `by_id` answers Patient?_id=... lookups."""
    def handler(url, params):
        if url.endswith("/Patient") and "_id" in params:
            wanted = params["_id"].split(",")
            return FakeResponse(bundle([p for p in (by_id or []) if p["id"] in wanted]))
        n = 0 if url.endswith("/" + record_type) else int(url.rsplit("page", 1)[1])
        nxt = f"{BASE}?page{n + 1}" if n + 1 < len(pages) else None
        return FakeResponse(bundle(pages[n], included=list(included), next_url=nxt))
    return handler


class FindTests(unittest.TestCase):
    def find(self, handler, kind="condition", **kw):
        client, session = client_for(handler)
        return services.find_patients_with_data(client, kind, **kw), session

    def test_pages_are_followed_so_counts_are_not_skewed_by_the_first_page(self):
        page1 = [condition(i, "1") for i in range(100)]
        page2 = [condition(100 + i, "2") for i in range(100)] + [condition(300 + i, "1") for i in range(50)]
        result, session = self.find(serve([page1, page2], [full_patient(1), full_patient(2)]),
                                    max_records=300)
        self.assertEqual(result.scanned, 250)
        self.assertEqual([(h.id, h.detail) for h in result.hits],
                         [("1", "150 condition records"), ("2", "100 condition records")])
        self.assertTrue(result.complete)
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[0][1]["_include"], "Condition:patient")

    def test_single_record_is_singular(self):
        result, _ = self.find(serve([[condition(1, "1")]], [full_patient(1)]))
        self.assertEqual(result.hits[0].detail, "1 condition record")

    def test_a_few_heavy_patients_cannot_fill_the_whole_scan(self):
        """Old behaviour: 250 + 50 records from two patients hid 22 other patients."""
        records = ([condition(i, 1) for i in range(250)] + [condition(1000 + i, 2) for i in range(50)]
                   + [condition(2000 + i, pid) for i, pid in enumerate(range(3, 25))])
        pages = [records[i:i + 100] for i in range(0, len(records), 100)]
        result, _ = self.find(serve(pages, [full_patient(p) for p in range(1, 25)]), top=20)
        self.assertEqual(len(result.hits), 20)

    def test_stops_scanning_once_enough_different_patients_are_found(self):
        pages = [[condition(i, i) for i in range(100)], [condition(500 + i, 500 + i) for i in range(100)]]
        result, session = self.find(serve(pages, [full_patient(i) for i in range(100)]), top=20)
        self.assertEqual(len(session.calls), 1)          # did not fetch page 2
        self.assertFalse(result.complete)                 # the server has more

    def test_stops_at_max_records(self):
        pages = [[condition(i * 100 + j, 1) for j in range(100)] for i in range(5)]
        result, session = self.find(serve(pages, [full_patient(1)]), max_records=200)
        self.assertEqual((result.scanned, len(session.calls), result.complete), (200, 2, False))

    def test_repeated_records_across_pages_are_counted_once(self):
        result, _ = self.find(serve([[condition(1, "1"), condition(2, "1")],
                                     [condition(2, "1"), condition(3, "1")]], [full_patient(1)]))
        self.assertEqual((result.scanned, result.hits[0].detail), (3, "3 condition records"))

    def test_entered_in_error_records_are_not_counted(self):
        mistake = dict(condition(9, "7"), verificationStatus={"coding": [{"code": "entered-in-error"}]})
        result, _ = self.find(serve([[mistake, condition(1, "8")]], [full_patient(7), full_patient(8)]))
        self.assertEqual([h.id for h in result.hits], ["8"])
        self.assertEqual(result.skipped_in_error, 1)

    def test_a_patient_whose_only_record_is_a_mistake_is_not_listed(self):
        mistake = dict(condition(9, "7"), verificationStatus={"coding": [{"code": "entered-in-error"}]})
        result, _ = self.find(serve([[mistake]], [full_patient(7)]))
        self.assertEqual(result.hits, [])

    def test_patients_missing_from_the_includes_are_looked_up_in_one_request(self):
        result, session = self.find(serve([[condition(1, "5"), condition(2, "6")]],
                                          included=[], by_id=[full_patient(5, "Ann", "Lee"),
                                                              full_patient(6, "Bob", "Ray")]))
        self.assertEqual(sorted(h.label.split("  ")[0] for h in result.hits), ["Ann Lee", "Bob Ray"])
        lookups = [c for c in session.calls if "_id" in c[1]]
        self.assertEqual(len(lookups), 1)

    def test_references_to_patients_that_do_not_exist_are_skipped_and_counted(self):
        """Old behaviour: 'Patient 99' was listed, ranked first, and gave a 404 when clicked."""
        records = [condition(1, 99), condition(2, 99), condition(3, 5)]
        result, _ = self.find(serve([records], included=[full_patient(5, "Real", "Person")]))
        self.assertEqual([h.id for h in result.hits], ["5"])
        self.assertEqual(result.missing_patients, 1)

    def test_a_failed_lookup_is_reported_as_unverified_not_as_missing(self):
        """We must not tell the user a patient 'doesn't exist' when we simply couldn't check."""
        def handler(url, params):
            if "_id" in params:
                return FakeResponse({}, status=500)
            return FakeResponse(bundle([condition(1, "5")], included=[full_patient(6)]))
        result, _ = self.find(handler)
        self.assertEqual((result.hits, result.missing_patients, result.unverified), ([], 0, 1))

    def test_dangling_references_cannot_stop_the_scan_before_enough_real_patients_are_found(self):
        """Old behaviour: 20 dangling ids on page 1 satisfied the stop rule, so Find returned 0
        patients although 20 real ones were waiting on page 2."""
        page1 = [condition(i, 1000 + i) for i in range(20)]                    # none of these exist
        page2 = [condition(100 + i, i) for i in range(20)]                     # 20 real patients
        real = [full_patient(i) for i in range(20)]

        def handler(url, params):
            if "_id" in params:
                wanted = params["_id"].split(",")
                return FakeResponse(bundle([p for p in real if p["id"] in wanted]))
            if url.endswith("/Condition"):
                return FakeResponse(bundle(page1, next_url=f"{BASE}?page1"))
            return FakeResponse(bundle(page2, included=real))
        result, session = self.find(handler, top=20)
        self.assertEqual(len(result.hits), 20)
        self.assertEqual(result.missing_patients, 20)
        self.assertEqual(sum(1 for url, _ in session.calls if "page1" in url), 1)

    def test_scanning_stops_as_soon_as_enough_REAL_patients_are_found(self):
        page1 = [condition(i, i) for i in range(25)] + [condition(500 + i, 9000 + i) for i in range(10)]
        pages = [page1, [condition(900 + i, 800 + i) for i in range(10)]]
        result, session = self.find(serve(pages, [full_patient(i) for i in range(25)]), top=20)
        self.assertEqual(len(result.hits), 20)
        self.assertEqual(len([c for c in session.calls if "page1" in c[0]]), 0)   # page 2 not fetched
        self.assertFalse(result.complete)

    def test_a_missing_patient_is_only_looked_up_once_across_pages(self):
        pages = [[condition(1, 99)], [condition(2, 99)], [condition(3, 5)]]
        result, session = self.find(serve(pages, [full_patient(5)], by_id=[]), top=5)
        lookups = [c[1]["_id"] for c in session.calls if "_id" in c[1]]
        self.assertEqual(lookups.count("99"), 1)
        self.assertEqual(result.missing_patients, 1)

    def test_lookups_are_chunked_so_urls_stay_short(self):
        records = [condition(i, 1000 + i) for i in range(120)]
        _, session = self.find(serve([records], by_id=[]), top=5)
        sizes = [len(c[1]["_id"].split(",")) for c in session.calls if "_id" in c[1]]
        self.assertEqual(sizes, [50, 50, 20])

    def test_an_unreadable_patient_reference_is_ignored(self):
        odd = [{"resourceType": "Condition", "id": "1", "subject": {"reference": "Group/9"}},
               {"resourceType": "Condition", "id": "2"},
               {"resourceType": "Condition", "id": "3", "subject": {"reference": 5}},
               condition(4, 7)]
        result, _ = self.find(serve([odd], [full_patient(7)]))
        self.assertEqual([h.id for h in result.hits], ["7"])

    def test_included_resources_that_are_not_patients_are_ignored(self):
        result, _ = self.find(serve([[condition(1, 7)]],
                                    [{"resourceType": "Organization", "id": "7"}, full_patient(7)]))
        self.assertEqual([h.id for h in result.hits], ["7"])

    def test_malformed_record_ids_do_not_crash_the_scan(self):
        records = [dict(condition(1, 7), id=["bad"]), dict(condition(2, 7), id=None), condition(3, 7)]
        result, _ = self.find(serve([records], [full_patient(7)]))
        self.assertEqual((result.scanned, result.hits[0].detail), (3, "3 condition records"))

    def test_vital_signs_are_searched_with_the_same_category_the_record_view_uses(self):
        """Old behaviour: Find searched every Observation but the record view only shows vitals."""
        obs = {"resourceType": "Observation", "id": "o1", "subject": {"reference": "Patient/3"}}
        result, session = self.find(serve([[obs]], [full_patient(3)], record_type="Observation"),
                                    kind="vitals")
        self.assertEqual(session.calls[0][1]["category"], "vital-signs")
        self.assertEqual(session.calls[0][1]["_include"], "Observation:patient")
        self.assertEqual(result.hits[0].detail, "1 vital signs record")

    def test_find_and_record_view_share_one_definition_of_each_record_type(self):
        record_client, record_session = client_for(RecordTests.handler())
        services.load_patient_record(record_client, "42")
        used = {(url.rsplit("/", 1)[1], tuple(sorted((k, v) for k, v in params.items()
                                                      if k not in ("patient", "_count"))))
                for url, params in record_session.calls if "/Patient/" not in url}
        defined = {(kind.resource_type, tuple(sorted(kind.params))) for kind in services.RECORD_KINDS}
        self.assertEqual(used, defined)

    def test_allergy_records_are_attributed_via_the_patient_field(self):
        allergy = {"resourceType": "AllergyIntolerance", "id": "a1", "patient": {"reference": "Patient/9"}}
        result, _ = self.find(serve([[allergy]], [full_patient(9)], record_type="AllergyIntolerance"),
                              kind="allergy")
        self.assertEqual([h.id for h in result.hits], ["9"])

    def test_hits_are_flagged_when_the_patient_has_little_or_no_information(self):
        records = [condition(i, i) for i in (1, 2, 3)]
        included = [{"resourceType": "Patient", "id": "1"},                       # empty
                    patient(2),                                                  # name only
                    full_patient(3)]
        result, _ = self.find(serve([records], included))
        by_id = {h.id: h for h in result.hits}
        self.assertEqual((by_id["1"].level, by_id["1"].flag), ("empty", "empty record"))
        self.assertEqual((by_id["2"].level, by_id["2"].flag), ("sparse", "sparse: only name"))
        self.assertEqual((by_id["3"].level, by_id["3"].flag), ("ok", None))

    # ---- the page budget follows max_records ----
    @staticmethod
    def stream(per_page, total, patient_ids=(1,)):
        """A server that sends `per_page` records per page, `total` records in all."""
        recs = [condition(i, patient_ids[i % len(patient_ids)]) for i in range(total)]
        pages = [recs[i:i + per_page] for i in range(0, len(recs), per_page)] or [[]]
        return serve(pages, [full_patient(p) for p in patient_ids])

    def test_the_page_budget_scales_with_max_records(self):
        self.assertEqual(services._page_budget(1000), 12)                 # the old default, unchanged
        self.assertEqual(services._page_budget(5000), 52)
        self.assertEqual(services._page_budget(1), 3)
        self.assertEqual(services._page_budget(10 ** 9), 200)             # politeness cap

    def test_a_larger_max_records_is_honoured(self):
        """Old behaviour: a fixed 12-page cap silently ended a max_records=5000 scan at 1200."""
        result, _ = self.find(self.stream(100, 9000), max_records=5000, top=20)
        self.assertEqual(result.scanned, 5000)
        self.assertEqual(result.stopped_by, "records")

    def test_short_pages_are_covered_by_the_slack_and_the_cap_is_reported(self):
        result, session = self.find(self.stream(50, 5000), max_records=1000, top=20)
        self.assertEqual((result.pages, result.scanned), (12, 600))
        self.assertEqual(result.stopped_by, "pages")                      # said out loud, not silent
        self.assertFalse(result.complete)

    def test_reaching_max_records_is_reported(self):
        result, _ = self.find(self.stream(100, 500), max_records=200, top=20)
        self.assertEqual((result.scanned, result.stopped_by, result.complete), (200, "records", False))

    def test_no_stop_reason_when_everything_was_scanned(self):
        result, _ = self.find(self.stream(100, 250), max_records=1000, top=20)
        self.assertEqual((result.scanned, result.stopped_by, result.complete), (250, None, True))

    def test_exactly_max_records_with_nothing_more_is_not_a_limit(self):
        result, _ = self.find(self.stream(100, 200), max_records=200, top=20)
        self.assertEqual((result.scanned, result.stopped_by, result.complete), (200, None, True))

    def test_no_stop_reason_when_enough_patients_were_found(self):
        result, _ = self.find(self.stream(100, 5000, tuple(range(1, 40))), max_records=1000, top=20)
        self.assertEqual((len(result.hits), result.stopped_by), (20, None))

    def test_id_less_records_repeated_across_pages_are_counted_once(self):
        anon = {"resourceType": "Condition", "subject": {"reference": "Patient/7"}}
        result, _ = self.find(serve([[dict(anon), dict(anon)], [dict(anon)]], [full_patient(7)]))
        self.assertEqual((result.scanned, result.hits[0].detail), (1, "1 condition record"))

    def test_unknown_record_type_is_rejected(self):
        client, _ = client_for(lambda u, p: FakeResponse(bundle()))
        with self.assertRaises(ValueError):
            services.find_patients_with_data(client, "banana")

    def test_kinds_can_be_looked_up_by_slug_or_label(self):
        self.assertEqual(services.record_kind("Vital signs").slug, "vitals")
        self.assertEqual(services.record_kind("vitals").resource_type, "Observation")
        self.assertEqual(services.record_kind(" ALLERGY ").resource_type, "AllergyIntolerance")


class SearchGuardTests(unittest.TestCase):
    def test_blank_names_are_refused_without_a_request(self):
        client, session = client_for(lambda url, params: FakeResponse(bundle([patient(1)])))
        for blank in ("", "   ", "\t\n", None):
            with self.assertRaises(FhirInputError):
                services.search_patients(client, blank)
        self.assertEqual(session.calls, [])

    def test_the_name_is_trimmed_before_it_is_sent(self):
        client, session = client_for(lambda url, params: FakeResponse(bundle([patient(1)])))
        services.search_patients(client, "  smith ")
        self.assertEqual(session.calls[0][1]["name"], "smith")


class SearchAndSampleTests(unittest.TestCase):
    def test_search_labels_and_completeness(self):
        found = [patient(1, "John", "Smith", gender="male", birthDate="1980-01-15"), patient(2)]
        client, session = client_for(lambda url, params: FakeResponse(bundle(found)))
        result = services.search_patients(client, "smith")
        self.assertEqual(result.hits[0].label, "John Smith  (male, 1980-01-15)")
        self.assertEqual(result.hits[1].label, "Test Person  (-, -)")
        self.assertTrue(result.complete)
        self.assertEqual(session.calls[0][1]["name"], "smith")

    def test_search_hits_are_flagged(self):
        found = [{"resourceType": "Patient", "id": "1"}, patient(2), full_patient(3)]
        client, _ = client_for(lambda url, params: FakeResponse(bundle(found)))
        flags = [h.flag for h in services.search_patients(client, "x").hits]
        self.assertEqual(flags, ["empty record", "sparse: only name", None])

    def test_sample_sorts_by_recent_and_passes_the_name(self):
        client, session = client_for(lambda url, params: FakeResponse(bundle([patient(1)])))
        sample = services.sample_patients(client, 100, "david")
        self.assertTrue(sample.sorted_by_recent)
        self.assertEqual((session.calls[0][1]["_sort"], session.calls[0][1]["name"]),
                         ("-_lastUpdated", "david"))

    def test_sample_retries_without_sort_when_the_server_says_400(self):
        def handler(url, params):
            return FakeResponse({}, status=400) if "_sort" in params else FakeResponse(bundle([patient(1)]))
        client, session = client_for(handler)
        sample = services.sample_patients(client, 100)
        self.assertFalse(sample.sorted_by_recent)
        self.assertEqual(len(sample.patients), 1)
        self.assertNotIn("_sort", session.calls[1][1])

    def test_sample_does_not_hide_other_http_errors(self):
        """Only a 400 on _sort may trigger the retry. A 500 on that request must surface:
        if the retry were too broad, the second (unsorted) request would succeed silently."""
        def handler(url, params):
            return FakeResponse({}, status=500) if "_sort" in params else FakeResponse(bundle([patient(1)]))
        client, session = client_for(handler)
        with self.assertRaises(FhirHttpError) as ctx:
            services.sample_patients(client, 100)
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(len(session.calls), 1)

    def test_sample_scope_flags(self):
        client, _ = client_for(lambda url, params: FakeResponse(bundle([patient(i) for i in range(5)])))
        self.assertTrue(services.sample_patients(client, 100).complete)       # 5 < 100
        self.assertTrue(services.sample_patients(client, 5).complete)         # exactly 5, no next link


class RecordTests(unittest.TestCase):
    @staticmethod
    def handler(failing=None, missing=False):
        def handle(url, params):
            if url.endswith("/Patient/42"):
                return FakeResponse({}, status=404) if missing else FakeResponse(patient(42, "Jane", "Doe"))
            for rtype in ("Condition", "MedicationRequest", "MedicationStatement",
                          "AllergyIntolerance", "Observation"):
                if url.endswith("/" + rtype):
                    if rtype == failing:
                        return FakeResponse({}, status=500)
                    return FakeResponse(bundle([{"resourceType": rtype, "id": "1"}]))
            return FakeResponse({}, status=404)
        return handle

    def test_all_sections_load(self):
        client, session = client_for(self.handler())
        record = services.load_patient_record(client, "42")
        self.assertEqual(record.patient["id"], "42")
        for section in (record.conditions, record.medications, record.medication_statements,
                        record.allergies, record.vitals):
            self.assertEqual(len(section.resources), 1)
            self.assertIsNone(section.error)
        queries = {url.rsplit("/", 1)[1]: params for url, params in session.calls if "/Patient/" not in url}
        self.assertEqual(queries["Observation"]["category"], "vital-signs")
        self.assertTrue(all(q["patient"] == "42" for q in queries.values()))

    def test_one_failing_section_does_not_break_the_others(self):
        client, _ = client_for(self.handler(failing="AllergyIntolerance"))
        record = services.load_patient_record(client, "42")
        self.assertIn("HTTP 500", record.allergies.error)
        self.assertEqual(len(record.conditions.resources), 1)
        self.assertIsNone(record.conditions.error)

    def test_unknown_patient_raises_a_404(self):
        client, _ = client_for(self.handler(missing=True))
        with self.assertRaises(FhirHttpError) as ctx:
            services.load_patient_record(client, "42")
        self.assertEqual(ctx.exception.status, 404)

    def test_truncated_section_is_flagged(self):
        def handle(url, params):
            if url.endswith("/Patient/42"):
                return FakeResponse(patient(42))
            if url.endswith("/Observation"):
                return FakeResponse(bundle([{"resourceType": "Observation", "id": str(i)} for i in range(3)],
                                           next_url=f"{BASE}?page1"))
            return FakeResponse(bundle())
        client, _ = client_for(handle)
        record = services.load_patient_record(client, "42", limit=3)
        self.assertTrue(record.vitals.truncated)
        self.assertFalse(record.conditions.truncated)


if __name__ == "__main__":
    unittest.main()
