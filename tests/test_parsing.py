import unittest
from datetime import date, datetime, timezone

from fhir_viewer import parsing as P

TODAY = date(2026, 12, 5)


class DateTests(unittest.TestCase):
    def test_full_partial_and_datetime_forms(self):
        self.assertEqual(P.parse_fhir_date("1990-05-12").isoformat(), "1990-05-12")
        self.assertEqual(P.parse_fhir_date("1990-05").precision, "month")
        self.assertEqual(P.parse_fhir_date("1990").precision, "year")
        self.assertEqual(P.parse_fhir_date("2020-01-02T10:30:00+03:00").isoformat(), "2020-01-02")

    def test_rejects_impossible_and_malformed(self):
        for bad in ["1990-02-31", "1990-13-01", "abc", "1990-5-5", "", None, 1990, "0000-01-01",
                    "1990-05T10:00:00Z"]:
            self.assertIsNone(P.parse_fhir_date(bad), bad)

    def test_leap_day(self):
        self.assertIsNotNone(P.parse_fhir_date("2024-02-29"))
        self.assertIsNone(P.parse_fhir_date("2023-02-29"))

    def test_display_date_distinguishes_missing_from_invalid(self):
        self.assertEqual(P.display_date(None), "-")
        self.assertEqual(P.display_date(""), "-")
        self.assertEqual(P.display_date("1990-02-31"), "invalid date")
        self.assertEqual(P.display_date("1990-05"), "1990-05")
        self.assertEqual(P.display_date("2020-01-02T10:30:00Z"), "2020-01-02")

    def test_to_datetime_applies_time_zones(self):
        utc = P.to_datetime("2020-01-02T10:00:00Z")
        plus3 = P.to_datetime("2020-01-02T13:00:00+03:00")
        self.assertEqual(utc, plus3)
        self.assertEqual(P.to_datetime("2020").year, 2020)
        self.assertIsNone(P.to_datetime("nonsense"))
        self.assertIsNone(P.to_datetime("2020-01-02T10:00:00+25:00"))


class DateEdgeCaseTests(unittest.TestCase):
    def test_surrounding_whitespace_is_tolerated(self):
        self.assertEqual(P.parse_fhir_date("  1990-05-12 ").isoformat(), "1990-05-12")
        self.assertEqual(P.display_date("  1990-05-12 "), "1990-05-12")

    def test_blank_strings_are_missing_not_invalid(self):
        for blank in ("", "   ", "\t"):
            self.assertEqual(P.display_date(blank), "-")

    def test_fractional_seconds_and_missing_seconds(self):
        self.assertEqual(P.to_datetime("2020-01-02T10:30:00.123Z"), P.to_datetime("2020-01-02T10:30:00Z"))
        self.assertEqual(P.to_datetime("2020-01-02T10:30"), P.to_datetime("2020-01-02T10:30:00Z"))

    def test_offsets_including_half_hours_and_negatives(self):
        self.assertEqual(P.to_datetime("2020-01-02T10:00:00+05:30"), P.to_datetime("2020-01-02T04:30:00Z"))
        self.assertEqual(P.to_datetime("2020-01-02T10:00:00-08:00"), P.to_datetime("2020-01-02T18:00:00Z"))

    def test_impossible_clock_times_are_rejected(self):
        for bad in ("2020-01-02T24:00:00Z", "2020-01-02T10:60:00Z", "2020-01-02T10:00:61Z"):
            self.assertIsNone(P.to_datetime(bad), bad)

    def test_century_leap_year_rules(self):
        self.assertIsNotNone(P.parse_fhir_date("2000-02-29"))     # divisible by 400
        self.assertIsNone(P.parse_fhir_date("1900-02-29"))        # divisible by 100 but not 400
        self.assertIsNotNone(P.parse_fhir_date("2024-02-29"))

    def test_month_lengths(self):
        self.assertIsNotNone(P.parse_fhir_date("2026-04-30"))
        self.assertIsNone(P.parse_fhir_date("2026-04-31"))
        self.assertIsNone(P.parse_fhir_date("2026-00-10"))
        self.assertIsNone(P.parse_fhir_date("2026-01-00"))

    def test_non_string_values_are_invalid_not_crashes(self):
        for junk in (19900512, 1.5, True, ["1990"], {"a": 1}):
            self.assertIsNone(P.parse_fhir_date(junk))
            self.assertEqual(P.display_date(junk), "invalid date")

    def test_latest_of_a_partial_date(self):
        self.assertEqual(P.parse_fhir_date("2024-02").latest().isoformat(), "2024-02-29")
        self.assertEqual(P.parse_fhir_date("2023-02").latest().isoformat(), "2023-02-28")
        self.assertEqual(P.parse_fhir_date("2023").latest().isoformat(), "2023-12-31")


class AgeTests(unittest.TestCase):
    def test_leap_day_birthdays(self):
        self.assertEqual(str(P.age_range("2000-02-29", date(2026, 2, 28))), "25")   # not yet
        self.assertEqual(str(P.age_range("2000-02-29", date(2026, 3, 1))), "26")
        self.assertEqual(str(P.age_range("2000-02-29", date(2028, 2, 29))), "28")

    def test_born_today_and_tomorrow(self):
        self.assertEqual(str(P.age_range("2026-12-05", TODAY)), "0")
        self.assertIsNone(P.age_range("2026-12-06", TODAY))

    def test_a_partial_date_in_the_current_period_is_not_in_the_future(self):
        self.assertEqual(str(P.age_range("2026", TODAY)), "0")
        self.assertEqual(str(P.age_range("2026-12", TODAY)), "0")
        self.assertIsNone(P.age_range("2027-01", TODAY))

    def test_exact_age_and_birthday_boundary(self):
        self.assertEqual(str(P.age_range("1997-05-21", TODAY)), "29")
        self.assertEqual(str(P.age_range("1997-12-05", TODAY)), "29")   # birthday today
        self.assertEqual(str(P.age_range("1997-12-06", TODAY)), "28")   # tomorrow

    def test_partial_dates_give_a_range_not_a_guess(self):
        self.assertEqual(str(P.age_range("1997", TODAY)), "28-29")
        self.assertEqual(str(P.age_range("1997-12", TODAY)), "28-29")
        self.assertEqual(str(P.age_range("1997-05", TODAY)), "29")      # birthday already passed

    def test_invalid_or_future_is_none(self):
        for bad in [None, "abc", "1990-02-31", "2030-01-01", "2027"]:
            self.assertIsNone(P.age_range(bad, TODAY), bad)

    def test_born_this_year(self):
        self.assertEqual(str(P.age_range("2026-10-10", TODAY)), "0")


class NameTests(unittest.TestCase):
    def test_official_beats_old_and_nickname(self):
        patient = {"name": [{"use": "old", "given": ["Mary"], "family": "Jones"},
                            {"use": "nickname", "given": ["Mimi"]},
                            {"use": "official", "given": ["Maria"], "family": "Smith"}]}
        self.assertEqual(P.best_name(patient), "Maria Smith")

    def test_usual_beats_unlabelled(self):
        patient = {"name": [{"given": ["A"], "family": "Plain"},
                            {"use": "usual", "given": ["B"], "family": "Usual"}]}
        self.assertEqual(P.best_name(patient), "B Usual")

    def test_expired_name_loses_to_current_one(self):
        patient = {"name": [{"use": "official", "given": ["Old"], "family": "Name",
                             "period": {"end": "2010-01-01"}},
                            {"given": ["Current"], "family": "Name"}]}
        self.assertEqual(P.best_name(patient, today=TODAY), "Current Name")

    def test_expired_name_still_used_if_nothing_else(self):
        patient = {"name": [{"given": ["Only"], "family": "Name", "period": {"end": "2010-01-01"}}]}
        self.assertEqual(P.best_name(patient, today=TODAY), "Only Name")

    def test_prefix_and_suffix_shown_but_not_used_for_matching(self):
        patient = {"name": [{"prefix": ["Dr."], "given": ["John", "Q"], "family": "Smith",
                             "suffix": ["Jr."]}]}
        self.assertEqual(P.display_name(patient), "Dr. John Q Smith, Jr.")
        self.assertEqual(P.match_name(patient), "john q smith")

    def test_free_text_and_later_entries_are_used(self):
        self.assertEqual(P.display_name({"name": [{"text": "Maria Elena Gonzalez"}]}),
                         "Maria Elena Gonzalez")
        self.assertEqual(P.display_name({"name": [{}, {"given": ["David"], "family": "Lopez"}]}),
                         "David Lopez")

    def test_no_name_cases(self):
        for patient in [{}, {"name": []}, {"name": [{}]}, {"name": [{"text": "  "}]}, {"name": "x"}]:
            self.assertEqual(P.display_name(patient), P.NO_NAME)
            self.assertEqual(P.match_name(patient), "")

    def test_normalization_strips_accents_and_punctuation(self):
        self.assertEqual(P.normalize_text("María  O'Brien-Jones"), "maria o brien jones")

    def test_non_latin_names_survive_normalization(self):
        self.assertEqual(P.normalize_text("محمد  العتيبي"), "محمد العتيبي")
        self.assertEqual(P.match_name({"name": [{"given": ["محمد"], "family": "العتيبي"}]}),
                         "محمد العتيبي")


class NameEdgeCaseTests(unittest.TestCase):
    def test_junk_in_name_fields_never_crashes(self):
        junk = [{"name": [{"use": ["x"], "family": "A"}]},
                {"name": [{"use": {"a": 1}, "family": "A"}]},
                {"name": [{"given": [None, 5, "Ann", ""], "family": 7}]},
                {"name": [{"family": ["A"]}]},
                {"name": [{"prefix": "Dr", "suffix": 3, "family": "A"}]},
                {"name": [{"period": "never"}, {"family": "B"}]},
                {"name": {"family": "A"}},
                {"name": "Ann Lee"},
                {"name": [None, 5, "x", {"family": "C"}]}]
        for patient in junk:
            P.display_name(patient)
            P.match_name(patient)

    def test_junk_values_are_skipped_but_good_ones_kept(self):
        self.assertEqual(P.display_name({"name": [{"given": [None, 5, "Ann", ""], "family": 7}]}), "Ann")
        self.assertEqual(P.display_name({"name": [None, 5, "x", {"family": "C"}]}), "C")
        self.assertEqual(P.display_name({"name": [{"use": ["x"], "family": "A"}]}), "A")

    def test_same_use_keeps_the_original_order(self):
        patient = {"name": [{"use": "official", "family": "First"}, {"use": "official", "family": "Second"}]}
        self.assertEqual(P.best_name(patient), "First")

    def test_period_end_on_or_after_today_is_still_current(self):
        patient = {"name": [{"use": "official", "family": "Now", "period": {"end": "2026-12-05"}},
                            {"use": "usual", "family": "Other"}]}
        self.assertEqual(P.best_name(patient, today=TODAY), "Now")

    def test_suffix_without_a_given_or_family_falls_back_to_text(self):
        self.assertEqual(P.display_name({"name": [{"suffix": ["Jr."], "text": "Ann Lee Jr."}]}), "Ann Lee Jr.")

    def test_names_that_normalize_to_nothing(self):
        self.assertEqual(P.normalize_text("***"), "")
        self.assertEqual(P.normalize_text(None), "")
        self.assertEqual(P.normalize_text(12345), "12345")

    def test_other_scripts_are_kept_and_compared_consistently(self):
        for name in ("山田 太郎", "Müller", "Øster", "Đorđe", "محمد بن سلمان"):
            self.assertTrue(P.normalize_text(name), name)
        self.assertEqual(P.normalize_text("MÜLLER"), P.normalize_text("muller"))


class ConceptTests(unittest.TestCase):
    def test_priority_text_display_code(self):
        self.assertEqual(P.concept_text({"text": "T", "coding": [{"display": "D"}]}), "T")
        self.assertEqual(P.concept_text({"coding": [{"code": "c"}, {"display": "D"}]}), "D")
        self.assertEqual(P.concept_text({"coding": [{"code": "c"}]}), "c")
        for bad in [None, {}, "x", {"coding": []}]:
            self.assertEqual(P.concept_text(bad), P.UNKNOWN)

    def test_business_identifiers_ignore_empty_values(self):
        patient = {"identifier": [{"system": "s", "value": " A1 "}, {"system": "s"}, {"value": ""}, "x"]}
        self.assertEqual(P.business_identifiers(patient), [("s", "A1")])


class ObservationTests(unittest.TestCase):
    def test_value_types(self):
        cases = {
            "valueQuantity": ({"value": 80.0, "unit": "bpm"}, "80 bpm"),
            "valueString": ("positive", "positive"),
            "valueBoolean": (True, "yes"),
            "valueInteger": (3, "3"),
            "valueCodeableConcept": ({"text": "Present"}, "Present"),
            "valueRange": ({"low": {"value": 1, "unit": "mg"}, "high": {"value": 5, "unit": "mg"}},
                           "1-5 mg"),
            "valueRatio": ({"numerator": {"value": 1}, "denominator": {"value": 128}}, "1 : 128"),
            "valuePeriod": ({"start": "2020-01-01", "end": "2020-02-01"}, "2020-01-01 to 2020-02-01"),
        }
        for key, (raw, expected) in cases.items():
            self.assertEqual(P.observation_value({key: raw}), expected, key)

    def test_quantity_comparator_and_decimals(self):
        self.assertEqual(P.format_quantity({"value": 98.6, "unit": "F"}), "98.6 F")
        self.assertEqual(P.format_quantity({"comparator": "<", "value": 5, "code": "mg"}), "<5 mg")

    def test_unknown_value_type_is_named_not_hidden(self):
        self.assertEqual(P.observation_value({"valueSampledData": {}}), "(SampledData not displayed)")

    def test_no_value_and_data_absent_reason(self):
        self.assertEqual(P.observation_value({}), "-")
        self.assertEqual(P.observation_value({"dataAbsentReason": {"text": "Not asked"}}),
                         "(no value: Not asked)")

    @staticmethod
    def _bp(sys_unit="mmHg", dia_unit="mmHg", sys_code="8480-6"):
        return {"component": [
            {"code": {"coding": [{"system": P.LOINC, "code": sys_code}], "text": "Systolic"},
             "valueQuantity": {"value": 120, "unit": sys_unit}},
            {"code": {"coding": [{"system": P.LOINC, "code": "8462-4"}], "text": "Diastolic"},
             "valueQuantity": {"value": 80, "unit": dia_unit}}]}

    def test_blood_pressure_combined_when_codes_and_units_match(self):
        self.assertEqual(P.observation_value(self._bp()), "120/80 mmHg")

    def test_blood_pressure_not_combined_when_units_differ(self):
        text = P.observation_value(self._bp(dia_unit="kPa"))
        self.assertEqual(text, "Systolic: 120 mmHg; Diastolic: 80 kPa")

    def test_components_not_combined_without_loinc_codes(self):
        text = P.observation_value(self._bp(sys_code="other"))
        self.assertIn("Systolic: 120 mmHg", text)
        self.assertNotIn("/", text)

    def test_interpretation_and_reference_range(self):
        obs = {"code": {"text": "Glucose"}, "valueQuantity": {"value": 9, "unit": "mmol/L"},
               "interpretation": [{"coding": [{"code": "H"}]}],
               "referenceRange": [{"low": {"value": 4, "unit": "mmol/L"},
                                   "high": {"value": 7, "unit": "mmol/L"}}]}
        line = P.observation_line(obs)
        self.assertEqual((line.flag, line.reference), ("high", "4-7 mmol/L"))

    def test_status_only_mentioned_when_unusual(self):
        self.assertIsNone(P.observation_line({"status": "final"}).status)
        self.assertEqual(P.observation_line({"status": "preliminary"}).status, "preliminary")

    def test_time_falls_back_through_the_fields(self):
        self.assertEqual(P.observation_time({"effectiveDateTime": "2020-01-01"}), "2020-01-01")
        self.assertEqual(P.observation_time({"effectivePeriod": {"start": "2020-02-01"}}), "2020-02-01")
        self.assertEqual(P.observation_time({"issued": "2020-03-01T00:00:00Z"}), "2020-03-01T00:00:00Z")
        self.assertIsNone(P.observation_time({}))

    def test_sort_key_uses_the_same_time_that_is_displayed(self):
        older = {"issued": "2025-08-01T00:00:00Z"}                 # only 'issued'
        newer = {"effectiveDateTime": "2025-08-05"}
        undated = {}
        ordered = sorted([undated, older, newer], key=P.observation_sort_key, reverse=True)
        self.assertEqual(ordered, [newer, older, undated])

    def test_sort_handles_mixed_time_zones_and_partial_dates(self):
        a = {"effectiveDateTime": "2025-08-05T23:00:00-05:00"}     # = 04:00 UTC on the 6th
        b = {"effectiveDateTime": "2025-08-06T01:00:00Z"}
        c = {"effectiveDateTime": "2025-08"}
        ordered = sorted([c, b, a], key=P.observation_sort_key, reverse=True)
        self.assertEqual(ordered, [a, b, c])


class RecordTests(unittest.TestCase):
    def test_entered_in_error_detection(self):
        self.assertTrue(P.is_entered_in_error({"status": "entered-in-error"}))
        self.assertTrue(P.is_entered_in_error(
            {"verificationStatus": {"coding": [{"code": "entered-in-error"}]}}))
        self.assertFalse(P.is_entered_in_error({"status": "final"}))

    def test_condition_distinguishes_onset_from_recorded(self):
        onset = P.condition_line({"code": {"text": "Asthma"}, "onsetDateTime": "2019-04-01",
                                  "recordedDate": "2020-01-01"})
        self.assertEqual((onset.when_label, onset.when), ("onset", "2019-04-01"))
        recorded = P.condition_line({"code": {"text": "Asthma"}, "recordedDate": "2020-01-01"})
        self.assertEqual((recorded.when_label, recorded.when), ("recorded", "2020-01-01"))
        none = P.condition_line({"code": {"text": "Asthma"}})
        self.assertIsNone(none.when)

    def test_condition_status_and_verification(self):
        line = P.condition_line({"code": {"text": "X"},
                                 "clinicalStatus": {"coding": [{"code": "active"}]},
                                 "verificationStatus": {"coding": [{"code": "provisional"}]}})
        self.assertEqual((line.clinical_status, line.verification), ("active", "provisional"))
        confirmed = P.condition_line({"verificationStatus": {"coding": [{"code": "confirmed"}]}})
        self.assertIsNone(confirmed.verification)

    def test_medication_name_patterns(self):
        self.assertEqual(P.medication_name({"medicationCodeableConcept": {"text": "Aspirin"}}), "Aspirin")
        self.assertEqual(P.medication_name({"medicationReference": {"display": "Metformin"}}), "Metformin")
        contained = {"medicationReference": {"reference": "#m1"},
                     "contained": [{"resourceType": "Medication", "id": "m1",
                                    "code": {"text": "Lisinopril 10mg"}}]}
        self.assertEqual(P.medication_name(contained), "Lisinopril 10mg")
        self.assertEqual(P.medication_name({"medicationReference": {"reference": "Medication/7"}}),
                         "Medication/7 (not resolved)")
        self.assertEqual(P.medication_name({}), P.UNKNOWN)

    def test_medication_line_dosage_status_and_source(self):
        request = P.medication_line({"resourceType": "MedicationRequest", "status": "active",
                                     "medicationCodeableConcept": {"text": "A"},
                                     "dosageInstruction": [{"text": "1 tablet daily"}],
                                     "authoredOn": "2024-03-04"})
        self.assertEqual((request.dosage, request.status, request.source, request.when),
                         ("1 tablet daily", "active", "prescribed", "2024-03-04"))
        statement = P.medication_line({"resourceType": "MedicationStatement",
                                       "medicationCodeableConcept": {"text": "B"},
                                       "dosage": [{"text": "twice daily"}],
                                       "dateAsserted": "2024-05-06"})
        self.assertEqual((statement.dosage, statement.source, statement.when),
                         ("twice daily", "patient-reported", "2024-05-06"))

    def test_allergy_line(self):
        line = P.allergy_line({"code": {"text": "Penicillin"}, "criticality": "high",
                               "clinicalStatus": {"coding": [{"code": "active"}]},
                               "reaction": [{"manifestation": [{"text": "Hives"}]}]})
        self.assertEqual((line.name, line.criticality, line.status, line.reaction),
                         ("Penicillin", "high", "active", "Hives"))


class InformationLevelTests(unittest.TestCase):
    def level(self, patient):
        return P.information_level(patient)

    def test_empty_records(self):
        for patient in [{}, {"resourceType": "Patient", "id": "1"},
                        {"id": "1", "meta": {"versionId": "3"}, "text": {"status": "generated", "div": "<div/>"}},
                        {"name": [{}], "gender": "  ", "birthDate": "", "identifier": [{"system": "s"}],
                         "address": [{}], "telecom": [], "contact": [{"name": {}}]}]:
            info = self.level(patient)
            self.assertEqual((info.level, info.flag), ("empty", "empty record"), patient)

    def test_sparse_records_say_what_they_do_have(self):
        self.assertEqual(self.level({"name": [{"family": "Smith"}]}).flag, "sparse: only name")
        self.assertEqual(self.level({"gender": "male"}).flag, "sparse: only gender")
        self.assertEqual(self.level({"birthDate": "1990"}).flag, "sparse: only birth date")
        self.assertEqual(self.level({"identifier": [{"system": "s", "value": "1"}]}).flag,
                         "sparse: only identifier")
        self.assertEqual(self.level({"address": [{"city": "Riyadh"}]}).flag, "sparse: only other details")

    def test_an_unreadable_birth_date_still_counts_as_present(self):
        self.assertEqual(self.level({"birthDate": "31/12/1990"}).core, ("birth date",))

    def test_two_core_fields_is_enough(self):
        info = self.level({"name": [{"family": "Smith"}], "gender": "male"})
        self.assertEqual((info.level, info.flag, info.core), ("ok", None, ("name", "gender")))

    def test_other_details_alone_are_not_empty_but_do_not_make_a_record_ok(self):
        info = self.level({"name": [{"family": "S"}], "telecom": [{"value": "555"}]})
        self.assertEqual((info.level, info.has_other), ("sparse", True))

    def test_false_and_zero_count_as_content(self):
        self.assertEqual(self.level({"deceasedBoolean": False}).level, "sparse")
        self.assertEqual(self.level({"multipleBirthInteger": 0}).level, "sparse")


class EntryGapTests(unittest.TestCase):
    def test_condition_without_a_code(self):
        self.assertEqual(P.condition_gap({}), "no information")
        self.assertEqual(P.condition_gap({"code": {"coding": [{}]}}), "no information")
        self.assertIsNone(P.condition_gap({"code": {"text": "Asthma"}}))
        self.assertIsNone(P.condition_gap({"code": {"coding": [{"code": "J45"}]}}))

    def test_medication_and_allergy_without_a_name(self):
        self.assertEqual(P.medication_gap({}), "no information")
        self.assertIsNone(P.medication_gap({"medicationCodeableConcept": {"text": "Aspirin"}}))
        self.assertEqual(P.allergy_gap({}), "no information")
        self.assertIsNone(P.allergy_gap({"code": {"text": "Penicillin"}}))

    def test_observation_gaps(self):
        self.assertEqual(P.observation_gap({}), "no information")
        self.assertEqual(P.observation_gap({"code": {"text": "Heart rate"}}), "no value")
        self.assertIsNone(P.observation_gap({"code": {"text": "Heart rate"},
                                             "valueQuantity": {"value": 70, "unit": "bpm"}}))
        # a value with no name is odd, but it is still information
        self.assertIsNone(P.observation_gap({"valueString": "positive"}))

    def test_an_explained_absence_is_not_a_gap(self):
        self.assertIsNone(P.observation_gap({"code": {"text": "Weight"},
                                             "dataAbsentReason": {"text": "Patient refused"}}))


if __name__ == "__main__":
    unittest.main()
