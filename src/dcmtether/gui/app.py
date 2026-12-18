"""The window: one tab per kind of command, a progress bar and a shared output pane.

Paths entered here stay in the input fields: they are never shown in the output, the title or
any file, because folder and file names can identify patients.
"""

import base64
import tkinter as tk
from collections.abc import Callable
from importlib import resources
from tkinter import filedialog, messagebox, ttk

from dcmtether import __version__, api, report
from dcmtether.convert.merge import parse_ids
from dcmtether.core.errors import DcmtetherError
from dcmtether.core.uids import UidError, check_root
from dcmtether.gui import theme
from dcmtether.gui.worker import Done, Failed, Lines, Progress, Task, Worker

POLL_MS = 100
TITLE = "dcmtether"
NOTICE = "Research use only — not for clinical or diagnostic use."

#: Browse dialogs by kind of path field.
_DIRECTORY, _FILE, _NIFTI, _JSON, _SAVE_DCM = "directory", "file", "nifti", "json", "save-dcm"
_CSV = "csv"
_FILETYPES = {
    _NIFTI: [("NIfTI", "*.nii.gz *.nii"), ("All files", "*.*")],
    _CSV: [("CSV", "*.csv"), ("All files", "*.*")],
    _JSON: [("JSON template", "*.json"), ("All files", "*.*")],
    _SAVE_DCM: [("DICOM", "*.dcm"), ("All files", "*.*")],
}
#: Window and taskbar icon (the logo of docs/assets), small to large.
ICON_SIZES = (32, 64, 256)
#: Where a merge writes: derivatives/merged, beside the series, or beside them and replacing them.
PLACEMENTS = {
    "merged": "In derivatives/merged (the single series stay)",
    "in_place": "Beside the converted series",
    "replace": "Beside the series, then remove the single series",
}
DERIVATIVES = {
    "seg": "Segmentation (SEG)",
    "pmap": "Parametric Map",
    "mr": "Derived MR images (any PACS)",
}
#: How the new UIDs of a derivative start (the CLI's default, --uid-root, --uid-source).
UID_MODES = {
    "synthetic": "Synthetic (2.25.)",
    "root": "Org root",
    "source": "Source stem",
}


def _icons() -> list[tk.PhotoImage]:
    folder = resources.files("dcmtether.gui")
    return [
        tk.PhotoImage(data=base64.b64encode((folder / f"icon-{size}.png").read_bytes()))
        for size in ICON_SIZES
    ]


class App:
    def __init__(self, root: tk.Tk | tk.Toplevel) -> None:
        self.root = root
        self.worker = Worker()
        self.fields: dict[str, tk.StringVar] = {}
        self.bids = tk.BooleanVar(value=False)
        self.full_name = tk.BooleanVar(value=False)
        self.compare_after = tk.BooleanVar(value=True)
        self.derivative = tk.StringVar(value="seg")
        self.uid_mode = tk.StringVar(value="synthetic")
        self.placement = tk.StringVar(value="merged")
        self.keep_device = tk.BooleanVar(value=False)
        self.keep_descriptions = tk.BooleanVar(value=False)
        self.show_log = tk.BooleanVar(value=False)  # not stored: the app keeps no settings
        self.dark_mode = tk.BooleanVar(value=theme.current() == "dark")  # follows the system
        self._buttons: list[ttk.Button] = []

        root.title(TITLE)
        self._icons = _icons()  # keep references: Tk drops images that Python lets go of
        root.iconphoto(True, *self._icons)
        root.minsize(640, 300)
        root.protocol("WM_DELETE_WINDOW", self.close)
        outer = ttk.Frame(root, padding=8)
        outer.pack(fill="both", expand=True)

        tabs = ttk.Notebook(outer)
        tabs.pack(fill="x")
        self.tabs = tabs
        self._convert_tab(tabs)
        self._merge_tab(tabs)
        self._anonymize_tab(tabs)
        self._rebuild_tab(tabs)
        self._compare_tab(tabs)
        self._derivatives_tab(tabs)

        progress = ttk.Frame(outer)
        progress.pack(fill="x", pady=(8, 0))
        self.status = tk.StringVar(value="Ready.")
        self.count = tk.StringVar(value="")
        ttk.Label(progress, textvariable=self.status).grid(row=0, column=0, sticky="w")
        ttk.Label(progress, textvariable=self.count).grid(row=0, column=1, sticky="e")
        self.bar = ttk.Progressbar(progress, mode="determinate")
        self.bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        ttk.Checkbutton(
            progress, text="Show log", variable=self.show_log, command=self._toggle_log
        ).grid(row=2, column=0, sticky="w", pady=(4, 0))
        ttk.Checkbutton(
            progress,
            text="Dark mode",
            style="Switch.TCheckbutton",
            variable=self.dark_mode,
            command=self._toggle_theme,
        ).grid(row=2, column=1, sticky="e", pady=(4, 0))
        progress.columnconfigure(0, weight=1)

        # The log is always filled; it is only shown on request (or when a run had problems).
        self._log = ttk.Frame(outer)
        self.output = tk.Text(self._log, height=14, wrap="word", state="disabled")
        scroll = ttk.Scrollbar(self._log, command=self.output.yview)
        self.output.configure(yscrollcommand=scroll.set)
        self.output.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        self._footer = ttk.Label(outer, text=f"{NOTICE}  v{__version__}", style="Hint.TLabel")
        self._footer.pack(anchor="e", pady=(8, 0))
        theme.restyle(self.output)

    def _toggle_theme(self) -> None:
        theme.apply("dark" if self.dark_mode.get() else "light")
        theme.restyle(self.output)

    def _toggle_log(self) -> None:
        if self.show_log.get():
            self._log.pack(fill="both", expand=True, pady=(8, 0), before=self._footer)
        else:
            self._log.pack_forget()

    def _open_log(self) -> None:
        self.show_log.set(True)
        self._toggle_log()

    # --- layout helpers --------------------------------------------------------------------

    def _path_row(self, frame: ttk.Frame, row: int, key: str, label: str, kind: str) -> None:
        var = self.fields.setdefault(key, tk.StringVar())
        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=2)
        ttk.Entry(frame, textvariable=var, width=60).grid(row=row, column=1, sticky="ew", padx=4)
        ttk.Button(frame, text="Browse…", command=lambda: self._browse(var, kind)).grid(
            row=row, column=2
        )

    def _run_button(self, frame: ttk.Frame, row: int, text: str, command: Callable) -> None:
        button = ttk.Button(frame, text=text, command=command)
        button.grid(row=row, column=1, sticky="e", pady=(8, 0))
        self._buttons.append(button)

    def _tab(self, tabs: ttk.Notebook, title: str, hint: str) -> ttk.Frame:
        frame = ttk.Frame(tabs, padding=8)
        frame.columnconfigure(1, weight=1)
        tabs.add(frame, text=title)
        ttk.Label(frame, text=hint, style="Hint.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 6)
        )
        return frame

    def _browse(self, var: tk.StringVar, kind: str) -> None:
        if kind == "output":  # derivatives: a file for SEG / Parametric Map, a folder for MR
            kind = _DIRECTORY if self.derivative.get() == "mr" else _SAVE_DCM
        if kind == _DIRECTORY:
            path = filedialog.askdirectory(parent=self.root, mustexist=False)
        elif kind == _SAVE_DCM:
            path = filedialog.asksaveasfilename(
                parent=self.root, defaultextension=".dcm", filetypes=_FILETYPES[_SAVE_DCM]
            )
        else:
            path = filedialog.askopenfilename(
                parent=self.root, filetypes=_FILETYPES.get(kind, [("All files", "*.*")])
            )
        if path:
            var.set(path)

    # --- tabs ------------------------------------------------------------------------------

    def _convert_tab(self, tabs: ttk.Notebook) -> None:
        frame = self._tab(
            tabs,
            "Convert",
            "DICOM folder → NIfTI dataset. Safe to run again: only new or failed series are done.",
        )
        self._path_row(frame, 1, "source", "DICOM folder", _DIRECTORY)
        self._path_row(frame, 2, "dataset", "Dataset folder", _DIRECTORY)
        ttk.Label(frame, text="Empty: written into the DICOM folder.", style="Hint.TLabel").grid(
            row=3, column=1, sticky="w", padx=4
        )
        ttk.Checkbutton(
            frame, text="BIDS-style file names", variable=self.bids, command=self._bids_changed
        ).grid(row=4, column=1, sticky="w", padx=4)
        self.full_name_check = ttk.Checkbutton(
            frame, text="Full patient name in subject labels", variable=self.full_name
        )
        self.full_name_check.grid(row=5, column=1, sticky="w", padx=4)
        self._bids_changed()
        self._run_button(frame, 6, "Convert", self.convert)

    def _bids_changed(self) -> None:
        # Short file names always use the full name: the option only applies to BIDS names.
        self.full_name_check.state(["!disabled"] if self.bids.get() else ["disabled"])

    def _merge_tab(self, tabs: ttk.Notebook) -> None:
        frame = self._tab(
            tabs,
            "Merge",
            "Experimental: series of one measurement (e.g. one per b-value) → one 4D NIfTI.",
        )
        self._path_row(frame, 1, "merge_dataset", "Dataset folder", _DIRECTORY)
        ttk.Label(frame, text="Series ids").grid(row=2, column=0, sticky="w", pady=2)
        ids = self.fields.setdefault("merge_ids", tk.StringVar())
        ttk.Entry(frame, textvariable=ids, width=20).grid(row=2, column=1, sticky="w", padx=4)
        ttk.Label(
            frame, text="e.g. 4,5,6 — empty: find the groups automatically.", style="Hint.TLabel"
        ).grid(row=3, column=1, sticky="w", padx=4)
        places = ttk.Frame(frame)
        places.grid(row=4, column=1, sticky="w", padx=4)
        for value, text in PLACEMENTS.items():
            ttk.Radiobutton(places, text=text, value=value, variable=self.placement).pack(
                anchor="w"
            )
        self._run_button(frame, 5, "Merge", self.merge)

    def _anonymize_tab(self, tabs: ttk.Notebook) -> None:
        frame = self._tab(
            tabs,
            "Anonymize",
            "Dataset → de-identified copy for sharing (DICOM PS3.15 Annex E). Check it before "
            "sharing: burned-in text and faces are not removed.",
        )
        self._path_row(frame, 1, "anon_dataset", "Dataset folder", _DIRECTORY)
        self._path_row(frame, 2, "anon_output", "Output folder", _DIRECTORY)
        ttk.Label(
            frame, text="A new or empty folder, outside the dataset.", style="Hint.TLabel"
        ).grid(row=3, column=1, sticky="w", padx=4)
        ttk.Checkbutton(
            frame,
            text="Keep device identity (station name, serial numbers)",
            variable=self.keep_device,
        ).grid(row=4, column=1, sticky="w", padx=4)
        ttk.Checkbutton(
            frame,
            text="Keep study, series and protocol descriptions",
            variable=self.keep_descriptions,
        ).grid(row=5, column=1, sticky="w", padx=4)
        ttk.Label(
            frame,
            text="Optional, only on a dataset that was never anonymized: choose the pseudonyms "
            "(e.g. the study's IDs) instead of sub-001 / ses-01.",
            style="Hint.TLabel",
        ).grid(row=6, column=0, columnspan=3, sticky="w", pady=(8, 2))
        for row, key, label in (
            (7, "anon_subject", "Subject pseudonym"),
            (8, "anon_session", "Session pseudonym"),
        ):
            var = self.fields.setdefault(key, tk.StringVar())
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=2)
            ttk.Entry(frame, textvariable=var, width=20).grid(row=row, column=1, sticky="w", padx=4)
        ttk.Label(
            frame,
            text="For a dataset with one subject (one session); letters and digits only.",
            style="Hint.TLabel",
        ).grid(row=9, column=1, sticky="w", padx=4)
        self._path_row(frame, 10, "anon_pseudonyms", "Pseudonym file", _CSV)
        ttk.Label(
            frame,
            text="Or a CSV file: patient_id,subject[,session_date,session] (several subjects).",
            style="Hint.TLabel",
        ).grid(row=11, column=1, sticky="w", padx=4)
        self._run_button(frame, 12, "Anonymize", self.anonymize)

    def _rebuild_tab(self, tabs: ttk.Notebook) -> None:
        frame = self._tab(tabs, "Rebuild", "Converted NIfTI → the original DICOM files.")
        self._path_row(frame, 1, "rebuild_nifti", "NIfTI file", _NIFTI)
        self._path_row(frame, 2, "rebuild_output", "Output folder", _DIRECTORY)
        ttk.Checkbutton(
            frame, text="Compare with the original folder:", variable=self.compare_after
        ).grid(row=3, column=1, sticky="w", padx=4)
        self._path_row(frame, 4, "rebuild_original", "Original folder", _DIRECTORY)
        self._run_button(frame, 5, "Rebuild", self.rebuild)

    def _compare_tab(self, tabs: ttk.Notebook) -> None:
        frame = self._tab(tabs, "Compare", "Two DICOM series, element by element.")
        self._path_row(frame, 1, "original", "Original folder", _DIRECTORY)
        self._path_row(frame, 2, "rebuilt", "Rebuilt folder", _DIRECTORY)
        self._run_button(frame, 3, "Compare", self.compare)

    def _derivatives_tab(self, tabs: ttk.Notebook) -> None:
        frame = self._tab(
            tabs,
            "Derivatives",
            "Label map or map on the grid of a converted NIfTI → DICOM. Templates: "
            "docs/examples/ (dcmqi format).",
        )
        kinds = ttk.Frame(frame)
        kinds.grid(row=1, column=1, sticky="w", padx=4)
        for value, text in DERIVATIVES.items():
            ttk.Radiobutton(kinds, text=text, value=value, variable=self.derivative).pack(
                side="left", padx=(0, 12)
            )
        self._path_row(frame, 2, "source_nifti", "Source NIfTI", _NIFTI)
        self._path_row(frame, 3, "derivative", "Label map / map", _NIFTI)
        self._path_row(frame, 4, "template", "Template (JSON)", _JSON)
        ttk.Label(frame, text="UIDs").grid(row=5, column=0, sticky="w", pady=2)
        modes = ttk.Frame(frame)
        modes.grid(row=5, column=1, sticky="w", padx=4)
        for value, text in UID_MODES.items():
            ttk.Radiobutton(
                modes,
                text=text,
                value=value,
                variable=self.uid_mode,
                command=self._uid_mode_changed,
            ).pack(side="left", padx=(0, 12))
        ttk.Label(frame, text="UID root").grid(row=6, column=0, sticky="w", pady=2)
        root = self.fields.setdefault("uid_root", tk.StringVar())
        self.uid_root_entry = ttk.Entry(frame, textvariable=root, width=40)
        self.uid_root_entry.grid(row=6, column=1, sticky="w", padx=4)
        ttk.Label(
            frame, text="Org root: only one your organisation owns.", style="Hint.TLabel"
        ).grid(row=7, column=1, sticky="w", padx=4)
        self._uid_mode_changed()
        self._path_row(frame, 8, "derived_output", "Output", "output")
        self._run_button(frame, 9, "Write DICOM", self.derive)

    def _uid_mode_changed(self) -> None:
        self.uid_root_entry.state(["!disabled"] if self.uid_mode.get() == "root" else ["disabled"])

    # --- commands --------------------------------------------------------------------------

    def value(self, key: str) -> str:
        return self.fields[key].get().strip()

    def _missing(self, *keys: str) -> bool:
        empty = [k for k in keys if not self.value(k)]
        if empty:
            self._show_error("Please fill in every field.")
        return bool(empty)

    def convert(self) -> None:
        if self._missing("source"):
            return
        source, dataset, bids, full_name = (
            self.value("source"),
            self.value("dataset"),
            self.bids.get(),
            self.full_name.get(),
        )

        def task(progress, show) -> tuple[list[str], bool]:
            result = api.run(
                source,
                dataset or None,
                bids=bids,
                full_name=full_name,
                progress=progress,
                _scanned=lambda summary, update: show(report.update_lines(summary, update)),
            )
            return report.conversion_lines(result.conversion), result.ok

        self._start("Convert", task)

    def merge(self) -> None:
        if self._missing("merge_dataset"):
            return
        try:
            ids = parse_ids(self.value("merge_ids"))
        except DcmtetherError as exc:
            self._show_error(str(exc))
            return
        placement = self.placement.get()
        if placement == "replace" and not self._confirm(
            "This removes the single series' files once their merged file is written. Continue?"
        ):
            return
        dataset = self.value("merge_dataset")

        def task(progress, show) -> tuple[list[str], bool]:
            result = api.merge_series(
                dataset,
                ids,
                in_place=placement != "merged",
                replace=placement == "replace",
                progress=progress,
            )
            return report.merge_lines(result), report.merge_ok(result, ids is not None)

        self._start("Merge", task)

    def anonymize(self) -> None:
        if self._missing("anon_dataset", "anon_output"):
            return
        dataset, output = self.value("anon_dataset"), self.value("anon_output")
        keep_device, keep_descriptions = self.keep_device.get(), self.keep_descriptions.get()
        subject_label = self.value("anon_subject") or None
        session_label = self.value("anon_session") or None
        pseudonyms = self.value("anon_pseudonyms") or None

        def task(progress, show) -> tuple[list[str], bool]:
            result = api.anonymize(
                dataset,
                output,
                keep_device=keep_device,
                keep_descriptions=keep_descriptions,
                subject_label=subject_label,
                session_label=session_label,
                pseudonyms=pseudonyms,
                progress=progress,
            )
            return report.anonymize_lines(result), report.anonymize_ok(result)

        self._start("Anonymize", task)

    def rebuild(self) -> None:
        compare = self.compare_after.get()
        keys = ("rebuild_nifti", "rebuild_output") + (("rebuild_original",) if compare else ())
        if self._missing(*keys):
            return
        nifti, output = self.value("rebuild_nifti"), self.value("rebuild_output")
        original = self.value("rebuild_original")

        def task(progress, show) -> tuple[list[str], bool]:
            lines = report.dcm_lines(api.to_dcm(nifti, output))
            if not compare:
                return lines, True
            show(lines)
            result = api.compare(original, output)
            return report.compare_lines(result), result.identical

        self._start("Rebuild", task)

    def compare(self) -> None:
        if self._missing("original", "rebuilt"):
            return
        original, rebuilt = self.value("original"), self.value("rebuilt")

        def task(progress, show) -> tuple[list[str], bool]:
            result = api.compare(original, rebuilt)
            return report.compare_lines(result), result.identical

        self._start("Compare", task)

    def derive(self) -> None:
        mode = self.uid_mode.get()
        keys = ("source_nifti", "derivative", "template", "derived_output")
        if self._missing(*keys, *(("uid_root",) if mode == "root" else ())):
            return
        uid_root = None
        if mode == "root":
            try:
                uid_root = check_root(self.value("uid_root"))
            except UidError as exc:  # value-free message, like the CLI
                self._show_error(str(exc))
                return
        kind = self.derivative.get()
        args = [self.value(k) for k in keys]
        options = {"uid_root": uid_root, "uid_source": mode == "source"}

        def task(progress, show) -> tuple[list[str], bool]:
            # A source-stem fallback counts as a problem, so the log with its note opens.
            if kind == "seg":
                result = api.to_seg(*args, **options)
                return report.seg_lines(result), not result.uid_fallback
            if kind == "pmap":
                result = api.to_pmap(*args, **options)
                return report.pmap_lines(result), not result.uid_fallback
            result = api.to_mr(*args, **options)
            return report.mr_lines(result), not result.uid_fallback

        self._start(DERIVATIVES[kind], task)

    # --- running ---------------------------------------------------------------------------

    def _start(self, title: str, task: Task) -> None:
        self._clear()
        self._write([f"{title}…"])
        self._set_busy(True)
        self.status.set("Working…")
        self.count.set("")
        self.bar.configure(mode="indeterminate", value=0)
        self.bar.start(15)
        self.worker.start(task)
        self.root.after(POLL_MS, self._poll)

    def _poll(self) -> None:
        for message in self.worker.messages():
            match message:
                case Progress(desc, n, total):
                    self.status.set(desc or "Working…")
                    if total:
                        self.bar.stop()
                        self.bar.configure(mode="determinate", maximum=total, value=n)
                        self.count.set(f"{n} / {total}")
                case Lines(lines):
                    self._write(lines)
                case Done(lines, ok):
                    self._write(lines)
                    if not ok:
                        self._open_log()
                    self._finish("Done." if ok else "Done, with problems (see log).", full=True)
                    return
                case Failed(text):
                    self._write([f"Error: {text}"])
                    self._open_log()
                    self._finish("Failed.")
                    self._show_error(text)
                    return
        self.root.after(POLL_MS, self._poll)

    def _finish(self, status: str, full: bool = False) -> None:
        """Back to idle; after a finished command the bar stays full (also for commands
        without steps to count) until the next one starts."""
        self.bar.stop()
        self.bar.configure(mode="determinate", maximum=1, value=1 if full else 0)
        self.status.set(status)
        self._set_busy(False)

    def _set_busy(self, busy: bool) -> None:
        for button in self._buttons:
            button.state(["disabled"] if busy else ["!disabled"])

    def _clear(self) -> None:
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.configure(state="disabled")

    def _write(self, lines: list[str]) -> None:
        self.output.configure(state="normal")
        for line in lines:
            self.output.insert("end", line + "\n")
        self.output.configure(state="disabled")
        self.output.see("end")

    def text(self) -> str:
        """The output pane's content."""
        return self.output.get("1.0", "end-1c")

    def _confirm(self, text: str) -> bool:
        return messagebox.askyesno(TITLE, text, parent=self.root)

    def _show_error(self, text: str) -> None:
        messagebox.showerror(TITLE, text, parent=self.root)

    def close(self) -> None:
        if self.worker.busy and not messagebox.askyesno(
            TITLE,
            "A command is still running. Quit anyway? The series it is working on may be "
            "left unfinished.",
            parent=self.root,
        ):
            return
        self.root.destroy()
