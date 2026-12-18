# Usage

All commands: `uv run dcmtether --help`, `uv run dcmtether COMMAND --help`. Output never shows
patient names, UIDs or file paths; series are named by their **manifest id** (`series #3`).
Existing files are never overwritten. Research use only.

Every command is also a Python function with the same behaviour: see [Python API](api.md).
Without a terminal: the [desktop app](gui.md).

## Workflow

```
DICOM folder ──run──▶ dataset (NIfTI + *.tether.json + sidecar, manifest.sqlite)
                         │
                         ├── to-dcm ──▶ DICOM identical to the original ──compare──▶ check
                         │
your tool ──▶ label map / ADC map on the NIfTI grid
                         ├── to-seg  ──▶ DICOM SEG
                         ├── to-pmap ──▶ DICOM Parametric Map
                         └── to-mr   ──▶ derived MR images (for PACS without SEG/PM support)
```

## Converting

### `run SOURCE [--output/-o DATASET] [--BIDS] [--full-name/-f] [--body-part/-b] [--verbose/-v]`

Scans SOURCE (headers only) and converts every convertible series into DATASET, which is SOURCE
itself unless `--output` names another directory. In-place, the dataset's own entries
(`manifest.sqlite`, `README.md`, `sub-*/` and its log files `logs/dcmtether*.jsonl`) are left
out of later scans. A SOURCE that already has `sub-*` folders of its own is therefore refused
on the first in-place run ("SOURCE already has sub-* folders (N); use --output"); a source
folder called `logs` is read as usual.

Safe to run again on the same SOURCE and DATASET: new series are added (with new ids), series that are not converted
yet are rescanned, failed ones are retried. Converted series are never touched; if their source
files changed, that is reported (delete their outputs and manifest entry to redo them). A
different SOURCE for an existing dataset is refused. `--verbose` lists every converted series.

`--body-part` lists every scanned series with its status and BodyPartExamined, e.g.
`series #3 (24 instances, body part ABDOMEN) supported` (`body part not set` if the tag is
empty). On a later run only the new and rescanned series are listed.

Files are named `<LastnameFirstname>_<SeriesNumber>_<ProtocolName>` in a folder per patient (full
family, given and middle name) and study date, e.g.
`sub-MuellerThomas/ses-20260314/anat/MuellerThomas_05_t2_tse_tra_fs_384.nii.gz`. ProtocolName is used
in full (else SeriesDescription), with unsafe characters replaced by `_`. When PatientName has
no given name (phantoms, study codes), the subject folder's label takes its place:
`sub-Phantomqa/ses-20260314/anat/Phantomqa_03_t1_vibe.nii.gz`.
See [formats](formats.md#file-names) for the details.

`--BIDS` names files the BIDS-inspired way instead,
`sub-MuellThoma_ses-20260314_acq-sagPDFs_ser-05_PDw.nii.gz`, as dcmtether 0.3.0 and earlier
did. The choice is fixed for a dataset on its first conversion: later runs keep it without the
option, and `--BIDS` is refused for a dataset already converted with the default names.
Datasets converted before keep their BIDS names.

`--full-name` (with `--BIDS`) builds subject labels from the full family, given and middle
name, digits included (`sub-MuellerThomas`, `sub-Phantom2Qa`), instead of the first 5 letters of
family and given name (`sub-MuellThoma`, `sub-PhantQa`); the default names always use the full
name. Use it when names differ only after the fifth letter, in a number or in the middle name;
with short labels such patients are numbered as a label clash. The choice is fixed for a
dataset on its first conversion: later runs keep it without the option, and it is refused for
a dataset already converted with short labels. Full names make paths longer (mind the Windows
path limit). Short options combine: `run SOURCE --BIDS -fv`.

Exit code 1 if any series failed.

### `scan SOURCE DATASET [--body-part/-b]` and `to-nii DATASET [--BIDS] [--full-name/-f] [--verbose/-v]`

The two halves of `run`: `scan` creates the manifest (and refuses an existing one), `to-nii`
converts what the manifest marks `supported` or `split`.

Each series ends up in one of three states (see [supported inputs](supported-inputs.md)):
`supported` (one NIfTI), `split` (one NIfTI per image plane, `chunk-<n>`) or `unsupported`
(with a reason; never converted "best effort").

### Progress

In a terminal, `run`, `scan`, `to-nii` and `merge` show progress bars on stderr (reading
headers, classifying, converting, reading series, merging). They show counts only, never file or patient names, and disappear
when done. They are not shown when the output is redirected; set `TQDM_DISABLE=1` to turn them
off in a terminal as well.

### `merge DATASET [--ids 4,5,6] [--in-place | --replace]` (experimental)

The desktop app has the same command on its Merge tab ([GUI](gui.md)).

Some scanners write one series per b-value (e.g. IVIM). Each is converted on its own; `merge`
adds one 4D NIfTI + sidecar + `*.tether.json` per measurement (`…_desc-merged_dwi.nii.gz`).
Where it goes:

| Option | Merged files | Single series |
|---|---|---|
| (none) | `DATASET/derivatives/merged/sub-…/ses-…/dwi/` | kept |
| `--in-place` | beside the single series, `DATASET/sub-…/ses-…/dwi/` | kept |
| `--replace` | beside the single series | removed (NIfTI, sidecar, tether) |

`--in-place` places files inside the dataset; it is unrelated to an in-place dataset (one
written into the DICOM folder). With `--replace`, the manifest lists the merged file as the
output of the first series; the others point to it (`merged_into`) and are never converted
again. A group without a merged `*.tether.json` (see below) is not replaced: its single series
stay, and the exit code is 1.

> [!WARNING]
> `--replace` deletes the single series' files. The merged `*.tether.json` and the DICOM source
> remain the way back; try it on a copy of the dataset first.

The merged
tether combines the series' own: `to-dcm` on the merged NIfTI writes all source series back,
identical to the originals, in their folders relative to a common one. Only use it on unchanged
voxels: the rebuilt files keep the original UIDs. A merged NIfTI with its `*.tether.json` is
also a source for derivatives (`to-seg`, `to-pmap`, `to-mr`, see [4D sources](#4d-sources)): an
ADC map on it references the images of every merged series. `--replace` after `--in-place`
replaces with the files merged before.

Without `--ids`, groups are found automatically among converted series of the same subject,
session, study, frame of reference and voxel grid (two acquisitions at different positions are
two groups), by two rules in this order:

| Rule (`DcmTether.MergeRule`) | Series |
|---|---|
| `siemens-xa-split` | split by Siemens XA from one enhanced acquisition: `MFSPLIT` in ImageType, XA software, the same SeriesTime (as dcm2niix groups XA classic data). Any type: diffusion, echoes, dynamics, …; SeriesNumbers may differ freely. Magnitude, phase and derived images stay apart. |
| `diffusion-protocol` | single-volume `dwi` series with the same protocol (ProtocolName, else SeriesDescription, without b-value tokens such as `b50`) and echo time, each with another b-value or gradient (a repeated measurement is not merged) |

`--ids` merges the named series (rule `ids`); only subject, session, study, frame of reference
and voxel grid are checked. SeriesTime is only compared, never written or printed.

```bash
uv run dcmtether merge study/
# Merged series #5, #6, #7 (3 volumes).
```

Volumes are sorted by b-value when every series has one, and within a b-value by gradient
direction: volumes without a direction first, then the directions in the order they were
acquired (first appearance by SeriesNumber), the same for every b-value. A series with
several volumes is placed by its smallest b-value and first direction; its own volumes keep
their order. Without b-values, volumes follow SeriesNumber. The sidecar lists the source ids under `DcmTether.MergedFrom` and
what differs between the series (b-values, SeriesNumber, …) under `DcmTether.PerVolume`.
Series with different stored scaling are merged as float32 (`DcmTether.Rescaled`) and get no
`*.tether.json`. Existing merged files are never overwritten. Exit code 1 if a group named with
`--ids` was not merged, or a group was not replaced.

## Back to DICOM

### `to-dcm NIFTI OUTPUT`

Rebuilds the DICOM files of one NIfTI from its `*.tether.json` (next to it), element- and
pixel-identical to the original. Files keep their original names relative to the series'
source folder, so use **one OUTPUT folder per series**. Lossless compressed originals are
written uncompressed (Explicit VR Little Endian); the command says so.

### `compare ORIGINAL REBUILT`

Compares two folders instance by instance (paired by SOPInstanceUID): every element's VR and
encoded value, sequences item by item, and the decoded pixels. Exit code 0 if identical.
Notes (not differences) are listed once with a count, e.g. a lossless→uncompressed transfer
syntax change.

## Derivatives

A derivative must lie **on the grid of the source NIfTI** (same shape and affine); other
grids are refused. The source DICOM is rebuilt from the `*.tether.json`, so the original
files are not needed. Derived objects get deterministic UIDs (same input → same UIDs, any
change → new UIDs), reference their source images, and are labelled "RESEARCH USE ONLY".

### 4D sources

A derivative is always 3D. For a 4D source (multi-echo, diffusion, dynamics, or a merged NIfTI)
it lies on the first three axes: the source's shape without the volume axis, the same affine.
Examples are a T2* map of a multi-echo series or an ADC map of a diffusion series.

- Each frame of a SEG or Parametric Map, and each derived MR image, references the source
  images of **every volume** at its slice position. The first volume (in acquisition order)
  gives the geometry.
- `to-mr` builds each image from the header of the first volume's image at that slice. Values
  that differ between the volumes there describe one volume only (echo time, b-value, time
  point, acquisition time, …), so they are written empty. Exceptions are ScanningSequence,
  SequenceVariant and FrameOfReferenceUID: DICOM requires a value, so the first volume's is
  written.
- `to-seg` and `to-pmap` need each volume of an enhanced (multi-frame) source in one file.
  Both common layouts work: all volumes in one file (Philips, Canon) and one file per volume
  (Siemens XA). `to-mr` takes any layout, also volumes split over several files.

### UIDs of derived objects

The new Series and SOP Instance UIDs end in a hash of the content, so reruns give the same
UIDs and changed content gives new ones. `to-seg`, `to-pmap` and `to-mr` choose how they
start:

| Option | New UIDs |
|---|---|
| none (default) | `2.25.<hash>` (synthetic, no organisation root needed) |
| `--uid-root ROOT` | `<ROOT>.<hash digits>`; use only a root your organisation owns (at most 39 characters) |
| `--uid-source` | the source series UID up to its last dot (shortened at a dot to 39 characters), then `<hash digits>` |

The two options cannot be combined. `--uid-source` uses another organisation's root and is
not strictly DICOM-conformant. Scanner series UIDs are often 50–64 characters long; their stem
is shortened at a dot to at most 39 characters, so 24 hash digits still fit. Only if the source
UID is malformed (or has no usable stem) are synthetic `2.25.` UIDs written, and a note says so.
The Study and Frame of Reference UIDs are kept in all modes.

Metadata uses the [dcmqi](https://qiicr.org/dcmqi/) JSON templates; examples:
[`seg-template.json`](examples/seg-template.json),
[`seg-template-abdomen.json`](examples/seg-template-abdomen.json), [`pmap-template.json`](examples/pmap-template.json).
How to write your own segmentation template, and where to find the codes:
[segmentation templates](seg-templates.md).

### `to-seg NIFTI LABELS METADATA OUTPUT`

Label map → DICOM SEG (binary segmentation). Label values must be integers and described in
`segmentAttributes`; non-consecutive labelIDs are renumbered 1..n (printed). Optional
template extensions: `SegmentAlgorithmVersion`, `SegmentAlgorithmFamilyCodeSequence`.

### `to-pmap NIFTI MAP METADATA OUTPUT`

Map (ADC, QSM, …) → DICOM Parametric Map with quantity, units and method. Values are stored
exactly: float32/float64 as floats; integer maps as 16-bit values whose real-world value
mapping reproduces the NIfTI values (including its scaling). NaN/Inf are refused.

### `to-mr NIFTI DERIVATIVE METADATA OUTPUT`

Fallback for PACS that cannot show SEG or Parametric Maps: one classic MR image per source
slice, built from the source image's header (private tags dropped), `ImageType
DERIVED\SECONDARY`. METADATA decides the kind: a SEG template writes label values as pixels
(exact), a parametric map template writes the map with RescaleSlope/Intercept. Integer maps
keep their stored values; if the scaling does not fit the 16 characters of a DICOM decimal
string, "Rescale rounded to DS precision: max error …" is printed. Float maps are
**quantized to 16 bits** ("Quantized to 16 bits: max error …"). `to-pmap` is the exact
form. Unlike Parametric Maps with float values, these images open in ITK/GDCM-based viewers
(ITK-SNAP, 3D Slicer).

Enhanced (multi-frame) sources work too, 3D and 4D, in any file layout. Each image is built
from the frame at its slice (first volume), flattened into classic attributes: patient,
study, series, equipment and frame of reference come from the multi-frame instance; position,
orientation, pixel spacing, slice thickness and spacing, and where present echo time,
repetition time, flip angle, inversion time and echo train length from the frame's functional
groups. ScanningSequence and SequenceVariant, which enhanced images do not have, are derived
from the pulse sequence elements (EchoPulseSequence → `SE`/`GR`, inversion recovery → `IR`,
echo planar → `EP`; steady state, spoiling, segmented k-space, magnetization transfer and
phase oversampling → `SS`/`TRSS`, `SP`, `SK`, `MTC`, `OSP`). Multi-frame and enhanced-only
elements are left out. SourceImageSequence references the multi-frame instance with the frame
number of every volume at that slice. Every frame must lie on its slice of the source NIfTI
grid, else nothing is written.

## Sharing

### `anonymize DATASET OUTPUT [--keep-device] [--keep-descriptions] [--subject-label LABEL] [--session-label LABEL] [--pseudonyms CSV]`

Writes a de-identified copy of the dataset into OUTPUT (a new or empty folder, not inside
DATASET). The dataset itself is not changed, except that its manifest records the pseudonyms
(below). Profile: DICOM PS3.15 Annex E, Basic Application Level Confidentiality Profile with
the Retain Longitudinal Temporal Information with Modified Dates option:

- only the converted series are exported, as NIfTI, sidecar and `*.tether.json`; the manifest,
  logs, README, `derivatives/` and any other file are not copied (the result counts them);
- subjects and sessions get pseudonyms, `sub-001`, `sub-002`, … and `ses-01`, `ses-02`, … per
  subject (in order of first export; an older study exported later gets the next number), and
  files are named `sub-001/ses-01/anat/sub-001_ses-01_ser-05_T1w.*` (`dwi/` for diffusion);
- headers (`*.tether.json`): elements of Annex E Table E.1-1 are removed, emptied or replaced
  by a dummy (`ANONYMIZED`); PatientName and PatientID become the subject pseudonym,
  PatientBirthDate and all private elements are removed; every instance UID becomes a new
  `2.25.` UID (the same in every export, references included; SOP class and transfer syntax
  UIDs stay); every date moves back by a random offset per subject (30 to 3650 days, the same
  for all studies of a subject, so intervals stay), times stay; PatientIdentityRemoved,
  DeidentificationMethod(CodeSequence) and LongitudinalTemporalInformationModified are added;
- sidecars keep acquisition values only; NIfTI files keep their voxels, with header text
  fields cleared.

`--keep-device` keeps device identifiers (StationName, DeviceSerialNumber, DeviceUID, …;
Retain Device Identity option). `--keep-descriptions` keeps StudyDescription,
SeriesDescription, ProtocolName and a few other descriptions, in headers, sidecars and the
`acq-` part of file names; comments are always removed.

The exported `*.tether.json` still rebuild DICOM with `to-dcm`, with the pseudonymous values:
"lossless" then means against the export, not the source DICOM. The pseudonyms, date offsets
and the secret for the new UIDs are stored in the manifest (`anon_subjects`, `anon_sessions`,
`anon_key`), so later exports of the dataset agree; whoever has the dataset can link an export
back to it. A merged file that holds series of several subjects is not exported (exit code 1).

#### Chosen pseudonyms

Instead of `sub-001`/`ses-01`, the pseudonyms can be chosen, e.g. the IDs a study assigns to its
patients. This is useful when data comes in patient by patient and each patient is converted
into a dataset of its own: numbered pseudonyms would start at `sub-001` in every dataset.

- `--subject-label STUDY042` (a dataset with one subject) and `--session-label BASE` (one
  session) give `sub-STUDY042/ses-BASE/…`. Either can be given alone. Each dataset knows
  nothing of the others, so dcmtether cannot notice the same label typed for two different
  patients in two datasets: prefer the pseudonym file, which is checked as a whole.
- `--pseudonyms CSV` (any number of subjects) reads a file with a header row and the columns
  `patient_id,subject` and, optionally, `session_date,session`. It is matched by PatientID, so
  one study-wide file can be used for every dataset; rows for patients or sessions that are not
  in the dataset are ignored. `session_date` is the dataset's session label (`YYYYMMDD`, or
  `YYYYMMDDTHHMM` for same-day studies: the `ses-` folder name in the dataset). A row with an
  empty session sets the subject only:

  ```csv
  patient_id,subject,session_date,session
  4711,STUDY042,20260314,BASE
  4711,STUDY042,20260921,FU1
  4712,STUDY043,,
  ```

  UTF-8 (also with BOM, as Excel writes it), separated by commas or semicolons. Keep PatientIDs
  as text in spreadsheet programs, or leading zeros get lost.

Rules:

- **Only on the first anonymization of a dataset.** If the manifest already holds pseudonyms
  (from any earlier export), choosing them is refused: an export always agrees with the earlier
  ones. Later exports without the options reuse the chosen pseudonyms; subjects and sessions
  added to the dataset later are numbered (`sub-001`, … skipping any chosen label that is
  taken).
- Labels consist of letters and digits only, given without `sub-`/`ses-` (BIDS labels).
- PatientName and PatientID in the headers become the value as given (`STUDY042`); numbered
  pseudonyms write `sub-001` there as before.
- Every subject that is exported needs a row with its PatientID (a subject without a known
  PatientID cannot be matched). Sessions without a row are numbered.
- The pseudonym file must map every pseudonym back to exactly one patient, across the whole
  file and not only for the patients of this dataset: a subject pseudonym given to two
  PatientIDs, a session pseudonym used twice for one patient, or a row that repeats another is
  refused, even if the patients concerned are not in the dataset. Pseudonyms are compared
  ignoring case. Two dataset subjects with the same PatientID cannot share a pseudonym either.
  See [formats](formats.md#pseudonym-file-anonymize---pseudonyms).
- All of this is checked before anything is written; errors name CSV rows and manifest series
  ids, never values.
- The pseudonym file holds PatientIDs: it is as sensitive as the dataset. It is never copied
  into the export, logged or printed.
- Date offsets stay random per subject *and dataset*: if a patient's follow-up is converted
  into a different dataset than the baseline, both exports carry the same pseudonym but
  different offsets, so the interval between them is not kept, and their UIDs come from
  different secrets. Keep all studies of a patient in one dataset when intervals matter.

> [!WARNING]
> De-identification of the headers is not a guarantee of anonymity. Text burned into the
> images and faces in head MRI (no defacing) are not removed. Check the export yourself before
> sharing it, and follow the rules of your institution.

## Logs

Commands that work on a dataset (`run`, `scan`, `to-nii`, `merge`, `anonymize`, and `to-dcm`/`to-seg`/`to-pmap`/
`to-mr` on a dataset NIfTI) write JSON lines to `DATASET/logs/dcmtether_<time>.jsonl` (a new
file per `run`, `scan` and `to-nii`; the other commands append to the newest): time,
version, command, event, manifest series id, safe reasons and counts — never element values,
names, UIDs or paths. See [formats](formats.md#log).

## Privacy

The dataset identifies patients: folder and file names contain the subject label (from
PatientName) and the study date, and `manifest.sqlite`/`*.tether.json` hold full DICOM
headers. Treat it like the source DICOM. Console output and logs are designed to be safe to
share (ids, keywords and counts only). To share the data itself, see [`anonymize`](#sharing).
