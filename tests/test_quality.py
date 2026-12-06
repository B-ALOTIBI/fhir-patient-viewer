import unittest
from datetime import date

from fhir_viewer import quality as Q

from .fakes import patient

TODAY = date(2026, 12, 5)


class BirthDateTests(unittest.TestCase):
    def check(self, value, expected):
        self.assertEqual(Q.assess_birth_date(value, TODAY), expected, value)

    def test_statuses(self):
        self.check(None, "missing")
        self.check("", "missing")
        self.check("1985-04-12", "ok")
        self.check("1990", "partial")
        self.check("1990-05", "partial")
        self.check("1990-02-31", "invalid")
        self.check("12/04/1985", "invalid")
        self.check(19850412, "invalid")
        self.check("2090-01-01", "future")
        self.check("2026-12-06", "future")
        self.check("2026-12-05", "ok")           # born today is fine
        self.check("1850-01-01", "over_120")

    def test_edges_of_the_120_year_rule(self):
        self.check("1906-12-05", "ok")           # turns exactly 120 today: not OVER 120
        self.check("1905-12-06", "ok")           # still 120 until tomorrow
        self.check("1905-12-05", "over_120")     # 121
        self.check("1906", "partial")            # year only: could be 119 or 120, so not flagged
        self.check("1900", "over_120")           # even the youngest possible age is over 120

    def test_year_only_in_current_year_is_partial_not_future(self):
        self.check("2026", "partial")
        self.check("2027", "future")


class PlaceholderTests(unittest.TestCase):
    def test_flags_test_data_with_a_reason(self):
        self.assertIn("test", Q.placeholder_reason("test patient"))
        self.assertEqual(Q.placeholder_reason("john doe"), "generic placeholder name")
        self.assertEqual(Q.placeholder_reason("patient1 smith"), "contains digits")
        self.assertIn("demo", Q.placeholder_reason("demo user"))

    def test_real_names_are_not_flagged(self):
        for name in ["maria testa", "luca demott", "david rahman", "robert james smith",
                     "محمد العتيبي", "john q smith iii", "contestado"]:
            self.assertIsNone(Q.placeholder_reason(name), name)

    def test_empty(self):
        self.assertIsNone(Q.placeholder_reason(""))


class IdStyleTests(unittest.TestCase):
    def test_styles(self):
        self.assertEqual(Q.id_style("12345"), "numeric")
        self.assertEqual(Q.id_style("123e4567-e89b-12d3-a456-426614174000"), "UUID")
        self.assertEqual(Q.id_style("MRN-551920"), "other text")

    def test_missing_and_malformed_ids_are_not_filed_under_other_text(self):
        for value in (None, "", "   "):
            self.assertEqual(Q.id_style(value), "missing", repr(value))
        for value in (["x"], {"a": 1}, True, 1.5):
            self.assertEqual(Q.id_style(value), "invalid", repr(value))
        self.assertEqual(Q.id_style(42), "numeric")

    def test_the_counts_reflect_missing_and_invalid_ids(self):
        stats = Q.analyze_patients([patient(1), {"resourceType": "Patient"}, patient("MRN-5"),
                                    {"resourceType": "Patient", "id": ["x"]},
                                    {"resourceType": "Patient", "id": ""}], today=TODAY)
        self.assertEqual(dict(stats.id_styles),
                         {"numeric": 1, "missing": 2, "other text": 1, "invalid": 1})
        self.assertEqual(sum(stats.id_styles.values()), stats.total)

    def test_an_id_less_patient_is_still_listed_in_examples_with_a_placeholder(self):
        stats = Q.analyze_patients([{"resourceType": "Patient"}], today=TODAY)
        self.assertEqual(stats.information_examples[0][0], "?")


def group_of(result, pid):
    return next((g for g in result.groups if pid in g.patient_ids), None)


class DuplicateTests(unittest.TestCase):
    def find(self, patients):
        return Q.find_duplicate_groups(patients, today=TODAY)

    def test_exact_name_and_birth_date(self):
        result = self.find([patient(1, "David", "Rahman", birthDate="1966-02-24"),
                            patient(2, "David", "Rahman", birthDate="1966-02-24")])
        group = group_of(result, "1")
        self.assertEqual((group.reason, group.confidence), ("same name and birth date", "high"))

    def test_accents_case_and_spacing_do_not_hide_a_duplicate(self):
        result = self.find([patient(1, "María", "López", birthDate="1990-05-15"),
                            patient(2, " maria ", "LOPEZ", birthDate="1990-05-15")])
        self.assertIsNotNone(group_of(result, "1"))

    def test_typo_in_name_same_birth_date(self):
        result = self.find([patient(1, "Maria", "Garcia", birthDate="1980-01-01"),
                            patient(2, "Mario", "Garcia", birthDate="1980-01-01")])
        group = group_of(result, "1")
        self.assertEqual((group.reason, group.confidence), ("similar name, same birth date", "medium"))

    def test_middle_name_difference(self):
        result = self.find([patient(1, "David", "Rahman", birthDate="1966-02-24"),
                            patient(2, "David James", "Rahman", birthDate="1966-02-24")])
        self.assertIsNotNone(group_of(result, "1"))

    def test_given_and_family_swapped(self):
        result = self.find([patient(1, "David", "Rahman", birthDate="1966-02-24"),
                            patient(2, "Rahman", "David", birthDate="1966-02-24")])
        self.assertIsNotNone(group_of(result, "1"))

    def test_day_and_month_swapped(self):
        result = self.find([patient(1, "Ann", "Lee", birthDate="1990-03-04"),
                            patient(2, "Ann", "Lee", birthDate="1990-04-03")])
        group = group_of(result, "1")
        self.assertEqual(group.reason, "same name, day and month swapped")

    def test_different_birth_dates_are_not_grouped(self):
        result = self.find([patient(1, "John", "Smith", birthDate="1980-01-01"),
                            patient(2, "John", "Smith", birthDate="1975-06-30")])
        self.assertEqual(result.groups, [])

    def test_common_name_with_conflicting_genders_is_not_grouped(self):
        result = self.find([patient(1, "John", "Smith", birthDate="1980-01-01", gender="male"),
                            patient(2, "John", "Smith", birthDate="1980-01-01", gender="female")])
        self.assertEqual(result.groups, [])
        self.assertEqual(result.gender_conflicts_skipped, 1)

    def test_unknown_or_missing_gender_does_not_block_a_match(self):
        result = self.find([patient(1, "John", "Smith", birthDate="1980-01-01", gender="male"),
                            patient(2, "John", "Smith", birthDate="1980-01-01", gender="unknown"),
                            patient(3, "John", "Smith", birthDate="1980-01-01")])
        self.assertEqual(len(group_of(result, "1").patient_ids), 3)

    def test_shared_identifier_groups_different_names_and_dates(self):
        ident = {"identifier": [{"system": "urn:mrn", "value": "A100"}]}
        result = self.find([patient(1, "Ann", "Lee", birthDate="1990-03-04", **ident),
                            patient(2, "Anna", "Leigh", birthDate="1991-01-01", **ident)])
        group = group_of(result, "1")
        self.assertEqual((group.reason, group.confidence), ("shared identifier", "high"))

    def test_identifier_without_a_system_is_not_trusted(self):
        ident = {"identifier": [{"value": "1"}]}
        result = self.find([patient(1, "Ann", "Lee", **ident), patient(2, "Bob", "Ray", **ident)])
        self.assertEqual(result.groups, [])

    def test_partial_or_invalid_birth_dates_are_not_used_for_name_matching(self):
        result = self.find([patient(1, "Ann", "Lee", birthDate="1990"),
                            patient(2, "Ann", "Lee", birthDate="1990"),
                            patient(3, "Bob", "Ray", birthDate="1990-02-31"),
                            patient(4, "Bob", "Ray", birthDate="1990-02-31")])
        self.assertEqual(result.groups, [])

    def test_nameless_patients_never_group(self):
        result = self.find([{"id": "1", "birthDate": "1990-01-01"}, {"id": "2", "birthDate": "1990-01-01"}])
        self.assertEqual(result.groups, [])

    def test_groups_chain_and_sort_high_confidence_first(self):
        result = self.find([
            patient(1, "Maria", "Garcia", birthDate="1980-01-01"),
            patient(2, "Mario", "Garcia", birthDate="1980-01-01"),      # medium group
            patient(3, "David", "Rahman", birthDate="1966-02-24"),
            patient(4, "David", "Rahman", birthDate="1966-02-24")])     # high group
        self.assertEqual([g.confidence for g in result.groups], ["high", "medium"])
        self.assertEqual(result.patients_involved, 4)

    # ---- confidence and membership: nothing is inherited from a different pair ----
    @staticmethod
    def bare(pid, name, birth="1980-01-01", **extra):
        """A patient whose whole name is one token, so name similarity is easy to control."""
        return {"resourceType": "Patient", "id": str(pid), "name": [{"given": [name]}],
                "birthDate": birth, **extra}

    def test_a_weakly_linked_record_does_not_inherit_high_confidence(self):
        ident = {"identifier": [{"system": "urn:mrn", "value": "M1"}]}
        result = self.find([patient(1, "Alexander", "Hamilton", birthDate="1980-01-01", **ident),
                            patient(2, "Alexandra", "Hamilton", birthDate="1980-01-01", **ident),
                            patient(3, "Alexandre", "Hamilton", birthDate="1980-01-01")])
        group = group_of(result, "1")
        self.assertEqual((group.patient_ids, group.confidence, group.reasons),
                         (("1", "2"), "high", ("shared identifier",)))
        self.assertIsNone(group_of(result, "3"))               # not a member of anything
        self.assertEqual([(m.patient_id, m.reason) for m in group.possible_members],
                         [("3", "similar name, same birth date")])

    def test_possible_members_are_not_counted_as_members(self):
        result = self.find([patient(1, "David", "Rahman", birthDate="1966-02-24"),
                            patient(2, "David", "Rahman", birthDate="1966-02-24"),
                            patient(3, "David James", "Rahman", birthDate="1966-02-24")])
        group = group_of(result, "1")
        self.assertEqual(group.patient_ids, ("1", "2"))
        self.assertEqual(result.patients_involved, 2)
        self.assertEqual(group.possible_members[0].patient_id, "3")

    def test_medium_evidence_never_merges_two_high_groups(self):
        result = self.find([patient(1, "Ann", "Lee", birthDate="1990-03-04"),
                            patient(2, "Ann", "Lee", birthDate="1990-03-04"),
                            patient(3, "Anne", "Lee", birthDate="1990-03-04"),
                            patient(4, "Anne", "Lee", birthDate="1990-03-04")])
        self.assertEqual(sorted(g.patient_ids for g in result.groups), [("1", "2"), ("3", "4")])
        self.assertTrue(all(g.confidence == "high" for g in result.groups))
        self.assertEqual(result.cross_group_links, 4)          # 2 x 2 weaker links, none used
        self.assertEqual(result.patients_involved, 4)

    def test_a_fuzzy_chain_becomes_separate_pairs_not_one_group(self):
        """A~B and B~C but A is not like C: A and C must not be pulled together."""
        result = self.find([self.bare(1, "abcdefghij"), self.bare(2, "abcdefghix"),
                            self.bare(3, "abcdefghxx")])
        self.assertEqual(sorted(g.patient_ids for g in result.groups), [("1", "2"), ("2", "3")])
        self.assertTrue(all(g.confidence == "medium" for g in result.groups))
        self.assertFalse(any({"1", "3"} <= set(g.patient_ids) for g in result.groups))

    def test_pairwise_similar_records_form_one_medium_group(self):
        result = self.find([self.bare(1, "abcdefghij"), self.bare(2, "abcdefghix"),
                            self.bare(3, "abcdefghiy")])
        self.assertEqual([(g.patient_ids, g.confidence) for g in result.groups],
                         [(("1", "2", "3"), "medium")])

    def test_medium_groups_never_include_records_already_in_a_high_group(self):
        result = self.find([patient(1, "Ann", "Lee", birthDate="1990-03-04"),
                            patient(2, "Ann", "Lee", birthDate="1990-03-04"),
                            patient(3, "Anne", "Lee", birthDate="1990-03-04"),
                            patient(4, "Anna", "Lee", birthDate="1990-03-04")])
        self.assertEqual(result.groups[0].patient_ids, ("1", "2"))
        self.assertEqual(sorted(m.patient_id for m in result.groups[0].possible_members), ["3", "4"])
        for group in result.groups[1:]:
            self.assertFalse({"1", "2"} & set(group.patient_ids))

    def test_same_name_group_is_transitive_because_it_is_the_same_key(self):
        result = self.find([patient(i, "Ann", "Lee", birthDate="1990-03-04") for i in range(1, 6)])
        self.assertEqual([len(g.patient_ids) for g in result.groups], [5])

    def test_identifier_chain_across_records_is_one_high_group(self):
        a = {"identifier": [{"system": "s", "value": "A"}]}
        ab = {"identifier": [{"system": "s", "value": "A"}, {"system": "s", "value": "B"}]}
        b = {"identifier": [{"system": "s", "value": "B"}]}
        result = self.find([patient(1, "Xx", "One", **a), patient(2, "Yy", "Two", **ab),
                            patient(3, "Zz", "Three", **b)])
        self.assertEqual([(g.patient_ids, g.confidence) for g in result.groups],
                         [(("1", "2", "3"), "high")])

    def test_groups_are_sorted_high_first(self):
        result = self.find([self.bare(1, "abcdefghij"), self.bare(2, "abcdefghix"),
                            patient(3, "Ann", "Lee", birthDate="1990-03-04"),
                            patient(4, "Ann", "Lee", birthDate="1990-03-04")])
        self.assertEqual([g.confidence for g in result.groups], ["high", "medium"])

    # ---- gender conflicts are counted the same way in every check ----
    def test_gender_conflicts_are_counted_in_every_kind_of_check(self):
        cases = {
            "same name and birth date": (patient(1, "Ann", "Lee", birthDate="1990-03-04", gender="female"),
                                         patient(2, "Ann", "Lee", birthDate="1990-03-04", gender="male")),
            "similar name": (patient(1, "Maria", "Garcia", birthDate="1980-01-01", gender="female"),
                             patient(2, "Mario", "Garcia", birthDate="1980-01-01", gender="male")),
            "day/month swapped": (patient(1, "Ann", "Lee", birthDate="1990-03-04", gender="female"),
                                  patient(2, "Ann", "Lee", birthDate="1990-04-03", gender="male")),
        }
        for label, pair in cases.items():
            result = self.find(list(pair))
            self.assertEqual((result.groups, result.gender_conflicts_skipped), ([], 1), label)

    def test_dissimilar_people_with_different_genders_are_not_counted_as_skipped_matches(self):
        result = self.find([patient(1, "Alice", "Jones", birthDate="2000-01-01", gender="female"),
                            patient(2, "Robert", "Nguyen", birthDate="2000-01-01", gender="male")])
        self.assertEqual(result.gender_conflicts_skipped, 0)

    def test_each_skipped_pair_is_counted_once(self):
        result = self.find([patient(1, "Ann", "Lee", birthDate="1990-03-04", gender="female"),
                            patient(2, "Ann", "Lee", birthDate="1990-03-04", gender="male"),
                            patient(3, "Ann", "Lee", birthDate="1990-03-04", gender="female")])
        self.assertEqual(result.gender_conflicts_skipped, 2)    # (1,2) and (2,3); (1,3) matched
        self.assertEqual(len(result.groups), 1)

    def test_a_pair_linked_by_a_shared_identifier_is_not_reported_as_ignored(self):
        ident = {"identifier": [{"system": "s", "value": "A"}]}
        result = self.find([patient(1, "Ann", "Lee", birthDate="1990-03-04", gender="female", **ident),
                            patient(2, "Ann", "Lee", birthDate="1990-03-04", gender="male", **ident)])
        self.assertEqual(result.gender_conflicts_skipped, 0)
        self.assertEqual(result.groups[0].reasons, ("shared identifier",))

    def test_unusual_gender_values_never_crash_duplicate_matching(self):
        weird = [patient(1, "Ann", "Lee", birthDate="1990-03-04", gender=["female"]),
                 patient(2, "Ann", "Lee", birthDate="1990-03-04", gender={"x": 1}),
                 patient(3, "Ann", "Lee", birthDate="1990-03-04", gender=7)]
        self.assertEqual(len(self.find(weird).groups[0].patient_ids), 3)

    def test_dissimilar_names_with_same_birth_date_are_not_grouped(self):
        result = self.find([patient(1, "Alice", "Jones", birthDate="2000-01-01"),
                            patient(2, "Robert", "Nguyen", birthDate="2000-01-01")])
        self.assertEqual(result.groups, [])

    def test_empty_and_single(self):
        self.assertEqual(self.find([]).groups, [])
        self.assertEqual(self.find([patient(1)]).groups, [])


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self.patients = [
            patient(1, "David", "Rahman", gender="male", birthDate="1966-02-24",
                    identifier=[{"system": "s", "value": "1"}]),
            patient(2, "David", "Rahman", gender="male", birthDate="1966-02-24"),
            {"resourceType": "Patient", "id": "123e4567-e89b-12d3-a456-426614174000",
             "birthDate": "2090-01-01"},                                  # no name/gender, future date
            patient("abc-1", "Test", "Patient1", gender="M", birthDate="1990"),
            patient(5, "Jane", "Doe", gender="female", birthDate="1990-02-31"),
            patient(6, "Old", "Timer", gender="other", birthDate="1850-01-01"),
            patient(7, "Fine", "Person", gender="female", birthDate="1975-06-30",
                    identifier=[{"system": "s", "value": ""}]),
        ]
        self.stats = Q.analyze_patients(self.patients, today=TODAY)

    def test_counts(self):
        s = self.stats
        self.assertEqual(s.total, 7)
        self.assertEqual(s.missing_name, 1)
        self.assertEqual(s.missing_gender, 1)
        self.assertEqual(s.invalid_gender, 1)
        self.assertEqual(s.missing_birth, 0)
        self.assertEqual(dict(s.birth_problems), {"future": 1, "invalid": 1, "over_120": 1})
        self.assertEqual(s.partial_birth, 1)

    def test_core_complete_counts_partial_dates_but_not_errors(self):
        # complete: patients 1, 2, 7 ('M' gender, bad dates, no name all excluded)
        self.assertEqual(self.stats.core_complete, 3)

    def test_identifier_check_requires_a_value(self):
        # only patient 1 has an identifier with a value; patient 7's is empty
        self.assertEqual(self.stats.no_identifier, 6)
        self.assertEqual(self.stats.structural["identifier entry with no value"], 1)

    def test_id_styles_and_placeholders(self):
        self.assertEqual(dict(self.stats.id_styles),
                         {"numeric": 5, "UUID": 1, "other text": 1})
        self.assertEqual(self.stats.placeholder_count, 2)   # 'Test Patient1' and 'Jane Doe'
        self.assertIn("generic placeholder name", self.stats.placeholder_reasons)
        self.assertEqual(len(self.stats.placeholder_examples), 2)

    def test_duplicates_are_included(self):
        self.assertEqual(len(self.stats.duplicates.groups), 1)

    def test_empty_and_sparse_records_are_counted_with_examples(self):
        patients = [{"resourceType": "Patient", "id": "1"},                       # empty
                    patient(2),                                                  # only a name
                    {"resourceType": "Patient", "id": "3", "gender": "male"},    # only gender
                    patient(4, gender="male", birthDate="1980-01-01")]           # fine
        stats = Q.analyze_patients(patients, today=TODAY)
        self.assertEqual((stats.empty_records, stats.sparse_records), (1, 2))
        self.assertEqual([(pid, flag) for pid, _, flag in stats.information_examples],
                         [("1", "empty record"), ("2", "sparse: only name"), ("3", "sparse: only gender")])

    def test_examples_are_limited_to_five(self):
        stats = Q.analyze_patients([{"resourceType": "Patient", "id": str(i)} for i in range(9)], today=TODAY)
        self.assertEqual((stats.empty_records, len(stats.information_examples)), (9, 5))

    def test_structural_checks(self):
        stats = Q.analyze_patients([{"resourceType": "Observation"}, {"resourceType": "Patient"}],
                                   today=TODAY)
        self.assertEqual(stats.structural["not a Patient resource"], 1)
        self.assertEqual(stats.structural["no resource id"], 2)

    def test_malformed_gender_values_are_counted_as_invalid_not_crashes(self):
        stats = Q.analyze_patients([patient(1, gender=["male"]), patient(2, gender={"a": 1}),
                                    patient(3, gender=1), patient(4, gender=True),
                                    patient(5, gender=""), patient(6, gender="  "),
                                    patient(7, gender=None)], today=TODAY)
        self.assertEqual((stats.invalid_gender, stats.missing_gender), (4, 3))

    def test_gender_status_helper(self):
        self.assertEqual([Q.gender_status(v) for v in ("male", "Male", "", " ", None, 3, ["x"])],
                         ["valid", "invalid", "missing", "missing", "missing", "invalid", "invalid"])

    def test_empty_input(self):
        stats = Q.analyze_patients([], today=TODAY)
        self.assertEqual((stats.total, stats.core_complete, stats.duplicates.groups), (0, 0, []))

    def test_scope_fields_are_carried_through(self):
        stats = Q.analyze_patients([patient(1)], today=TODAY, scope_name="x", requested=50,
                                   complete_set=True, sorted_by_recent=False)
        self.assertEqual((stats.scope_name, stats.requested, stats.complete_set,
                          stats.sorted_by_recent), ("x", 50, True, False))


if __name__ == "__main__":
    unittest.main()
