# Changelog

All notable changes to dcmtether are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/) (before 1.0, minor versions may break the CLI or
file formats).

## [Unreleased]

## [0.6.0] - 2026-12-22

### Added

- Anonymized export (#19): `anonymize DATASET OUTPUT` writes a de-identified copy of a dataset
  for sharing, also as `dcmtether.anonymize` and on a new "Anonymize" tab of the desktop app.
  - DICOM PS3.15 Annex E Basic Application Level Confidentiality Profile (2026c) with the
    Retain Longitudinal Temporal Information with Modified Dates option: identifying elements
    removed, emptied or replaced, private elements removed, instance UIDs replaced
    consistently, every date moved back by a random offset per subject.
  - `--keep-device` (Retain Device Identity option) and `--keep-descriptions` (study, series
    and protocol descriptions).
  - Only converted series are exported (NIfTI with header text cleared, allowlisted sidecar,
    `*.tether.json`), under pseudonyms `sub-001/ses-01`; manifest, logs and other files are not
    copied. The exported `*.tether.json` still rebuild DICOM with `to-dcm`.
  - Chosen pseudonyms instead of `sub-001/ses-01`, on the first anonymization of a dataset only:
    `--subject-label`/`--session-label` for a dataset with one subject, or `--pseudonyms CSV`
    (`patient_id,subject[,session_date,session]`, matched by PatientID). PatientName and
    PatientID then hold the chosen value.
  - Burned-in text and faces in the images are not removed.

### Changed

- The manifest has schema version 7: `anon_subjects` (with `header_value` for chosen
  pseudonyms), `anon_sessions` and `meta.anon_key` keep the pseudonyms, date offsets and UID
  secret of anonymized exports, so later exports agree. Older manifests are upgraded when
  opened.

- Internal modules moved into the subpackages `core`, `dicom`, `convert` and `derived`
  (for example `dcmtether.forward` is now `dcmtether.convert.forward`). The Python API in
  `dcmtether.__all__`, the CLI and the file formats are unchanged.

## [0.5.0] - 2026-12-15

### Added

- Derivatives of 4D sources (#20). `to-seg`, `to-pmap` and `to-mr` accept multi-echo, diffusion
  and dynamic series, and merged NIfTIs that have a `*.tether.json`, e.g. for a T2* map of a
  multi-echo series or an ADC map of a diffusion series.
  - The derivative is 3D, on the source's first three axes.
  - Every derived frame references the source images of every volume at its slice position;
    the first volume gives the geometry.
  - Enhanced (multi-frame) sources work for SEG and Parametric Map when each volume lies in
    one file: all volumes in one file (Philips, Canon) or one file per volume (Siemens XA).
  - `to-mr` writes values that differ between the volumes (echo time, b-value, time point,
    …) empty.
  - `n_sources` ("on N source images") counts the source files of every volume.
  - For 4D sources the new UIDs also depend on the referenced source images, so a map on a
    merged NIfTI and the same map on its first series get different UIDs.
- `to-mr` accepts enhanced (multi-frame) sources, 3D and 4D, in any file layout (all volumes
  in one file, one file per volume, or volumes split over several files). It still writes one
  classic MR image per slice, which ITK/GDCM-based viewers (ITK-SNAP, 3D Slicer) can open,
  unlike float Parametric Maps.
  - Each image is the frame at its slice (first volume) flattened into classic attributes:
    position, orientation, pixel spacing, slice thickness/spacing, echo and repetition time,
    flip angle, inversion time, echo train length. ScanningSequence and SequenceVariant are
    derived from the pulse sequence elements; multi-frame and enhanced-only elements are
    left out.
  - SourceImageSequence references the multi-frame instances with ReferencedFrameNumber, for
    every volume's frame at that slice.
  - Every frame is checked against the source NIfTI's grid; a source that cannot be
    flattened is refused with a message and nothing is written.
- `T2PrepDuration` in the sidecar (#21; seconds, under `DcmTether.PerVolume` when it differs
  between volumes): the T2 preparation time of Siemens MyoMaps T2 mapping, which stores it only
  as text in ImageComments (`T2 prep. duration = 25 ms`). The comment itself is not copied into
  the sidecar (the `*.tether.json` still holds it, as every header element).

### Fixed

- Enhanced MR: the inversion time is read from `InversionTimes` (`MRModifierSequence`) if
  there is no `InversionTime`, so series whose volumes differ only by it are converted and the
  sidecar lists it. A frame with several values is left without one.
- Enhanced MR: file naming reads echo, repetition and inversion time from the functional
  groups.

## [0.4.0] - 2026-12-01

### Added

- Phase encoding in the sidecar: `InPlanePhaseEncodingDirection` (`ROW`/`COL`, as stored; for
  enhanced MR from `MRFOVGeometrySequence`) and `PhaseEncodingAxis`, the NIfTI voxel axis
  (`i`/`j`/`k`) it runs along after the reorientation to closest RAS. Both go under
  `DcmTether.PerVolume` if they differ between volumes. No `PhaseEncodingDirection`: DICOM
  does not record the polarity.
- `--BIDS` for `run` and `to-nii` (API: `bids=True`; desktop app: "BIDS-style file names"):
  the BIDS-inspired names of earlier versions
  (`sub-MuellThoma_ses-20260314_acq-sagPDFs_ser-05_PDw.nii.gz`), unchanged. Fixed for a dataset
  on its first conversion; refused for a dataset already converted with the default names.
- Sidecar keys for the default names: `DcmTether.Suffix` (the series type, e.g. `dwi`, `T1w`,
  which the name no longer shows), `DcmTether.NameSource` (ProtocolName or
  SeriesDescription) and `DcmTether.FirstNameSource` (`FamilyGivenName` or `Subject`).

### Changed

- **Shorter default file names** (#17): `<LastnameFirstname>_<SeriesNumber>_<ProtocolName>`, e.g.
  `sub-MuellerThomas/ses-20260314/anat/MuellerThomas_05_t2_tse_tra_fs_384.nii.gz`. The folders stay
  as they were, but subject labels are the full name (as with `--full-name`). The family +
  given name (no middle name) and ProtocolName (else SeriesDescription) are used in full, never
  cut; there is no contrast suffix in the name. Duplicates and chunks are marked at the end (`_02`, `_chunk-1`). When
  PatientName has no given name (phantoms, study codes), the subject label takes its place,
  clash number included (`sub-Phantomqa01/…/Phantomqa01_03_t1_vibe.nii.gz`).
  `--full-name` now only matters with `--BIDS`.
- Manifest schema 6: `meta.file_names` (`short`/`bids`). Datasets converted by earlier versions
  get `bids` when opened, so their new series keep the BIDS names; older dcmtether versions
  cannot open schema 6 manifests.
- `merge`: merged files of default-named series are called `<first series' name>_merged`
  (BIDS names keep `_desc-merged_<suffix>`); single diffusion series are found by the sidecar's
  `DcmTether.Suffix` as well as by the `_dwi` name.

## [0.3.0] - 2026-11-11

### Added

- Desktop app `dcmtether-gui` (optional `gui` extra, see Changed): the CLI's commands in a
  window with folder pickers, one tab each for Convert, Merge, Rebuild, Compare and
  Derivatives. Also as a portable Windows app (`dcmtether-gui-<version>-win64.zip` on the
  release, built with `scripts/build_windows.ps1`; see `docs/dev/Install.md`).
- Desktop app: a Merge tab (the CLI's `merge`; replacing the single series asks first) and a
  progress block (label, `n / total` count and a bar that stays full after a run).
- `merge.parse_ids` and `report.merge_lines` / `report.merge_ok`: the id parsing and the result
  lines of `merge`, shared by the CLI and the GUI. `scan_lines` and `update_lines` take
  `body_part`.
- `--uid-root ROOT` and `--uid-source` for `to-seg`, `to-pmap` and `to-mr` (API: `uid_root=`,
  `uid_source=`): new Series and SOP Instance UIDs as `<ROOT>.<hash digits>` or starting with
  the source series UID up to its last dot (shortened at a dot to 39 characters), instead of
  the synthetic `2.25.<hash>` (still the default). The options cannot be combined; a malformed
  source UID falls back to `2.25.` (`uid_fallback` on the results, a note from
  `report.seg_lines` / `pmap_lines` / `mr_lines`).
  The API adds `UidError`. Desktop app: a "UIDs" choice (Synthetic / Org root / Source stem)
  in the Derivatives tab.
- Diffusion b-matrix in the sidecar: `DcmTether.PerVolume.DiffusionBMatrix` (Bxx, Bxy, Bxz, Byy,
  Byz, Bzz per volume) from the standard enhanced-MR elements `DiffusionBValueXX`–`ZZ` or
  Siemens' `(0019,xx27)`; also in merged sidecars.

### Changed

- The desktop app's dependencies (`sv-ttk`, `darkdetect`) are the optional `gui` extra:
  `uv tool install "dcmtether[gui]"`. The CLI and the API no longer install them;
  `dcmtether-gui` without the extra says how to add it. The Windows build includes them.
- Desktop app: modern Windows 11 look (Sun Valley theme via `sv-ttk`), following the system's
  light or dark mode, with a "Dark mode" switch. New dependencies (`gui` extra): `sv-ttk` and
  `darkdetect`.
- Desktop app: the log is hidden by default ("Show log" shows it; it opens by itself when a run
  had problems or failed). The status for a run with problems now says "(see log)".

### Fixed

- `dcmtether.cli` could not be imported after the GUI branch was merged (leftover scan and
  conversion helpers without their imports); the CLI uses the shared `report` lines again.

## [0.2.0] - 2026-10-23

### Added

- `merge DATASET [--ids …]` / `merge_series` (experimental): merge series of one measurement
  (e.g. one series per IVIM b-value) into one 4D NIfTI under `derivatives/merged/`; groups are
  found automatically (Siemens XA split series: `MFSPLIT` + same SeriesTime, any type;
  single-b-value diffusion series of one protocol) or named by manifest id. The converted
  series stay as they are; a combined `*.tether.json` lets `to-dcm` write all source series
  back from the merged file. `--in-place` writes beside the single series, `--replace` also
  removes them (manifest schema 5: `merged_into`). Volumes are sorted by b-value, then gradient
  direction (in acquisition order), else by SeriesNumber. Shows a progress bar in a terminal
  (`progress=` in the API). Exit code 1 if a named group was not merged or not replaced. The
  sidecar records the grouping rule (`DcmTether.MergeRule`). The API adds `MergeResult`,
  `MergedGroup` and `MergeError`.

- `--body-part/-b` for `scan` and `run`: list every scanned series with its BodyPartExamined;
  `SeriesInfo.body_part` in the Python API.

### Changed

- Licensed under GPL-3.0-or-later (`LICENSE`); `dcmtether --version` shows the copyright
  notice.

- `scan` and `run` ignore `derivatives/merged/` when the dataset lies inside the scanned
  folder. Existing manifests upgrade to schema 5 automatically.

- Diffusion series with a single b-value are now named `dwi` too: from ImageType `DIFFUSION`,
  else the keywords `dwi`, `dti`, `ivim` or `diff` in SeriesDescription/ProtocolName (before:
  only series whose b-values differ between volumes). `ivim` also counts as a diffusion word
  for bare `fa` (FA maps).

### Fixed

- Diffusion b-values and gradients are now written to the sidecar for every diffusion series
  (`dwi` or a diffusion map), always under `DcmTether.PerVolume` (one entry per volume), also
  for a series with a single b-value (e.g. one series per IVIM b-value). Before, they only
  appeared when they told the volumes of a 4D series apart.

## [0.1.0] - 2026-10-12

First release. Research use only — not for clinical or diagnostic use.

### Added

- `run SOURCE [-o DATASET]`: scan and convert in one step, safe to run again. Manifest ids
  stay stable, new series are added, series not converted yet are rescanned and failed ones
  retried; converted series are never touched. The dataset defaults to SOURCE itself.
- `scan SOURCE DATASET` and `to-nii DATASET`: the two halves of `run`.
- Python API: every command as a function (`dcmtether.run`, `scan`, `to_nii`, `to_dcm`,
  `compare`, `to_seg`, `to_pmap`, `to_mr`) returning result objects, with one base class
  for errors (`DcmtetherError`) and `log=False` to skip the dataset log. See `docs/api.md`.
- Header-only scan that classifies every series as `supported`, `split` or `unsupported`,
  always with a reason; nothing is converted "best effort".
- DICOM → NIfTI conversion: raw stored values, closest-RAS reorientation without resampling,
  uniform rescale in `scl_slope`/`scl_inter`, a BIDS-style sidecar and a `*.tether.json`
  (format v3) holding everything needed to rebuild the DICOM.
- Sidecar times are in seconds throughout, including the per-volume values of 4D series
  (`DcmTether.PerVolume`).
- 4D series (multi-echo, diffusion, dynamics) as one 4D NIfTI; series with several image
  planes (localizers) as one NIfTI per plane (`chunk-<n>`).
- Diffusion b-values and gradients from the standard elements, or from Siemens, GE and
  Philips private tags in classic exports.
- Enhanced MR (multi-frame) input, and lossless RLE, JPEG Lossless, JPEG-LS Lossless and
  JPEG 2000 Lossless transfer syntaxes.
- `to-dcm NIFTI OUTPUT`: rebuild the original DICOM from the tether, element- and
  pixel-identical (lossless compressed sources are written uncompressed).
- `compare ORIGINAL REBUILT`: instance-by-instance check of elements and decoded pixels.
- Derivatives on the source NIfTI grid, with deterministic UIDs and references to the source
  images:
  - `to-seg`: label map → DICOM SEG.
  - `to-pmap`: map → DICOM Parametric Map, values stored exactly.
  - `to-mr`: label map or map → classic derived MR images, for PACS without SEG or
    Parametric Map support.
- BIDS-inspired file names:
  `sub-<subject>_ses-<session>[_acq-<acq>]_ser-<NN>[_<XX>][_chunk-<n>]_<suffix>`, in
  `anat/` and `dwi/` folders. `acq-` comes from SeriesDescription (ProtocolName as fallback).
  The suffix (`dwi`, `T1w`, `T2w`, `PDw`, `FLAIR`, `MR`) comes from keywords or TR/TE/TI.
- Diffusion maps calculated by the scanner are stored in `dwi/` as `ADC`, `eADC`, `FA` or
  `TRACE`, recognised by ImageType or by keywords.
- `--full-name`/`-f` for `run` and `to-nii`: subject labels from the full patient name,
  digits included (`sub-MuellerThomas`) instead of 5+5 letters (`sub-MuellThoma`); fixed per dataset.
- Name clashes are numbered and reported as warnings, never resolved silently:
  - Different PatientIDs with the same subject label get `sub-<label>01`, `02`, ….
  - Series that would share a file name get `_01`, `_02`, … after `ser-`. Names that differ
    only in upper/lower case count as the same.
- Converted series are fixed: their names are stored in the manifest, so later runs neither
  need their source files again nor rename them.
- Manifest (`manifest.sqlite`), a dataset README, and a structured JSON-lines log
  (`logs/dcmtether_<time>.jsonl`, one file per `run`, `scan` and `to-nii`) holding ids,
  keywords and counts only.
- Console output never names patients, UIDs or paths; series are named by manifest id.
- `run` without `--output` refuses a SOURCE that already has `sub-*` folders.
- Progress bars on stderr in a terminal (`TQDM_DISABLE=1` turns them off).

### Known limitations

- Not converted (a reason is always given):
  - Siemens mosaic.
  - Lossy compression.
  - Missing slices or uneven spacing.
  - Volumes no attribute tells apart (e.g. GE fMRI).
  - Legacy Converted Enhanced MR.
  - Enhanced MR files whose frames lie in several image planes.
  - Non-MR images.
- Derivatives need a 3D source.
- Only `anat/` and `dwi/` folders so far.
- The dataset identifies patients, through file names, the manifest and the tethers. Do not
  share it as is.

[Unreleased]: https://github.com/darksim33/dcmtether/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/darksim33/dcmtether/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/darksim33/dcmtether/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/darksim33/dcmtether/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/darksim33/dcmtether/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/darksim33/dcmtether/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/darksim33/dcmtether/releases/tag/v0.1.0
