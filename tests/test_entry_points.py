"""Missing-dependency behaviour, tested in real subprocesses with the package truly blocked
(`sys.modules[name] = None` makes `import name` fail), so nothing is mocked."""
import contextlib
import io
import os
import subprocess
import sys
import unittest

from fhir_viewer import deps

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PIP_HINT = "pip install -r requirements.txt"


def run_python(code: str, **kw):
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                          text=True, timeout=60, **kw)


def blocked(*names: str) -> str:
    return "import sys; " + "; ".join(f"sys.modules[{n!r}] = None" for n in names) + "; "


class DepsUnitTests(unittest.TestCase):
    def test_present_modules_pass(self):
        deps.require("json", "os")

    def test_every_missing_module_is_listed_at_once(self):
        with self.assertRaises(deps.MissingDependencyError) as ctx:
            deps.require("json", "definitely_not_installed_a", "definitely_not_installed_b")
        self.assertEqual(ctx.exception.missing, ["definitely_not_installed_a", "definitely_not_installed_b"])
        self.assertEqual(str(ctx.exception).count("is not available"), 2)

    def test_known_packages_get_specific_instructions(self):
        message = str(deps.MissingDependencyError(["requests", "tkinter"]))
        self.assertIn(PIP_HINT, message)
        self.assertIn("python3-tk", message)
        self.assertIn("tcl/tk", message)

    def test_show_error_prints_to_stderr_and_can_skip_the_dialog(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            deps.show_error("Title", "Something is missing", dialog=False)
        self.assertEqual(err.getvalue().strip(), "Something is missing")


class CommandLineWithoutRequests(unittest.TestCase):
    def test_a_command_gives_a_clear_message_and_no_traceback(self):
        result = run_python(blocked("requests") +
                            "import fhir_viewer.cli as c; sys.exit(c.main(['search', 'x']))")
        self.assertEqual(result.returncode, 1)
        self.assertIn(PIP_HINT, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_help_still_works(self):
        result = run_python(blocked("requests") +
                            "import fhir_viewer.cli as c; c.main(['--help'])")
        self.assertEqual(result.returncode, 0)
        self.assertIn("find", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_a_usage_error_is_reported_before_any_dependency_problem(self):
        result = run_python(blocked("requests") +
                            "import fhir_viewer.cli as c; c.main(['find', 'banana'])")
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


class WindowWithoutDependencies(unittest.TestCase):
    def window(self, *names):
        return run_python(blocked(*names) +
                          "from fhir_viewer.__main__ import main; sys.exit(main(show_dialog=False))")

    def test_missing_requests(self):
        result = self.window("requests")
        self.assertEqual(result.returncode, 1)
        self.assertIn(PIP_HINT, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_missing_tkinter(self):
        result = self.window("tkinter")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Tkinter", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_both_missing_are_reported_together(self):
        result = self.window("tkinter", "requests")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Tkinter", result.stderr)
        self.assertIn(PIP_HINT, result.stderr)


class ModuleImportsAreConsistent(unittest.TestCase):
    def test_importing_the_ui_or_client_without_requests_gives_the_same_clear_error(self):
        for module in ("fhir_viewer.client", "fhir_viewer.ui"):
            result = run_python(blocked("requests") +
                                f"import {module}")
            self.assertIn("MissingDependencyError", result.stderr, module)
            self.assertIn(PIP_HINT, result.stderr, module)

    def test_the_pure_layers_need_no_third_party_package_at_all(self):
        code = blocked("requests", "tkinter") + (
            "import fhir_viewer.errors, fhir_viewer.parsing, fhir_viewer.quality, "
            "fhir_viewer.config, fhir_viewer.deps, fhir_viewer.record_kinds, "
            "fhir_viewer.async_runner; print('ok')")
        result = run_python(code)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "ok"), result.stderr)


if __name__ == "__main__":
    unittest.main()
