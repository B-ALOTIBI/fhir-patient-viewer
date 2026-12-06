import contextlib
import io
import unittest
from unittest import mock

from fhir_viewer import cli
from fhir_viewer.client import FhirClient

from .fakes import FakeResponse, FakeSession, bundle, patient

BASE = "https://example.org/fhir"


def fake_client():
    def handler(url, params):
        if url.endswith("/Patient/7"):
            return FakeResponse(patient(7, "Jane", "Doe", gender="female", birthDate="1990-05-12"))
        if url.endswith("/Patient"):
            return FakeResponse(bundle([patient(1, "John", "Smith", gender="male", birthDate="1980-01-15")]))
        if url.endswith("/Condition") and "_include" in params:
            return FakeResponse(bundle([{"resourceType": "Condition", "id": "c", "subject": {"reference": "Patient/1"}}],
                                       included=[patient(1, "John", "Smith")]))
        return FakeResponse(bundle([]))
    return FhirClient(BASE, session=FakeSession(handler))


def run_cli(argv, client=None):
    parser_args = cli.build_parser().parse_args(argv)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cli.run(parser_args, client or fake_client())
    return out.getvalue()


class CliTests(unittest.TestCase):
    def test_search(self):
        out = run_cli(["search", "smith"])
        self.assertIn("John Smith  (male, 1980-01-15)", out)

    def test_record(self):
        out = run_cli(["record", "7"])
        self.assertIn("Jane Doe", out)
        self.assertIn("Conditions (0)", out)

    def test_find(self):
        out = run_cli(["find", "condition"])
        self.assertIn("John Smith", out)
        self.assertIn("[1 condition record]", out)
        self.assertIn("<sparse: only name>", out)       # included as John Smith has only a name

    def test_find_reports_what_it_skipped(self):
        mistake = {"resourceType": "Condition", "id": "m", "subject": {"reference": "Patient/1"},
                   "verificationStatus": {"coding": [{"code": "entered-in-error"}]}}
        dangling = {"resourceType": "Condition", "id": "d", "subject": {"reference": "Patient/404"}}
        real = {"resourceType": "Condition", "id": "c", "subject": {"reference": "Patient/1"}}

        def handler(url, params):
            if "_id" in params:
                return FakeResponse(bundle([]))
            return FakeResponse(bundle([mistake, dangling, real], included=[patient(1, "Jane", "Doe")]))
        out = run_cli(["find", "condition"], FhirClient(BASE, session=FakeSession(handler)))
        self.assertIn("Jane Doe", out)
        self.assertIn("1 record(s) marked entered-in-error were ignored.", out)
        self.assertIn("1 patient reference(s) point to patients that don't exist", out)
        self.assertIn("Scanned 3 records.", out)

    def test_every_record_type_is_available_on_the_command_line(self):
        for slug in ("condition", "vitals", "medication-request", "medication-statement", "allergy"):
            self.assertEqual(cli.build_parser().parse_args(["find", slug]).record_type, slug)

    def test_quality(self):
        out = run_cli(["quality", "--name", "smith", "--size", "50"])
        self.assertIn("Data quality report", out)
        self.assertIn("all 1 patient whose name matches 'smith'", out)

    def test_numeric_arguments_must_be_positive_whole_numbers(self):
        for argv in (["search", "x", "--limit", "0"], ["quality", "--size", "-3"],
                     ["find", "--max-records", "many"], ["quality", "--size", "2.5"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                cli.build_parser().parse_args(argv)

    def test_blank_name_search_is_a_friendly_error_not_a_traceback(self):
        err = io.StringIO()
        with mock.patch("fhir_viewer.client.FhirClient", return_value=fake_client()), \
                contextlib.redirect_stderr(err):
            code = cli.main(["search", "   "])
        self.assertEqual(code, 1)
        self.assertIn("Type a name", err.getvalue())

    def test_invalid_patient_id_is_a_friendly_error(self):
        err = io.StringIO()
        with mock.patch("fhir_viewer.client.FhirClient", return_value=fake_client()), \
                contextlib.redirect_stderr(err):
            code = cli.main(["record", "1/_history/2"])
        self.assertEqual(code, 1)
        self.assertIn("not a valid FHIR ID", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_unknown_patient_is_a_friendly_error(self):
        broken = FhirClient(BASE, session=FakeSession(lambda u, p: FakeResponse({}, status=404)))
        err = io.StringIO()
        with mock.patch("fhir_viewer.client.FhirClient", return_value=broken), \
                contextlib.redirect_stderr(err):
            code = cli.main(["record", "999"])
        self.assertEqual(code, 1)
        self.assertIn("No patient with ID '999'", err.getvalue())

    def test_bad_resource_type_is_rejected_by_the_parser(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            cli.build_parser().parse_args(["find", "Banana"])

    def test_errors_become_a_friendly_message_and_exit_code_1(self):
        broken = FhirClient(BASE, session=FakeSession(lambda url, params: FakeResponse({}, status=503)))
        err = io.StringIO()
        with mock.patch("fhir_viewer.client.FhirClient", return_value=broken), \
                contextlib.redirect_stderr(err):
            code = cli.main(["search", "x"])
        self.assertEqual(code, 1)
        self.assertIn("HTTP 503", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())


if __name__ == "__main__":
    unittest.main()
