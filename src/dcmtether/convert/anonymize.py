"""Anonymized export: a de-identified copy of a dataset (DICOM PS3.15 Annex E).

The copy is built from an allowlist, never by copying and scrubbing: only the outputs the
manifest knows are exported (NIfTI, sidecar, tether.json), each rewritten:

- tether.json: every header element through :mod:`dcmtether.dicom.deid_profile` (Basic profile
  with the Retain Longitudinal Temporal Information with Modified Dates option), private
  elements removed, UIDs replaced, dates moved back by a per-subject offset;
- sidecar: allowlisted keys only;
- NIfTI: the same voxels; header text fields and extensions cleared.

Pseudonyms (``sub-001``, ``ses-01``), date offsets and the UID key are stored in the manifest
(:class:`dcmtether.convert.manifest.AnonMapping`), so every export of a dataset agrees. They
are stored only after the export succeeded. The source dataset is never modified otherwise.

On the first export of a dataset the subject and session pseudonyms can be chosen instead
(``subject_label``/``session_label`` for a dataset with one subject, or a pseudonym file keyed by
PatientID, see :func:`read_pseudonyms`), e.g. the IDs a study assigns. Once pseudonyms are
stored they are fixed: choosing them again is refused.
"""

import copy
import csv
import gzip
import hashlib
import hmac
import io
import json
import re
import secrets
import shutil
import struct
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from pydicom.datadict import tag_for_keyword
from pydicom.uid import UID_dictionary

from dcmtether.core.errors import DcmtetherError
from dcmtether.core.progress import Progress, no_progress
from dcmtether.dicom import deid_profile, naming, tether
from dcmtether.dicom.tether import TETHER_SUFFIX, TetherError

from . import manifest
from .forward import DATATYPE_DIR, DWI_DIR, NIFTI_SUFFIX, SIDECAR_SUFFIX

#: Days every date of a subject is moved back: drawn once per subject from this range.
MIN_OFFSET_DAYS = 30
MAX_OFFSET_DAYS = 3650

DEIDENTIFICATION_METHOD = "DICOM PS3.15 Annex E Basic Profile (dcmtether)"
#: Replacement for ``D`` (dummy) values of text VRs.
DUMMY_TEXT = "ANONYMIZED"

_TEXT_VRS = frozenset({"AE", "CS", "LO", "LT", "SH", "ST", "UC", "UR", "UT"})
_NUMBER_VRS = frozenset({"DS", "FD", "FL", "IS", "SL", "SS", "SV", "UL", "US", "UV"})


def _hex(keyword: str) -> str:
    return f"{tag_for_keyword(keyword):08X}"


_NAME_TAG = _hex("PatientName")
_ID_TAG = _hex("PatientID")
_BIRTH_DATE_TAG = _hex("PatientBirthDate")

#: UID elements that name a class or encoding, not an instance: never replaced.
_CLASS_UID_TAGS = frozenset(
    _hex(k)
    for k in (
        "MediaStorageSOPClassUID",
        "TransferSyntaxUID",
        "ImplementationClassUID",
        "ReferencedSOPClassUIDInFile",
        "ReferencedTransferSyntaxUIDInFile",
        "SOPClassUID",
        "RelatedGeneralSOPClassUID",
        "OriginalSpecializedSOPClassUID",
        "ReferencedSOPClassUID",
        "CodingSchemeUID",
        "SOPClassesInStudy",
    )
)

#: File meta elements that are exported; all others (AE titles, private information) are not.
_FILE_META_KEPT = frozenset(
    _hex(k)
    for k in (
        "FileMetaInformationVersion",
        "MediaStorageSOPClassUID",
        "MediaStorageSOPInstanceUID",
        "TransferSyntaxUID",
        "ImplementationClassUID",
        "ImplementationVersionName",
    )
)

#: Sidecar keys that are exported (see :data:`dcmtether.convert.forward._SIDECAR_KEYWORDS`).
SIDECAR_KEYS = frozenset(
    {
        "Modality",
        "Manufacturer",
        "ManufacturersModelName",
        "SoftwareVersions",
        "MagneticFieldStrength",
        "ReceiveCoilName",
        "BodyPartExamined",
        "SeriesNumber",
        "ImageType",
        "ScanningSequence",
        "SequenceVariant",
        "ScanOptions",
        "SequenceName",
        "MRAcquisitionType",
        "InPlanePhaseEncodingDirection",
        "PhaseEncodingAxis",
        "SliceThickness",
        "SpacingBetweenSlices",
        "EchoTime",
        "RepetitionTime",
        "InversionTime",
        "FlipAngle",
        "EchoTrainLength",
        "PixelBandwidth",
        "ImagingFrequency",
        "RescaleSlope",
        "RescaleIntercept",
        "T2PrepDuration",
        "DiffusionBValue",
        "DiffusionGradientOrientation",
        "DiffusionGradientVendor",
        "DiffusionBMatrix",
    }
)
#: Exported only with ``keep_descriptions``.
SIDECAR_DESCRIPTION_KEYS = frozenset({"SeriesDescription", "ProtocolName"})
#: ``DcmTether`` keys that are exported (``NameSource``/``FirstNameSource`` are not).
SIDECAR_INFO_KEYS = frozenset(
    {
        "Version",
        "Suffix",
        "SuffixRule",
        "AcqSource",
        "DiffusionSource",
        "Duplicate",
        "Chunk",
        "VolumeKey",
        "PerVolume",
        "MergedFrom",
    }
)

#: NIfTI-1 header text fields cleared in the export: (offset, length).
_NIFTI1_TEXT_FIELDS = ((4, 10), (14, 18), (148, 80), (228, 24), (328, 16))
_NIFTI1_HEADER_SIZE = 348
_NIFTI1_DATA_OFFSET = 352

_ACQ = re.compile(r"_acq-([A-Za-z0-9]+)_")


class AnonymizeError(DcmtetherError, ValueError):
    """The export cannot be made. Messages never contain dataset values."""


# --- header -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Scrub:
    """How one series' headers are rewritten."""

    #: Subject pseudonym (``sub-001``): the folder, and PatientName/PatientID unless
    #: ``patient_value`` is set.
    label: str
    date_offset_days: int
    key: bytes
    keep_device: bool = False
    keep_descriptions: bool = False
    #: The new PatientName and PatientID for a chosen pseudonym (``STUDY042``).
    patient_value: str | None = None


def new_uid(key: bytes, uid: str) -> str:
    """``2.25.`` and 128 bits of HMAC-SHA256(key, uid): stable, irreversible without the key."""
    digest = hmac.new(key, uid.encode("ascii", "replace"), hashlib.sha256).digest()
    return f"2.25.{int.from_bytes(digest[:16], 'big')}"


def _shift_date(value: str, days: int) -> str | None:
    """``YYYYMMDD`` (or the date part of a DT) moved back by ``days``; ``None`` if not a date."""
    head = value[:8]
    if len(head) != 8 or not head.isdigit():
        return None
    try:
        moved = date(int(head[:4]), int(head[4:6]), int(head[6:])) - timedelta(days=days)
    except ValueError:
        return None
    return moved.strftime("%Y%m%d") + value[8:]


def _dummy(vr: str, element: dict) -> dict:
    if vr == "PN":
        return {"vr": vr, "Value": [{"Alphabetic": DUMMY_TEXT}]}
    if vr in _TEXT_VRS:
        return {"vr": vr, "Value": [DUMMY_TEXT]}
    if vr in _NUMBER_VRS:
        return {"vr": vr, "Value": [0]}
    if vr == "AS":
        return {"vr": vr, "Value": ["000Y"]}
    return {"vr": vr}  # binary and anything else: empty


def _scrub_value(tag: str, element: dict, action: str | None, scrub: Scrub) -> dict | None:
    """The new element (``None``: removed). DA/DT/TM/UI follow the options, not ``Z``/``D``."""
    vr = element.get("vr", "")
    values = element.get("Value")
    if vr in ("DA", "DT"):  # longitudinal option: every date is moved, none emptied
        if not values:
            return element
        moved = [
            _shift_date(v, scrub.date_offset_days) if isinstance(v, str) else None for v in values
        ]
        if any(m is None for m in moved):
            return {"vr": vr}  # not a date we can move: emptied
        return {"vr": vr, "Value": moved}
    if vr == "TM":  # dates move by whole days: times stay
        return element
    if vr == "UI":
        if not values or tag in _CLASS_UID_TAGS:
            return element if action != deid_profile.EMPTY else {"vr": vr}
        return {
            "vr": vr,
            "Value": [
                v if not isinstance(v, str) or v in UID_dictionary else new_uid(scrub.key, v)
                for v in values
            ],
        }
    if action == deid_profile.EMPTY:
        return {"vr": vr}
    if action == deid_profile.DUMMY:
        return _dummy(vr, element)
    return element


def scrub_elements(elements: dict, scrub: Scrub, changed: set[str], prefix: str = "") -> dict:
    """De-identified copy of DICOM JSON ``elements``; paths of changed elements go to
    ``changed`` (as in :data:`dcmtether.dicom.tether.Strings`)."""
    out: dict = {}
    for tag, element in elements.items():
        path = f"{prefix}{tag}"
        number = int(tag, 16)
        vr = element.get("vr", "")
        if (number >> 16) % 2 or vr == "UN":  # private, or of unknown content
            changed.add(path)
            continue
        if tag in (_NAME_TAG, _ID_TAG):
            patient = scrub.patient_value if scrub.patient_value is not None else scrub.label
            value = {"Alphabetic": patient} if vr == "PN" else patient
            out[tag] = {"vr": vr, "Value": [value]}
            changed.add(path)
            continue
        action = deid_profile.action(
            number, keep_device=scrub.keep_device, keep_descriptions=scrub.keep_descriptions
        )
        if action == deid_profile.REMOVE or tag == _BIRTH_DATE_TAG:
            changed.add(path)
            continue
        if vr == "SQ":
            if action in (deid_profile.EMPTY, deid_profile.DUMMY):
                out[tag] = {"vr": vr}
                changed.add(path)
                continue
            items = element.get("Value")
            if items:
                element = {
                    **element,
                    "Value": [
                        scrub_elements(item, scrub, changed, f"{path}/{n}/")
                        for n, item in enumerate(items)
                    ],
                }
            out[tag] = element
            continue
        new = _scrub_value(tag, element, action, scrub)
        if new is None:
            changed.add(path)
            continue
        if new != element:
            changed.add(path)
        out[tag] = new
    return out


def _code(value: str, meaning: str) -> dict:
    return {
        _hex("CodeValue"): {"vr": "SH", "Value": [value]},
        _hex("CodingSchemeDesignator"): {"vr": "SH", "Value": ["DCM"]},
        _hex("CodeMeaning"): {"vr": "LO", "Value": [meaning]},
    }


def markers(scrub: Scrub) -> dict:
    """The elements that say how the header was de-identified (PS3.15 E.1.1, PS3.16 CID 7050)."""
    codes = [
        _code("113100", "Basic Application Confidentiality Profile"),
        _code("113107", "Retain Longitudinal Temporal Information Modified Dates Option"),
    ]
    if scrub.keep_device:
        codes.append(_code("113109", "Retain Device Identity Option"))
    method = DEIDENTIFICATION_METHOD
    if scrub.keep_descriptions:
        method += "; descriptions kept"
    return {
        _hex("PatientIdentityRemoved"): {"vr": "CS", "Value": ["YES"]},
        _hex("DeidentificationMethod"): {"vr": "LO", "Value": [method]},
        _hex("DeidentificationMethodCodeSequence"): {"vr": "SQ", "Value": codes},
        _hex("LongitudinalTemporalInformationModified"): {"vr": "CS", "Value": ["MODIFIED"]},
    }


def _kept_strings(strings: dict, changed: set[str]) -> dict:
    """Original strings of unchanged elements; changed ones are written canonically."""
    return {
        path: parts
        for path, parts in strings.items()
        if not any(path == c or path.startswith(f"{c}/") for c in changed)
    }


def _scrub_meta(meta: dict, scrub: Scrub) -> dict:
    kept = {tag: element for tag, element in meta.items() if tag in _FILE_META_KEPT}
    return scrub_elements(kept, scrub, set())


def anonymize_document(document: dict, scrub: Scrub) -> dict:
    """De-identified tether document; still rebuildable with ``to-dcm``."""
    elements, strings, metas, layouts = [], [], [], []
    for n, instance in enumerate(document["instances"], start=1):
        changed: set[str] = set()
        merged = {**document["shared"], **instance["elements"]}
        new = scrub_elements(merged, scrub, changed)
        new.update(markers(scrub))
        elements.append(dict(sorted(new.items())))
        merged_strings = {**document["original_strings"], **instance["original_strings"]}
        strings.append(_kept_strings(merged_strings, changed))
        metas.append(_scrub_meta({**document["file_meta"], **instance["file_meta"]}, scrub))
        # pixel_data_trailing (bytes after the last pixel) is not exported: unknown content
        layout = {k: copy.deepcopy(v) for k, v in instance.items() if k in ("index", "frames")}
        layouts.append({**layout, "file_name": f"IM-{n:04d}.dcm"})

    meta_shared, meta_rest = tether.split_shared(metas)
    shared, shared_strings, rest, rest_strings = tether.split_with_strings(elements, strings)
    source = dict(document["source"])
    source["series_instance_uid"] = new_uid(scrub.key, source["series_instance_uid"])
    out = {
        **{k: v for k, v in document.items() if k not in ("instances",)},
        "source": source,
        "file_meta": meta_shared,
        "shared": shared,
        "original_strings": shared_strings,
        "instances": [
            {**layout, "file_meta": meta, "elements": elems, "original_strings": st}
            for layout, meta, elems, st in zip(layouts, meta_rest, rest, rest_strings, strict=True)
        ],
    }
    tether.rebuild_datasets(out)  # fail here, not in a later to-dcm
    return out


# --- sidecar and NIfTI --------------------------------------------------------------------------


def anonymize_sidecar(sidecar: dict, keep_descriptions: bool = False) -> dict:
    """Allowlisted keys only (also inside ``DcmTether`` and its ``PerVolume``)."""
    allowed = SIDECAR_KEYS | (SIDECAR_DESCRIPTION_KEYS if keep_descriptions else frozenset())
    out = {k: v for k, v in sidecar.items() if k in allowed}
    info = sidecar.get("DcmTether")
    if isinstance(info, dict):
        new_info = {k: v for k, v in info.items() if k in SIDECAR_INFO_KEYS}
        if isinstance(new_info.get("PerVolume"), dict):
            new_info["PerVolume"] = {k: v for k, v in new_info["PerVolume"].items() if k in allowed}
        if not keep_descriptions:
            new_info.pop("AcqSource", None)
        new_info["Anonymized"] = True
        out["DcmTether"] = new_info
    return out


def anonymize_nifti(data: bytes) -> bytes:
    """Gzipped NIfTI-1 with the same voxels; text fields, extensions and gzip name/time cleared."""
    raw = bytearray(gzip.decompress(data))
    if len(raw) < _NIFTI1_DATA_OFFSET:
        raise AnonymizeError("NIfTI file is too short")
    for endian in ("<", ">"):
        if struct.unpack_from(f"{endian}i", raw, 0)[0] == _NIFTI1_HEADER_SIZE:
            break
    else:
        raise AnonymizeError("not a NIfTI-1 file")
    offset = int(struct.unpack_from(f"{endian}f", raw, 108)[0])
    if offset < _NIFTI1_DATA_OFFSET or offset > len(raw):
        raise AnonymizeError("NIfTI data offset is invalid")
    for start, length in _NIFTI1_TEXT_FIELDS:
        raw[start : start + length] = bytes(length)
    struct.pack_into(f"{endian}f", raw, 108, float(_NIFTI1_DATA_OFFSET))
    out = raw[:_NIFTI1_HEADER_SIZE] + bytes(4) + raw[offset:]  # no extensions
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=0) as f:
        f.write(out)
    return buffer.getvalue()


# --- dataset ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Exported:
    """One exported output."""

    #: The series whose volumes it holds (several for a merged file), first one first.
    series_ids: tuple[int, ...]
    chunk: int
    #: NIfTI path relative to the export.
    path: str


@dataclass(frozen=True)
class NotExported:
    series_ids: tuple[int, ...]
    #: Value-free.
    reason: str


@dataclass(frozen=True)
class AnonymizeResult:
    output: Path
    exported: tuple[Exported, ...]
    #: Converted outputs that could not be exported (a problem: ``ok`` is false).
    not_exported: tuple[NotExported, ...]
    #: Series without output (not converted, or conversion failed): nothing to export.
    not_converted: tuple[int, ...]
    n_subjects: int
    n_sessions: int
    #: Files of the dataset that are not exported (manifest, logs, README, unknown files).
    n_files_skipped: int

    @property
    def ok(self) -> bool:
        return not self.not_exported


@dataclass
class _Series:
    id: int
    subject: str | None
    session: str | None
    series_number: int | None
    dup: int | None
    status: str | None
    merged_into: int | None
    #: ``""`` if the header has none; ``None`` if unknown.
    patient_id: str | None = None
    outputs: list[manifest.Output] = field(default_factory=list)


def _read_series(db) -> list[_Series]:
    series = {
        r["id"]: _Series(
            r["id"],
            r["subject"],
            r["session"],
            r["series_number"],
            r["dup"],
            r["conversion_status"],
            r["merged_into"],
            r["patient_id"],
        )
        for r in db.execute(
            "SELECT id, subject, session, series_number, dup, conversion_status, merged_into, "
            "patient_id FROM series ORDER BY id"
        )
    }
    for r in db.execute(
        "SELECT series_id, chunk, nifti_path, tether_path, sidecar_path, n_volumes "
        "FROM outputs ORDER BY series_id, chunk"
    ):
        series[r["series_id"]].outputs.append(manifest.Output(*tuple(r)[1:]))
    return list(series.values())


def check_folders(dataset: Path, output: Path) -> None:
    """OUTPUT must be new or empty and apart from DATASET."""
    dataset, output = dataset.resolve(), output.resolve()
    if output == dataset or output.is_relative_to(dataset):
        raise AnonymizeError("OUTPUT must not lie inside DATASET")
    if dataset.is_relative_to(output):
        raise AnonymizeError("DATASET must not lie inside OUTPUT")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise AnonymizeError("OUTPUT exists and is not an empty folder")


def _random_offset() -> int:
    return MIN_OFFSET_DAYS + secrets.randbelow(MAX_OFFSET_DAYS - MIN_OFFSET_DAYS + 1)


def _next_label(prefix: str, width: int, used: set[str]) -> str:
    """The next numbered label (``sub-003``): after the highest number in use; chosen labels
    that are not numbers do not count, and a label in use is never repeated."""
    pattern = re.compile(rf"{prefix}-(\d+)")
    numbers = [int(m.group(1)) for label in used if (m := pattern.fullmatch(label))]
    number = max(numbers, default=0) + 1
    while f"{prefix}-{number:0{width}d}" in used:
        number += 1
    return f"{prefix}-{number:0{width}d}"


class _Pseudonyms:
    """Stored pseudonyms plus the ones this export adds (stored only at the end)."""

    def __init__(
        self, stored: manifest.AnonMapping, preset: manifest.AnonMapping | None = None
    ) -> None:
        self.stored = stored
        self.new = manifest.AnonMapping(key=None if stored.key else secrets.token_bytes(32))
        if preset is not None:  # chosen pseudonyms (only on a dataset without stored ones)
            self.new.subjects.update(preset.subjects)
            self.new.sessions.update(preset.sessions)

    @property
    def key(self) -> bytes:
        key = self.stored.key or self.new.key
        assert key is not None  # one of them is set in __init__
        return key

    def subject(self, subject: str) -> manifest.AnonSubject:
        found = self.stored.subjects.get(subject) or self.new.subjects.get(subject)
        if found is None:
            used = {s.label for s in (*self.stored.subjects.values(), *self.new.subjects.values())}
            found = manifest.AnonSubject(_next_label("sub", 3, used), _random_offset())
            self.new.subjects[subject] = found
        return found

    def session(self, subject: str, session: str) -> str:
        key = (subject, session)
        found = self.stored.sessions.get(key) or self.new.sessions.get(key)
        if found is None:
            used = {
                label
                for (s, _), label in (*self.stored.sessions.items(), *self.new.sessions.items())
                if s == subject
            }
            found = _next_label("ses", 2, used)
            self.new.sessions[key] = found
        return found


# --- chosen pseudonyms --------------------------------------------------------------------------

_LABEL = re.compile(r"[A-Za-z0-9]+")
_SESSION_DATE = re.compile(r"\d{8}(T\d{4})?")
#: Columns of a pseudonym file; the last two are optional (both or neither).
PSEUDONYM_COLUMNS = ("patient_id", "subject", "session_date", "session")


def check_label(value: str, kind: str) -> str:
    """A chosen pseudonym, stripped: letters and digits only (a BIDS label), no prefix."""
    value = value.strip()
    if not _LABEL.fullmatch(value):
        prefix = "sub" if kind == "subject" else "ses"
        raise AnonymizeError(
            f"a {kind} pseudonym must consist of letters and digits only, given without '{prefix}-'"
        )
    return value


@dataclass(frozen=True)
class PseudonymTable:
    """A pseudonym file: chosen pseudonyms by PatientID. Holds PatientIDs: never logged."""

    #: PatientID → subject pseudonym (without ``sub-``).
    subjects: dict[str, str]
    #: (PatientID, dataset session label) → session pseudonym (without ``ses-``).
    sessions: dict[tuple[str, str], str]


def read_pseudonyms(path: Path) -> PseudonymTable:
    """Read a pseudonym file: CSV (UTF-8, comma or semicolon) with a header row.

    Columns ``patient_id`` and ``subject``, optionally ``session_date`` (the dataset session
    label, ``YYYYMMDD`` or ``YYYYMMDDTHHMM``) and ``session``. A row with an empty session
    sets the subject only; several rows of one patient (one per session) must name the same
    subject.

    The file must map pseudonyms back to patients uniquely, across the whole file and not only
    for the patients of one dataset: a subject pseudonym belongs to one patient_id, a session
    pseudonym to one session of a patient, and no row may repeat another. Pseudonyms are
    compared ignoring case (``sub-A1`` and ``sub-a1`` are one folder on Windows). Errors name
    row numbers, never values.
    """
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        raise AnonymizeError("the pseudonym file is not readable (a UTF-8 CSV file)") from None
    header = text.splitlines()[0] if text.strip() else ""
    reader = csv.DictReader(
        io.StringIO(text), delimiter=";" if header.count(";") > header.count(",") else ","
    )
    columns = [name.strip().lower() for name in reader.fieldnames or []]
    if columns not in (list(PSEUDONYM_COLUMNS[:2]), list(PSEUDONYM_COLUMNS)):
        raise AnonymizeError(
            "the pseudonym file needs the columns patient_id, subject and optionally "
            "session_date, session (in this order)"
        )
    reader.fieldnames = columns
    subjects: dict[str, str] = {}
    sessions: dict[tuple[str, str], str] = {}
    rows: dict[tuple[str, ...], int] = {}  # row values → first row number
    owners: dict[str, tuple[str, int]] = {}  # subject pseudonym (casefolded) → patient_id, row
    for row_number, row in enumerate(reader, start=2):
        if None in row or any(v is None for v in row.values()):
            raise AnonymizeError(f"pseudonym file row {row_number}: wrong number of fields")
        values = {k: v.strip() for k, v in row.items()}
        if not any(values.values()):
            continue
        where = f"pseudonym file row {row_number}"
        first_row = rows.setdefault(tuple(values[c] for c in columns), row_number)
        if first_row != row_number:
            raise AnonymizeError(f"{where}: repeats row {first_row}")
        patient_id = values["patient_id"]
        if not patient_id:
            raise AnonymizeError(f"{where}: patient_id is empty")
        try:
            subject = check_label(values["subject"], "subject")
        except AnonymizeError as exc:
            raise AnonymizeError(f"{where}: {exc}") from None
        if subjects.setdefault(patient_id, subject) != subject:
            raise AnonymizeError(f"{where}: another subject pseudonym for the same patient_id")
        owner, owner_row = owners.setdefault(subject.casefold(), (patient_id, row_number))
        if owner != patient_id:
            raise AnonymizeError(
                f"{where}: subject pseudonym already given to another patient_id in row {owner_row}"
            )
        session_date, session = values.get("session_date", ""), values.get("session", "")
        if bool(session_date) != bool(session):
            raise AnonymizeError(f"{where}: give both session_date and session, or neither")
        if not session_date:
            continue
        if not _SESSION_DATE.fullmatch(session_date):
            raise AnonymizeError(f"{where}: session_date is not YYYYMMDD or YYYYMMDDTHHMM")
        try:
            session = check_label(session, "session")
        except AnonymizeError as exc:
            raise AnonymizeError(f"{where}: {exc}") from None
        if sessions.setdefault((patient_id, session_date), session) != session:
            raise AnonymizeError(f"{where}: another session pseudonym for the same session")
        same_label = [
            d
            for (p, d), label in sessions.items()
            if p == patient_id and label.casefold() == session.casefold()
        ]
        if len(same_label) > 1:
            raise AnonymizeError(f"{where}: session pseudonym used twice for the same patient_id")
    return PseudonymTable(subjects, sessions)


def _chosen_mapping(
    items: list[_Series],
    all_series: list[_Series],
    subject_label: str | None,
    session_label: str | None,
    table: PseudonymTable | None,
) -> manifest.AnonMapping:
    """The chosen pseudonyms for the subjects and sessions of ``items`` (the exported series).

    Raises:
        AnonymizeError: They cannot be matched (refers to series by id only).
    """
    first: dict[str, int] = {}
    for s in items:
        assert s.subject is not None  # exported series have labels
        first.setdefault(s.subject, s.id)
    sessions = sorted({(s.subject, s.session) for s in items if s.subject and s.session})
    preset = manifest.AnonMapping()
    if table is None:
        if len(first) != 1:
            raise AnonymizeError("a chosen pseudonym needs a dataset with exactly one subject")
        (subject,) = first
        if subject_label is not None:
            preset.subjects[subject] = manifest.AnonSubject(
                f"sub-{subject_label}", _random_offset(), subject_label
            )
        if session_label is not None:
            if len(sessions) != 1:
                raise AnonymizeError(
                    "a chosen session pseudonym needs a dataset with exactly one session"
                )
            preset.sessions[sessions[0]] = f"ses-{session_label}"
        return preset

    owner: dict[str, int] = {}  # subject pseudonym → series id of the first subject using it
    for subject, series_id in first.items():
        ids = {s.patient_id.strip() for s in all_series if s.subject == subject and s.patient_id}
        if len(ids) != 1 or "" in ids:
            raise AnonymizeError(f"series #{series_id}: PatientID is missing or not unique")
        (patient_id,) = ids
        value = table.subjects.get(patient_id)
        if value is None:
            raise AnonymizeError(f"series #{series_id}: PatientID has no row in the pseudonym file")
        if value in owner:
            raise AnonymizeError(
                f"series #{owner[value]}, #{series_id}: two subjects get the same pseudonym"
            )
        owner[value] = series_id
        preset.subjects[subject] = manifest.AnonSubject(f"sub-{value}", _random_offset(), value)
        for s, session in sessions:
            chosen = table.sessions.get((patient_id, session)) if s == subject else None
            if chosen is not None:
                preset.sessions[(subject, session)] = f"ses-{chosen}"
    return preset


def _suffix(sidecar: dict, nifti_path: str, datatype: str) -> str:
    """The series type: from the sidecar (short names), the BIDS name, else ``dwi``/``MR``."""
    info = sidecar.get("DcmTether") if isinstance(sidecar.get("DcmTether"), dict) else {}
    suffix = info.get("Suffix")
    if not isinstance(suffix, str):
        name = Path(nifti_path).name.removesuffix(NIFTI_SUFFIX)
        suffix = name.rsplit("_", 1)[-1] if name.startswith("sub-") else None
    if not suffix or not re.fullmatch(r"[A-Za-z0-9]+", suffix):
        suffix = "dwi" if datatype == DWI_DIR else "MR"
    return suffix


def _stem(
    subject: str,
    session: str,
    item: _Series,
    output: manifest.Output,
    suffix: str,
    acq: str | None,
    used: set[str],
) -> str:
    ser = naming.series_label(item.series_number if item.series_number is not None else item.id)
    chunk = output.chunk if len(item.outputs) > 1 else None
    dup = item.dup
    stem = naming.file_stem(subject[4:], session[4:], ser, suffix, acq, chunk, dup)
    while stem in used:  # e.g. the same SeriesNumber twice in one session
        dup = (dup or 1) + 1
        stem = naming.file_stem(subject[4:], session[4:], ser, suffix, acq, chunk, dup)
    used.add(stem)
    return stem


def _export_one(
    dataset: Path,
    out: Path,
    item: _Series,
    output: manifest.Output,
    scrub: Scrub,
    session: str,
    used: set[str],
) -> str:
    document = tether.load(dataset / output.tether_path)
    try:
        sidecar = json.loads((dataset / output.sidecar_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise AnonymizeError("sidecar is not readable") from None
    if not isinstance(sidecar, dict):
        raise AnonymizeError("sidecar is not readable")
    try:
        nifti = (dataset / output.nifti_path).read_bytes()
    except OSError:
        raise AnonymizeError("NIfTI file is not readable") from None
    datatype = Path(output.nifti_path).parent.name
    datatype = datatype if datatype in (DATATYPE_DIR, DWI_DIR) else DATATYPE_DIR
    match = _ACQ.search(Path(output.nifti_path).name) if scrub.keep_descriptions else None
    stem = _stem(
        scrub.label,
        session,
        item,
        output,
        _suffix(sidecar, output.nifti_path, datatype),
        match.group(1) if match else None,
        used,
    )
    new_document = anonymize_document(document, scrub)
    new_sidecar = anonymize_sidecar(sidecar, scrub.keep_descriptions)
    new_nifti = anonymize_nifti(nifti)
    folder = out / scrub.label / session / datatype
    folder.mkdir(parents=True, exist_ok=True)
    tether.write(new_document, folder / f"{stem}{TETHER_SUFFIX}")
    (folder / f"{stem}{SIDECAR_SUFFIX}").write_text(
        json.dumps(new_sidecar, indent=2) + "\n", encoding="utf-8"
    )
    (folder / f"{stem}{NIFTI_SUFFIX}").write_bytes(new_nifti)
    return (folder / f"{stem}{NIFTI_SUFFIX}").relative_to(out).as_posix()


def anonymize(
    dataset: Path,
    output: Path,
    *,
    keep_device: bool = False,
    keep_descriptions: bool = False,
    subject_label: str | None = None,
    session_label: str | None = None,
    pseudonyms: Path | None = None,
    progress: Progress = no_progress,
) -> AnonymizeResult:
    """Write a de-identified copy of ``dataset`` into ``output`` (new or empty).

    ``subject_label``/``session_label`` (a dataset with one subject) or ``pseudonyms`` (a
    pseudonym file, see :func:`read_pseudonyms`) choose the pseudonyms instead of numbering
    them; only on a dataset that was never anonymized.
    """
    check_folders(dataset, output)
    if pseudonyms is not None and (subject_label is not None or session_label is not None):
        raise AnonymizeError(
            "a pseudonym file cannot be combined with a chosen subject or session pseudonym"
        )
    if subject_label is not None:
        subject_label = check_label(subject_label, "subject")
    if session_label is not None:
        session_label = check_label(session_label, "session")
    table = read_pseudonyms(pseudonyms) if pseudonyms is not None else None
    chosen = table is not None or subject_label is not None or session_label is not None
    dataset = dataset.resolve()
    db = manifest.open_manifest(dataset)
    created = not output.exists()
    try:
        series = _read_series(db)
        stored = manifest.anon_mapping(db)
        if chosen and not stored.is_empty():
            raise AnonymizeError(
                "the dataset was anonymized before: its pseudonyms are fixed and cannot be chosen"
            )
        by_id = {s.id: s for s in series}
        members: dict[int, list[int]] = {}
        for s in series:
            if s.merged_into is not None:
                members.setdefault(s.merged_into, []).append(s.id)

        exported: list[Exported] = []
        not_exported: list[NotExported] = []
        not_converted: list[int] = []
        exported_files: set[Path] = set()
        used: set[str] = set()
        jobs = []
        for s in series:
            if s.merged_into is not None:
                continue  # exported with the series that holds its volumes
            if s.status != "converted" or not s.outputs:
                not_converted.append(s.id)
                continue
            ids = (s.id, *members.get(s.id, []))
            subjects = {by_id[i].subject for i in ids if i in by_id}
            if len(subjects) != 1 or None in subjects or s.session is None:
                why = "merged file spans several subjects" if len(subjects) > 1 else "no labels"
                not_exported.append(NotExported(ids, why))
                continue
            jobs.extend((s, ids, o) for o in s.outputs)

        preset = None
        if chosen:  # before anything is written: a mismatch leaves no trace
            items = list({id(s): s for s, _, _ in jobs}.values())
            preset = _chosen_mapping(items, series, subject_label, session_label, table)
        names = _Pseudonyms(stored, preset)

        output.mkdir(parents=True, exist_ok=True)
        for s, ids, o in progress(jobs, total=len(jobs), desc="Anonymizing", unit="file"):
            assert s.subject is not None and s.session is not None  # checked above
            subject = names.subject(s.subject)
            session = names.session(s.subject, s.session)
            scrub = Scrub(
                subject.label,
                subject.date_offset_days,
                names.key,
                keep_device,
                keep_descriptions,
                subject.header_value,
            )
            try:
                path = _export_one(dataset, output, s, o, scrub, session, used)
            except (AnonymizeError, TetherError, naming.LabelError) as exc:
                not_exported.append(NotExported(ids, str(exc)))
                continue
            exported.append(Exported(ids, o.chunk, path))
            exported_files.update(
                (dataset / p).resolve() for p in (o.nifti_path, o.tether_path, o.sidecar_path)
            )

        manifest.add_anon_mapping(db, _used_only(names, exported, by_id))
    except BaseException:
        _remove_partial(output, created)
        raise
    finally:
        db.close()

    n_dataset_files = sum(1 for p in dataset.rglob("*") if p.is_file())  # resolved above
    labels = {e.path.split("/")[0] for e in exported}
    sessions = {"/".join(e.path.split("/")[:2]) for e in exported}
    return AnonymizeResult(
        output=output,
        exported=tuple(exported),
        not_exported=tuple(sorted(not_exported, key=lambda n: n.series_ids)),
        not_converted=tuple(not_converted),
        n_subjects=len(labels),
        n_sessions=len(sessions),
        n_files_skipped=n_dataset_files - len(exported_files),
    )


def _used_only(
    pseudonyms: _Pseudonyms, exported: list[Exported], by_id: dict[int, _Series]
) -> manifest.AnonMapping:
    """New pseudonyms of exported series only: a failed one leaves nothing behind."""
    subjects = {by_id[e.series_ids[0]].subject for e in exported}
    sessions = {(by_id[e.series_ids[0]].subject, by_id[e.series_ids[0]].session) for e in exported}
    new = pseudonyms.new
    return manifest.AnonMapping(
        key=new.key if exported else None,
        subjects={k: v for k, v in new.subjects.items() if k in subjects},
        sessions={k: v for k, v in new.sessions.items() if k in sessions},
    )


def _remove_partial(output: Path, created: bool) -> None:
    """Undo a failed export: the folder's contents (and the folder, if this export made it)."""
    if not output.exists():
        return
    for child in output.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    if created:
        output.rmdir()
