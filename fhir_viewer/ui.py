"""The Tkinter window. A thin layer: it wires buttons to `services`, shows
`reports` output, and runs slow work through `AsyncRunner` so it never freezes."""
from __future__ import annotations

from .deps import require

require("tkinter", "requests")   # one clear message listing everything that is missing

import tkinter as tk  # noqa: E402
from tkinter import ttk  # noqa: E402

from . import quality, reports, services  # noqa: E402
from .async_runner import AsyncRunner  # noqa: E402
from .client import FhirClient  # noqa: E402
from .errors import friendly_message  # noqa: E402

# A newer action on a channel replaces an older one on the SAME channel only.
LIST = "list"   # name searches and "find patients with...": the left-hand list
VIEW = "view"   # a patient record or a quality report: the right-hand pane

RECORD_TYPES = [kind.label for kind in services.RECORD_KINDS]
FLAG_COLOURS = {"empty": "#999999", "sparse": "#b9770e"}
SAMPLE_SIZES = ["100 patients", "300 patients", "500 patients"]


class App:
    def __init__(self, root: tk.Tk, client: FhirClient | None = None,
                 runner: AsyncRunner | None = None):
        self.root = root
        self.client = client or FhirClient()
        self.runner = runner or AsyncRunner()
        self.ids: list[str] = []   # patient IDs, parallel to the listbox rows

        root.title("FHIR Patient Viewer")
        root.geometry("980x600")
        root.minsize(760, 420)

        # status bar first, so it spans the whole bottom edge
        self.status = ttk.Label(root, text="Search for a patient, or pick a record type and press Find.",
                                anchor="w", padding=(8, 2))
        self.status.pack(side="bottom", fill="x")

        left = ttk.Frame(root, padding=8)
        left.pack(side="left", fill="y")

        ttk.Label(left, text="Search by name").pack(anchor="w")
        row = ttk.Frame(left)
        row.pack(fill="x", pady=(2, 8))
        self.entry = ttk.Entry(row, width=22)
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", lambda _event: self.do_search())
        ttk.Button(row, text="Search", command=self.do_search).pack(side="left", padx=(6, 0))

        ttk.Label(left, text="Or patients that have...").pack(anchor="w")
        row2 = ttk.Frame(left)
        row2.pack(fill="x", pady=(2, 8))
        self.record_type = ttk.Combobox(row2, state="readonly", width=19, values=RECORD_TYPES)
        self.record_type.current(0)
        self.record_type.pack(side="left")
        ttk.Button(row2, text="Find", command=self.do_find).pack(side="left", padx=(6, 0))

        ttk.Label(left, text="Or check data quality of...").pack(anchor="w")
        row3 = ttk.Frame(left)
        row3.pack(fill="x", pady=(2, 8))
        self.sample = ttk.Combobox(row3, state="readonly", width=19, values=SAMPLE_SIZES)
        self.sample.current(1)
        self.sample.pack(side="left")
        ttk.Button(row3, text="Analyze", command=self.do_quality).pack(side="left", padx=(6, 0))
        ttk.Button(left, text="Analyze the name typed above",
                   command=self.do_quality_name).pack(fill="x", pady=(0, 8))

        list_frame = ttk.Frame(left)
        list_frame.pack(fill="both", expand=True)
        self.listbox = tk.Listbox(list_frame, width=40, exportselection=False,
                                  font=("Segoe UI", 10), activestyle="none")
        scroll = ttk.Scrollbar(list_frame, command=self.listbox.yview)
        self.listbox.config(yscrollcommand=scroll.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.listbox.bind("<<ListboxSelect>>", self.on_select)

        right = ttk.Frame(root, padding=(0, 8, 8, 8))
        right.pack(side="left", fill="both", expand=True)
        text_frame = ttk.Frame(right)
        text_frame.pack(fill="both", expand=True)
        self.text = tk.Text(text_frame, wrap="word", font=("Segoe UI", 10), padx=12, pady=10,
                            state="disabled", relief="solid", borderwidth=1)
        text_scroll = ttk.Scrollbar(text_frame, command=self.text.yview)
        self.text.config(yscrollcommand=text_scroll.set)
        text_scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_config("title", font=("Segoe UI", 18, "bold"))
        self.text.tag_config("h", font=("Segoe UI", 11, "bold"), spacing1=6)
        self.text.tag_config("dim", foreground="#777777")
        self.text.tag_config("err", foreground="#c0392b")
        self.text.tag_config("warn", foreground="#b9770e")

        self.show_message("Select a patient on the left.")
        self.poll()

    # ---------- plumbing ----------
    def poll(self) -> None:
        """Main thread, every 100 ms: deliver finished background results."""
        self.runner.drain()
        self.root.after(100, self.poll)

    def run(self, work, on_ok, *, channel: str, on_error) -> None:
        """Start background work. The token is taken now, so anything started later on the
        same channel makes this answer stale."""
        token = self.runner.next_token(channel)
        self.runner.submit(work, on_ok, on_error, token, channel=channel)

    def on_list_error(self, error: Exception) -> None:
        """A failed search must not wipe out the record being read: say it in the status bar."""
        self.status.config(text=friendly_message(error))

    def on_view_error(self, error: Exception) -> None:
        self.status.config(text="Something went wrong.")
        self.render([("Something went wrong\n", "h"), (friendly_message(error) + "\n", "err")])

    def render(self, pieces) -> None:
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        for piece, tag in pieces:
            self.text.insert("end", piece, tag)
        self.text.config(state="disabled")

    def show_message(self, message: str) -> None:
        self.render([(message, "dim")])

    # ---------- actions ----------
    def do_search(self) -> None:
        name = self.entry.get().strip()
        if not name:
            self.status.config(text="Type a name first.")
            return
        self.status.config(text=f"Searching for '{name}'...")
        self.run(lambda: services.search_patients(self.client, name), self.fill_list,
                 channel=LIST, on_error=self.on_list_error)

    def do_find(self) -> None:
        kind = self.record_type.get()
        self.status.config(text=f"Finding patients with {kind.lower()} records...")
        self.run(lambda: services.find_patients_with_data(self.client, kind), self.fill_list,
                 channel=LIST, on_error=self.on_list_error)

    def fill_list(self, result: services.HitList) -> None:
        self.listbox.delete(0, "end")
        self.ids = [hit.id for hit in result.hits]
        for row, hit in enumerate(result.hits):
            detail = f"  [{hit.detail}]" if hit.detail else ""
            flag = f"  <{hit.flag}>" if hit.flag else ""
            self.listbox.insert("end", f"{hit.label}{detail}{flag}   #{hit.id[:12]}")
            if hit.level in FLAG_COLOURS:
                self.listbox.itemconfig(row, foreground=FLAG_COLOURS[hit.level])
        notes = []
        if result.scanned:
            notes.append(f"scanned {result.scanned} records")
        if result.skipped_in_error:
            notes.append(f"{result.skipped_in_error} marked entered-in-error ignored")
        if result.missing_patients:
            notes.append(f"{result.missing_patients} point(s) to patients that don't exist, skipped")
        if result.unverified:
            notes.append(f"{result.unverified} patient(s) could not be checked and were left out")
        if result.stopped_by == "pages":
            notes.append(f"stopped after {result.pages} requests: the server sends small pages")
        elif result.stopped_by == "records":
            notes.append("stopped at the record limit")
        detail = f" ({'; '.join(notes)})" if notes else ""
        if not result.hits:
            self.status.config(text=f"No patients found.{detail}")
            return
        more = " More exist: narrow your search." if not result.complete else ""
        self.status.config(text=f"{len(result.hits)} patient(s) listed{detail}.{more}")

    def on_select(self, _event) -> None:
        selection = self.listbox.curselection()
        if not selection:
            return
        patient_id = self.ids[selection[0]]
        self.status.config(text=f"Loading patient {patient_id}...")
        self.show_message("Loading...")
        self.run(lambda: services.load_patient_record(self.client, patient_id),
                 self.show_record, channel=VIEW, on_error=self.on_view_error)

    def show_record(self, record: services.PatientRecord) -> None:
        self.render(reports.build_patient_report(record))
        self.status.config(text="Loaded.")

    def do_quality(self) -> None:
        self.start_quality()

    def do_quality_name(self) -> None:
        name = self.entry.get().strip()
        if not name:
            self.status.config(text="Type a name in the search box first.")
            return
        self.start_quality(name)

    def start_quality(self, name: str | None = None) -> None:
        size = int(self.sample.get().split()[0])
        self.listbox.selection_clear(0, "end")
        what = f"patients matching '{name}'" if name else "patients"
        self.status.config(text=f"Analyzing up to {size} {what}... this can take a few seconds.")
        self.show_message("Analyzing...")

        def work() -> quality.QualityStats:  # runs in a background thread
            sample = services.sample_patients(self.client, size, name)
            return quality.analyze_patients(
                sample.patients, scope_name=name, requested=size,
                complete_set=sample.complete, sorted_by_recent=sample.sorted_by_recent)

        self.run(work, self.show_quality, channel=VIEW, on_error=self.on_view_error)

    def show_quality(self, stats: quality.QualityStats) -> None:
        self.render(reports.build_quality_report(stats))
        self.status.config(text=f"Analyzed {stats.total} patients.")
