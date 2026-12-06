import unittest
from datetime import date

from fhir_viewer import quality, reports
from fhir_viewer.services import PatientRecord, Section

from .fakes import patient

TODAY = date(2026, 12, 5)
text = reports.pieces_to_text


def record(patient_resource=None, **sections):
    empty = {name: Section() for name in
             ("conditions", "medications", "medication_statements", "allergies", "vitals")}
    empty.update(sections)
    return PatientRecord(patient=patient_resource or patient(1, "Jane", "Doe"), **empty)


def obs(when_key, when, label, value, unit="bpm", **extra):
    return {"resourceType": "Observation", "code": {"text": label}, when_key: when,
            "valueQuantity": {"value": value, "unit": unit}, **extra}


class PatientReportTests(unittest.TestCase):
    def test_header_shows_partial_birth_dates_as_an_age_range(self):
        out = text(reports.build_patient_report(
            record(patient(1, "Jane", "Doe", gender="female", birthDate="1997")), TODAY))
        self.assertIn("Born: 1997 (age 28-29)", out)

    def test_header_handles_missing_and_invalid_birth_dates(self):
        self.assertIn("Born: -", text(reports.build_patient_report(record(), TODAY)))
        bad = text(reports.build_patient_report(record(patient(1, birthDate="1990-02-31")), TODAY))
        self.assertIn("Born: invalid date", bad)
        self.assertNotIn("age", bad)

    def test_nameless_patient_and_empty_sections(self):
        out = text(reports.build_patient_report(record({"resourceType": "Patient", "id": "9"}), TODAY))
        self.assertIn("(no name)", out)
        self.assertEqual(out.count("none on record"), 4)

    def test_entered_in_error_records_are_hidden_and_counted(self):
        conditions = Section([
            {"code": {"text": "Asthma"}},
            {"code": {"text": "Mistake"}, "verificationStatus": {"coding": [{"code": "entered-in-error"}]}}])
        out = text(reports.build_patient_report(record(conditions=conditions), TODAY))
        self.assertIn("Conditions (1)", out)
        self.assertIn("Asthma", out)
        self.assertNotIn("Mistake", out)
        self.assertIn("1 entry marked entered-in-error hidden", out)

    def test_condition_labels_onset_and_recorded_differently(self):
        conditions = Section([{"code": {"text": "A"}, "onsetDateTime": "2019-04-01"},
                              {"code": {"text": "B"}, "recordedDate": "2020-01-01"}])
        out = text(reports.build_patient_report(record(conditions=conditions), TODAY))
        self.assertIn("A  onset 2019-04-01", out)
        self.assertIn("B  recorded 2020-01-01", out)

    def test_vitals_sort_order_matches_the_dates_shown(self):
        """The old code sorted on effectiveDateTime but displayed `issued` when it was missing."""
        vitals = Section([
            obs("issued", "2025-08-01T00:00:00Z", "Heart rate", 70),          # displayed 2025-08-01
            obs("effectiveDateTime", "2025-08-05", "Heart rate", 90),
            obs("effectiveDateTime", "2025-08-03", "Heart rate", 80)])
        shown = text(reports.build_patient_report(record(vitals=vitals), TODAY))
        dates = [line.split()[1] for line in shown.splitlines() if "Heart rate" in line]
        self.assertEqual(dates, ["2025-08-05", "2025-08-03", "2025-08-01"])

    def test_vitals_limited_with_a_note(self):
        vitals = Section([obs("effectiveDateTime", f"2025-01-{d:02d}", "HR", 60) for d in range(1, 21)])
        out = text(reports.build_patient_report(record(vitals=vitals), TODAY))
        self.assertIn("Recent vitals (20)", out)
        self.assertIn("showing the latest 15 of 20", out)
        self.assertEqual(out.count("HR:"), 15)

    def test_vital_flags_and_reference_ranges(self):
        vitals = Section([obs("effectiveDateTime", "2025-01-01", "Glucose", 9, "mmol/L",
                              interpretation=[{"coding": [{"code": "H"}]}],
                              referenceRange=[{"text": "4-7 mmol/L"}], status="preliminary")])
        out = text(reports.build_patient_report(record(vitals=vitals), TODAY))
        self.assertIn("Glucose: 9 mmol/L  [high]  (ref 4-7 mmol/L)  (preliminary)", out)

    def test_medications_combine_requests_and_statements_with_their_source(self):
        meds = Section([{"resourceType": "MedicationRequest", "status": "active",
                         "medicationCodeableConcept": {"text": "Aspirin"},
                         "dosageInstruction": [{"text": "1 daily"}], "authoredOn": "2024-03-04"}])
        stmts = Section([{"resourceType": "MedicationStatement", "status": "active",
                          "medicationCodeableConcept": {"text": "Metformin"}}])
        out = text(reports.build_patient_report(record(medications=meds, medication_statements=stmts), TODAY))
        self.assertIn("Medications (2)", out)
        self.assertIn("Aspirin  [active]  1 daily  (prescribed, 2024-03-04)", out)
        self.assertIn("Metformin  [active]  (patient-reported)", out)

    def test_failed_section_shows_the_error_and_others_still_render(self):
        out = text(reports.build_patient_report(
            record(allergies=Section(error="The request timed out. Check your connection.")), TODAY))
        self.assertIn("could not load: The request timed out", out)
        self.assertIn("Conditions (0)", out)

    def test_truncated_section_is_noted(self):
        out = text(reports.build_patient_report(
            record(conditions=Section([{"code": {"text": "X"}}], truncated=True)), TODAY))
        self.assertIn("the server has more records than were fetched", out)


def stats_for(patients, **kw):
    return quality.analyze_patients(patients, today=TODAY, **kw)


class InformationBannerTests(unittest.TestCase):
    EMPTY = {"resourceType": "Patient", "id": "9"}

    def report(self, patient_resource, **sections):
        return text(reports.build_patient_report(record(patient_resource, **sections), TODAY))

    def test_empty_patient_with_no_clinical_records_gets_one_clear_line(self):
        out = self.report(self.EMPTY)
        self.assertIn("Empty record: no demographic details and no clinical records.", out)
        self.assertNotIn("No clinical records on file", out)

    def test_empty_patient_with_clinical_records_is_flagged_but_not_called_empty(self):
        out = self.report(self.EMPTY, conditions=Section([{"code": {"text": "Asthma"}}]))
        self.assertIn("No demographic details", out)
        self.assertNotIn("Empty record", out)
        self.assertNotIn("No clinical records on file", out)

    def test_patient_with_information_but_no_clinical_records(self):
        out = self.report(patient(1, "Jane", "Doe", gender="female", birthDate="1990-05-12"))
        self.assertIn("No clinical records on file", out)
        self.assertNotIn("Sparse", out)

    def test_sparse_demographics_say_what_is_present(self):
        out = self.report(patient(1, "Jane", "Doe"), conditions=Section([{"code": {"text": "X"}}]))
        self.assertIn("Sparse demographics: only name.", out)

    def test_never_claims_no_records_when_a_section_failed(self):
        out = self.report(patient(1, gender="male", birthDate="1990-01-01"),
                          allergies=Section(error="The request timed out."))
        self.assertNotIn("No clinical records on file", out)
        self.assertNotIn("Empty record", out)

    def test_never_claims_no_records_when_a_section_was_cut_short(self):
        out = self.report(patient(1, gender="male", birthDate="1990-01-01"),
                          vitals=Section([], truncated=True))
        self.assertNotIn("No clinical records on file", out)

    def test_only_mistakes_is_reported_as_such(self):
        mistake = {"code": {"text": "Oops"}, "verificationStatus": {"coding": [{"code": "entered-in-error"}]}}
        out = self.report(patient(1, gender="male", birthDate="1990-01-01"), conditions=Section([mistake]))
        self.assertIn("Every clinical entry is marked entered-in-error", out)
        self.assertNotIn("No clinical records on file", out)

    def test_a_complete_patient_with_records_gets_no_banner(self):
        out = self.report(patient(1, gender="male", birthDate="1990-01-01"),
                          conditions=Section([{"code": {"text": "Asthma"}}]))
        for phrase in ("Empty record", "Sparse", "No demographic", "No clinical", "entered-in-error"):
            self.assertNotIn(phrase, out)

    def test_banner_lines_use_the_warning_style(self):
        pieces = reports.build_patient_report(record(self.EMPTY), TODAY)
        self.assertTrue(any(tag == "warn" and "Empty record" in t for t, tag in pieces))


class EntryFlagTests(unittest.TestCase):
    def test_entries_with_no_information_are_flagged_and_counted_in_the_heading(self):
        conditions = Section([{"code": {"text": "Asthma"}}, {}, {"code": {"coding": [{}]}}])
        out = text(reports.build_patient_report(record(conditions=conditions), TODAY))
        self.assertIn("Conditions (3, 2 flagged)", out)
        self.assertEqual(out.count("(unknown)  [no information]"), 2)

    def test_observations_with_no_value_are_flagged_differently(self):
        vitals = Section([{"code": {"text": "Heart rate"}, "effectiveDateTime": "2025-01-01"},
                          {"effectiveDateTime": "2025-01-02"}])
        out = text(reports.build_patient_report(record(vitals=vitals), TODAY))
        self.assertIn("Heart rate: -  [no value]", out)
        self.assertIn("(unknown): -  [no information]", out)
        self.assertIn("Recent vitals (2, 2 flagged)", out)

    def test_heading_has_no_flag_count_when_nothing_is_flagged(self):
        out = text(reports.build_patient_report(
            record(conditions=Section([{"code": {"text": "Asthma"}}])), TODAY))
        self.assertIn("Conditions (1)\n", out)

    def test_flags_use_the_warning_style(self):
        pieces = reports.build_patient_report(record(conditions=Section([{}])), TODAY)
        self.assertIn(("  [no information]", "warn"), pieces)


class QualityReportTests(unittest.TestCase):
    def sample(self, count=40):
        return [patient(i, f"Name{chr(97 + i % 26)}", f"Family{chr(97 + (i * 7) % 26)}", gender="male",
                        birthDate=f"19{50 + i % 40}-0{1 + i % 9}-1{i % 9}",
                        identifier=[{"system": "s", "value": str(i)}]) for i in range(count)]

    def test_empty(self):
        self.assertIn("nothing to analyze", text(reports.build_quality_report(stats_for([]))))

    def test_scope_wording_for_each_case(self):
        data = self.sample()
        whole = text(reports.build_quality_report(stats_for(data, scope_name="Al", complete_set=True)))
        self.assertIn("Scope: all 40 patients whose name matches 'Al'", whole)
        capped = text(reports.build_quality_report(stats_for(data, scope_name="Al", complete_set=False)))
        self.assertIn("the first 40 patients whose name matches 'Al'", capped)
        self.assertIn("more exist", capped)
        server = text(reports.build_quality_report(stats_for(data, sorted_by_recent=False)))
        self.assertIn("in server order", server)

    def test_caveats_are_conditional(self):
        data = self.sample()
        complete_name = text(reports.build_quality_report(stats_for(data, scope_name="Al", complete_set=True)))
        self.assertNotIn("not a random sample", complete_name)
        self.assertIn("start of any name part", complete_name)
        partial = text(reports.build_quality_report(stats_for(data)))
        self.assertIn("not a random sample", partial)
        self.assertNotIn("start of any name part", partial)
        self.assertIn("Only 2 patients analyzed", text(reports.build_quality_report(stats_for(data[:2]))))
        self.assertNotIn("percentages swing", partial)

    def test_always_states_what_is_not_checked_and_the_sandbox_caveat(self):
        out = text(reports.build_quality_report(stats_for(self.sample())))
        self.assertIn("What this does not check", out)
        self.assertIn("clinical records", out)
        self.assertIn("shared sandboxes", out)

    def test_core_demographics_wording_does_not_overclaim(self):
        out = text(reports.build_quality_report(stats_for(self.sample())))
        self.assertIn("Core demographics", out)
        self.assertNotIn("Complete records", out)

    def test_duplicates_and_placeholders_are_listed_with_reasons(self):
        data = [patient(1, "David", "Rahman", birthDate="1966-02-24", gender="male"),
                patient(2, "David", "Rahman", birthDate="1966-02-24", gender="male"),
                patient(3, "Test", "Patient", birthDate="1990-01-01"),
                patient(4, "John", "Smith", birthDate="1980-01-01", gender="male"),
                patient(5, "John", "Smith", birthDate="1980-01-01", gender="female")]
        out = text(reports.build_quality_report(stats_for(data)))
        self.assertIn("1 group covering 2 patients", out)
        self.assertIn("David Rahman, born 1966-02-24: 2 records; evidence: same name and birth date; high confidence", out)
        self.assertIn("1 pair with the same name and birth date ignored because their genders differ", out)
        self.assertIn("e.g. Test Patient (ID 3): contains the word 'test'", out)

    def test_possible_members_and_unmerged_links_are_shown_but_not_counted(self):
        data = [patient(1, "Ann", "Lee", birthDate="1990-03-04"), patient(2, "Ann", "Lee", birthDate="1990-03-04"),
                patient(3, "Anne", "Lee", birthDate="1990-03-04"), patient(4, "Anne", "Lee", birthDate="1990-03-04"),
                patient(5, "Anna", "Lee", birthDate="1990-03-04")]
        out = text(reports.build_quality_report(stats_for(data)))
        self.assertIn("2 groups covering 4 patients", out)                 # 5 is not counted
        self.assertIn("2 high confidence, 0 medium", out)
        self.assertIn("also possibly the same person (weaker evidence, not counted): Anna Lee (ID 5)", out)
        self.assertIn("weaker links between separate high-confidence groups were not used to merge them", out)

    def test_a_chain_is_reported_as_pairs(self):
        bare = lambda pid, name: {"resourceType": "Patient", "id": str(pid), "name": [{"given": [name]}],
                                  "birthDate": "1980-01-01"}
        out = text(reports.build_quality_report(stats_for(
            [bare(1, "abcdefghij"), bare(2, "abcdefghix"), bare(3, "abcdefghxx")])))
        self.assertIn("2 groups covering 3 patients", out)
        self.assertIn("0 high confidence, 2 medium", out)

    def test_birth_problems_and_partial_dates_are_reported_separately(self):
        data = [patient(1, birthDate="2090-01-01"), patient(2, birthDate="1990-02-31"),
                patient(3, birthDate="1850-01-01"), patient(4, birthDate="1990")]
        out = text(reports.build_quality_report(stats_for(data)))
        self.assertIn("Birth date in the future: 1", out)
        self.assertIn("Birth date unreadable or impossible: 1", out)
        self.assertIn("Birth date implying an age over 120: 1", out)
        self.assertIn("year or month only (legal in FHIR, so not an error): 1", out)

    def test_records_with_little_or_no_information_are_reported_with_examples(self):
        data = [{"resourceType": "Patient", "id": "1"}, patient(2, "Solo", "Name"),
                patient(3, gender="male", birthDate="1980-01-01")]
        out = text(reports.build_quality_report(stats_for(data)))
        self.assertIn("Records with little or no information", out)
        self.assertIn("Empty (no name, gender, birth date, identifier or other details): 1 (33%)", out)
        self.assertIn("Sparse (at most one of name, gender, birth date, identifier): 1 (33%)", out)
        self.assertIn("e.g. (no name) (ID 1): empty record", out)
        self.assertIn("e.g. Solo Name (ID 2): sparse: only name", out)

    def test_missing_ids_are_reported_as_missing_not_as_other_text(self):
        data = [patient(1), {"resourceType": "Patient"}, patient("MRN-5")]
        out = text(reports.build_quality_report(stats_for(data)))
        self.assertIn("Resource ID is missing: 1", out)
        self.assertIn("Resource ID is other text: 1", out)

    def test_no_unfinished_markers(self):
        out = text(reports.build_quality_report(stats_for(self.sample())))
        self.assertNotIn("TODO", out)


if __name__ == "__main__":
    unittest.main()
