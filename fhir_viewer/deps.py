"""One way to detect and explain missing dependencies, shared by every entry point
(window, command line, and any module that needs a third-party package)."""
from __future__ import annotations

import importlib
import sys

_HELP = {
    "requests": "The 'requests' package is not installed. Run:  pip install -r requirements.txt",
    "tkinter": ("Tkinter (Python's window toolkit) is not available. On Windows, reinstall Python "
                "from python.org and keep 'tcl/tk and IDLE' ticked; on Linux install the "
                "python3-tk package."),
}


class MissingDependencyError(Exception):
    """A required package is missing. `str(error)` is a complete, user-ready message."""

    def __init__(self, missing: list[str]):
        self.missing = missing
        super().__init__("\n".join(_HELP.get(name, f"The '{name}' package is not available.")
                                   for name in missing))


def require(*modules: str) -> None:
    """Raise MissingDependencyError listing EVERY module that cannot be imported."""
    missing = []
    for name in modules:
        try:
            importlib.import_module(name)
        except ImportError:   # also covers a package that is present but broken (e.g. _tkinter)
            missing.append(name)
    if missing:
        raise MissingDependencyError(missing)


def show_error(title: str, message: str, *, dialog: bool = True) -> None:
    """Print to stderr always; also show a dialog when a window toolkit is available."""
    print(message, file=sys.stderr)
    if not dialog:
        return
    try:
        import tkinter
        from tkinter import messagebox
        root = tkinter.Tk()
        root.withdraw()
        messagebox.showerror(title, message)
        root.destroy()
    except Exception:
        pass   # no display or no Tkinter: the stderr message is enough
