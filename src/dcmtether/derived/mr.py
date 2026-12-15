"""Derived MR images (DERIVED\\SECONDARY) as a fallback for PACS without SEG/PM support.

One classic MR image per source slice, built from that source image's header as a template:
new deterministic UIDs, ``ImageType DERIVED\\SECONDARY``, a SourceImageSequence reference, tool
equipment and research labeling; private tags, overlays, icons and values that described the
source pixels are removed. For a 4D source the template is the first volume's image at that
slice; every volume's image there is referenced, and values that differ between them (echo
time, b-value, time point, ...) describe one volume only, so they are written empty (except
ScanningSequence, SequenceVariant and FrameOfReferenceUID, which need a value: the first
volume's).

Enhanced (multi-frame) sources have no per-slice header: the template is the multi-frame
instance's frame at that slice (first volume) flattened into classic attributes. Top-level
modules (patient, study, series, equipment, frame of reference, ...) are kept; the frame's
functional groups give ImagePositionPatient, ImageOrientationPatient, PixelSpacing,
SliceThickness, SpacingBetweenSlices and, where present, EchoTime, RepetitionTime, FlipAngle,
InversionTime and EchoTrainLength; ScanningSequence and SequenceVariant are derived from the
MR Pulse Sequence elements; multi-frame and enhanced-only elements are left out. Each image
references every volume's frame at its slice (ReferencedFrameNumber), whether the volumes lie
in one instance, one instance each or several. The frames' geometry is checked against the
source NIfTI's affine.

Pixel values:

- label map (dcmqi SEG template): label values as pixels, exact;
- map (dcmqi parametric map template): integer maps exact up to the rounding of
  RescaleSlope/Intercept to DS precision (reported if not zero); float maps
  quantized to 16 bits (MR images hold integers) with the maximum error computed and reported.
  The Parametric Map (``to-pmap``) remains the lossless representation.

Error messages never contain element values or file names.
"""

import copy
import json
from dataclasses import dataclass
from pathlib import Path

import nibabel as nib
import numpy as np
from nibabel import orientations
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.tag import BaseTag, Tag
from pydicom.uid import ExplicitVRLittleEndian, MRImageStorage
from pydicom.valuerep import DS

from dcmtether import __version__
from dcmtether.core import uids
from dcmtether.core._quiet import quiet_pydicom
from dcmtether.derived import pmap, seg
from dcmtether.derived.base import (
    CONTENT_DESCRIPTION,
    DerivedError,
    Source,
    check_output,
    content_digest,
    load_on_grid,
    load_source,
    series_description,
)
from dcmtether.dicom import frames, orientation
from dcmtether.dicom.scanning import ORIENTATION_TOL, POSITION_TOL_MM

#: Failures of derived MR creation (all derived-object failures share one type).
DerivedMRError = DerivedError

_UINT16_MAX = 65535
#: Removed from the template: they describe the source pixels or the acquiring device.
_REMOVED_KEYWORDS = (
    "IconImageSequence",
    "SmallestImagePixelValue",
    "LargestImagePixelValue",
    "PixelPaddingValue",
    "PixelPaddingRangeLimit",
    "WindowCenter",
    "WindowWidth",
    "WindowCenterWidthExplanation",
    "VOILUTFunction",
    "VOILUTSequence",
    "ModalityLUTSequence",
    "RescaleSlope",
    "RescaleIntercept",
    "RescaleType",
    "LossyImageCompression",
    "LossyImageCompressionRatio",
    "LossyImageCompressionMethod",
    "DeviceSerialNumber",
    "StationName",
    "ReferencedImageSequence",
    "DerivationCodeSequence",
    "SourceImageSequence",
    "InstanceCreationDate",
    "InstanceCreationTime",
)
_OUTPUT_PATTERN = "MR_{:04d}.dcm"
#: Type 1 in the MR Image IOD, so they cannot be empty: the first volume's value is kept even
#: if the other volumes differ.
_KEPT_REQUIRED = frozenset(
    Tag(keyword) for keyword in ("ScanningSequence", "SequenceVariant", "FrameOfReferenceUID")
)
#: Kept from the first volume's image although other volumes may differ within the scan's
#: tolerances: the derived image lies on the first volume's grid.
_KEPT_GEOMETRY = frozenset(
    Tag(keyword)
    for keyword in (
        "ImagePositionPatient",
        "ImageOrientationPatient",
        "PixelSpacing",
        "SliceLocation",
        "SliceThickness",
        "SpacingBetweenSlices",
        "PixelData",
    )
)


def load_metadata(path: Path) -> seg.SegMetadata | pmap.PmapMetadata:
    """A dcmqi SEG template (-> label map) or parametric map template (-> map)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DerivedMRError(f"metadata is not readable JSON ({type(exc).__name__})") from None
    return parse_metadata(data)


def parse_metadata(data: dict) -> seg.SegMetadata | pmap.PmapMetadata:
    """Check a loaded dcmqi SEG or parametric map template."""
    is_seg = isinstance(data, dict) and "segmentAttributes" in data
    is_pmap = isinstance(data, dict) and "QuantityValueCode" in data
    if is_seg == is_pmap:
        raise DerivedMRError(
            "metadata must be a dcmqi SEG template (segmentAttributes) or a dcmqi parametric "
            "map template (QuantityValueCode), not both"
        )
    return seg.parse_metadata(data) if is_seg else pmap.parse_metadata(data)


@dataclass(frozen=True)
class DerivedMRResult:
    paths: list[Path]
    kind: str  # "map" or "labels"
    #: Largest |written real value - NIfTI value| (0 if exact).
    max_error: float
    #: The error comes from writing the rescale values as DS only (integer map: the stored
    #: values are exact), not from quantizing a float map to 16 bits.
    rounded: bool = False
    #: ``uid_source`` was asked for, but the source UID stem was not usable: synthetic UIDs.
    uid_fallback: bool = False


def _label_pixels(path: Path, source, metadata: seg.SegMetadata):
    labels = seg._label_values(path, source, metadata)
    if labels.max() > _UINT16_MAX:
        raise DerivedMRError("label values above 65535 do not fit in MR pixel data")
    return labels.astype(np.uint16), 1.0, 0.0, None


def _ds(value: float) -> DS:
    return DS(value, auto_format=True)


def _as_written(value: float) -> float:
    """The number a reader gets: DS holds 16 characters (float(DS) still gives the original)."""
    return float(str(_ds(value)))


def _map_pixels(path: Path, source):
    """(uint16 stored values, slope, intercept, real values) in NIfTI space."""
    img = load_on_grid(path, source, "map")
    raw = np.asarray(img.dataobj.get_unscaled())
    if raw.dtype.kind in "iu":
        stored, slope, intercept = pmap._stored_values(img)
        real = stored.astype(np.float64) * slope + intercept
        return stored.astype(np.uint16), slope, intercept, real
    real = np.asanyarray(img.dataobj).astype(np.float64)
    if not np.all(np.isfinite(real)):
        raise DerivedMRError("map has NaN or infinite values (replace them, e.g. with 0)")
    low, high = float(real.min()), float(real.max())
    slope = (high - low) / _UINT16_MAX if high > low else 1.0
    slope, intercept = _as_written(slope), _as_written(low)
    stored = np.clip(np.rint((real - intercept) / slope), 0, _UINT16_MAX).astype(np.uint16)
    return stored, slope, intercept, real


def _per_volume_tags(template: Dataset, others: list[Dataset]) -> list[BaseTag]:
    """Public elements of ``template`` that another volume's image at its slice lacks or has
    with another value: they describe one volume, not the map (geometry and required values
    excepted)."""
    return [
        elem.tag
        for elem in template
        if not elem.tag.is_private
        and elem.tag not in _KEPT_GEOMETRY | _KEPT_REQUIRED
        and any(elem.tag not in other or other[elem.tag].value != elem.value for other in others)
    ]


#: Top-level elements of enhanced MR instances that the classic MR Image IOD does not have
#: (multi-frame, dimension and concatenation modules, Enhanced MR Image module and MR Image and
#: Spectroscopy Instance macro specifics, MR Pulse Sequence module), left out when flattening.
_MULTI_FRAME_ONLY = frozenset(
    Tag(keyword)
    for keyword in (
        "SharedFunctionalGroupsSequence",
        "PerFrameFunctionalGroupsSequence",
        "NumberOfFrames",
        "FrameIncrementPointer",
        "RepresentativeFrameNumber",
        "ConcatenationUID",
        "ConcatenationFrameOffsetNumber",
        "InConcatenationNumber",
        "InConcatenationTotalNumber",
        "SOPInstanceUIDOfConcatenationSource",
        "StereoPairsPresent",
        "DimensionOrganizationSequence",
        "DimensionOrganizationType",
        "DimensionIndexSequence",
        "ContentQualification",
        "PixelPresentation",
        "VolumetricProperties",
        "VolumeBasedCalculationTechnique",
        "ComplexImageComponent",
        "AcquisitionContrast",
        "ResonantNucleus",
        "KSpaceFiltering",
        "ApplicableSafetyStandardAgency",
        "ApplicableSafetyStandardDescription",
        "AcquisitionDuration",
        "ReferencedRawDataSequence",
        "ReferencedWaveformSequence",
        "ReferencedImageEvidenceSequence",
        "SourceImageEvidenceSequence",
        "ReferencedPresentationStateSequence",
        "PresentationLUTShape",
        "PulseSequenceName",
        "EchoPulseSequence",
        "MultipleSpinEcho",
        "MultiPlanarExcitation",
        "PhaseContrast",
        "TimeOfFlightContrast",
        "ArterialSpinLabelingContrast",
        "Spoiling",
        "SteadyStatePulseSequence",
        "EchoPlanarPulseSequence",
        "SaturationRecovery",
        "SpectrallySelectedSuppression",
        "OversamplingPhase",
        "GeometryOfKSpaceTraversal",
        "RectilinearPhaseEncodeReordering",
        "SegmentedKSpaceTraversal",
        "CoverageOfKSpace",
        "NumberOfKSpaceTrajectories",
        "InversionRecovery",
        "MagnetizationTransfer",
        "PixelData",
    )
)
#: Classic attributes taken as they are from a frame's functional groups (same tag and VR).
_FRAME_ATTRIBUTES = (
    "ImagePositionPatient",
    "ImageOrientationPatient",
    "PixelSpacing",
    "SliceThickness",
    "SpacingBetweenSlices",
    "RepetitionTime",
    "FlipAngle",
    "EchoTrainLength",
)
#: Type 2 attributes of the classic MR Image module, written empty if the source has none.
_TYPE_2 = ("ScanOptions", "MRAcquisitionType", "EchoTime", "EchoTrainLength")
_SCANNING_SEQUENCE = {"SPIN": ["SE"], "GRADIENT": ["GR"], "BOTH": ["SE", "GR"]}
_STEADY_STATE = {
    "FREE_PRECESSION": "SS",
    "TRANSVERSE": "SS",
    "LINEAR": "SS",
    "TIME_REVERSED": "TRSS",
}


def _text(view: Dataset, keyword: str) -> str | None:
    value = view.get(keyword)
    return str(value).strip().upper() if value not in (None, "") else None


def sequence_codes(view: Dataset) -> tuple[list[str], list[str]] | None:
    """(ScanningSequence, SequenceVariant) of a classic image from the enhanced MR Pulse
    Sequence elements of a frame view; ``None`` without EchoPulseSequence."""
    scanning = _SCANNING_SEQUENCE.get(_text(view, "EchoPulseSequence") or "")
    if scanning is None:
        return None
    scanning = list(scanning)
    if _text(view, "InversionRecovery") == "YES":
        scanning.append("IR")
    if _text(view, "EchoPlanarPulseSequence") == "YES":
        scanning.append("EP")
    variant = []
    if (steady := _STEADY_STATE.get(_text(view, "SteadyStatePulseSequence") or "")) is not None:
        variant.append(steady)
    if _text(view, "Spoiling") not in (None, "NONE"):
        variant.append("SP")
    if _text(view, "SegmentedKSpaceTraversal") not in (None, "SINGLE"):
        variant.append("SK")
    if _text(view, "MagnetizationTransfer") not in (None, "NONE"):
        variant.append("MTC")
    if _text(view, "OversamplingPhase") not in (None, "NONE"):
        variant.append("OSP")
    return scanning, variant or ["NONE"]


def _flat_frame(ds: Dataset, view: Dataset) -> Dataset:
    """One frame of an enhanced instance as a classic image header (no pixel data).

    Elements are shared with ``ds`` (``_image`` copies the template); read-only.
    """
    flat = Dataset()
    for elem in ds:
        if elem.tag not in _MULTI_FRAME_ONLY:
            flat.add(elem)
    for keyword in _FRAME_ATTRIBUTES:
        if keyword in view:
            flat.add(view[keyword])
    if (echo := view.get("EffectiveEchoTime")) is not None:
        flat.EchoTime = _ds(float(echo))
    inversion = view.get("InversionTimes")  # a number if single-valued (several: left out)
    if isinstance(inversion, int | float):
        flat.InversionTime = _ds(float(inversion))
    codes = sequence_codes(view)
    if codes is not None:
        flat.ScanningSequence, flat.SequenceVariant = codes
    for keyword in _TYPE_2:
        if keyword not in flat:
            setattr(flat, keyword, None)
    return flat


def _dicom_affine(source: Source) -> np.ndarray:
    """LPS affine of the source grid in DICOM order (row i, column j, slice k)."""
    pixel = source.document["pixel"]
    ornt = np.asarray(pixel["orientation"]["ornt_transform"])
    shape = tuple(pixel["shape_dicom"][:3])
    ras = source.nifti.affine @ np.linalg.inv(orientations.inv_ornt_aff(ornt, shape))
    return orientation.LPS_TO_RAS @ ras


def _floats(view: Dataset, keyword: str) -> np.ndarray:
    value = view.get(keyword)
    if value is None or value == "":
        raise DerivedError(f"source frames have no {keyword}")
    try:
        return np.asarray([float(v) for v in value], dtype=float)
    except (TypeError, ValueError):
        raise DerivedError(f"source frames have no valid {keyword}") from None


def _check_geometry(source: Source, slices_views: list[list[Dataset]]) -> None:
    """Every frame lies on its slice of the source NIfTI grid (pixels land where they belong).

    Tolerances are twice the scan's: it compares each frame with one reference frame, which
    may itself differ from the first volume's first frame (the NIfTI origin) as much.
    """
    affine = _dicom_affine(source)
    col_step, row_step, slice_step, origin = (affine[:3, n] for n in range(4))
    spacing = np.array([np.linalg.norm(col_step), np.linalg.norm(row_step)])
    iop = np.concatenate([row_step / spacing[1], col_step / spacing[0]])
    slice_spacing = float(np.linalg.norm(slice_step))
    normal = slice_step / slice_spacing
    for k, views in zip(source.slices, slices_views, strict=True):
        for view in views:
            position = _floats(view, "ImagePositionPatient")
            ok = np.allclose(
                _floats(view, "ImageOrientationPatient"), iop, rtol=0, atol=2 * ORIENTATION_TOL
            ) and np.allclose(
                _floats(view, "PixelSpacing"), spacing, rtol=0, atol=2 * ORIENTATION_TOL
            )
            offset = position - (origin + k * slice_step)
            along = float(offset @ normal)
            in_plane = float(np.linalg.norm(offset - along * normal))
            if not ok or in_plane > 2 * POSITION_TOL_MM or abs(along) >= slice_spacing / 2:
                raise DerivedError("source frames do not match the NIfTI geometry")


#: (ReferencedSOPClassUID, ReferencedSOPInstanceUID, ReferencedFrameNumber or None)
_Reference = tuple[str, str, int | None]


def _slice_sources(source: Source) -> list[tuple[Dataset, list[Dataset], list[_Reference], str]]:
    """Per derived image: (template, other volumes' headers, references, UID hash input)."""
    if not source.volume_frames:  # classic
        return [
            (
                template,
                others,
                [(ds.SOPClassUID, ds.SOPInstanceUID, None) for ds in (template, *others)],
                str(template.SOPInstanceUID),
            )
            for template, others in zip(source.originals, source.others, strict=True)
        ]
    views: dict[int, list[Dataset]] = {}
    with quiet_pydicom():
        for group in source.volume_frames:
            for ds, _ in group:
                if id(ds) not in views:
                    views[id(ds)] = frames.frame_views(ds)
    slices_views = [[views[id(ds)][f] for ds, f in group] for group in source.volume_frames]
    _check_geometry(source, slices_views)
    result = []
    for group, group_views in zip(source.volume_frames, slices_views, strict=True):
        flat = [_flat_frame(ds, view) for (ds, _), view in zip(group, group_views, strict=True)]
        references = [(ds.SOPClassUID, ds.SOPInstanceUID, f + 1) for ds, f in group]
        first_ds, first_frame = group[0]
        result.append(
            (flat[0], flat[1:], references, f"{first_ds.SOPInstanceUID}/{first_frame + 1}")
        )
    return result


def _image(
    template: Dataset,
    others: list[Dataset],
    references: list[_Reference],
    pixels: np.ndarray,
    number: int,
    uid: str,
    series_uid: str,
    info: dict,
) -> Dataset:
    ds = copy.deepcopy(template)
    ds.remove_private_tags()
    for elem in list(ds):
        if 0x6000 <= elem.tag.group <= 0x601E and elem.tag.group % 2 == 0:  # overlays
            del ds[elem.tag]
    for keyword in _REMOVED_KEYWORDS:
        if keyword in ds:
            delattr(ds, keyword)
    for tag in _per_volume_tags(template, others):
        if tag in ds:  # written empty (Type 2 elements must stay present)
            ds[tag].value = [] if ds[tag].VR == "SQ" else None
    ds.SOPClassUID = MRImageStorage
    ds.SOPInstanceUID = uid
    ds.SeriesInstanceUID = series_uid
    ds.SeriesNumber = info["series_number"]
    ds.SeriesDescription = info["series_description"]
    ds.InstanceNumber = number
    ds.ImageType = ["DERIVED", "SECONDARY", "OTHER"]
    ds.DerivationDescription = info["derivation"]
    ds.ImageComments = info["comments"]
    ds.BurnedInAnnotation = "NO"
    items = []
    for sop_class, sop_instance, frame in references:  # every volume here, the first one first
        ref = Dataset()
        ref.ReferencedSOPClassUID = sop_class
        ref.ReferencedSOPInstanceUID = sop_instance
        if frame is not None:
            ref.ReferencedFrameNumber = frame
        items.append(ref)
    ds.SourceImageSequence = items
    ds.Manufacturer = "dcmtether"
    ds.ManufacturerModelName = "dcmtether"
    ds.SoftwareVersions = __version__
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.Rows, ds.Columns = pixels.shape
    ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 16, 15, 0
    if info["rescale"] is not None:
        slope, intercept, units = info["rescale"]
        ds.RescaleSlope, ds.RescaleIntercept = _ds(slope), _ds(intercept)
        ds.RescaleType = units[:64]
    center, width = info["window"]
    ds.WindowCenter, ds.WindowWidth = _ds(center), _ds(width)
    ds.PixelData = np.ascontiguousarray(pixels, dtype="<u2").tobytes()
    ds["PixelData"].VR = "OW"
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = MRImageStorage
    meta.MediaStorageSOPInstanceUID = uid
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta = meta
    return ds


def to_derived_mr(
    source_nifti: Path,
    derivative_nifti: Path,
    metadata: seg.SegMetadata | pmap.PmapMetadata,
    output_dir: Path,
    *,
    uid_root: str | None = None,
    uid_source: bool = False,
) -> DerivedMRResult:
    """Write one derived MR image per source slice into ``output_dir`` (new files only).

    ``uid_root`` / ``uid_source`` choose the prefix of the new UIDs (``uids.uid_prefix``); the
    stem always comes from the source *series* UID, so all images share one prefix.
    """
    source = load_source(source_nifti, flatten_frames=True)
    root, uid_fallback = uids.uid_prefix(source.series_instance_uid, uid_root, uid_source)
    slice_sources = _slice_sources(source)
    targets = [output_dir / _OUTPUT_PATTERN.format(n) for n in range(1, len(source.slices) + 1)]
    for target in targets:
        check_output(target)

    is_labels = isinstance(metadata, seg.SegMetadata)
    rounded = False
    if is_labels:
        stored, slope, intercept, real = _label_pixels(derivative_nifti, source, metadata)
        derivation = "dcmtether: label map (pixel value = label value)"
        rescale = None
        max_error = 0.0
    else:
        stored, slope, intercept, real = _map_pixels(derivative_nifti, source)
        quantity, units = metadata.quantity.meaning, metadata.units.meaning
        derivation = f"dcmtether: {quantity} map ({units})"
        rescale = (slope, intercept, metadata.units.value)
        written = stored.astype(np.float64) * _as_written(slope) + _as_written(intercept)
        max_error = float(np.max(np.abs(written - real)))
        rounded = nib.load(derivative_nifti).get_data_dtype().kind in "iu"
    planes = source.frames(stored)
    real_low = float(planes.min()) * slope + intercept
    real_high = float(planes.max()) * slope + intercept
    comments = f"{CONTENT_DESCRIPTION}. {derivation}"
    if max_error > 0:
        cause = "rescale rounded to DS precision" if rounded else "quantized to 16 bits"
        comments += f"; {cause}, max error {max_error:.3g}"
    info = {
        "series_number": metadata.series_number,
        "series_description": series_description(metadata.series_description),
        "derivation": derivation[:1024],
        "comments": comments[:10240],
        "rescale": rescale,
        "window": ((real_low + real_high) / 2, max(real_high - real_low, 1e-12)),
    }
    digest = content_digest(source, "derived-mr", [metadata.canonical], planes)
    series_uid = uids.derived_uid(source.series_instance_uid, "derived-mr", digest, "series", root)
    # Each image UID hashes the series UID's digits without prefix: independent of the prefix
    # and, for synthetic UIDs, the same value earlier versions used.
    content = str(uids.derived_number(source.series_instance_uid, "derived-mr", digest, "series"))

    written_paths: list[Path] = []
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        with quiet_pydicom():
            for n, ((template, others, references, key), plane, target) in enumerate(
                zip(slice_sources, planes, targets, strict=True), start=1
            ):
                uid = uids.derived_uid(key, "derived-mr", content, "instance", root)
                image = _image(template, others, references, plane, n, uid, series_uid, info)
                partial = target.with_name(target.name + ".partial")
                written_paths.append(partial)  # before writing: a failed write leaves a file
                image.save_as(partial, enforce_file_format=True)
            for partial, target in zip(written_paths, targets, strict=True):
                partial.rename(target)
    except BaseException:
        for path in (*written_paths, *targets):
            path.unlink(missing_ok=True)
        raise
    return DerivedMRResult(
        targets, "labels" if is_labels else "map", max_error, rounded, uid_fallback
    )
