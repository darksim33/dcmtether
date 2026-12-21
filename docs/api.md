# Python API

Every command of the CLI is also a function. The functions do exactly what the commands do (the
CLI calls them) and return what the CLI prints as objects.

```python
import dcmtether as dt

result = dt.run("/path/to/dicom", "/path/to/dataset")
result.converted  # manifest ids, e.g. [1, 2, 4]
result.failed  # e.g. {3: "PatientName is missing"}

rebuilt = dt.to_dcm("dataset/sub-…/….nii.gz", "rebuilt/")
dt.compare("/path/to/dicom/series", "rebuilt/").identical  # True
```

Only the names listed on this page (`dcmtether.__all__`) are the API. Modules such as
`dcmtether.convert.forward` or `dcmtether.convert.manifest` are internal and may change.

## Rules that hold for every function

- **Paths** may be `str` or `pathlib.Path`.
- **A series that cannot be converted does not raise.** It is listed in the result with its
  reason, as on the console. Errors that stop a command raise a `DcmtetherError`.
- **Messages are safe.** Exception messages and reasons never contain patient names, UIDs,
  dates or paths; series are named by manifest id. Result objects do hold the paths that were
  written.
- **Logging.** Functions that work on a dataset write the same records to
  `DATASET/logs/dcmtether_<time>.jsonl` as the CLI ([formats](formats.md#log)). Pass
  `log=False` to write none.
- **Progress.** `scan`, `to_nii`, `run`, `merge_series` and `anonymize` take `progress=`, a callable used like `tqdm`
  (`progress(iterable, total=…, desc=…, unit=…)`), e.g. `progress=tqdm.tqdm`. Default: none.
- Existing files are never overwritten. Research use only.

## Converting

### `run(source, output=None, *, bids=False, full_name=False, log=True, progress=None)` → `RunResult`

Scan `source` and convert it into a dataset; safe to call again ([usage](usage.md#converting)).
The dataset is `output`, or `source` itself. Files are named `<LastnameFirstname>_<NN>_<ProtocolName>`;
`bids=True` names them the BIDS-inspired way, and `full_name=True` then uses the full patient
name in their subject labels (the `--BIDS` and `--full-name` options; both fixed for a dataset
on its first conversion, see [formats](formats.md#file-names)).

```python
result = dt.run("dicom/", "study/", bids=True, full_name=True)
if not result.ok:
    for series_id, reason in result.failed.items():
        print(series_id, reason)
```

`RunResult`:

| Field | |
|---|---|
| `scan` | `ScanSummary` of this scan |
| `new`, `rescanned`, `unchanged` | series ids, by what the scan meant for the manifest |
| `changed_after_conversion` | converted series whose source files differ now (not reconverted) |
| `missing` | series in the manifest that the scan no longer found (kept) |
| `conversion` | `ConversionResult` |
| `converted`, `failed`, `ok` | shortcuts to the same fields of `conversion` |

### `scan(source, dataset, *, log=True, progress=None)` → `ScanSummary`

Index and classify the series under `source` (headers only) and write the manifest to
`dataset`. Raises `ManifestError` if `dataset` already has one.

`ScanSummary`: `n_files`, `n_instances` (DICOM files), `n_skipped`, `skipped` (reason → number
of files), `series` and `count(status)`. Each entry of `series` is a `SeriesInfo`: `id`,
`status` (a `Status`: `SUPPORTED`, `SPLIT` or `UNSUPPORTED`), `reasons`, `n_instances` and
`body_part` (BodyPartExamined, or `None`).

```python
summary = dt.scan("dicom/", "study/")
for s in summary.series:
    if s.status is dt.Status.UNSUPPORTED:
        print(s.id, "; ".join(s.reasons))
```

### `to_nii(dataset, *, bids=False, full_name=False, log=True, progress=None)` → `ConversionResult`

Convert every scanned series of `dataset` that is not converted yet; failed ones are retried.
`bids` and `full_name` as for `run`.

`ConversionResult`: `outcomes` (one `Outcome` per attempted series: `series_id`, `ok`,
`message`, `outputs`, `warning`), and from them `converted` (ids), `failed` (id → reason),
`warnings` (id → text, e.g. a numbered duplicate name) and `ok`.

### `merge_series(dataset, ids=None, *, in_place=False, replace=False, log=True, progress=None)` → `MergeResult`

Merge series of one measurement (e.g. one series per IVIM b-value) into one 4D NIfTI under
`dataset/derivatives/merged/`, or beside the single series with `in_place=True`
(experimental; see [usage](usage.md)). `replace=True` (implies `in_place`) then removes the
single series' files if the merged `*.tether.json` was written. Without `ids`, groups are found
automatically. `MergeResult`: `groups`, `merged` and `skipped` (lists of `MergedGroup`:
`series_ids`, `n_volumes`, `path`, `skipped` (the reason a group was not written),
`tether_path`, `no_tether` (the reason no `*.tether.json` was written) and `rule`
(`"siemens-xa-split"`, `"diffusion-protocol"` or `"ids"`), `replaced` and `not_replaced`
(the reason the single series were kept)).
Raises `MergeError` if the series named in `ids` cannot be merged.

### `anonymize(dataset, output, *, keep_device=False, keep_descriptions=False, subject_label=None, session_label=None, pseudonyms=None, log=True, progress=None)` → `AnonymizeResult`

Write a de-identified copy of `dataset` into `output` (a new or empty folder outside the
dataset): DICOM PS3.15 Annex E Basic profile with dates moved back per subject (see
[usage](usage.md#sharing)). `subject_label`/`session_label` (a dataset with one subject and
one session) or `pseudonyms` (path of a [pseudonym file](formats.md#pseudonym-file-anonymize---pseudonyms))
choose the pseudonyms instead of numbering them, only on a dataset that was never anonymized
([usage](usage.md#chosen-pseudonyms)). `AnonymizeResult`: `output`, `exported` (list of `Exported`:
`series_ids`, `chunk`, `path` relative to `output`), `not_exported` (list of `NotExported`:
`series_ids` and the `reason`), `not_converted` (ids of series without output), `n_subjects`,
`n_sessions`, `n_files_skipped` (dataset files not copied) and `ok` (nothing in
`not_exported`). Raises `AnonymizeError` if `output` is not empty or the folders contain each
other, or if chosen pseudonyms are invalid, cannot be matched to the dataset or the dataset was
anonymized before (nothing is written then).

## Back to DICOM

### `to_dcm(nifti, output, *, log=True)` → `DcmResult`

Rebuild the DICOM files of a converted NIfTI from it and the `*.tether.json` next to it, into
the folder `output`. `DcmResult`: `paths` and `transfer_syntax_change` (`(source, written)`
names for lossless compressed sources, else `None`).

### `compare(original, rebuilt)` → `Report`

Compare two DICOM series (folders) element by element, paired by SOPInstanceUID. `Report`:
`identical`, `n_compared`, `differences` and `notes` (lists of `Difference` with `instance`,
`where`, `kind`), and `lines()` for printing.

## Derivatives

`metadata` is a dcmqi template: a path to the JSON file or the loaded `dict`
([examples](examples/)). The derivative must lie on the grid of `nifti`, a converted source
(for a 4D source: its first three axes, see [4D sources](usage.md#4d-sources)). `n_sources`
on the results counts the source files referenced: for a 4D source, those of every volume.

New Series and SOP Instance UIDs end in digits hashed from the source and the derived content
(same input → same UIDs). The keywords `uid_root` and `uid_source` choose how they start:

| Keywords | New UIDs start with |
|---|---|
| neither (default) | `2.25.` (synthetic, no organisation root needed) |
| `uid_root="1.2.3"` | the given root; use only one your organisation owns (at most 39 characters) |
| `uid_source=True` | the source series UID up to its last dot, shortened at a dot to 39 characters (another organisation's root) |

`uid_root` and `uid_source` cannot be combined. If the source UID is malformed or has no usable
stem, synthetic UIDs are written and the result's `uid_fallback` is true.

### `to_seg(nifti, labels, metadata, output, *, uid_root=None, uid_source=False, log=True)` → `SegResult`

Write the label map `labels` as a DICOM SEG file `output`. `SegResult`: `path`,
`segment_numbers` (label value → segment number), `n_sources` and `uid_fallback`.

### `to_pmap(nifti, map, metadata, output, *, uid_root=None, uid_source=False, log=True)` → `PmapResult`

Write `map` (e.g. ADC, QSM) as a DICOM Parametric Map file `output`. `PmapResult`: `path`,
`dtype`, `n_sources` and `uid_fallback`.

### `to_mr(nifti, derivative, metadata, output, *, uid_root=None, uid_source=False, log=True)` → `DerivedMRResult`

Write a label map (SEG template) or map (parametric map template) as classic derived MR
images into the folder `output`, for PACS without SEG / Parametric Map support and for
ITK/GDCM-based viewers. Classic and enhanced (multi-frame) sources, 3D or 4D.
`DerivedMRResult`: `paths`, `kind` (`"labels"` or `"map"`), `max_error`, `rounded`
(the error comes only from rounding the rescale values, not from quantizing a float map) and
`uid_fallback`.

```python
template = {"SeriesNumber": "900", "QuantityValueCode": {...}, "MeasurementUnitsCode": {...}}
dt.to_pmap(nifti, "adc.nii.gz", template, "adc.dcm")
```

## Errors

| Exception | Raised when |
|---|---|
| `DcmtetherError` | base class of all of the following |
| `ManifestError` | no manifest, a manifest that already exists, another SOURCE, a SOURCE with `sub-*` folders on the first in-place run, `full_name` on a short-label dataset, `bids` on a dataset converted with the default names |
| `ConversionError` | a series cannot be converted (normally reported per series, not raised) |
| `ReverseError` | `to_dcm`: the NIfTI does not match its tether, or output files exist |
| `MergeError` | `merge_series`: named series that are not converted, split, or not on one grid |
| `AnonymizeError` | `anonymize`: `output` not empty, inside the dataset, or containing it; chosen pseudonyms invalid, unmatched, or the dataset was anonymized before |
| `TetherError` | a `*.tether.json` is unreadable, foreign, too old or damaged |
| `DerivedError` | `to_seg`, `to_pmap`, `to_mr`: bad template, derivative off the grid, unsupported source, output exists |
| `UidError` | `to_seg`, `to_pmap`, `to_mr`: malformed or too long `uid_root`, or `uid_root` together with `uid_source` (raised before any file is read) |

A path that does not exist raises `FileNotFoundError` (`NotADirectoryError` for a file where a
folder is needed). `__version__` holds the installed version.
