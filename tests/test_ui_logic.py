"""Window LOGIC tested without a display: Tkinter is replaced by stand-in widgets, so this runs
everywhere. It checks sequencing, what is shown, and what is not overwritten. It cannot check
how the window LOOKS: that needs a person (or the optional real-window test in test_ui_smoke.py).

Timing is controlled with gates: a request blocks until the test releases it, so "slow answer
arrives after a newer one" is reproduced exactly instead of hoped for.
"""
import importlib
import sys
import threading
import time
import types
import unittest
from unittest.mock import MagicMock

from fhir_viewer.client import FhirClient

from .fakes import FakeResponse, FakeSession, bundle, patient

_STUBBED = ("tkinter", "tkinter.ttk")
_saved: dict = {}
ui = None


class _FakeToolkit(types.ModuleType):
    """Every attribute is a widget factory returning a FRESH mock, so widgets never share state."""

    def __getattr__(self, name):
        factory = MagicMock(side_effect=lambda *a, **k: MagicMock())
        setattr(self, name, factory)
        return factory


def setUpModule():
    global ui
    for name in _STUBBED + ("fhir_viewer.ui",):
        _saved[name] = sys.modules.get(name)
    tk, ttk = _FakeToolkit("tkinter"), _FakeToolkit("tkinter.ttk")
    tk.ttk = ttk
    sys.modules.update({"tkinter": tk, "tkinter.ttk": ttk})
    sys.modules.pop("fhir_viewer.ui", None)
    ui = importlib.import_module("fhir_viewer.ui")


def tearDownModule():
    for name, module in _saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module
    package = sys.modules.get("fhir_viewer")
    if package is not None and _saved.get("fhir_viewer.ui") is None and hasattr(package, "ui"):
        delattr(package, "ui")


def full(pid, given, family):
    return patient(pid, given, family, gender="male", birthDate="1980-01-01")


class Gates:
    def __init__(self, *names):
        self.events = {name: threading.Event() for name in names}

    def wait(self, name):
        self.events[name].wait(5)

    def release(self, name):
        self.events[name].set()


def build_app(gates: Gates):
    def handler(url, params):
        name = params.get("name")
        if url.endswith("/Patient/1"):
            gates.wait("record1")
            return FakeResponse(full(1, "First", "Patient"))
        if url.endswith("/Patient/2"):
            gates.wait("record2")
            return FakeResponse(full(2, "Second", "Patient"))
        if url.endswith("/Patient") and name == "slow":
            gates.wait("slow_search")
            return FakeResponse(bundle([full(10, "Slow", "Result")]))
        if url.endswith("/Patient") and name == "fast":
            return FakeResponse(bundle([full(20, "Fast", "Result")]))
        if url.endswith("/Patient") and name == "empty":
            return FakeResponse(bundle([{"resourceType": "Patient", "id": "30"}, patient(31, "Solo", "Name"),
                                        full(32, "Complete", "Person")]))
        if url.endswith("/Patient") and name == "boom":
            return FakeResponse({}, status=503)
        if "/Patient/" in url:
            return FakeResponse({}, status=404)          # any other patient does not exist
        if url.endswith("/Condition") and "_include" in params:
            gates.wait("find")
            return FakeResponse(bundle([{"resourceType": "Condition", "id": "c1", "subject": {"reference": "Patient/40"}}],
                                       included=[full(40, "Found", "Patient")]))
        return FakeResponse(bundle([]))
    return ui.App(MagicMock(), FhirClient("https://x.org/fhir", session=FakeSession(handler)))


def pane(app) -> str:
    """The text in the right-hand pane: everything inserted since the last delete."""
    calls = app.text.mock_calls
    last = max((i for i, c in enumerate(calls) if c[0] == "delete"), default=-1)
    return "".join(c.args[1] for c in calls[last + 1:] if c[0] == "insert")


def rows(app) -> list:
    calls = app.listbox.mock_calls
    last = max((i for i, c in enumerate(calls) if c[0] == "delete"), default=-1)
    return [c.args[1].split("   #")[0] for c in calls[last + 1:] if c[0] == "insert"]


def status(app) -> str:
    return app.status.config.call_args.kwargs["text"]


def pump(app, seconds=0.12):
    end = time.time() + seconds
    while time.time() < end:
        app.runner.drain()
        time.sleep(0.01)


def click(app, index, patient_id):
    app.ids = [patient_id]
    app.listbox.curselection.return_value = (index,)
    app.on_select(None)


def search(app, name):
    app.entry.get.return_value = name
    app.do_search()


class WindowLogicTests(unittest.TestCase):
    def setUp(self):
        self.gates = Gates("record1", "record2", "slow_search", "find")
        self.app = build_app(self.gates)

    def tearDown(self):
        for event in self.gates.events.values():
            event.set()        # let any blocked worker threads finish

    # ---- searches ----
    def test_a_search_fills_the_list(self):
        search(self.app, "fast")
        pump(self.app)
        self.assertEqual(rows(self.app), ["Fast Result  (male, 1980-01-01)"])

    def test_two_searches_finishing_out_of_order_show_the_newest(self):
        """Old behaviour: the older, slower search finished last and replaced the newer list."""
        search(self.app, "slow")
        search(self.app, "fast")
        pump(self.app)
        self.assertEqual(rows(self.app), ["Fast Result  (male, 1980-01-01)"])
        self.gates.release("slow_search")
        pump(self.app)
        self.assertEqual(rows(self.app), ["Fast Result  (male, 1980-01-01)"])

    def test_a_search_started_after_a_find_replaces_it_even_if_the_find_finishes_last(self):
        self.app.record_type.get.return_value = "Condition"
        self.app.do_find()
        search(self.app, "fast")
        pump(self.app)
        self.gates.release("find")
        pump(self.app)
        self.assertEqual(rows(self.app), ["Fast Result  (male, 1980-01-01)"])

    def test_a_find_started_after_a_search_replaces_it(self):
        search(self.app, "slow")
        self.app.record_type.get.return_value = "Condition"
        self.gates.release("find")
        self.app.do_find()
        pump(self.app)
        self.gates.release("slow_search")
        pump(self.app)
        self.assertEqual([r.split("  [")[0] for r in rows(self.app)], ["Found Patient  (male, 1980-01-01)"])

    def test_list_rows_are_flagged_and_coloured(self):
        search(self.app, "empty")
        pump(self.app)
        self.assertEqual(rows(self.app), ["(no name)  (-, -)  <empty record>",
                                          "Solo Name  (-, -)  <sparse: only name>",
                                          "Complete Person  (male, 1980-01-01)"])
        colours = [(c.args[0], c.kwargs["foreground"]) for c in self.app.listbox.itemconfig.call_args_list]
        self.assertEqual(colours, [(0, "#999999"), (1, "#b9770e")])

    # ---- records ----
    def test_a_record_still_arrives_after_a_new_search_because_the_user_asked_for_it(self):
        """Gemini's scenario. A search never writes to the pane, so nothing is overwritten:
        the record the user clicked simply arrives and the new list is untouched."""
        self.gates.release("slow_search")
        click(self.app, 0, "1")
        search(self.app, "fast")
        pump(self.app)
        self.assertEqual(pane(self.app), "Loading...")
        self.gates.release("record1")
        pump(self.app)
        self.assertIn("First Patient", pane(self.app))
        self.assertEqual(rows(self.app), ["Fast Result  (male, 1980-01-01)"])

    def test_a_newer_click_replaces_an_older_slow_record(self):
        click(self.app, 0, "1")
        self.gates.release("record2")
        click(self.app, 0, "2")
        pump(self.app)
        self.assertIn("Second Patient", pane(self.app))
        self.gates.release("record1")
        pump(self.app)
        self.assertIn("Second Patient", pane(self.app))
        self.assertNotIn("First Patient", pane(self.app))

    def test_a_failed_search_does_not_wipe_out_the_record_being_read(self):
        """Old behaviour: the error replaced the pane, so the record you were reading vanished."""
        self.gates.release("record1")
        click(self.app, 0, "1")
        pump(self.app)
        self.assertIn("First Patient", pane(self.app))
        search(self.app, "boom")
        pump(self.app)
        self.assertIn("First Patient", pane(self.app))
        self.assertIn("HTTP 503", status(self.app))
        self.assertIn("Try again", status(self.app))

    def test_a_failed_search_error_is_not_overwritten_by_a_late_record(self):
        search(self.app, "boom")
        pump(self.app)
        self.assertIn("HTTP 503", status(self.app))
        click(self.app, 0, "1")
        self.gates.release("record1")
        pump(self.app)
        self.assertIn("First Patient", pane(self.app))

    def test_a_failed_record_load_is_shown_in_the_pane(self):
        self.app.ids = ["9"]
        self.app.listbox.curselection.return_value = (0,)
        self.app.on_select(None)           # patient 9: the fake server has no such patient
        pump(self.app)
        self.assertIn("Something went wrong", pane(self.app))
        self.assertIn("No patient with ID '9'", pane(self.app))

    # ---- quality vs record share the right-hand pane ----
    def test_a_quality_run_replaces_a_pending_record(self):
        click(self.app, 0, "1")
        self.app.sample.get.return_value = "100 patients"
        self.app.do_quality()
        pump(self.app)
        self.assertIn("Data quality report", pane(self.app))
        self.gates.release("record1")
        pump(self.app)
        self.assertIn("Data quality report", pane(self.app))
        self.assertNotIn("First Patient", pane(self.app))

    def test_a_record_click_replaces_a_pending_quality_run(self):
        self.app.sample.get.return_value = "100 patients"
        self.app.do_quality()
        self.gates.release("record2")
        click(self.app, 0, "2")
        pump(self.app)
        self.assertIn("Second Patient", pane(self.app))
        self.assertNotIn("Data quality report", pane(self.app))

    def test_a_quality_run_does_not_cancel_a_search(self):
        search(self.app, "slow")
        self.app.sample.get.return_value = "100 patients"
        self.app.do_quality()
        self.gates.release("slow_search")
        pump(self.app)
        self.assertEqual(rows(self.app), ["Slow Result  (male, 1980-01-01)"])
        self.assertIn("Data quality report", pane(self.app))

    # ---- guards and messages ----
    def test_blank_searches_and_analyses_do_nothing(self):
        search(self.app, "   ")
        self.assertEqual(status(self.app), "Type a name first.")
        self.app.entry.get.return_value = "  "
        self.app.do_quality_name()
        self.assertEqual(status(self.app), "Type a name in the search box first.")
        self.assertEqual(self.app.runner.current_token("list"), 0)
        self.assertEqual(self.app.runner.current_token("view"), 0)

    def test_quality_for_a_name_says_what_it_covered(self):
        self.app.entry.get.return_value = "fast"
        self.app.sample.get.return_value = "100 patients"
        self.app.do_quality_name()
        pump(self.app)
        self.assertIn("whose name matches 'fast'", pane(self.app))
        self.assertEqual(status(self.app), "Analyzed 1 patients.")

    def test_the_find_status_reports_skipped_and_stopped(self):
        self.gates.release("find")
        self.app.record_type.get.return_value = "Condition"
        self.app.do_find()
        pump(self.app)
        self.assertEqual(rows(self.app), ["Found Patient  (male, 1980-01-01)  [1 condition record]"])
        self.assertIn("1 patient(s) listed (scanned 1 records)", status(self.app))

    def test_the_record_types_in_the_window_match_the_shared_definitions(self):
        from fhir_viewer import services
        self.assertEqual(ui.RECORD_TYPES, [k.label for k in services.RECORD_KINDS])
        self.assertEqual(ui.RECORD_TYPES[1], "Vital signs")


if __name__ == "__main__":
    unittest.main()
