# Formats

## Dataset layout

```
dataset/
├── manifest.sqlite                 scan and conversion records
├── README.md                       identifying-data warning, how files are named
├── logs/dcmtether_<time>.jsonl     structured log (no PHI)
├── derivatives/merged/sub-…/…      merged series (`merge`; NIfTI + sidecar + tether;
│                                   with --in-place/--replace beside the series instead)
└── sub-<subject>/ses-<session>/
    ├── anat/<stem>.nii.gz          voxels (raw stored values, closest RAS)
    ├── anat/<stem>.json            human-readable sidecar (BIDS-style keys)
    ├── anat/<stem>.tether.json     everything needed to rebuild the DICOM
    └── dwi/<stem>.*                the same for diffusion series and maps
```

## File names

Two forms; a dataset keeps the one it was first converted with (stored in the manifest).

### Default: `<LastnameFirstname>_<SeriesNumber>[_<ProtocolName>][_<XX>][_chunk-<n>]`

In `sub-<FamilyGivenMiddle>/ses-<session>/anat|dwi/`, e.g.
`sub-MuellerThomas/ses-20260314/anat/MuellerThomas_05_t2_tse_tra_fs_384.nii.gz`.

| Part | Content |
|---|---|
| `sub-` (folder) | family + given + middle name in full, ASCII, CamelCase, digits included — **identifies the patient** |
| `ses-` (folder) | StudyDate `YYYYMMDD`; `THHMM` from StudyTime only when one subject has several studies that day |
| `<LastnameFirstname>` | family + given name in full, no middle name (ASCII, CamelCase, digits kept); without a given name (phantoms, study codes such as `PHANTOM_QA`) the subject folder's label, clash number included (`Phantomqa01_03_t1_vibe`) |
| `<SeriesNumber>` | at least two digits |
| `<ProtocolName>` | ProtocolName (else SeriesDescription) in full, never cut: every run of characters other than letters, digits and `-` becomes one `_`; left out if there is neither |
| `_XX` | counter `01`, `02`, … only for series that would otherwise share a name in one session (e.g. same ProtocolName and SeriesNumber), in manifest order |
| `_chunk-<n>` | one per image plane when a series holds several (e.g. localizers), InstanceNumber order |

There is no suffix in the name. The series type (the BIDS suffix below) is still worked out the
same way: it decides between `anat/` and `dwi/` and is recorded in the sidecar
(`DcmTether.Suffix`, `DcmTether.SuffixRule`).

### `--BIDS`: `sub-<subject>_ses-<session>[_acq-<acq>]_ser-<NN>[_<XX>][_chunk-<n>]_<suffix>`

BIDS-inspired, not BIDS-compliant; in `sub-<subject>/ses-<session>/anat|dwi/`, e.g.
`sub-MuellThoma_ses-20260314_acq-sagPDFs_ser-05_PDw.nii.gz`. Datasets converted with
dcmtether 0.3.0 or earlier use these names, and keep them for their new series.

| Entity | Content |
|---|---|
| `sub-` | first 5 letters of the family name + first 5 of the given name (ASCII, CamelCase), or family + given + middle name in full, digits included, with `--full-name` (one form per dataset) — **identifies the patient** |
| `ses-` | StudyDate `YYYYMMDD`; `THHMM` from StudyTime only when one subject has several studies that day |
| `acq-` | SeriesDescription (else ProtocolName) reduced to letters/digits, camelCase, ≤24 chars |
| `ser-` | SeriesNumber, at least two digits |
| `_XX` | counter `01`, `02`, … only for series that would otherwise share a name (e.g. same SeriesDescription and SeriesNumber), in manifest order |
| `chunk-` | one per image plane when a series holds several (e.g. localizers), InstanceNumber order |
| suffix | `dwi` for diffusion series; `ADC`/`eADC`/`FA`/`TRACE` for diffusion maps calculated by the scanner; else `T1w`/`T2w`/`PDw`/`FLAIR` from keywords in the `acq-` text or from TR/TE/TI; else `MR` |

Diffusion maps are recognised by an ImageType value (`ADC`, `EADC`, `FA`, `TRACEW`, `TRACE`),
else by keywords in the `acq-` text (`adc`, `apparent diffusion`, `trace`, `tracew`,
`fractional anisotropy`; a bare `fa` only next to `dti`, `dwi`, `diff`, `ivim` or `tensor`,
because it also means flip angle). They are stored in `dwi/`. A text naming several maps is not
used.

Diffusion series are recognised by b-values that differ between volumes, else (e.g. a series
with a single b-value) by the ImageType value `DIFFUSION`, else by the keywords `dwi`, `dti`,
`ivim` or `diff` (not `difference`) in the `acq-` text. Map rules are checked first, since
scanner maps carry `DIFFUSION` too. The `acq-` text is SeriesDescription (else ProtocolName)
with both forms of file names.

### Clashes

Name clashes are never resolved silently:

- Different PatientIDs giving the same `sub-` label (e.g. phantoms or study codes in
  PatientName) get a two-digit number appended, `sub-PhantQa01`, `sub-PhantQa02`, …, in the
  manifest order of each patient's first series, reported as a warning. A patient converted
  before the clash appeared keeps its label; its number is not reused. The family + given name in the
  default file names is not numbered: the subject folders already tell the patients apart. A
  subject label used in place of a missing name keeps its number (`Phantomqa01_…`,
  `Phantomqa02_…`), since then it alone tells the two patients' files apart.
- Series sharing a file name are numbered (`_XX`) and reported as a warning. Names that
  differ only in upper/lower case count as the same name.
- Session label clashes (several studies of one subject with the same StudyDate and StudyTime)
  make the affected series fail with a reason.

A converted series keeps its names for good. They are stored in the manifest, so later runs
do not need its source files again and do not rename it when naming rules change. Series
that join a name later get the next free `_XX`; a series converted without a counter keeps
its bare name and counts as the first.

## NIfTI

gzip, raw stored values in the source data type, reoriented to the closest RAS orientation by
axis permutation/flip only (never resampled; oblique rotation stays in the affine), sform =
qform (scanner). A uniform DICOM rescale is written to `scl_slope`/`scl_inter`; if it differs
between volumes of a 4D series, the header stays unscaled and the values are listed in the
sidecar. 4D series (multi-echo, diffusion, dynamics) are one 4D NIfTI.

## `*.tether.json` (format version 3)

The DICOM headers as [DICOM JSON](https://dicom.nema.org/medical/dicom/current/output/chtml/part18/chapter_F.html),
without pixel data:

| Key | Content |
|---|---|
| `format_version`, `tool` | 3; tool name and version |
| `source` | series/SOP class/transfer syntax UIDs, number of instances |
| `file_meta`, `shared` | elements equal in every instance |
| `original_strings` | original text of elements a JSON round trip would change (DS/IS formatting, padding) |
| `instances[]` | per file: `file_name` (relative to the series folder), `index` (`[slice]` or `[slice, volume]`) or for multi-frame files `frames` (one index per frame), its own `file_meta`, `elements`, `original_strings`, optional `pixel_data_trailing` |
| `pixel` | `dtype`, `shape_dicom`, `pixel_data_vr`, `orientation.ornt_transform` (DICOM order → NIfTI) |

Indices always refer to DICOM order (rows, columns, slices along the slice normal[, volumes]),
never to NIfTI order. Version 2 files are still read.

A merged tether (`merge`) has the same format. It holds the instances of several series:
`source` describes the first and adds `n_series`; `file_name` starts with the series' folder
relative to a common one; series *k*'s volumes follow those of the series before it.

## Sidecar (`<stem>.json`)

Readable BIDS-style keys (times in seconds) — not used to rebuild the DICOM, no patient
identifiers. `DcmTether` holds tool information: `Version`, `Suffix` (default file names
only: the series type, which the name does not show), `SuffixRule`, `AcqSource` (`--BIDS`:
SeriesDescription/ProtocolName, the source of `acq-`), `NameSource` (default file names:
ProtocolName/SeriesDescription, the source of the sequence name), `FirstNameSource` (default
file names: `FamilyGivenName`, or `Subject` when the subject label stood in), `Duplicate` (the `_XX`
counter), `DiffusionSource`, `Chunk`,
for 4D series `VolumeKey` (the DICOM attribute that tells the volumes apart), and
`PerVolume` (values that differ between volumes, and diffusion values; see below).

`InPlanePhaseEncodingDirection` (0018,1312) is listed as stored (`ROW`/`COL`; for enhanced MR
from `MRFOVGeometrySequence`), and as `PhaseEncodingAxis`: the NIfTI voxel axis (`i`, `j`
or `k`) it runs along, after the reorientation to closest RAS. DICOM does not record the
polarity, so there is no `PhaseEncodingDirection` (`j` vs `j-`).

`T2PrepDuration` (seconds) is the T2 preparation time of Siemens MyoMaps T2 mapping, which
stores it only as text in `ImageComments` (0020,4000), e.g. `T2 prep. duration = 25 ms`. It
follows the same rules as the other keys (under `PerVolume` when it differs between volumes).
Only the number in milliseconds is taken (`ms` is required; other spellings or units are not
recognised and leave the key out). The comment itself is not copied into the sidecar; the
`*.tether.json` still holds it, like every header element.

`PerVolume` uses the same keys and units as the top level: times are in seconds, and the
echo time of an enhanced series (`EffectiveEchoTime`) is listed as `EchoTime`. Attributes
without a sidecar key (`EchoNumbers`, `TriggerTime`, diffusion values, …) are listed under
their DICOM keyword, unchanged. Sidecars written before this rule may list `EchoTime` or
`InversionTime` in milliseconds when that attribute was the volume key; they are not
rewritten.

Diffusion b-values and gradients come from `DiffusionBValue (0018,9087)` /
`DiffusionGradientOrientation (0018,9089)`; when those are missing (older classic exports), from
the vendor private tags, found by private creator:

| Vendor | b-value | Gradient |
|---|---|---|
| Siemens | `SIEMENS MR HEADER` (0019,xx0C) | (0019,xx0E), patient LPS |
| GE | `GEMS_PARM_01` (0043,xx39) first value, 10⁹ offset removed | `GEMS_ACQU_01` (0019,xxBB–xxBD), scanner frame |
| Philips | `Philips Imaging DD 001` (2001,xx03) | `Philips MR Imaging DD 001` (2005,xxB0–xxB2), RL/AP/FH |

`DiffusionSource` then names the tags. GE and Philips gradients are not in patient LPS and are
listed unconverted under `DiffusionGradientVendor` instead of
`DiffusionGradientOrientation`. GE values are used only when the gradient tags are present too.
Diffusion values are always under `PerVolume`, one entry per volume, also when they are the
same for every volume or the series has a single volume: one series per IVIM b-value gets
`"PerVolume": {"DiffusionBValue": [800.0], "DiffusionGradientOrientation": [[1.0, 0.0, 0.0]]}`.
Images without a gradient (b0, trace) have `null`. If the DICOM stores a b-matrix, it is listed
per volume as `DiffusionBMatrix`, the upper triangle `[Bxx, Bxy, Bxz, Byy, Byz, Bzz]` (`null` where
a volume has none, absent if no volume has one). It comes from `DiffusionBValueXX`–`ZZ`
(0018,9602–9607) in enhanced MR, else from Siemens `SIEMENS MR HEADER` (0019,xx27); GE and Philips
store none. Values are as stored, not rotated. Only diffusion series (suffix `dwi` or a
diffusion map) get them: Philips writes a zero b-value into other images too.

## Manifest (`manifest.sqlite`, schema 7)

| Table | Content |
|---|---|
| `meta` | schema/tool version, source root, scan time, `anon_key` (secret for the UIDs of anonymized exports, created by the first `anonymize`), `file_names` (`short`/`bids`) and `subject_names` (`brief`/`full`), both set on the first conversion |
| `series` | one row per SeriesInstanceUID: id, status (`supported`/`split`/`unsupported`), reasons, equipment, geometry summary, conversion status and error, and the names it was converted under (subject and session labels, file stem, `_XX` counter, PatientID, subject label before clash numbering), `merged_into` (`merge --replace`: the series whose output holds this one's volumes) |
| `instances` | one row per file (path relative to the source root) |
| `outputs` | one row per NIfTI: series id, chunk, NIfTI/tether/sidecar paths, number of volumes |
| `skipped_files` | files that are not DICOM images, with the reason |
| `anon_subjects` | `anonymize`: per dataset subject label its pseudonym (`sub-001`, … or `sub-<chosen>`), date offset in days and `header_value` (the PatientName/PatientID of a chosen pseudonym; NULL: the pseudonym itself) |
| `anon_sessions` | `anonymize`: per dataset subject and session label the session pseudonym (`ses-01`, …) |

Older manifests are upgraded in place when opened; one with converted series (all named the
BIDS way then) gets `file_names` `bids`, so its new series are named like the old ones. The manifest holds UIDs, PatientIDs and source paths, and the pseudonyms and UID key that link an anonymized export back to the dataset: it is as sensitive as the DICOM headers, and `anonymize` never copies it.

## Pseudonym file (`anonymize --pseudonyms`)

CSV, UTF-8 (a BOM is allowed), comma- or semicolon-separated (whichever the header row uses
more), with a header row naming the columns in this order:

| Column | Content |
|---|---|
| `patient_id` | PatientID as in the DICOM headers (compared after stripping spaces) |
| `subject` | subject pseudonym, letters and digits, without `sub-` |
| `session_date` | optional: the dataset session label, `YYYYMMDD` or `YYYYMMDDTHHMM` |
| `session` | optional (with `session_date`): session pseudonym, letters and digits, without `ses-` |

The last two columns come together or not at all; in a row they are both filled or both
empty (subject only). Several rows of one `patient_id` (e.g. one per session) must name the
same subject. The file must map every pseudonym back to one patient, across the whole file,
not only for the patients of the dataset being exported:

- a subject pseudonym belongs to one `patient_id` only;
- a session date appears once per patient, and a session pseudonym once per patient;
- no row repeats another row (a repeat is often a copied row that was not edited);
- pseudonyms are compared ignoring case (`sub-A1` and `sub-a1` are one folder on Windows).

Empty lines are skipped. The file is only read, by `anonymize`, and only on a dataset that was
never anonymized ([usage](usage.md#chosen-pseudonyms)).

## Log

`logs/dcmtether_<time>.jsonl`: one JSON object per line, written by every command that works
on the dataset. `<time>` is the UTC start of the command (`YYYYMMDDTHHMMSS`; `_2`, `_3`, …
are added within the same second). `run`, `scan` and `to-nii` start a file each; `to-dcm`,
`to-seg`, `to-pmap`, `to-mr`, `merge` and `anonymize` append to the newest one, or start one if there is none. A
`logs/dcmtether.jsonl` from before the names had a timestamp is left as it is. Fields come from a fixed allowlist (`dcmtether.convert.log.ALLOWED_FIELDS`): `time`,
`version`, `command`, `event`, `series_id`, `series_ids`, `status`, `reason`, counts (`count`, `outputs`,
`n_files`, `n_series`, `n_converted`, `n_failed`, …), lists of series ids (`new`,
`rescanned`, `unchanged`, `changed_after_conversion`, `missing`) and `kind`. Events: `start`,
`end`, `error`, `scanned`, `manifest_updated`, `series_classified`, `series_converted`,
`series_failed`, `written`, `merged`, `not_merged`, `replaced`, `not_replaced`, `anonymized`,
`not_anonymized`.
