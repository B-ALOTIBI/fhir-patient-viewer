"""A real-window smoke test. It is skipped automatically where Tkinter or a display
is unavailable (for example some CI machines), and runs on a normal Windows PC."""
import unittest

from fhir_viewer.client import FhirClient

from .fakes import FakeResponse, FakeSession, bundle, patient


def tk_available() -> bool:
    try:
        import tkinter
        root = tkinter.Tk()
        root.destroy()
        return True
    except Exception:
        return False


def handler(url, params):
    if url.endswith("/Patient/1"):
        return FakeResponse(patient(1, "Jane", "Doe", gender="female", birthDate="1990-05-12"))
    if url.endswith("/Patient"):
        return FakeResponse(bundle([patient(1, "Jane", "Doe", gender="female", birthDate="1990-05-12")]))
    return FakeResponse(bundle([]))


@unittest.skipUnless(tk_available(), "Tkinter or a display is not available")
class WindowSmokeTest(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from fhir_viewer.ui import App
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = App(self.root, FhirClient("https://example.org/fhir", session=FakeSession(handler)))

    def tearDown(self):
        self.root.destroy()

    def pump_until(self, condition, seconds=3.0):
        import time
        end = time.time() + seconds
        while time.time() < end:
            self.root.update()
            if condition():
                return True
            time.sleep(0.02)
        return False

    def shown(self):
        return self.app.text.get("1.0", "end")

    def test_search_select_and_analyze(self):
        self.app.entry.insert(0, "jane")
        self.app.do_search()
        self.assertTrue(self.pump_until(lambda: self.app.listbox.size() == 1))

        self.app.listbox.selection_set(0)
        self.app.on_select(None)
        self.assertTrue(self.pump_until(lambda: "Jane Doe" in self.shown()))
        self.assertIn("Conditions (0)", self.shown())

        self.app.do_quality()
        self.assertTrue(self.pump_until(lambda: "Data quality report" in self.shown()))

    def test_blank_name_does_not_start_an_analysis(self):
        self.app.do_quality_name()
        self.assertIn("Type a name", self.app.status.cget("text"))


if __name__ == "__main__":
    unittest.main()
