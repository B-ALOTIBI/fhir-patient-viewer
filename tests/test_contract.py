"""Contract tests: facts that must be true of ANY FHIR server.

They always run against the in-memory server in tests/fake_server.py. To run the very same
checks against the public sandbox (it needs a network, and results depend on the server's data):

    Windows (cmd):         set FHIR_LIVE=1
    Windows (PowerShell):  $env:FHIR_LIVE = "1"
    then:                  py -m unittest tests.test_contract -v

Optional: FHIR_BASE (another FHIR R4 server) and FHIR_NAME (a surname that exists there).
A network failure SKIPS a live test instead of failing it. A failure is a real finding.
"""
import os
import unittest

from fhir_viewer import parsing as P
from fhir_viewer import quality, reports, services
from fhir_viewer.client import FhirClient
from fhir_viewer.config import DEFAULT_BASE_URL, FIND_TOP, SEARCH_LIMIT
from fhir_viewer.errors import FhirNetworkError

from .fake_server import FakeFhirServer
from .fakes import patient

SECTION_OF = {"condition": "conditions", "vitals": "vitals", "medication-request": "medications",
              "medication-statement": "medication_statements", "allergy": "allergies"}


# ----------------------------------------------------------------------------------------
# A demo dataset with the awkward cases a real server has
# ----------------------------------------------------------------------------------------
def full(pid, given, family, **extra):
    return patient(pid, given, family, gender="female", birthDate="1985-04-12", **extra)


def build_demo_server() -> FakeFhirServer:
    server = FakeFhirServer(max_count=50)
    for i in range(1, 7):
        server.add(full(i, f"Ann{i}", "Smith"))                       # six Smiths
    for i in range(7, 38):
        server.add(full(i, f"Pat{i}", f"Family{i}"))
    server.add({"resourceType": "Patient", "id": "38"},                          # empty
               patient(39, "Solo", "Flag"),                                      # name only
               {"resourceType": "Patient", "id": "40", "gender": "male"},        # gender only
               full(41, "Twin", "Duplicate"), full(42, "Twin", "Duplicate"))     # duplicates
    n = 0

    def rid():
        nonlocal n
        n += 1
        return f"r{n}"

    for pid in range(1, 26):                                                     # conditions
        for k in range(1 + pid % 3):
            server.add({"resourceType": "Condition", "id": rid(), "code": {"text": f"Cond{k}"},
                        "subject": {"reference": f"Patient/{pid}"}})
    for pid in (900, 901, 902):                                                  # dangling references
        server.add({"resourceType": "Condition", "id": rid(), "code": {"text": "Orphan"},
                    "subject": {"reference": f"Patient/{pid}"}})
    server.add({"resourceType": "Condition", "id": rid(), "code": {"text": "Mistake"},
                "subject": {"reference": "Patient/26"},
                "verificationStatus": {"coding": [{"code": "entered-in-error"}]}})
    for pid in range(1, 11):                                                     # vital signs
        server.add({"resourceType": "Observation", "id": rid(), "code": {"text": "Heart rate"},
                    "category": [{"coding": [{"code": "vital-signs"}]}],
                    "valueQuantity": {"value": 70 + pid, "unit": "bpm"},
                    "effectiveDateTime": f"2025-01-{pid:02d}", "subject": {"reference": f"Patient/{pid}"}})
    for pid in range(11, 21):                                                    # labs only: NOT vitals
        server.add({"resourceType": "Observation", "id": rid(), "code": {"text": "Glucose"},
                    "category": [{"coding": [{"code": "laboratory"}]}],
                    "valueQuantity": {"value": 5, "unit": "mmol/L"},
                    "subject": {"reference": f"Patient/{pid}"}})
    for pid in range(1, 6):
        server.add({"resourceType": "MedicationRequest", "id": rid(), "status": "active",
                    "medicationCodeableConcept": {"text": "Aspirin"},
                    "subject": {"reference": f"Patient/{pid}"}})
    for pid in range(3, 9):                                                      # uses `patient`, not `subject`
        server.add({"resourceType": "AllergyIntolerance", "id": rid(), "code": {"text": "Penicillin"},
                    "patient": {"reference": f"Patient/{pid}"}})
    return server


# ----------------------------------------------------------------------------------------
# The contract
# ----------------------------------------------------------------------------------------
class ServerContract:
    """Mixed into a TestCase that provides `client` and `search_name`."""

    expect_name_hits = False    # the fake server has Smiths for certain; a live one may not

    def guarded(self, function, *args, **kwargs):
        try:
            return function(*args, **kwargs)
        except FhirNetworkError as error:
            self.skipTest(f"server unreachable ({error})")

    def test_name_search_results_are_well_formed(self):
        result = self.guarded(services.search_patients, self.client, self.search_name)
        if self.expect_name_hits:
            self.assertTrue(result.hits)
        self.assertLessEqual(len(result.hits), SEARCH_LIMIT)
        if not result.complete:
            self.assertEqual(len(result.hits), SEARCH_LIMIT)
        for hit in result.hits:
            self.assertTrue(hit.id and hit.label)
            self.assertIn(hit.level, ("empty", "sparse", "ok"))
            self.assertEqual(hit.level == "ok", hit.flag is None)

    def test_every_listed_patient_really_exists(self):
        """The old Find listed references to deleted patients, which then 404'd when clicked."""
        for kind in services.RECORD_KINDS:
            result = self.guarded(services.find_patients_with_data, self.client, kind)
            self.assertLessEqual(len(result.hits), FIND_TOP, kind.slug)
            counts = [int(hit.detail.split()[0]) for hit in result.hits]
            self.assertEqual(counts, sorted(counts, reverse=True), kind.slug)
            self.assertTrue(all(c >= 1 for c in counts), kind.slug)
            for hit in result.hits[:3]:
                found = self.guarded(self.client.read, "Patient", hit.id)
                self.assertIsNotNone(found, f"{kind.slug}: {hit.id} is listed but does not exist")

    def test_find_and_the_record_view_agree(self):
        """A patient listed under a record type must show records of that type when opened."""
        for kind in services.RECORD_KINDS:
            result = self.guarded(services.find_patients_with_data, self.client, kind)
            for hit in result.hits[:2]:
                record = self.guarded(services.load_patient_record, self.client, hit.id)
                section = getattr(record, SECTION_OF[kind.slug])
                self.assertIsNone(section.error, f"{kind.slug}/{hit.id}")
                self.assertTrue(any(not P.is_entered_in_error(r) for r in section.resources),
                                f"{hit.id} is listed under {kind.label} but opens with none")

    def test_a_record_report_renders_for_a_found_patient(self):
        result = self.guarded(services.find_patients_with_data, self.client, "condition")
        if not result.hits:
            self.skipTest("the server returned no patients with conditions")
        record = self.guarded(services.load_patient_record, self.client, result.hits[0].id)
        text = reports.pieces_to_text(reports.build_patient_report(record))
        self.assertIn(P.display_name(record.patient), text)
        self.assertIn("Conditions (", text)

    def test_sample_and_quality_report_are_internally_consistent(self):
        sample = self.guarded(services.sample_patients, self.client, 60)
        self.assertLessEqual(len(sample.patients), 60)
        self.assertTrue(all(p.get("resourceType") == "Patient" for p in sample.patients))
        stats = quality.analyze_patients(sample.patients, complete_set=sample.complete)
        self.assertEqual(stats.total, len(sample.patients))
        self.assertEqual(sum(stats.id_styles.values()), stats.total)
        self.assertLessEqual(stats.core_complete, stats.total)
        self.assertLessEqual(stats.empty_records + stats.sparse_records, stats.total)
        ids = {str(p.get("id")) for p in sample.patients}
        for group in stats.duplicates.groups:
            self.assertGreaterEqual(len(group.patient_ids), 2)
            self.assertTrue(set(group.patient_ids) <= ids)
            self.assertIn(group.confidence, ("high", "medium"))
            self.assertTrue(group.reasons)
        self.assertLessEqual(stats.duplicates.patients_involved, stats.total)
        text = reports.pieces_to_text(reports.build_quality_report(stats))
        self.assertIn("Data quality report", text)

    def test_a_name_search_and_its_quality_sample_cover_the_same_patients(self):
        """If a name search returned EVERY match, the quality sample for that name is the same set."""
        found = self.guarded(services.search_patients, self.client, self.search_name, 30)
        sample = self.guarded(services.sample_patients, self.client, 30, self.search_name)
        if not found.complete:
            self.skipTest("more than 30 matches: the two lists are different slices")
        self.assertEqual({h.id for h in found.hits}, {str(p["id"]) for p in sample.patients})
        self.assertTrue(sample.complete)


# ----------------------------------------------------------------------------------------
# Run against the in-memory server (always)
# ----------------------------------------------------------------------------------------
class FakeServerContract(ServerContract, unittest.TestCase):
    expect_name_hits = True
    search_name = "smith"

    def setUp(self):
        self.server = build_demo_server()
        self.client = FhirClient(self.server.base, session=self.server.session())


class FakeServerScenarios(unittest.TestCase):
    """Things only a server we control can prove."""

    def setUp(self):
        self.server = build_demo_server()
        self.client = FhirClient(self.server.base, session=self.server.session())

    def hits(self, kind, **kwargs):
        return services.find_patients_with_data(self.client, kind, **kwargs)

    def test_dangling_references_are_skipped_and_counted(self):
        result = self.hits("condition", top=50)
        self.assertEqual(result.missing_patients, 3)
        self.assertFalse({"900", "901", "902"} & {h.id for h in result.hits})

    def test_entered_in_error_only_patients_are_not_listed(self):
        result = self.hits("condition", top=50)
        self.assertNotIn("26", {h.id for h in result.hits})
        self.assertEqual(result.skipped_in_error, 1)

    def test_lab_only_patients_are_not_listed_under_vital_signs(self):
        ids = {h.id for h in self.hits("vitals", top=50).hits}
        self.assertEqual(ids, {str(i) for i in range(1, 11)})
        self.assertFalse(ids & {str(i) for i in range(11, 21)})

    def test_allergies_are_found_through_the_patient_field(self):
        ids = {h.id for h in self.hits("allergy", top=50).hits}
        self.assertEqual(ids, {str(i) for i in range(3, 9)})

    def test_a_server_that_caps_pages_below_the_requested_size_still_works(self):
        result = self.hits("condition", top=50)
        self.assertEqual(len(result.hits), 25)
        self.assertGreater(result.pages, 1)               # 100 asked, 50 served: several pages
        self.assertIsNone(result.stopped_by)
        self.assertTrue(result.complete)

    def test_search_by_name_finds_the_smiths_and_flags_poor_records(self):
        self.assertEqual(len(services.search_patients(self.client, "smith").hits), 6)
        flagged = {h.id: h.flag for h in services.search_patients(self.client, "solo").hits}
        self.assertEqual(flagged, {"39": "sparse: only name"})

    def test_duplicates_are_found_in_a_sample(self):
        sample = services.sample_patients(self.client, 100)
        stats = quality.analyze_patients(sample.patients)
        groups = [g.patient_ids for g in stats.duplicates.groups]
        self.assertIn(("41", "42"), groups)

    def test_empty_and_sparse_records_are_counted_in_a_sample(self):
        stats = quality.analyze_patients(services.sample_patients(self.client, 100).patients)
        self.assertEqual((stats.empty_records, stats.sparse_records), (1, 2))   # 38 | 39, 40

    def test_unknown_patient_gives_a_404_error(self):
        from fhir_viewer.errors import FhirHttpError
        with self.assertRaises(FhirHttpError) as ctx:
            services.load_patient_record(self.client, "9999")
        self.assertEqual(ctx.exception.status, 404)

    def test_every_request_the_stack_makes_is_a_normal_fhir_search(self):
        services.find_patients_with_data(self.client, "vitals")
        services.load_patient_record(self.client, "1")
        services.sample_patients(self.client, 50)
        for url, params in self.server.requests:
            self.assertTrue(url.startswith(self.server.base), url)
            self.assertNotIn("TODO", str(params))


# ----------------------------------------------------------------------------------------
# Run against a live server (only on request)
# ----------------------------------------------------------------------------------------
@unittest.skipUnless(os.environ.get("FHIR_LIVE") == "1", "set FHIR_LIVE=1 to run against a live server")
class LiveServerContract(ServerContract, unittest.TestCase):
    search_name = os.environ.get("FHIR_NAME", "smith")

    def setUp(self):
        self.client = FhirClient(os.environ.get("FHIR_BASE", DEFAULT_BASE_URL), timeout=60)


if __name__ == "__main__":
    unittest.main()
