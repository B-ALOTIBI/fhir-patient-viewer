"""Run the window:  python -m fhir_viewer"""
import sys


def main(*, show_dialog: bool = True) -> int:
    from .deps import MissingDependencyError, require, show_error

    try:
        require("tkinter", "requests")
    except MissingDependencyError as error:
        show_error("FHIR Patient Viewer", str(error), dialog=show_dialog)
        return 1

    import tkinter as tk
    from .ui import App

    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
