"""``*.tether.json``: everything but pixel data, as DICOM JSON (docs/formats.md)."""

import base64
import copy
import json
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pydicom
from pydicom.charset import decode_bytes
from pydicom.datadict import keyword_for_tag
from pydicom.dataelem import DataElement, RawDataElement
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.filebase import DicomBytesIO
from pydicom.filewriter import write_data_element
from pydicom.valuerep import DS, IS, PN_DELIMS, TEXT_VR_DELIMS

from dcmtether import __version__
from dcmtether.core._quiet import quiet_pydicom
from dcmtether.core.errors import DcmtetherError

FORMAT_VERSION = 3
#: v2 documents (no multi-frame ``frames``) are a subset of v3 and still readable.
READABLE_VERSIONS = (2, 3)
TETHER_SUFFIX = ".tether.json"

#: Never stored in tether.json: the voxels live in the NIfTI.
PIXEL_TAGS = frozenset({"7FE00010", "7FE00008", "7FE00009"})  # Pixel / Float / Double Float

DICOM_ORDER = "dicom_rows_columns_slices"

#: Original strings of text elements, keyed by element path: ``TAG`` or ``TAG/item/TAG/...``
#: inside sequences; one string per value (VM), exactly as encoded (incl. padding).
Strings = dict[str, list[str]]

TEXT_VRS = frozenset(
    {"AE", "AS", "CS", "DA", "DS", "DT", "IS", "LO", "LT", "PN", "SH", "ST", "TM", "UC", "UI"}
    | {"UR", "UT"}
)
#: Text VRs that are encoded with SpecificCharacterSet (others are ASCII).
CHARSET_VRS = frozenset({"LO", "LT", "PN", "SH", "ST", "UC", "UT"})
#: Text VRs where a backslash is part of the value, not a value delimiter.
SINGLE_VALUE_VRS = frozenset({"LT", "ST", "UR", "UT"})
#: Converted by pydicom while reading (it needs it to decode text), so its raw bytes are gone.
_CONVERTED_ON_READ = frozenset({0x00080005})  # SpecificCharacterSet


class TetherError(DcmtetherError, ValueError):
    """The header cannot be stored losslessly. Messages never contain element values."""


def element_name(tag: int) -> str:
    return keyword_for_tag(tag) or f"({tag >> 16:04X},{tag & 0xFFFF:04X})"


def _to_json(ds: pydicom.Dataset) -> dict:
    with quiet_pydicom():
        try:
            data = ds.to_json_dict()
        except Exception as exc:
            raise TetherError(
                f"header cannot be represented as DICOM JSON ({type(exc).__name__})"
            ) from None
    return {tag: value for tag, value in data.items() if tag not in PIXEL_TAGS}


# --- original strings -------------------------------------------------------------------------


def _encoded(elem: DataElement, encodings) -> bytes:
    """The value bytes exactly as pydicom writes them (including the even-length pad)."""
    fp = DicomBytesIO()
    fp.is_little_endian, fp.is_implicit_VR = True, True
    write_data_element(fp, elem, encodings)
    return fp.getvalue()[8:]  # implicit VR header: tag + 4-byte length


def _decode(data: bytes, vr: str, encodings) -> list[str]:
    chunks = [data] if vr in SINGLE_VALUE_VRS else data.split(b"\\")
    if vr == "PN":  # like pydicom: each component group (``=``) is decoded on its own
        return [
            "=".join(decode_bytes(group, encodings, PN_DELIMS) for group in chunk.split(b"="))
            for chunk in chunks
        ]
    if vr in CHARSET_VRS:
        return [decode_bytes(chunk, encodings, TEXT_VR_DELIMS) for chunk in chunks]
    return [chunk.decode("latin-1") for chunk in chunks]


def _restore(elem: DataElement, parts: list[str]) -> None:
    """Give ``elem`` values that pydicom writes as exactly ``parts``.

    DS() and IS() strip spaces, so their ``original_string`` (which the writer uses) is forced.
    """
    values: list = list(parts)
    if elem.VR in ("DS", "IS"):
        cls = DS if elem.VR == "DS" else IS
        for n, part in enumerate(parts):
            if part.strip():
                values[n] = cls(part.strip())
                values[n].original_string = part
    elem.value = values if len(values) > 1 else values[0]


def capture_strings(ds: Dataset, prefix: str = "") -> Strings:
    """Original strings of text elements that a DICOM JSON round trip would not reproduce.

    Must run on a freshly read dataset, before its elements are accessed: pydicom strips spaces
    when it converts values, so only the raw bytes hold the original string.
    """
    strings: Strings = {}
    with quiet_pydicom():
        encodings = ds._character_set
        for tag in ds.keys():
            raw = ds.get_item(tag)
            key = f"{prefix}{tag:08X}"
            elem = ds[tag]  # converted; ``raw`` keeps the bytes
            if elem.VR == "SQ":
                for n, item in enumerate(elem.value):
                    strings.update(capture_strings(item, f"{key}/{n}/"))
                continue
            if elem.VR not in TEXT_VRS:
                continue
            if isinstance(raw, RawDataElement):
                data = raw.value or b""
            elif raw.value in (None, ""):  # pydicom converts zero-length elements while reading
                data = b""
            elif tag in _CONVERTED_ON_READ:
                continue
            else:
                raise TetherError(
                    f"{element_name(tag)}: element converted before its string was captured"
                )
            value = json.loads(json.dumps(elem.to_json_dict(None, 0))).get("Value")
            if value is None:  # empty element
                canonical = b""
            else:
                rebuilt = DataElement.from_json(Dataset, key[-8:], elem.VR, value, "Value")
                canonical = _encoded(rebuilt, encodings)
            if canonical == data:
                continue
            parts = _decode(data, elem.VR, encodings)
            trial = copy.deepcopy(elem)  # fail now, not when rebuilding
            _restore(trial, parts)
            if _encoded(trial, encodings) != data:
                raise TetherError(f"{element_name(tag)}: original string cannot be reproduced")
            strings[key] = parts
    return strings


def _apply_strings(ds: Dataset, strings: Strings) -> None:
    for path, parts in strings.items():
        steps = path.split("/")
        target = ds
        for tag, item in zip(steps[0::2], steps[1::2], strict=False):
            target = target[int(tag, 16)].value[int(item)]
        _restore(target[int(steps[-1], 16)], parts)


# --- document ----------------------------------------------------------------------------------


def split_shared(items: Sequence[dict]) -> tuple[dict, list[dict]]:
    """Elements present in every item with an equal value → shared; the rest per item."""
    if not items:
        return {}, []
    shared = {
        tag: value
        for tag, value in items[0].items()
        if all(tag in other and other[tag] == value for other in items[1:])
    }
    rest = [{tag: v for tag, v in item.items() if tag not in shared} for item in items]
    return shared, rest


def _split_with_strings(
    items: Sequence[dict], strings: Sequence[Strings]
) -> tuple[dict, Strings, list[dict], list[Strings]]:
    """:func:`split_shared`, where an element's DS/IS strings count as part of its value."""
    keyed = [
        {tag: (value, {p: s for p, s in st.items() if p[:8] == tag}) for tag, value in item.items()}
        for item, st in zip(items, strings, strict=True)
    ]
    shared, rest = split_shared(keyed)
    return (
        {tag: value for tag, (value, _) in shared.items()},
        {p: s for _, st in shared.values() for p, s in st.items()},
        [{tag: value for tag, (value, _) in r.items()} for r in rest],
        [{p: s for _, st in r.values() for p, s in st.items()} for r in rest],
    )


def _pixel_data_trailing(ds: pydicom.Dataset) -> str | None:
    """Bytes stored after the last pixel (beyond the even-length pad), base64; else ``None``.

    Not applicable to compressed (encapsulated) pixel data, which is written back natively.
    """
    if ds.file_meta.TransferSyntaxUID.is_compressed:
        return None
    n_bits = ds.Rows * ds.Columns * ds.SamplesPerPixel * ds.BitsAllocated
    expected = (n_bits * int(ds.get("NumberOfFrames") or 1) + 7) // 8
    extra = ds.PixelData[expected:]
    if not extra or (expected % 2 and extra == b"\0"):
        return None
    return base64.b64encode(extra).decode("ascii")


def _native_pixel_data_vr(ds: pydicom.Dataset) -> str:
    """VR of the PixelData to write: the source's, or OB/OW for compressed (encapsulated) data."""
    if ds.file_meta.TransferSyntaxUID.is_compressed:
        return "OW" if ds.BitsAllocated > 8 else "OB"
    return ds["PixelData"].VR


def _instance(layout, name, file_meta, elements, strings, ds) -> dict:
    if not isinstance(layout, dict):  # a plain index (classic instance)
        layout = {"index": list(layout)}
    entry = {
        **layout,
        "file_name": name,
        "file_meta": file_meta,
        "elements": elements,
        "original_strings": strings,
    }
    trailing = _pixel_data_trailing(ds)
    if trailing is not None:
        entry["pixel_data_trailing"] = trailing
    return entry


def build(
    datasets: Sequence[pydicom.Dataset],
    file_names: Sequence[str],
    layouts: Sequence[dict | Sequence[int]],
    dtype: np.dtype,
    shape_dicom: Sequence[int],
    ornt: np.ndarray,
    strings: Sequence[Strings],
) -> dict:
    """Build the tether document: one entry per file (``datasets``, ``strings``, ``layouts``).

    A layout is ``{"index": [slice(, volume)]}`` for a classic instance or
    ``{"frames": [[slice(, volume)], ...]}`` (one per frame, frame order) for a multi-frame
    instance; a plain index is shorthand for the first.
    """
    first = datasets[0]
    meta_shared, meta_rest = split_shared([_to_json(ds.file_meta) for ds in datasets])
    shared, shared_strings, rest, rest_strings = _split_with_strings(
        [_to_json(ds) for ds in datasets], strings
    )
    return {
        "format_version": FORMAT_VERSION,
        "tool": {"name": "dcmtether", "version": __version__},
        "source": {
            "series_instance_uid": str(first.SeriesInstanceUID),
            "sop_class_uid": str(first.SOPClassUID),
            "transfer_syntax_uid": str(first.file_meta.TransferSyntaxUID),
            "n_instances": len(datasets),
        },
        "file_meta": meta_shared,
        "shared": shared,
        "original_strings": shared_strings,
        "instances": [
            _instance(*entry)
            for entry in zip(
                layouts, file_names, meta_rest, rest, rest_strings, datasets, strict=True
            )
        ],
        "pixel": {
            "dtype": np.dtype(dtype).name,
            "shape_dicom": [int(n) for n in shape_dicom],
            "pixel_data_vr": _native_pixel_data_vr(first),
            "orientation": {
                "from": DICOM_ORDER,
                "to": "closest_RAS",
                "ornt_transform": np.asarray(ornt).astype(int).tolist(),
            },
        },
    }


_COMBINED_SOURCE_KEYS = ("sop_class_uid", "transfer_syntax_uid")


def combine(documents: Sequence[dict], prefixes: Sequence[str]) -> dict:
    """One document for several series on one grid, each series' volumes after the previous
    one's (e.g. one series per b-value): ``to-dcm`` then writes all of them back.

    Every instance keeps its own header (SeriesInstanceUID included); only the volume index
    changes. ``prefixes`` are the series' folders relative to a common one, prepended to the
    file names. :class:`TetherError` if the pixel layouts differ.
    """
    first = documents[0]
    for doc in documents[1:]:
        if (
            doc["pixel"]["dtype"] != first["pixel"]["dtype"]
            or doc["pixel"]["pixel_data_vr"] != first["pixel"]["pixel_data_vr"]
            or doc["pixel"]["orientation"] != first["pixel"]["orientation"]
            or doc["pixel"]["shape_dicom"][:3] != first["pixel"]["shape_dicom"][:3]
        ):
            raise TetherError("series differ in pixel layout")
        if any(doc["source"][k] != first["source"][k] for k in _COMBINED_SOURCE_KEYS):
            raise TetherError("series differ in SOP class or transfer syntax")

    instances, metas, elements, strings = [], [], [], []
    offset = 0
    for doc, prefix in zip(documents, prefixes, strict=True):
        shape = doc["pixel"]["shape_dicom"]

        def remap(index: list[int], offset: int = offset) -> list[int]:
            return [index[0], offset + (index[1] if len(index) > 1 else 0)]

        for inst in doc["instances"]:
            layout = (
                {"frames": [remap(i) for i in inst["frames"]]}
                if "frames" in inst
                else {"index": remap(inst["index"])}
            )
            name = f"{prefix}/{inst['file_name']}" if prefix else inst["file_name"]
            extra = {k: v for k, v in inst.items() if k == "pixel_data_trailing"}
            instances.append({**layout, "file_name": name, **extra})
            metas.append({**doc["file_meta"], **inst["file_meta"]})
            elements.append({**doc["shared"], **inst["elements"]})
            strings.append({**doc["original_strings"], **inst["original_strings"]})
        offset += shape[3] if len(shape) > 3 else 1

    meta_shared, meta_rest = split_shared(metas)
    shared, shared_strings, rest, rest_strings = _split_with_strings(elements, strings)
    for entry, meta, elems, st in zip(instances, meta_rest, rest, rest_strings, strict=True):
        trailing = entry.pop("pixel_data_trailing", None)
        entry.update(file_meta=meta, elements=elems, original_strings=st)
        if trailing is not None:
            entry["pixel_data_trailing"] = trailing
    return {
        "format_version": FORMAT_VERSION,
        "tool": {"name": "dcmtether", "version": __version__},
        "source": {**first["source"], "n_instances": len(instances), "n_series": len(documents)},
        "file_meta": meta_shared,
        "shared": shared,
        "original_strings": shared_strings,
        "instances": instances,
        "pixel": {**first["pixel"], "shape_dicom": [*first["pixel"]["shape_dicom"][:3], offset]},
    }


def write(document: dict, path: Path) -> None:
    try:
        text = json.dumps(document, indent=1, allow_nan=False)
    except ValueError:
        raise TetherError("header contains NaN or infinite values (not storable as JSON)") from None
    path.write_text(text + "\n", encoding="utf-8")


def _is_index(value) -> bool:
    return (
        isinstance(value, list)
        and 1 <= len(value) <= 2
        and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in value)
    )


def _is_document(document: dict) -> bool:
    """Whether ``document`` has the parts every reader relies on (not: valid DICOM JSON)."""
    try:
        source, pixel, instances = document["source"], document["pixel"], document["instances"]
        shape = pixel["shape_dicom"]
        ornt = pixel["orientation"]["ornt_transform"]
        return (
            all(isinstance(document[key], dict) for key in ("file_meta", "shared"))
            and isinstance(document["original_strings"], dict)
            and all(
                isinstance(source[key], str)
                for key in ("series_instance_uid", "sop_class_uid", "transfer_syntax_uid")
            )
            and all(isinstance(pixel[key], str) for key in ("dtype", "pixel_data_vr"))
            and isinstance(shape, list)
            and len(shape) in (3, 4)
            and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape)
            and np.asarray(ornt, dtype=float).shape == (3, 2)
            and isinstance(instances, list)
            and len(instances) > 0
            and all(
                isinstance(i["file_name"], str)
                and all(
                    isinstance(i[key], dict)
                    for key in ("file_meta", "elements", "original_strings")
                )
                and (
                    isinstance(i["frames"], list)
                    and len(i["frames"]) > 0
                    and all(_is_index(index) for index in i["frames"])
                    if "frames" in i
                    else _is_index(i["index"])
                )
                for i in instances
            )
        )
    except (KeyError, TypeError, ValueError):
        return False


def load(path: Path) -> dict:
    """Read a tether document; :class:`TetherError` if it is unreadable, foreign or too old."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise TetherError("tether.json is not readable") from None
    if not isinstance(document, dict) or "format_version" not in document:
        raise TetherError("not a tether document")
    version = document["format_version"]
    if version not in READABLE_VERSIONS:
        raise TetherError(
            f"tether format version {version} is not supported (expected {FORMAT_VERSION}); "
            "re-run to-nii"
        )
    if not _is_document(document):
        raise TetherError("not a tether document")
    return document


def rebuild_datasets(document: dict) -> list[Dataset]:
    """Per-instance datasets (with file meta, without pixel data), in ``instances`` order."""
    datasets = []
    with quiet_pydicom():
        for instance in document["instances"]:
            try:
                ds = Dataset.from_json({**document["shared"], **instance["elements"]})
                ds.file_meta = FileMetaDataset(
                    Dataset.from_json({**document["file_meta"], **instance["file_meta"]})
                )
                _apply_strings(ds, {**document["original_strings"], **instance["original_strings"]})
            except TetherError:
                raise
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                # Damaged by hand or by a transfer; the values must not reach the message.
                raise TetherError("tether.json does not hold valid DICOM JSON") from None
            datasets.append(ds)
    return datasets
