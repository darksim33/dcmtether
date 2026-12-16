# Package architecture

> **TL;DR** — `src/dcmtether/` is split into four subpackages (`core`, `dicom`, `convert`, `derived`) plus an entry layer (`api`, `cli`, `report`, `gui`). Imports go one way, from the entry layer down to `core`. This page covers the layout, the dependency rule, where new code goes, and how to check the rule.

---

## Layout

```text
dcmtether/
  __init__.py   __main__.py   py.typed
  api.py   cli.py   report.py      # entry layer
  gui/                             # entry layer, optional tkinter window
  derived/                         # DICOM objects built from NIfTI
  convert/                         # DICOM <-> NIfTI, dataset on disk
  dicom/                           # reading and describing DICOM series
  core/                            # shared building blocks
```

| Package | Module | Purpose |
|---|---|---|
| `core` | `errors` | `DcmtetherError`, the base of all errors |
| | `progress` | `Progress` hook protocol and `no_progress` |
| | `uids` | UID root checks and UID derivation |
| | `_quiet` | `quiet_pydicom`, silences pydicom warnings |
| `dicom` | `scanning` | Reads headers, groups and classifies series (`Status`) |
| | `frames` | Frame views of Enhanced MR |
| | `diffusion` | b-value and gradient from standard and vendor tags |
| | `orientation` | DICOM and NIfTI orientation math |
| | `tether` | `*.tether.json`: the DICOM elements NIfTI cannot hold |
| | `naming` | File and folder names |
| | `deid_profile` | De-identification rules: Annex E actions and the retain options |
| | `deid_table` | DICOM PS3.15 Annex E Table E.1-1 as data |
| `convert` | `forward` | DICOM to NIfTI (`to-nii`) |
| | `reverse` | NIfTI to DICOM (`to-dcm`) |
| | `manifest` | The SQLite manifest of a dataset |
| | `merge` | Merging NIfTIs of a series |
| | `anonymize` | De-identified copy of a dataset (`anonymize`) |
| | `comparison` | `compare`: element-wise DICOM comparison |
| | `log` | Per-dataset log with a fixed field allowlist |
| `derived` | `base` | Shared code for SEG, parametric map and derived MR |
| | `seg` | DICOM SEG (`to-seg`) |
| | `pmap` | Parametric Map (`to-pmap`) |
| | `mr` | Derived MR (`to-mr`) |

## Dependency rule

Each layer may import from the layers below it, never from the ones above.

```text
cli, gui  ->  report  ->  api  ->  derived  ->  convert  ->  dicom  ->  core
```

- `core` imports no other dcmtether subpackage.
- `dicom` imports only `core`.
- `convert` imports `dicom` and `core`.
- `derived` imports `convert`, `dicom` and `core`. `derived.base` uses `convert.reverse`.
- `api` ties everything together. `cli`, `report` and `gui` call `api`; they do not reach into `convert` or `derived` for work, only for small helpers such as `merge.parse_ids`.

`log` lives in `convert` and not in `core` because it reads the manifest name and the log folder name from `convert.manifest` and `dicom.scanning`. In `core` it would break the rule.

## Public and internal names

Only the names in `dcmtether.__all__` are public ([API](../api.md)). Module paths such as `dcmtether.convert.forward` are internal and may move again.

In `__init__.py`, `__version__` is defined before the other imports, because modules in the subpackages import it with `from dcmtether import __version__`.

## Where new code goes

| New code | Goes in |
|---|---|
| Reads or classifies DICOM headers, no NIfTI | `dicom` |
| Writes NIfTI, DICOM series or files of the dataset folder | `convert` |
| A new DICOM derived object type | `derived`, next to `seg`; shared parts in `derived.base` |
| Needed by `dicom` and everything above (errors, hooks, UIDs) | `core` |
| A new command | function in `api.py`, command in `cli.py`, text in `report.py`, then the window in `gui/` |

Keep PHI rules in mind when adding modules: results, errors and log records name series by manifest id only (see `CLAUDE.md`).

## Checking the rule

There is no import checker in the test suite. A quick manual check lists the upward imports; both commands should print nothing:

```bash
grep -rnE --include="*.py" "^\s*(from|import) dcmtether\.(dicom|convert|derived|api)" src/dcmtether/core
grep -rnE --include="*.py" "^\s*(from|import) dcmtether\.(convert|derived|api)" src/dcmtether/dicom
```

Tests stay flat in `tests/`, one file per module, and import from the new paths (`from dcmtether.dicom import scanning`).
