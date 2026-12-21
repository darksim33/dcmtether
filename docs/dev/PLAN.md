# PLAN — DCMtether: DICOM ⇄ NIfTI round-trip tool

> Project name: **DCMtether** — package, import and CLI: `dcmtether`. Recovery files: `*.tether.json`.
> Status: Phases 0–6 done (viewer check of derivatives pending, done locally); remaining work: future features (§5). This file records goals, settled decisions, the phase plan and open questions.
> Update it whenever a decision is made so later sessions don't re-litigate it.

---

## 1. Goal

Convert MRI DICOM series (whole-body: knee, abdomen, etc.) into **NIfTI + metadata pairs** that can be
converted back into DICOM that is **element- and pixel-identical** to the original.

The pairs are the basis for **derivatives** (segmentations, ADC maps, QSM maps) that are later written back
as properly referenced DICOM objects (DICOM SEG, Parametric Map, or derived MR images).

### Non-goals
- Byte-identical DICOM files (see §6 — possible stretch goal for uncompressed originals only).
- Strict BIDS compliance (layout is BIDS-*inspired*; a BIDS exporter can be added later if needed).
- Resampling, registration or any image processing — the tool converts and references, it does not process.
- Clinical/diagnostic use (research use only, see §6).

---

## 2. Settled decisions

| Topic | Decision |
|---|---|
| Language | Python. Core libs: `pydicom`, `nibabel`, `numpy`, `highdicom`; CLI: `click`. Tooling: `uv`, `pytest`, `ruff`. A Rust port is optional later, using the Python tests as reference. |
| Test data | `dicom-test-files`, plus Chris Rorden's **dcm_qa** repositories (dcm2niix validation data, BSD-2-Clause; added 2026-10-08), pinned per commit with git blob SHA-1 checks (`tests/dcmqa.py`, `tests/data/dcm_qa.json`). **No real patient data in Claude Code sessions** — not as files, not in logs, not in error messages. Real data is run locally, outside sessions; only anonymized failure reports come back. |
| NIfTI orientation | Reoriented to **closest RAS** (axis permutation/flip only, **never resampled**). The applied transform is stored in `tether.json`; a helper applies/inverts it. Oblique rotation stays in the affine. |
| NIfTI voxel values | **Raw stored values** in the original dtype. RescaleSlope/Intercept (and vendor private scaling, e.g. Philips) stay in the metadata, not baked into voxels. If slope/intercept are uniform across the series they are **also** written to NIfTI `scl_slope`/`scl_inter` so viewers show real values. Rescale varying within a volume → `unsupported`; varying **between** volumes of a 4D series (Philips) is allowed, but then `scl_slope`/`scl_inter` stay unset and the values are listed per volume in the sidecar (NIfTI has only one global scaling). |
| Recovery metadata | **DICOM JSON Model** (PS3.18 Annex F) via `Dataset.to_json_dict()` / `Dataset.from_json()`. One `*.tether.json` **per NIfTI** (= per series), structured as file meta + shared + per-instance elements. PixelData excluded. |
| Shared vs per-instance | An element goes into `shared` only if it is **present in every instance with an equal value**; otherwise it is stored per instance (absence is represented by omission in that instance). |
| Instance index order | `instances[].index` refers to positions in the **DICOM-order volume** (`pixel.shape_dicom`, before reorientation), never to NIfTI/RAS order. Mapping to NIfTI goes through `ornt_transform` only. |
| Original strings | Store the **original string** of every text-VR element (DS/IS, but also PN/LO/CS/UI/…) whose raw bytes a DICOM JSON round trip would not reproduce, in an `original_strings` side map in `tether.json`, so round trips stay byte-identical per element rather than merely equal in value. Extended from DS/IS-only on 2026-10-08 after whitespace-only PN values (GE) came back empty. |
| Identity (compare) | Instances paired by SOPInstanceUID. Non-sequence elements: same VR **and same encoded value bytes**; sequences compared item by item; PixelData: equal **decoded arrays** (raw byte differences are reported as notes only). Not compared: defined/undefined lengths, element order, preamble, file meta group length. Reports never contain values, UIDs or file names. |
| Human metadata | Separate BIDS-style `*.json` sidecar (keyword: value) — readable, not used for recovery. |
| File names (default) | **Decided 2026-11-26 (issue #17: BIDS names were long, and their suffix often wrong):** short names are the default, `<GivenName | subject label>_<NN>[_<ProtocolName>][_<XX>][_chunk-<n>]`, e.g. `sub-MuellerThomas/ses-20260314/anat/Thomas_05_t2_tse_tra_fs_384.nii.gz`. Folders as for BIDS names, but subject labels always the full name (no 5+5 abbreviation). Given name in full (digits kept); **no given name (phantoms, study codes, e.g. all dcm_qa data) → the subject label in its place, clash number included** (`Phantomqa01_03_…`; decided with the user, replacing a first "fail the series" rule the same day: the number is then all that tells two patients' files apart; given names are never numbered); recorded as `DcmTether.FirstNameSource` (`GivenName`/`Subject`). Sequence name = **ProtocolName in full** (user's choice), else SeriesDescription; never cut or camelCased, only ASCII-folded with every run of characters other than letters/digits/`-` replaced by one `_`. Counter and chunk at the end. No suffix in the name: it is still classified (folder `anat/` vs `dwi/`) and written to the sidecar as `DcmTether.Suffix` (+ `SuffixRule`, `NameSource`). Duplicate detection keys on subject + session + stem (short stems lack them). The BIDS form below stays available as `--BIDS` (API `bids=True`), unchanged incl. sidecar and dataset README. The form is fixed per dataset in `meta.file_names` (`short`/`bids`); manifest schema 6 sets `bids` for older manifests with converted series, so they never mix forms; `--BIDS` on a short-name dataset with converted series is refused. `merge`: short names get `<stem>_merged`, dwi members are also found via `DcmTether.Suffix`. |
| Naming (`--BIDS`) | BIDS-inspired key-value filenames with custom entities, always including the series number: `sub-MuellThoma_ses-20260314_acq-sagPDFs_ser-05_PDw.nii.gz`, folder `sub-…/ses-…/anat/`. **No body-part entity** (decided 2026-10-07; BodyPartExamined stays in manifest and sidecar). `acq-` = **SeriesDescription**, else ProtocolName (changed back 2026-10-09: SeriesDescription is the name users know the series by; ProtocolName remains the fallback for series without a usable description), reduced to letters/digits, camelCase, ≤24 chars; source recorded in the sidecar (`DcmTether.AcqSource`). Already converted series keep their old names (re-runs skip them). Suffix `T1w`/`T2w`/`PDw`/`FLAIR` from keywords in the same text (T2* excluded), else TR/TE/TI rules, else `MR`; rule recorded in the sidecar. Diffusion series: suffix `dwi`, folder `dwi/`. Diffusion maps calculated by the scanner (single 3D volumes) also go to `dwi/`, with suffix `ADC`/`eADC`/`FA`/`TRACE` from ImageType, else from keywords in the same text (a bare `fa` only next to a diffusion word, since it is also a flip angle); before, they were named by TR/TE (usually `T2w`) in `anat/` (decided 2026-10-13). Multi-plane series: `chunk-<n>` entity after `ser-` (decided 2026-10-08). Series that would share a file name (e.g. repeated SeriesDescription + SeriesNumber) are numbered `ser-<NN>_01`, `_02`, … in manifest order and reported as a warning (decided 2026-10-09); counter recorded in the sidecar (`DcmTether.Duplicate`). |
| 4D series | **One 4D NIfTI per series** (decided 2026-10-08), instances indexed `[slice, volume]`. Volumes are told apart by the first attribute in `scan.VOLUME_KEYS` (EchoNumbers, TemporalPositionIdentifier, DiffusionBValue + GradientOrientation, TemporalPositionIndex, AcquisitionNumber, EffectiveEchoTime, ComplexImageComponent, EchoTime, InversionTime, TriggerTime) whose values are distinct at every slice position, with the same set at every position; last resort (4c): all candidates that vary, combined (e.g. time point × echo); otherwise `unsupported` (never guessed). Volumes are ordered by acquisition (lowest InstanceNumber, then frame), then by key value. Diffusion values fall back to vendor private tags (Siemens `0019,xx0C/xx0E`, GE `0043,xx39` + `0019,xxBB–BD`, Philips `2001,xx03` + `2005,xxB0–B2`, found by private creator; decided 2026-10-09) when the standard elements are missing, so older classic multi-b series are no longer unsupported; GE/Philips gradients stay unconverted (`DiffusionGradientVendor`). |
| Enhanced MR | (Phase 4c, decided 2026-10-08) Enhanced MR Image Storage is classified **frame by frame**: each frame is one image whose geometry, rescale and echo/time/diffusion values come from a *frame view* (top-level elements + shared functional groups + that frame's per-frame groups, `dcmtether.frames`), so 3D/4D/split rules apply unchanged; one series may span several enhanced files. tether.json keeps the functional groups as they are (no restructuring) and lists per file `frames: [[slice(, volume)], …]` in frame order (format v3; v2 files stay readable). Multi-frame classic MR and Legacy Converted Enhanced MR stay `unsupported`. |
| Split series | Several image planes in one series (localizers) → one NIfTI per plane (`chunk-<n>`, InstanceNumber order) if **every** plane is a supported stack; otherwise the whole series is `unsupported`. A multi-frame file whose frames lie in several planes is `unsupported` at scan ("several image planes in one multi-frame instance", decided 2026-10-13, FIX_PLAN finding 3): a chunk's tether lists whole files, so it was promised as `split` but always failed in `to-nii`. Several multi-frame files with one plane each stay `split`. |
| Compressed TS | (Phase 4b, decided 2026-10-08) Lossless syntaxes only: RLE Lossless, JPEG Lossless (Process 14, incl. SV1), JPEG-LS Lossless, JPEG 2000 Lossless (`scan.LOSSLESS_COMPRESSED_TRANSFER_SYNTAXES`), decoded with `pylibjpeg` (+ libjpeg/openjpeg/rle plugins, runtime dependencies). `to-dcm` writes **Explicit VR Little Endian** with native PixelData (OW, OB for 8-bit); tether.json keeps the source TS. `compare` reports exactly this change as a note ("changed from … (lossless)"), not a difference; all elements and decoded pixels must still match; any other TS change is a difference. Lossy (JPEG baseline/extended, JPEG-LS near-lossless, JPEG 2000) stays `unsupported` with its own reason (decoders may differ). |
| Collisions | Never silent. Existing target → error (or explicit suffix + log). Manifest enforces uniqueness on SeriesInstanceUID. **Converted series are fixed (decided 2026-10-13, FIX_PLAN findings 1, 7, 8):** the names a series was converted under (subject, session, stem, `_XX` counter, PatientID, subject label before numbering) are stored in the manifest (schema 4) and never rebuilt from the source or from current naming rules; a converted series cannot be marked failed. New series are checked against the stored names: a late duplicate gets the next free counter, a bare converted name counts as `_01`. File stems are compared without case (Windows/macOS). An upgraded v3 manifest is completed on the next run (stem and counter from the output path, PatientID from the source); while the source of such a series is unreadable, new series with the same subject label fail rather than guess. |
| Manifest | **SQLite** (stdlib, supports in-place status updates for resumable runs; Parquet would add `pyarrow` for little gain). One table per dataset: one row per NIfTI with paths, subject, session, body part, modality, vendor, SOPClassUID, TransferSyntaxUID, SeriesInstanceUID, StudyInstanceUID, source directory, status. |
| New UIDs | `2.25.<uuid-as-integer>` by default (no org root needed). (decided 2026-11-09) Optional `--uid-root ROOT` (`<root>.<hash digits>`) or `--uid-source` (source series UID stem, shortened at a dot to fit (decided 2026-11-11: scanner stems are usually longer than 39 characters); a foreign root, falls back to `2.25.` only for malformed UIDs); the prefix is at most 39 characters so at least 24 hash digits (≈ 80 bits) remain. Deterministic via `uuid.uuid5(namespace, source_uid + derivation + content_hash)` so identical reruns reproduce UIDs, but **different content always gets a different UID** (reusing a UID for changed data violates DICOM uniqueness and PACS may silently keep only one copy). Note: pydicom's `generate_uid()` uses pydicom's root by default — don't use it as-is. |
| Subject/session labels | (Since 2026-11-26 the default short file names always use the full name below; 5+5 letters only with `--BIDS`.) **Decided 2026-10-07 (replaces the earlier pseudonymous mapping-file plan):** `sub-` = first 5 letters of family + first 5 of given name (umlauts transliterated, ASCII letters only, CamelCase); `ses-` = StudyDate, plus `THHMM` from StudyTime only when one subject has several studies that day. Optional full names (decided 2026-10-13): `--full-name`/`-f` on `run`/`to-nii` uses the whole family + given + middle name, digits kept (`MuellerThomas`, `Phantom2Qa`; digits and middle names added 2026-10-13, because phantoms and study codes often differ only there); short stays the default (shorter paths, existing datasets unchanged). The choice is stored in the manifest (`meta.subject_names`) on the first conversion and reused; asking for full names on a dataset already converted with short labels is refused, so one patient never ends up in two subject folders. **The dataset itself therefore identifies patients and must not be shared as is.** Clashes are never silent: different PatientIDs with the same subject label → numbered `<label>01`, `<label>02`, … in manifest order of each patient's first series, with a warning; a patient converted earlier keeps its label (decided 2026-10-09, for phantoms and study codes in PatientName); same-day studies with equal times → those series fail with an error naming manifest ids only; two series mapping to one file name → numbered `_01`, `_02`, … with a warning (2026-10-09, see Naming). Missing PatientName or StudyDate → the series fails (anonymized data cannot be converted under this scheme). |
| Damaged inputs | (decided 2026-10-13, FIX_PLAN findings 4, 12) A tether.json that is unreadable, foreign, too old or inconsistent (`tether.load` checks the parts every reader relies on; `to-dcm` checks that the instance indices fill the volume exactly once) and a malformed SEG / parametric map template end in a one-line error without values or file names, in `to-dcm`, `to-seg`, `to-pmap` and `to-mr` alike. |
| Validation | `dicom-validator` (pure Python, `validate_iods`) in pytest. `dciodvfy` (dicom3tools, C++) as an extra check later via subprocess (a Docker image is a future feature, §5). |
| Derivatives | `highdicom`: `seg.Segmentation` for label maps, `pm.ParametricMap` for ADC/QSM. Fallback: derived MR images (`ImageType = DERIVED\SECONDARY`) for PACS that can't display SEG/PM. Source datasets are rebuilt in memory from `tether.json` — no original files needed. |
| SEG (5a) | (decided 2026-10-08) Segment metadata = **dcmqi JSON template** (one label map: `segmentAttributes[0]`); `dcmtether to-seg NIFTI LABELS METADATA OUTPUT`. Label map must lie on the **source NIfTI grid** (same shape/affine; other grids rejected for now); integer values, every value declared; labelIDs renumbered to segment numbers 1..n (reported). **BINARY** segmentation (Segmentation Storage), not the newer LABELMAP SOP class: target viewers are **3D Slicer and clinical PACS** (decided 2026-10-08), whose LABELMAP support is new/uneven. Algorithm version defaults to `unknown`, family to CID 7162 "Artificial Intelligence" (optional template extensions `SegmentAlgorithmVersion`, `SegmentAlgorithmFamilyCodeSequence`). 3D sources only at first; 4D sources since 2026-12-08 (see "Derivatives of 4D sources"); enhanced sources need each volume in one file. |
| Parametric Map (5b) | (decided 2026-10-08) `dcmtether to-pmap NIFTI MAP METADATA OUTPUT`; metadata = **dcmqi parametric map template** (QuantityValueCode, MeasurementUnitsCode required; MeasurementMethodCode optional → second QuantityDefinition item "Measurement Method"; other template keys ignored). Same grid rule as SEG. **Lossless values:** float32/float64 → Float/DoubleFloatPixelData (slope 1); uint8/uint16 → stored as is with the NIfTI scaling as RWVM slope/intercept; signed or wider integers → shifted into uint16 with the intercept adjusted (range > 65535 → rejected, never rounded). NaN/Inf rejected. ContentQualification `RESEARCH`. Shared derivative code lives in `derived.py` (source rebuild, grid check, highdicom geometry normalisation, UIDs, labeling, writing). |
| Derived MR (5c) | (decided 2026-10-08) `dcmtether to-mr NIFTI DERIVATIVE METADATA OUTPUT_DIR`: one classic MR image per source slice from the source header as template (fallback for PACS without SEG/PM). Inputs: maps (dcmqi PM template) and label maps (dcmqi SEG template, **label values as pixels**). **Private tags dropped**, overlays/icons/LUTs/window/rescale/compression flags and device identifiers removed; new deterministic UIDs, `ImageType DERIVED\SECONDARY\OTHER`, SourceImageSequence, DerivationDescription, ImageComments + SeriesDescription research labels, BurnedInAnnotation NO, Manufacturer/model/software = dcmtether. Integer maps and labels keep their values; **float maps are quantized to 16 bits** (MR pixels are integers) and the max error is reported. The error is computed with the rescale values as a reader gets them (16-character DS); for integer maps it can only come from that and is reported as "rescale rounded to DS precision, max error …", not as quantization (decided 2026-10-13, FIX_PLAN finding 11) — the Parametric Map stays the lossless form. RescaleSlope/Intercept/Type are written although the classic MR IOD has no Modality LUT module (as Philips does; PACS apply them). Enhanced sources rejected; classic 4D sources since 2026-12-08 (see "Derivatives of 4D sources"). |
| Derivatives of 4D sources | (decided 2026-12-08, issue #20) `to-seg`, `to-pmap` and `to-mr` accept 4D sources (multi-echo, DWI, dynamics, merged NIfTIs with a tether). The derivative stays 3D, on the source's first three axes (`load_on_grid` compares `shape[:3]`). **References: every volume** (user's choice over first-volume-only): each derived frame references all source images/frames at its slice position. The first volume (volume index 0, acquisition order) is highdicom's `source_images` and gives the geometry; the rest are `further_source_images` (several series for merged sources). highdicom references a further image only at *exactly* the closest position and leaves out a whole series or file without notice if one slice does not match, so the in-memory copies get the first volume's orientation, pixel spacing and slice positions (differences within the scan tolerances). `derived.check_references` then checks every frame's references after building (3D too); a mismatch is an error, never silent. **Enhanced 4D** (user's choice: SEG/PM yes): each volume must lie in one file (Philips/Canon: all volumes in one file; Siemens XA: one file per volume); a primary file holding more than the first volume gets explicit `plane_positions`; a volume split over files is refused ("several multi-frame instances"). **to-mr** (classic sources only, as before): the template is the first volume's image at that slice, SourceImageSequence lists every volume's image there, and public elements whose value differs between them are **written empty** (user's choice over keeping the first volume's values; geometry kept from the first volume). **UIDs**: for 4D sources the content hash also covers every referenced source image/frame (the source series UID alone does not tell a merged NIfTI from its first series); 3D hashes unchanged. `n_sources` = source files referenced. Viewer check of a 4D-derived SEG/PM in 3D Slicer pending (local). |
| Pipeline (6) | (decided 2026-10-08) Batch mode = **`dcmtether run SOURCE DATASET`** only (scan + to-nii, rerunnable: new series appended with new ids, non-converted series rescanned, failed retried, converted series never touched — source changes after conversion are reported; another SOURCE is refused). **Logging = JSON lines in `DATASET/logs/dcmtether_<UTC time>.jsonl`** (changed 2026-10-13, FIX_PLAN finding 5: a new file per `run`/`scan`/`to-nii`, single-series commands append to the newest; an older `dcmtether.jsonl` is left alone), fields from a fixed allowlist (`log.ALLOWED_FIELDS`, unknown keys raise), so no element values/UIDs/paths can be logged; `to-dcm`/`to-seg`/`to-pmap`/`to-mr` log into the dataset their NIfTI belongs to. Docs = short README + `docs/usage.md`, `docs/formats.md`, `docs/supported-inputs.md`, example templates in `docs/examples/` (tested). |
| Python API | (decided 2026-10-13) **One function per CLI command**, exported from `dcmtether` (`run`, `scan`, `to_nii`, `to_dcm`, `compare`, `to_seg`, `to_pmap`, `to_mr`; `__all__` is the whole API, documented in `docs/api.md`, everything else is internal). Dataset-based only (no in-memory conversion). The functions live in `api.py` and hold all command logic incl. the dataset log; **`cli.py` only parses and prints**, so both always behave the same. Results are frozen dataclasses (`RunResult`, `ScanSummary`, `ConversionResult`, `DcmResult`, plus the existing `Report`, `SegResult`, `PmapResult`, `DerivedMRResult`); a failing series is listed, not raised. All expected errors derive from `errors.DcmtetherError` (and keep their old base class); messages stay value-free, results may hold the written paths. Logging is on by default with the CLI's command names and records, `log=False` turns it off. Templates may be a path or a dict. Modules `scan` and `compare` were renamed `scanning` and `comparison` so the functions of the same name do not shadow them (older entries in this file use the old names). |
| Anonymized export pseudonyms | (decided 2026-12-18, issue #19) Default: numbered `sub-001`/`ses-01` per dataset, stored in the manifest (`anon_subjects`, `anon_sessions`, `meta.anon_key`) so every export of a dataset agrees. **Chosen pseudonyms** for study data that arrives patient by patient (one dataset per patient would otherwise give `sub-001` every time): `--subject-label`/`--session-label` for a dataset with one subject (one session), or `--pseudonyms CSV` with `patient_id,subject[,session_date,session]`. **Keyed by PatientID** (what enrolment lists use and the manifest already stores; the dataset subject label comes from PatientName and would have to be looked up), so one study-wide file serves every dataset; rows not in the dataset are ignored, every exported subject needs a row, sessions without a row are numbered. **The file must be unique in both directions, checked over the whole file** (not only the dataset's patients, since with one patient per dataset a pseudonym given to two PatientIDs would otherwise pass unnoticed and break the traceback): a subject pseudonym belongs to one PatientID, a session pseudonym to one session of a patient, repeated rows are refused (a repeat is usually a copied row that was not edited), pseudonyms compared ignoring case (Windows folders). Accepted consequence: one patient with two PatientIDs cannot share a pseudonym (dcmtether treats them as two subjects anyway). `--subject-label` across datasets cannot be checked (no shared state); the docs point to the file. **Only on the first anonymization of a dataset** (refused once any pseudonym or key is stored), so stored pseudonyms are never changed and all exports of a dataset agree; later plain exports reuse them, later subjects are numbered past any chosen numeric label. PatientName/PatientID get the **value as given** (`STUDY042`, column `anon_subjects.header_value`), the folder `sub-STUDY042`; labels are letters and digits only. Checked before anything is written; errors name CSV rows and series ids only. Date offsets and the UID key stay **per dataset** (accepted limitation: a follow-up converted into another dataset gets another offset; a shared key file was considered and left for later). Schema 7 was still unreleased, so `header_value` went into the 6→7 upgrade itself. |
| Research labeling | SeriesDescription suffix "RESEARCH USE ONLY", ContentLabel/ContentDescription (SEG/PM), ImageComments, Manufacturer/SoftwareVersions = this tool + version. No burned-in watermark by default (if ever added: set `BurnedInAnnotation = YES`). |
| dcm2niix | Not used for the recovery path. Used as a **test oracle** and optionally to produce the human sidecar. dcm2niix does not reorient to RAS, so oracle comparisons are done **in world space** (via the affines / index permutation), never on raw arrays. |
| Synthetic test data | PHI-free series generated with pydicom from a template: all axis permutations/flips, oblique angles, gaps, mixed thickness, localizers, per-slice rescale. Primary fixture source for Phases 1–3; complements `dicom-test-files`. |

---

## 3. Output layout

```
dataset/
├── manifest.sqlite
├── README.md                       # identifying-data warning + how files are named
└── sub-MuellerThomas/
    └── ses-20260314/
        └── anat/
            ├── Thomas_05_sag_PD_fs.nii.gz
            ├── Thomas_05_sag_PD_fs.json           # human sidecar
            └── Thomas_05_sag_PD_fs.tether.json    # recovery metadata
```

With `--BIDS` (the only layout before 2026-11-26): `sub-MuellThoma/ses-20260314/anat/sub-MuellThoma_ses-20260314_acq-sagPDFs_ser-05_PDw.nii.gz` etc.

Derivatives later go under `dataset/derivatives/<tool-name>/…` mirroring the same structure.

---

## 4. `*.tether.json` format (v1 draft)

```json
{
  "format_version": 3,
  "tool": { "name": "dcmtether", "version": "0.1.0" },
  "source": {
    "series_instance_uid": "…",
    "sop_class_uid": "1.2.840.10008.5.1.4.1.1.4",
    "transfer_syntax_uid": "1.2.840.10008.1.2.1",
    "n_instances": 30
  },
  "file_meta": { "/* DICOM JSON: group 0002 */": {} },
  "shared":    { "/* DICOM JSON: elements identical across all instances */": {} },
  "original_strings": { "00180080": ["500 "], "00081140/0/00180050": ["3.00"] },
  "instances": [
    {
      "index": [0],
      "file_name": "IM_0001",
      "file_meta": { "/* only elements that differ from shared file_meta, e.g. MediaStorageSOPInstanceUID */": {} },
      "elements":  { "/* DICOM JSON: elements that differ per instance */": {} },
      "original_strings": { "/* per-instance original strings */": [] },
      "pixel_data_trailing": "/* optional, base64: bytes after the last pixel */"
    }
  ],
  "pixel": {
    "dtype": "int16",
    "shape_dicom": [512, 512, 30],
    "pixel_data_vr": "OW",
    "orientation": {
      "from": "dicom_rows_columns_slices",
      "to": "closest_RAS",
      "ornt_transform": [[1, 1], [0, -1], [2, 1]]
    }
  }
}
```

Notes:
- `pixel.orientation.from = dicom_rows_columns_slices`: array axes (row index, column index, slice), slices sorted by ascending position along `cross(row_dir, col_dir)` (not acquisition order).
- `file_name` is the source path relative to the series' source directory (POSIX).
- `index` is in DICOM volume order (`shape_dicom`), not NIfTI order. It is a list so 4D series fit: `[slice]` for 3D, `[slice, volume]` for multi-echo / DWI / dynamics.
- Enhanced multi-frame (format v3): an instance has `"frames": [[slice, volume], …]` (one index per frame, frame order) instead of `"index"`; functional groups stay in `elements` unchanged.
- PixelData (7FE0,0010) is never stored here.
- An element appears in `shared` only if every instance has it with an equal value.
- `original_strings` (top level = shared, and per instance): element path → original strings, one
  per value, exactly as encoded incl. the even-length pad. Path = `TAG`, or `TAG/item/TAG/…` inside
  sequences. Only elements whose JSON round trip would change the bytes are listed. An element is
  `shared` only if its JSON value **and** its original strings are equal in every instance.
- `pixel_data_vr`: PixelData is not in the JSON, so its VR (OB/OW) is recorded here.
- `pixel_data_trailing`: bytes stored after the last pixel (e.g. `MR_small_padded.dcm` has 128),
  other than the normal single pad byte.
- Format version 3 since Phase 4c (adds `frames`); version 2 documents are still read; `to-dcm` refuses other versions ("re-run to-nii").

---

## 5. Phases

Each phase: tests first, one branch/session per phase, update this file with decisions at the end.

### Phase 0 — Setup
- Repo skeleton: `uv` project, `src/` layout, `pytest`, `ruff`, pre-commit (optional). Default branch `main`.
- Confirm Python 3.13 wheels exist for `highdicom`, `pylibjpeg` + plugins and `dicom-validator`; lower `requires-python` if not.
- `CLAUDE.md` with conventions, PHI rules, and the one check command.
- `.gitignore` PHI guards: `*.dcm`, `*.nii`, `*.nii.gz`, `*.tether.json`, `dataset/`, subject-mapping file; approved fixtures re-included via explicit `!` rules only.
- Test data fixtures from `dicom-test-files`; inventory which MR series are available (single-frame, enhanced, compressed).
- Synthetic series generator (see §2) for orientation/geometry edge cases.
- CLI skeleton (`dcmtether scan | to-nii | to-dcm | compare`).

**Done when:** `uv run pytest` passes on an empty test suite in a fresh clone; CLI prints help.

**Status: ✅ done (2026-10-07, branch `phase-0-setup`).** Fresh-copy check: format + lint clean, 43 tests pass, none skipped.
Outcome and decisions:
- `dicom-test-files` = GitHub `robyoung/dicom-test-files` (not on PyPI), pinned to commit `6279c96a`. `tests/data/dicom_test_files.json` lists names + SHA-256; `tests/testdata.py` downloads on demand into `.cache/` (ignored), verifies the hash and decompresses `.zst` (`zstandard` dev dep). No DICOM files are committed.
- Inventory in `docs/dev/test-data.md`: the only real multi-slice MR series is a GE ADC map (20 slices); `emri_small` has no functional groups; no multi-echo/DWI/dynamics/localizer/mosaic. Synthetic data must carry Phases 1–3; Phase 4 will need more data.
- Synthetic generator `tests/synthetic.py`: orientations, flips, oblique, ascending/descending/shuffled, gaps, per-slice thickness and rescale, signed, localizer; returns ground-truth `volume` + `affine_lps`; passes `dicom-validator` (rescale is the one deliberate, Philips-like IOD deviation).
- `dicom-validator` pinned to DICOM edition `2026d`, cached in `.cache/dicom-validator`.
- Python 3.13 confirmed: wheels exist for highdicom, dicom-validator, pylibjpeg + libjpeg/openjpeg/rle plugins (Windows/Linux/macOS, also 3.14).
- CLI: `click` (switched from argparse); input paths must exist (usage error, exit 2), stubs exit with code 3 ("not implemented"); output is ASCII only (cp1252 consoles crashed on `⇄`).
- Pre-commit: skipped for now (optional); the check command lives in `CLAUDE.md`.

### Phase 1 — Scan & index
- Walk a directory, read headers only (`stop_before_pixels`), group by SeriesInstanceUID.
- Record per series: SOPClassUID, TransferSyntaxUID, Implementation UID/Version, Manufacturer, Model, SoftwareVersions, orientation(s), slice positions, spacing, thickness, instance count, gaps.
- Classify: `supported` / `split` / `unsupported` with a reason. Cases: localizer with mixed orientations, non-uniform spacing, missing slices, mixed thickness, per-slice varying RescaleSlope/Intercept, Siemens mosaic, enhanced multi-frame, compressed transfer syntax.
- Write the manifest.

**Done when:** every test series gets a correct classification with a human-readable reason; scan output contains no pixel data reads.

**Status: ✅ done (2026-10-07, branch `phase-1-scan`).** Fresh-copy check: format + lint clean, 94 tests pass, none skipped. Code: `src/dcmtether/scan.py`, `src/dcmtether/manifest.py`, `dcmtether scan SOURCE DATASET`.
Outcome and decisions:
- **Status rules.** `supported` = one regular stack or a single slice. `split` = several stacks in one series: distinct image planes (orientation/matrix/pixel spacing, e.g. localizers) or equal-count volumes at the same positions (multi-echo/DWI/dynamics). `unsupported` = anything else needing a guess: missing slices, non-uniform spacing, sheared stack, mixed thickness, per-instance rescale, duplicate SOPInstanceUID, uneven instances per position, mosaic, multi-frame, compressed or deflated transfer syntax, non-MR SOP class, missing geometry, mixed SOP class/TS/modality/frame of reference/study, non-grayscale or mixed pixel format. Unsupported wins over split. **All** findings are reported, not just the first; geometry checks are skipped for rejected SOP classes and multi-frame (noise).
- **Supported SOP classes:** MR Image Storage only. **Transfer syntaxes:** Implicit VR LE, Explicit VR LE, Explicit VR BE.
- **Tolerances:** orientation cosines and pixel spacing 1e-4; positions and slice-spacing jitter 0.01 mm (`ORIENTATION_TOL`, `POSITION_TOL_MM`). Jitter inside the tolerance is lossless anyway, since `tether.json` keeps the exact IPP.
- **Privacy.** Reasons and CLI output never contain UIDs, names, descriptions, dates or paths; series are named by manifest id. pydicom value-validation warnings are suppressed during the scan (they quote element values); invalid values are kept as read.
- **Skipped files** are recorded with a reason: not DICOM, no SeriesInstanceUID, unreadable header, or *bare dataset without preamble/file meta* (detected separately, not supported).
- **Manifest schema v1** (`manifest.sqlite`): `meta` (schema/tool version, source root, scan time), `series` (one row per SeriesInstanceUID, UNIQUE; ids 1..n in scan order; reasons and geometry as JSON), `instances` (relative POSIX paths), `skipped_files`. Subject/session/NIfTI path columns are added in Phase 2 with a schema bump. An existing manifest is never overwritten; writes go to a `.partial` file first.
- The target dataset directory is excluded from the walk when it lies inside the source.
- On the public test data, all MR codec variants share series UIDs, so only the GE ADC series (when scanned on its own) and single Siemens/pydicom MR files are `supported`; everything else is correctly `unsupported`.
- Note for Phase 4: per-volume rescale in 4D series (Philips) is currently `unsupported`; the splitting policy should allow rescale to vary between volumes but not within one. (Done in 4a.)

### Phase 2 — Forward: DICOM → NIfTI + metadata
- Volume assembly from pydicom (own writer, sort by ImagePositionPatient projected on slice normal).
- Affine from IOP/IPP/PixelSpacing; LPS → RAS; reorient to closest RAS, record `ornt_transform`.
- Raw stored values, original dtype; record rescale/vendor scaling; uniform slope/intercept also into NIfTI `scl_slope`/`scl_inter`.
- `tether.json`: split shared vs per-instance elements (rule in §2); file meta included.
- Human sidecar; naming; collision checks; manifest update.
- Oracle test: compare shape/affine/voxels against dcm2niix output in world space (where dcm2niix is available).

**Done when:** all `supported` test series convert; oracle comparisons agree or differences are documented as deliberate.

**Status: ✅ done (2026-10-07, branch `phase-2-forward`).** Format + lint clean, 225 tests pass, none skipped. Code: `src/dcmtether/{forward,naming,orientation,tether,_quiet}.py`, `dcmtether to-nii DATASET`.
Outcome and decisions:
- **Oracle:** dcm2niix (PyPI `dcm2niix`, dev dependency) agrees exactly with our output on 10 synthetic orientation variants (axial/coronal/sagittal, flips, two obliques, descending, shuffled, signed) and on the real oblique GE ADC series: same shape, affine within 1e-3 mm, identical raw voxels after reorienting both to closest RAS. No deliberate differences. Single-slice series are only checked against ground truth.
- **Ground truth:** every NIfTI voxel is checked in world space against the synthetic volume (NIfTI RAS → LPS → synthetic index), independent of our reorientation code; all 48 axis permutation/flip cases round-trip through `to_closest_ras`/`from_closest_ras`.
- **NIfTI:** gzip, raw stored values in the source dtype, sform = qform (code 1, scanner), units mm. The header is written directly because nibabel's normal save recomputes `scl_slope`/`scl_inter`; uniform DICOM rescale is stored there, otherwise slope/inter stay unset. (nibabel moves scaling into `img.dataobj` on load, so check `dataobj.slope`, not `header.get_slope_inter()`.) Single slice: slice spacing from SpacingBetweenSlices, else SliceThickness, else 1 mm.
- **Re-validation:** before converting, each series' headers are re-read and re-classified; a series that is no longer `supported` (files changed or missing since the scan) fails instead of converting.
- **tether.json:** built with `to_json_dict()` (InlineBinary for bulk data), pixel elements (7FE0,0010/0008/0009) removed, shared/per-instance split also for file meta. A header that cannot be expressed as DICOM JSON fails the series (no silent loss). DS/IS original strings are **not** captured yet (Phase 3).
- **Sidecar:** curated BIDS-style keys (times in seconds), `DcmTether.{Version, SuffixRule}`; no patient identifiers or dates.
- **Manifest schema v2:** adds `subject`, `session`, `nifti_path`, `tether_path`, `sidecar_path`, `conversion_status` (`converted`/`failed`), `conversion_error`. New manifests are created as v1 and upgraded, so the upgrade path is always exercised. Re-running `to-nii` skips converted series and retries failed ones. Unexpected exceptions are stored in full in the manifest only; the CLI prints the exception type.
- **Collisions:** existing output files are never overwritten (series fails, nothing partial is left behind).
- pydicom value warnings are suppressed during conversion too (`_quiet.quiet_pydicom`).

### Phase 3 — Reverse + round-trip verification ⛔ gate
- Rebuild per-instance datasets from `tether.json` (`Dataset.from_json`), apply inverse orientation, slice voxels back into PixelData, restore file meta, write files.
- `compare` command: element-by-element (incl. sequences and private tags) + decoded pixel arrays; clear diff report.
- Implement DS/IS original-string preservation (decided in §2; see §6, caveat 3).
- Targeted tests for known JSON-model losses (§6, caveats 3–5): DS/IS formatting, character-set re-encoding, NaN/Inf in FL/FD, ambiguous `US or SS` VRs, private-tag VRs.
- `dicom-validator` on reconstructed files.

**Done when:** round trip is element- and pixel-identical for every `supported` test series. **No phase 4+ work before this passes.**

**Status: ✅ done (2026-10-08, branch `phase-3-reverse`).** Format + lint clean, 318 tests pass, none skipped. Code: `src/dcmtether/{reverse,compare}.py`, `tether.py` (format v2), `dcmtether to-dcm NIFTI OUTPUT`, `dcmtether compare ORIGINAL REBUILT`.
Outcome and decisions:
- **Gate result:** byte-identical per element, with no notes, for all 11 synthetic geometry variants, uniform rescale, 12-bit and 8-bit odd-length data, the GE ADC series (20 slices) and every uncompressed public MR file (`MR_small` incl. implicit/big-endian/padded variants, Siemens with overlays + CSA, `MR2_UNCI/UNCR`, WG04 `MR1–4_UNC`). Rebuilt files give the same `dicom-validator` errors as their originals.
- **JSON-model edge cases** (§6, 3–5), each with a round-trip test: DS/IS formatting (`"500"`, `" 1.0"`, `"0005"`), whitespace-only/trailing-space text, Latin-1, UTF-8 and ISO 2022 (Japanese PN), `US or SS` (signed and unsigned), private tags in explicit and implicit VR, nested/empty sequences and items, empty vs absent. All are lossless.
- **Original strings** are captured from the raw bytes **right after `dcmread`**, before anything accesses the elements (pydicom strips spaces on conversion). Exception: SpecificCharacterSet, which pydicom converts while reading, so it is not captured (compare still checks it). Capture checks that restoring gives the exact bytes and fails the series otherwise.
- **NaN/Inf** in FL/FD: the series fails in `to-nii` ("header contains NaN or infinite values"); the JSON is written with `allow_nan=False`.
- **to-dcm** checks that the NIfTI belongs to the tether.json (dtype, shape after reorientation, affine within 0.01 mm, scl_slope/inter). It rejects unsafe or duplicate file names, never overwrites (`.partial` files, all-or-nothing) and writes the original transfer syntax (big endian byte-swapped). Output files keep their names relative to the series' source directory.
- **Unused high bits** (above BitsStored) are not kept: the NIfTI holds decoded values. compare reports this as a note, not a difference (test `test_unused_high_bits_are_not_kept`).
- `MR_truncated.dcm` is classified `supported` by the header-only scan but fails cleanly in `to-nii` (pixel data too short).
- Test infrastructure: dicom-validator changes pydicom's global validation mode; the `iod_errors` fixture now restores it. `SPECS` moved to `tests/roundtrip.py` (shared round-trip helpers).

### Phase 4 — Harder inputs
Split into sub-phases (decided 2026-10-08), one branch/PR each:
- **4a:** 4D (multi-echo, DWI incl. b-values/gradient directions, dynamics) + splitting policy for `split` series.
- **4b:** compressed transfer syntaxes (`pylibjpeg` + plugins), lossless only: decode to NIfTI; on the way back write Explicit VR LE and record that the TS changed.
- **4c:** enhanced multi-frame MR (per-frame functional groups); needs a synthetic generator (no realistic public test data).

**Done when:** each new input type has its own round-trip tests and passes the Phase 3 compare.

**Status 4a: ✅ done (2026-10-08, branch `phase-4a-4d`).** Format + lint clean, 365 tests pass, none skipped.
Outcome and decisions:
- 4D series with a volume key are now `supported`; `split` now means "converted as chunks". Scan geometry records `volume_key` (and `parts` for split series); `Series.parts` lists what to convert (instances, `(slice[, volume])` indices, volume key).
- Rescale and slice-thickness checks moved from the series to each plane/volume.
- Manifest **schema v3**: new `outputs` table (series id, chunk, NIfTI/tether/sidecar paths, n_volumes); the path columns left `series`. v2 manifests are upgraded in place (paths moved, chunk 1). A series converts all its chunks or none.
- Sidecar for 4D: values that differ between volumes (TE, rescale, …) and the volume-key attributes go to `DcmTether.PerVolume` (one entry per volume), plus `VolumeKey`; `PerVolume` always uses the sidecar key and unit (seconds; `EffectiveEchoTime` → `EchoTime`), also for volume-key attributes, while `VolumeKey` keeps the DICOM keywords (decided 2026-10-13, FIX_PLAN finding 2; existing sidecars are not rewritten); split chunks record `Chunk`. DiffusionGradientOrientation is listed as in DICOM (patient LPS), `null` for b0.
- Oracle: dcm2niix agrees on oblique dynamic and diffusion series (4D) and on multi-echo per echo (it writes one file per echo). Round trips through `compare` are identical for all 4D kinds (axial/oblique/shuffled), per-volume rescale, localizers and two-plane series.
- Volume order follows acquisition (lowest InstanceNumber), not key value, so DWI volumes keep the scanner's gradient order.

**Status 4b: ✅ done (2026-10-08, branch `phase-4b-compressed`, stacked on `phase-4a-4d`).** Format + lint clean, 455 tests pass, none skipped.
Outcome and decisions:
- Round trips through `compare` are identical (only the transfer-syntax note) for synthetic series in RLE, JPEG-LS and JPEG 2000 (axial, oblique, signed, shuffled, 4D) and for all 16 WG04 lossless MR files (MR1–4 × RLE/JPLL/JLSL/J2KR) plus the pydicom `MR_small` RLE/J2K/JPEG-LS variants and `MR2_J2KR`.
- Oracle: each WG04 lossless file gives exactly the same NIfTI (voxels and affine) as its uncompressed `REF/MR*_UNC` original.
- Decompressed files give the same dicom-validator errors as their compressed originals.
- `pixel_data_trailing` does not apply to encapsulated data; `pixel_data_vr` is now the VR of the native PixelData to write.
- `to-dcm` prints the transfer syntax change; `compare` prints each kind of note once with an instance count.
- Not supported (no test data): Deflated Explicit VR LE, HTJ2K. pydicom's `compress()`/`decompress()` create new SOPInstanceUIDs by default; tests pass `generate_instance_uid=False` (the product never uses them).

**Status 4c: ✅ done (2026-10-08, branch `phase-4c-enhanced`, stacked on `phase-4b-compressed`).** Format + lint clean, 487 tests pass, none skipped.
Outcome and decisions:
- Real data (dcm_qa_enh) converts and round-trips identically (no differences, no notes): Canon DTI (520 frames, 13 volumes by b-value/gradient), Philips T1 (magnitude/phase by ComplexImageComponent, per-volume rescale), Philips field map (2 echoes), Philips fMRI (4 time points × 2 echoes by the combined key), Siemens XA10 (4 files × 6 frames, time points by TemporalPositionIndex). Rebuilt Siemens files give the same dicom-validator errors as the originals.
- Synthetic Enhanced MR (`synthetic.make_enhanced`, 1 or several files) passes world-space ground truth and round trips for 3D and all 4D kinds, per-volume rescale, and RLE compression.
- `scan.read_instances` returns one `Instance` per frame (`frame` = index); counts in the scan output and manifest (`n_instances`, `instances` rows) stay per file.
- The combined key lists every varying candidate (for Philips fMRI five keywords incl. redundant ones); fine for assignment, verbose in `DcmTether.VolumeKey`.
- Sidecar: EchoTime falls back to EffectiveEchoTime (enhanced).
- Philips DWI enhanced (`dcm_qa_philips_dwi/In/enh`) stays unsupported: its series mixes presentation states and raw data with the images.

### Phase 5 — Derivatives
Split into sub-phases (decided 2026-10-08), one branch/PR each: **5a** DICOM SEG, **5b** Parametric Map (ADC/QSM), **5c** derived-MR fallback (important: clinical PACS is a target viewer).

- Label-map metadata JSON (segment number → label, SNOMED CT category/type codes, color, algorithm info).
- NIfTI label map + source pair → DICOM SEG (`highdicom.seg.Segmentation`).
- NIfTI float map + source pair → Parametric Map (`highdicom.pm.ParametricMap`) with units/real-world value mapping (ADC in mm²/s, QSM in ppm).
- Derived MR fallback via the template approach.
- Grid check: same affine + shape → per-frame source references; different grid → explicit `plane_positions`/`pixel_measures`, frame-of-reference-only linking.
- Research labeling (§2), deterministic content-hashed UIDs.
- `dicom-validator` (+ optionally `dciodvfy`) on all outputs.

**Done when:** SEG and Parametric Map outputs validate and load in 3D Slicer / OHIF with correct geometry.

**Status 5a: ✅ done (2026-10-08, branch `phase-5a-seg`).** Format + lint clean, 521 tests pass, none skipped. Code: `src/dcmtether/{seg,uids}.py`, `dcmtether to-seg`.
Outcome and decisions:
- Geometry is checked independently of our reorientation code: every source pixel is mapped through world space into the label map and compared with highdicom's per-source-instance read-back; and the SEG volume rebuilt from its own plane positions (as viewers do) is compared voxel by voxel. Passes for 7 orientation variants, compressed and enhanced (incl. Philips-style per-frame geometry) sources, and the real GE ADC series.
- dicom-validator flags the functional group macros of **every** SEG as "unexpected", including dcmqi's reference SEG that 3D Slicer reads (validator limitation); the test asserts our SEG has exactly those errors and no others. Not checked in a viewer from the session: open a generated SEG in 3D Slicer once locally.
- highdicom compares source orientations exactly and wants multi-frame geometry in the shared groups; the in-memory source copies passed to it get the first image's orientation (differences ≤ `ORIENTATION_TOL`, already accepted by the scan) and per-frame orientation/pixel measures moved to the shared groups. Files and tether.json are never changed.
- UIDs: `uids.derived_uid` = `2.25.<uuid5(namespace, source series UID | derivation | content hash | role)>` (with `--uid-root` / `--uid-source`: `<prefix>.<the same number's digits>`, cut to 64 characters, §2); the content hash covers the SEG pixel array and the canonical metadata JSON. Identical reruns give identical UIDs; any change gives new ones.
- Research labeling: SeriesDescription suffix `RESEARCH USE ONLY`, ContentDescription "RESEARCH USE ONLY - not for clinical use", Manufacturer/model `dcmtether`, SoftwareVersions = tool version. Existing outputs are never overwritten.


**Status 5b: ✅ done (2026-10-08, branch `phase-5b-pmap`, stacked on `phase-5a-seg`).** Format + lint clean, 548 tests pass, none skipped. Code: `src/dcmtether/{pmap,derived}.py`, `dcmtether to-pmap`.
Outcome and decisions:
- Values checked in world space per frame through each frame's source reference (highdicom re-sorts frames by position, references stay correct): 5 orientation variants, float32/float64, uint8/uint16/int16/int32 with and without NIfTI scaling, enhanced source (frame references), and the real GE ADC series (its own voxels as the map).
- No reference Parametric Map in the pinned test data: the validator test allows only the functional-group false positives seen on every SEG (5a) and nothing else.
- NIfTI keeps `scl_slope`/`scl_inter` as float32; the Parametric Map reproduces the values as stored in the file.
- Not supported yet: maps of 4D sources (done 2026-12-08, issue #20, see §2), several maps (e.g. ADC + quality map) in one object, `.bval`/`.bvec`-based provenance (SourceImageDiffusionBValues is ignored).

**Status 5c: ✅ done (2026-10-08, branch `phase-5c-derived-mr`, stacked on `phase-5b-pmap`).** Format + lint clean, 565 tests pass, none skipped. Code: `src/dcmtether/derived_mr.py`, `dcmtether to-mr`.
Outcome and decisions:
- Independent check of what a PACS gets: the derived series is scanned and converted back with dcmtether (`supported`), and must reproduce the map (within the reported quantisation error) and the source NIfTI affine; label maps and integer maps come back exactly. Passes for 4 orientations and the real GE ADC series.
- The derived images give no dicom-validator errors beyond the source's, except the three documented rescale tags.
- **Phase 5 "done when" is met except the viewer check:** open one SEG, one Parametric Map and one derived MR series in 3D Slicer and the target PACS locally (not possible from a session).

### Phase 6 — Packaging & pipeline
- Batch mode, resumable runs via the manifest, structured logging (no PHI in logs by default).
- README for users; document custom BIDS entities.

**Status: ✅ done (2026-10-08, branch `phase-6-pipeline`).** Format + lint clean, 589 tests pass, none skipped. Code: `src/dcmtether/log.py`, `manifest.update_manifest`, `dcmtether run`, `--verbose` for `run`/`to-nii`; docs under `docs/`.
Outcome and decisions:
- `run` keeps manifest ids stable across reruns; the update is one transaction; skipped files are replaced by the latest scan. Outcomes now carry the number of NIfTIs written (chunks).
- Logs: `start`/`end` around every command, `error` with the safe message, per-series `series_classified`/`series_converted`/`series_failed`, `scanned`, `manifest_updated`, `written`. A test asserts no names, UIDs, dates or paths reach the log.
- Docs are kept honest by tests: every CLI command appears in `docs/usage.md`, the example templates parse, documented log fields exist, README links resolve.
- `run SOURCE [-o DATASET]` (changed 2026-10-12): the output is optional and defaults to SOURCE; in-place, scans skip the dataset's top-level entries (`manifest.sqlite*`, `README.md`, `logs/`, `sub-*/`). `scan SOURCE DATASET` keeps its positional output.
- Progress bars (added 2026-10-09): `tqdm` on stderr for `scan`/`to-nii`/`run` (reading headers, classifying, converting), terminal only, removed when done, `TQDM_DISABLE=1` to switch off. Library functions take an optional `progress` hook (`dcmtether.progress`) and stay UI-free; bars show fixed labels and counts only (no PHI).

- Small fixes (decided 2026-10-13, FIX_PLAN findings 5, 6, 9, 10): the first in-place `run`/`scan` refuses a SOURCE with top-level `sub-*` folders ("SOURCE already has sub-* folders (N); use --output"), and in-place scans skip only `logs/dcmtether*.jsonl`, not `logs/` as a whole. Messages say DATASET instead of the dataset path. `update_manifest` frees paths before inserting: a series the scan no longer finds loses paths that are another series' files now; a file of a converted series that belongs to another series is an error by id (rolled back). `to-mr` leaves no `.partial` file after a failed write.

### Future features (not scheduled)
The public copy of this list is `docs/roadmap.md` (no phases, dates or internal names); keep the two in step.

- **Multi-plane enhanced files** (added 2026-10-13): one multi-frame file with frames in
  several image planes, as chunks. Needs a tether format change (a chunk that holds only
  some frames of a file); rejected at scan until then.
- **Docker image** (incl. dcm2niix and dciodvfy for checks). Moved out of Phase 6 on 2026-10-08;
  the tool installs with `uv`, so it isn't needed for the planned phases.
- **Dataset-wide to-dcm** (rebuild every converted series into `OUTPUT/<series id>/`, optionally
  followed by compare). Moved out of Phase 6 on 2026-10-08.
- **Batch derivatives** (convert everything under `dataset/derivatives/<tool>/` to SEG /
  Parametric Map / derived MR in one go). Moved out of Phase 6 on 2026-10-08.
- **BIDS exporter** for subsets that need strict compliance. Moved out of Phase 6 on 2026-10-08.
- **Anonymizer** (added 2026-10-08): a de-identified *export* of a dataset that can be shared:
  pseudonymous `sub-`/`ses-` labels instead of name/date-based ones (mapping kept locally, never
  exported), DICOM PS3.15 Annex E Basic Profile (+ chosen options) applied to `*.tether.json`,
  sidecars and derivatives, consistent UID remapping (`2.25.` UIDs) and date shifting per
  subject, no manifest/source paths. UIDs made with `--uid-source` carry the source's root, so
  they must be remapped too (also those that are not `2.25.`). The original dataset stays
  untouched; an anonymized export is by definition no longer element-identical to the source
  DICOM. Related: open question on anonymized *inputs* (§7). **Done for the converted series in
  #19** (`anonymize`; pseudonym rules incl. chosen pseudonyms in §2 "Anonymized export
  pseudonyms"). Still open: derivatives, defacing, burned-in text check, and a study-wide key
  file so date offsets and UIDs agree across datasets.
- **More datatype folders and suffixes** (added 2026-10-09). Today there are only `anat/` and
  `dwi/` (`forward.py`: `DATATYPE_DIR`, `DWI_DIR`); everything that isn't diffusion lands in
  `anat/` labelled `T1w`/`T2w`/`PDw`/`FLAIR` by keyword or TR/TE, else `MR`. Candidates, following
  BIDS naming where it fits:
  - `func/` (fMRI, `bold`), `fmap/` (field maps: `magnitude`/`phasediff`/`epi`), `perf/` (ASL).
  - QSM/SWI: multi-echo GRE as `MEGRE` with `part-mag`/`part-phase` (from `ImageType` `M`/`P`,
    `MAGNITUDE`/`PHASE`, or `ComplexImageComponent`) instead of the current `T1w` by TR/TE;
    scanner-reconstructed maps as `Chimap`/`swi`. Decide whether QSM gets its own folder or stays
    in `anat/` as in BIDS.
  - Derived scanner maps (ADC, trace, FA) recognised from `ImageType` and labelled instead of
    `MR`/`T2w`.
  - Detection from `ImageType`, volume key (e.g. `TemporalPositionIdentifier` + EPI for `func`),
    sequence/vendor tags and SeriesDescription keywords; the chosen rule recorded in the sidecar
    like `SuffixRule`.
- From earlier phases: InstanceNumber order as last-resort volume key (GE fMRI, §7),
  `.bval`/`.bvec` with gradients rotated into the NIfTI frame (vendor private diffusion keys done
  2026-10-09; GE/Philips gradients still unconverted), Siemens mosaic, derivatives of enhanced
  4D sources with a volume split over several files and `to-mr` from enhanced sources (other 4D
  sources done 2026-12-08), arbitrary derivative grids.

---

## 6. Caveats & risks

1. **PHI.** DICOM headers and therefore `*.tether.json` files are personal health data (GDPR). Keep real data out of Claude Code sessions entirely; treat output datasets with the same care as the source DICOMs. **File and folder names contain patient names and study dates** (§2), and the manifest holds UIDs and source paths, so the whole dataset is identifying. Code still never prints labels, names or output paths; problems are reported by manifest series id.
2. **Identity definition.** Target = every data element equal + decoded pixels equal. Byte identity additionally depends on transfer syntax, defined vs undefined sequence lengths, padding and compression — stretch goal only for uncompressed originals.
3. **DS/IS formatting.** DICOM JSON stores Decimal String / Integer String values as JSON numbers, so `"0.500000"` comes back as `"0.5"`. Decided: keep original strings where they differ (§2).
4. **Character sets.** Respect SpecificCharacterSet (PN, LO, etc. with non-ASCII names) on both sides. JSON holds decoded UTF-8; re-encoding may not reproduce the original bytes (notably ISO 2022 escape sequences) — test explicitly.
5. **Private tags.** Need correct VR to survive; large vendor blobs (Siemens CSA) end up as base64 `InlineBinary` — fine, but files get bigger.
   - **Other JSON-model edge cases:** NaN/Inf in FL/FD cannot be JSON numbers; ambiguous `US or SS` / `OB or OW` VRs must resolve the same way on both sides; empty vs absent values must be preserved.
6. **Non-volume series.** Localizers, gaps, variable spacing/thickness and mosaics are common in clinical data; the Phase 1 classification is the safety net — never "best effort" convert silently.
7. **Orientation bugs** are the most likely silent failure. Always verify with the oracle test (world space), the synthetic permutation/flip series, and visual spot checks of a few slices.
8. **Viewer support.** SEG/Parametric Map work well in 3D Slicer and OHIF; clinical PACS support varies — check the target viewer early.
9. **Regulatory.** If derivatives ever influence clinical diagnosis, the tool may fall under EU MDR as medical device software. Intended use = research; labeling supports but does not by itself settle this.
10. **Test data coverage.** `dicom-test-files` has limited multi-slice MRI. Synthetic series (§2) cover geometry; the dcm_qa repositories (since 2026-10-08) add real Siemens/GE/Philips/Canon series (multi-echo, fMRI, DWI, enhanced, transfer syntaxes). Larger dcm_qa sets (`dcm_qa_ge`, `dcm_qa_toshiba`, `dcm_qa_dti`, …) can be pinned when a phase needs them.
11. **UID reuse.** Deterministic UIDs without a content hash would give changed derivatives the same UID; mitigated by the §2 rule.
12. **to-nii does not check its own output** (postponed, decided 2026-10-08). A JSON-model loss nobody anticipated only shows up when `to-dcm` + `compare` are run. Possible later step: rebuild each series in memory during `to-nii` and fail it on any difference (roughly doubles conversion time).
13. **Pixel raw bytes vs decoded values.** Bits above BitsStored (old overlay-in-pixel-data, scanner junk) are lost, because the NIfTI holds decoded values. Signed data with BitsStored < BitsAllocated may also be re-encoded with full sign extension. The decoded pixels stay equal; compare reports it as a note.
14. **File meta strings** are not captured into `original_strings` (pydicom converts group 0002 while reading). Every test file round-trips anyway; a real-data failure here would show up in compare.
15. **Vendor-private 4D keys.** Volumes are only told apart by standard attributes. Vendor-private diffusion values (Siemens SIEMENS MR HEADER `(0019,xx0C)` b-value / `(0019,xx0E)` gradient, GE `(0043,xx39)` / `(0019,xxBB-xxBD)`) are written to the sidecar (`DcmTether.PerVolume`, `DiffusionSource`), but do not tell volumes apart: a 4D series that only they distinguish stays `unsupported` ("no attribute tells them apart"). Not read: the Siemens CSA header and B-matrix `(0019,xx27)` (see the roadmap). No `.bval`/`.bvec` export yet (needed for ADC in Phase 5).
16. **to-dcm output folders.** File names in tether.json are relative to the series' source folder, so rebuilding several series into one OUTPUT can collide (e.g. two `IM_0001`); use one OUTPUT per series. Chunks of one series can share an OUTPUT.

---

## 7. Open questions

- [ ] Vendor mix (Siemens / Philips / GE) and share of classic vs enhanced multi-frame in the real data → answered by running Phase 1 locally.
- [x] Target viewers → 3D Slicer and clinical PACS (decided 2026-10-08).
- [x] DS/IS handling → store original strings where they differ (§2).
- [x] Manifest format → SQLite (§2).
- [x] Subject mapping → none: labels come from PatientName/StudyDate (§2, decided 2026-10-07).
- [ ] Anonymized inputs (empty PatientName) currently fail naming. Fallback wanted (e.g. sanitized PatientID)?
- [x] Label-map metadata schema → dcmqi JSON template (decided 2026-10-08).
- [x] Additional public test data → dcm_qa repositories (decided 2026-10-08); TCIA not needed for now.
- [ ] GE fMRI (`dcm_qa_nih`): volumes differ only by InstanceNumber. Allow InstanceNumber order as a last-resort volume key?

---

## 8. Working with Claude Code

- One phase per session/branch; start each session by reading `docs/dev/PLAN.md` and `CLAUDE.md`.
- Tests first; `uv run pytest` must pass before a phase is called done.
- Never commit or paste real patient data; fixtures come only from approved test data.
- Record every design decision in §2 of this file (and conventions in `CLAUDE.md`) at the end of the session.
- Keep changes small and reviewable; the Phase 3 gate is non-negotiable.
