"""Shared machinery for derived DICOM objects (SEG, Parametric Map, derived MR).

A derivative is a 3D NIfTI on the grid of a converted source NIfTI (for a 4D source: its first
three axes). The source images are rebuilt in memory from its tether.json (no original files
needed), every derived frame references the source images at its slice position (for a 4D
source: those of every volume), UIDs are deterministic and content-hashed, and every object is
labelled for research use. Error messages never contain element values or file names.
"""

import copy
import hashlib
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import highdicom as hd
import nibabel as nib
import numpy as np
import pydicom
from pydicom.sequence import Sequence as DicomSequence
from pydicom.sr.coding import Code

from dcmtether.convert import reverse
from dcmtether.core import uids
from dcmtether.core._quiet import quiet_pydicom
from dcmtether.core.errors import DcmtetherError
from dcmtether.dicom import orientation, tether
from dcmtether.dicom.scanning import ORIENTATION_TOL, POSITION_TOL_MM

#: Marks every derived object (appended to SeriesDescription, in the content description).
RESEARCH_LABEL = "RESEARCH USE ONLY"
CONTENT_DESCRIPTION = f"{RESEARCH_LABEL} - not for clinical use"
EQUIPMENT = {
    "manufacturer": "dcmtether",
    "manufacturer_model_name": "dcmtether",
    "device_serial_number": "none",
}
_LO_MAX = 64


class DerivedError(DcmtetherError, ValueError):
    """Expected failure with a safe (value-free) message."""


def template_code(entry: dict, key: str, where: str, required: bool = True) -> Code | None:
    """A dcmqi-template code ``{CodeValue, CodingSchemeDesignator, CodeMeaning}``."""
    value = entry.get(key)
    if value is None:
        if required:
            raise DerivedError(f"{where}: {key} is missing")
        return None
    try:
        return Code(
            str(value["CodeValue"]),
            str(value["CodingSchemeDesignator"]),
            str(value["CodeMeaning"]),
        )
    except (KeyError, TypeError):
        raise DerivedError(
            f"{where}: {key} needs CodeValue, CodingSchemeDesignator and CodeMeaning"
        ) from None


def template_instance_number(data: dict) -> int:
    """``InstanceNumber`` of a dcmqi template (default 1)."""
    value = data.get("InstanceNumber") or 1
    try:
        if isinstance(value, bool) or not isinstance(value, int | str):
            raise ValueError
        return int(value)
    except ValueError:
        raise DerivedError("metadata: InstanceNumber is not an integer") from None


def series_description(description: str) -> str:
    """``<description> RESEARCH USE ONLY``, within the LO length limit."""
    return f"{description[: _LO_MAX - len(RESEARCH_LABEL) - 1]} {RESEARCH_LABEL}"


#: A source image or frame: (SOPInstanceUID, 1-based frame number of a multi-frame instance,
#: ``None`` for a single-frame image), as derived frames reference it.
Ref = tuple[str, int | None]


@dataclass
class Source:
    document: dict
    #: highdicom's ``source_images``: the first volume, one image per derived frame, or the one
    #: multi-frame instance that holds it; one shared geometry (see :func:`_shared_geometry`).
    images: list[pydicom.Dataset]
    #: Per derived frame (in ``images`` / frame order): the slice index it shows.
    slices: list[int]
    nifti: nib.Nifti1Image
    #: The rebuilt source images as they are (same order as ``images``, own geometry).
    originals: list[pydicom.Dataset]
    #: Classic 4D sources: per derived frame, the other volumes' images at its slice (as
    #: rebuilt, volume order); empty lists for 3D, nothing for multi-frame sources.
    others: list[list[pydicom.Dataset]] = field(default_factory=list)
    #: highdicom's ``further_source_images``: the other volumes (classic images or multi-frame
    #: instances), on the geometry of the first volume (see :func:`_shared_geometry`).
    further: list[pydicom.Dataset] = field(default_factory=list)
    #: Plane positions of the derived frames where highdicom cannot copy them from ``images``
    #: (a multi-frame instance that holds more than the first volume), else ``None``.
    plane_positions: list[hd.PlanePositionSequence] | None = None
    #: Every source image/frame -> the slice it shows.
    references: dict[Ref, int] = field(default_factory=dict)
    #: Multi-frame sources: per derived frame, every volume's (instance as rebuilt, 0-based
    #: frame) at its slice, volume order; empty for classic sources.
    volume_frames: list[list[tuple[pydicom.Dataset, int]]] = field(default_factory=list)

    @property
    def series_instance_uid(self) -> str:
        return self.document["source"]["series_instance_uid"]

    @property
    def n_sources(self) -> int:
        """Source instances (files) the derived object references."""
        return len(self.images) + len(self.further)

    def frames(self, volume_ras: np.ndarray) -> np.ndarray:
        """A NIfTI-space volume on the source grid as derived frames (frames, rows, columns)."""
        ornt = np.asarray(self.document["pixel"]["orientation"]["ornt_transform"])
        dicom_order = orientation.from_closest_ras(volume_ras, ornt)  # (rows, columns, slices)
        return np.stack([dicom_order[:, :, k] for k in self.slices])


@dataclass
class _Layout:
    """Which rebuilt source instances play which part (see :func:`_layout`)."""

    primary: list  # classic: first volume, one per derived frame; multi-frame: [its instance]
    slices: list[int]
    others: list[list]  # classic only: per derived frame, the other volumes at its slice
    further: list  # every other instance
    #: Multi-frame: 0-based frames of ``primary[0]`` that are derived frames, if it holds more.
    frames: list[int] | None
    references: dict[Ref, int]
    #: Multi-frame only: per derived frame, every volume's (instance, 0-based frame).
    volume_frames: list[list[tuple[pydicom.Dataset, int]]] = field(default_factory=list)
    #: Multi-frame only: a volume lies in several instances (highdicom cannot reference it).
    split: bool = False


def _volume(index: list[int]) -> int:
    return index[1] if len(index) > 1 else 0


def _layout(document: dict, datasets: list, *, split_ok: bool = False) -> _Layout:
    """The first volume defines the derived frames; every volume is referenced.

    ``reverse.rebuild`` has checked that the indices fill the volume exactly once.
    ``split_ok``: multi-frame volumes may lie in several instances (the caller does not pass
    the source to highdicom).
    """
    instances = document["instances"]
    multi_frame = ["frames" in i for i in instances]
    if any(multi_frame) and not all(multi_frame):
        raise DerivedError("source mixes multi-frame and single-frame instances")
    if not any(multi_frame):
        by_slice: dict[int, dict[int, pydicom.Dataset]] = defaultdict(dict)
        for ds, instance in zip(datasets, instances, strict=True):
            by_slice[instance["index"][0]][_volume(instance["index"])] = ds
        slices = sorted(by_slice)
        others = [[by_slice[s][v] for v in sorted(by_slice[s]) if v] for s in slices]
        return _Layout(
            primary=[by_slice[s][0] for s in slices],
            slices=slices,
            others=others,
            further=[ds for group in others for ds in group],
            frames=None,
            references={
                (str(ds.SOPInstanceUID), None): instance["index"][0]
                for ds, instance in zip(datasets, instances, strict=True)
            },
        )

    # Multi-frame: highdicom takes one multi-frame instance as source_images, so the first
    # volume must lie in one file; the other files are further sources, which highdicom only
    # references where a file covers every slice position: each volume must lie in one file.
    files_of: dict[int, set[int]] = defaultdict(set)
    at: dict[int, dict[int, tuple[pydicom.Dataset, int]]] = defaultdict(dict)
    for n, instance in enumerate(instances):
        for f, index in enumerate(instance["frames"]):
            files_of[_volume(index)].add(n)
            at[index[0]][_volume(index)] = (datasets[n], f)
    references = {
        (str(ds.SOPInstanceUID), f + 1): index[0]
        for ds, instance in zip(datasets, instances, strict=True)
        for f, index in enumerate(instance["frames"])
    }
    split = any(len(files) > 1 for files in files_of.values())
    if split and not split_ok:
        raise DerivedError(
            "source volumes split over several multi-frame instances are not supported"
        )
    if split:  # the first volume's frames in instance, then frame order
        slices = [
            index[0]
            for instance in instances
            for index in instance["frames"]
            if _volume(index) == 0
        ]
        return _Layout(
            primary=[ds for n, ds in enumerate(datasets) if n in files_of[0]],
            slices=slices,
            others=[],
            further=[ds for n, ds in enumerate(datasets) if n not in files_of[0]],
            frames=None,
            references=references,
            volume_frames=[[at[s][v] for v in sorted(at[s])] for s in slices],
            split=True,
        )
    [first] = files_of[0]
    frames = instances[first]["frames"]
    derived = [f for f, index in enumerate(frames) if _volume(index) == 0]
    slices = [frames[f][0] for f in derived]
    return _Layout(
        primary=[datasets[first]],
        slices=slices,
        others=[],
        further=[ds for n, ds in enumerate(datasets) if n != first],
        frames=derived if len(derived) < len(frames) else None,
        references=references,
        volume_frames=[[at[s][v] for v in sorted(at[s])] for s in slices],
    )


#: Frame geometry that highdicom wants in the shared functional groups.
_SHARED_GROUPS = (
    ("PlaneOrientationSequence", "ImageOrientationPatient"),
    ("PixelMeasuresSequence", "PixelSpacing"),
)


def _floats(values) -> np.ndarray:
    return np.asarray([float(v) for v in values])


def _share_frame_geometry(ds: pydicom.Dataset, groups: dict[str, DicomSequence] | None) -> None:
    """Move orientation and pixel measures of a multi-frame copy into its shared groups.

    ``groups``: the primary's shared groups to write (checked within ORIENTATION_TOL);
    ``None`` for the primary itself (its frames are checked against each other).
    """
    shared = ds.SharedFunctionalGroupsSequence[0]
    per_frame = ds.PerFrameFunctionalGroupsSequence
    for keyword, attribute in _SHARED_GROUPS:
        if groups is None and (keyword in shared or keyword not in per_frame[0]):
            continue
        values = np.asarray(
            [
                _floats((item if keyword in item else shared)[keyword][0][attribute])
                for item in per_frame
            ]
        )
        reference = values[0] if groups is None else _floats(groups[keyword][0][attribute])
        if not np.allclose(values, reference, rtol=0, atol=ORIENTATION_TOL):
            raise DerivedError(f"source frames differ in {attribute}")
        group = per_frame[0][keyword] if groups is None else copy.deepcopy(groups[keyword])
        setattr(shared, keyword, group)
        for item in per_frame:
            if keyword in item:
                del item[keyword]


def _position_per_frame(ds: pydicom.Dataset) -> None:
    """Move a shared plane position (one slice position) of a multi-frame copy to its frames."""
    shared = ds.SharedFunctionalGroupsSequence[0]
    if "PlanePositionSequence" not in shared:
        return
    for item in ds.PerFrameFunctionalGroupsSequence:
        if "PlanePositionSequence" not in item:
            item.PlanePositionSequence = copy.deepcopy(shared.PlanePositionSequence)
    del shared.PlanePositionSequence


def _align_multi_frame(
    primary: pydicom.Dataset, further: list[pydicom.Dataset], layout: _Layout
) -> list[hd.PlanePositionSequence] | None:
    """Shared geometry in every multi-frame copy; plane positions if highdicom needs them.

    For 4D sources every frame gets the position of the first volume's frame at its slice.
    """
    for ds in (primary, *further):
        _position_per_frame(ds)
    _share_frame_geometry(primary, None)
    if layout.frames is None and not further:  # 3D: one file, every frame a derived frame
        return None
    shared = primary.SharedFunctionalGroupsSequence[0]
    for keyword, attribute in _SHARED_GROUPS:
        if keyword not in shared:
            raise DerivedError(f"source frames have no {attribute}")
    groups = {keyword: shared[keyword].value for keyword, _ in _SHARED_GROUPS}
    per_frame = primary.PerFrameFunctionalGroupsSequence
    derived = layout.frames if layout.frames is not None else range(len(per_frame))
    position = {
        s: per_frame[f].PlanePositionSequence[0].ImagePositionPatient
        for s, f in zip(layout.slices, derived, strict=True)
    }
    for ds in (primary, *further):
        if ds is not primary:
            _share_frame_geometry(ds, groups)
        uid = str(ds.SOPInstanceUID)
        for f, item in enumerate(ds.PerFrameFunctionalGroupsSequence, start=1):
            item.PlanePositionSequence[0].ImagePositionPatient = position[
                layout.references[(uid, f)]
            ]
    if layout.frames is None:  # the first volume is the whole primary file: copied as is
        return None
    return [
        hd.PlanePositionSequence(hd.CoordinateSystemNames.PATIENT, _floats(position[s]).tolist())
        for s in layout.slices
    ]


def _align_classic(images: list[pydicom.Dataset], others: list[list]) -> list[pydicom.Dataset]:
    """Copies of the other volumes' images on the geometry of the first volume's image."""
    further = []
    for image, group in zip(images, others, strict=True):
        for original in group:
            ds = copy.deepcopy(original)
            for keyword in ("ImageOrientationPatient", "PixelSpacing"):
                reference = images[0][keyword].value
                if not np.allclose(
                    _floats(ds[keyword].value), _floats(reference), rtol=0, atol=ORIENTATION_TOL
                ):
                    raise DerivedError(f"source images differ in {keyword}")
                setattr(ds, keyword, reference)
            ds.ImagePositionPatient = image.ImagePositionPatient
            further.append(ds)
    return further


def _shared_geometry(
    layout: _Layout,
) -> tuple[list, list, list[hd.PlanePositionSequence] | None]:
    """(images, further, plane positions): source copies on one geometry, as highdicom needs.

    highdicom compares orientations exactly and wants multi-frame geometry in the shared
    functional groups. Scanners write rounding noise (GE) or per-frame groups (Philips); the
    scan accepted differences up to ORIENTATION_TOL, so the first image's values are used.
    For 4D sources, highdicom references a further image or frame only at exactly the closest
    position, and leaves out a whole series or file without notice if one slice position does
    not match; so the other volumes also get the first volume's orientation, pixel spacing and
    slice positions (the scan accepted differences up to ORIENTATION_TOL / POSITION_TOL_MM).
    Only the in-memory copies passed to highdicom change, never files or tether.json.
    """
    images = [copy.deepcopy(ds) for ds in layout.primary]
    if any(ds.StudyInstanceUID != images[0].StudyInstanceUID for ds in layout.further):
        raise DerivedError("source images belong to different studies")
    if "PerFrameFunctionalGroupsSequence" in images[0]:
        further = [copy.deepcopy(ds) for ds in layout.further]
        return images, further, _align_multi_frame(images[0], further, layout)

    orientations = np.asarray([_floats(ds.ImageOrientationPatient) for ds in images])
    if not np.allclose(orientations, orientations[0], rtol=0, atol=ORIENTATION_TOL):
        raise DerivedError("source images differ in ImageOrientationPatient")
    for ds in images[1:]:
        ds.ImageOrientationPatient = images[0].ImageOrientationPatient
    return images, _align_classic(images, layout.others), None


def load_source(source_nifti: Path, *, flatten_frames: bool = False) -> Source:
    """Rebuild the source images of a converted NIfTI (checked against its tether.json).

    ``flatten_frames``: the caller builds classic images from multi-frame sources itself
    (``volume_frames``) and does not pass them to highdicom, so volumes may lie in several
    instances and no aligned multi-frame copies are made. Classic sources are unaffected.
    """
    try:
        document, datasets = reverse.rebuild(source_nifti)
    except (reverse.ReverseError, tether.TetherError) as exc:
        raise DerivedError(f"source: {exc}") from None
    layout = _layout(document, datasets, split_ok=flatten_frames)
    if flatten_frames and layout.volume_frames:
        if any(ds.StudyInstanceUID != datasets[0].StudyInstanceUID for ds in datasets):
            raise DerivedError("source images belong to different studies")
        images, further, plane_positions = list(layout.primary), list(layout.further), None
    else:
        with quiet_pydicom():
            images, further, plane_positions = _shared_geometry(layout)
    return Source(
        document,
        images,
        layout.slices,
        nib.load(source_nifti),
        layout.primary,
        others=layout.others,
        further=further,
        plane_positions=plane_positions,
        references=layout.references,
        volume_frames=layout.volume_frames,
    )


def load_on_grid(path: Path, source: Source, what: str) -> nib.Nifti1Image:
    """A NIfTI that must lie on the source grid (same 3D shape and affine)."""
    img = nib.load(path)
    if img.shape != source.nifti.shape[:3]:
        raise DerivedError(f"{what} shape does not match the source NIfTI (3D, same grid)")
    if not np.allclose(img.affine, source.nifti.affine, rtol=0, atol=POSITION_TOL_MM):
        raise DerivedError(f"{what} affine does not match the source NIfTI (same grid needed)")
    return img


def _frame_references(item: pydicom.Dataset) -> set[Ref]:
    return {
        (
            str(ref.ReferencedSOPInstanceUID),
            int(ref.ReferencedFrameNumber) if "ReferencedFrameNumber" in ref else None,
        )
        for derivation in item.get("DerivationImageSequence") or []
        for ref in derivation.get("SourceImageSequence") or []
    }


def check_references(derived: pydicom.Dataset, source: Source) -> None:
    """Every frame of a SEG / Parametric Map references exactly the source images or frames at
    its slice position: those of every volume, and no others.

    highdicom finds the references itself and leaves out what it cannot match without notice.
    """
    at_slice: dict[int, set[Ref]] = defaultdict(set)
    for ref, k in source.references.items():
        at_slice[k].add(ref)
    for item in derived.PerFrameFunctionalGroupsSequence:
        refs = _frame_references(item)
        slices = {source.references.get(ref) for ref in refs}
        if len(slices) != 1 or None in slices or refs != at_slice[slices.pop()]:
            raise DerivedError("derived frames do not reference every source volume")


def content_digest(source: Source, derivation: str, parts: Iterable[str], array: np.ndarray) -> str:
    """SHA-256 (hex) of the source series, the derivation, ``parts`` and the derived pixels.

    For 4D sources also of every source image/frame referenced: the source series UID alone
    does not tell a merged source from its first series.
    """
    content = hashlib.sha256()
    for part in (source.series_instance_uid, derivation, str(array.shape), str(array.dtype)):
        content.update(part.encode("utf-8") + b"\0")
    for part in parts:
        content.update(part.encode("utf-8") + b"\0")
    if len(source.document["pixel"]["shape_dicom"]) == 4:
        for uid, frame in sorted(source.references, key=lambda ref: (ref[0], ref[1] or 0)):
            content.update(f"{uid}/{frame or 0}".encode() + b"\0")
    content.update(np.ascontiguousarray(array).tobytes())
    return content.hexdigest()


def uids_for(
    source: Source,
    derivation: str,
    parts: Iterable[str],
    array: np.ndarray,
    root: str | None = None,
) -> tuple[str, str]:
    """(series UID, SOP instance UID): the same inputs give the same UIDs, other content new.

    ``root`` is the prefix from ``uids.uid_prefix`` (``None``: synthetic ``2.25.``).
    """
    digest = content_digest(source, derivation, parts, array)
    return (
        uids.derived_uid(source.series_instance_uid, derivation, digest, "series", root),
        uids.derived_uid(source.series_instance_uid, derivation, digest, "instance", root),
    )


def check_output(output: Path) -> None:
    if output.exists():
        raise DerivedError("output file already exists (existing files are never overwritten)")


def write(dataset: pydicom.Dataset, output: Path) -> None:
    """Write via a ``.partial`` file; nothing is left behind on failure."""
    check_output(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(output.name + ".partial")
    try:
        with quiet_pydicom():
            dataset.save_as(partial)
        partial.rename(output)
    finally:
        partial.unlink(missing_ok=True)
