"""Derived MR images (DERIVED\\SECONDARY) as a fallback for PACS without SEG/PM."""

import copy
import json
from collections import defaultdict
from pathlib import Path

import nibabel as nib
import numpy as np
import pydicom
import pytest
import SimpleITK as sitk
from click.testing import CliRunner
from derivatives import source_views, voxel
from dicom_validator.validator.validation_result import ErrorCode
from pydicom.dataset import Dataset
from pydicom.tag import Tag
from pydicom.uid import EnhancedMRImageStorage, MRImageStorage
from pydicom.valuerep import DS
from roundtrip import SPECS, forward, output_rows
from synthetic import make_4d, make_enhanced, make_series, write_series
from test_pmap import META as PMAP_META
from test_seg import META as SEG_META

from dcmtether import __version__
from dcmtether.cli import main
from dcmtether.convert.forward import convert_dataset
from dcmtether.convert.manifest import write_manifest
from dcmtether.derived import mr as derived_mr
from dcmtether.dicom.orientation import LPS_TO_RAS
from dcmtether.dicom.scanning import Status, scan


def _source(tmp_path: Path, series) -> tuple[Path, Path]:
    src = tmp_path / "src" / "series"
    write_series(series, src)
    [row] = forward(tmp_path / "src", tmp_path / "dataset")
    return tmp_path / "dataset" / row["nifti_path"], src


def _metadata(tmp_path: Path, meta: dict) -> Path:
    path = tmp_path / "meta.json"
    path.write_text(json.dumps(meta), "utf-8")
    return path


def _save(nifti: Path, data: np.ndarray, path: Path, scaling=None) -> None:
    img = nib.Nifti1Image(data, nib.load(nifti).affine)
    if scaling is not None:
        img.header.set_slope_inter(*scaling)
    nib.save(img, path)


def _float_map(nifti: Path, path: Path) -> np.ndarray:
    i, j, k = np.indices(nib.load(nifti).shape[:3])
    values = (1e-3 * (i + 10 * j + 100 * k) + 1e-4).astype(np.float32)
    _save(nifti, values, path)
    return values


def _labels(nifti: Path, path: Path) -> np.ndarray:
    i, j, k = np.indices(nib.load(nifti).shape[:3])
    labels = np.zeros(i.shape, np.uint8)
    labels[(i + 2 * j + 3 * k) % 4 == 1] = 1
    labels[(i + 2 * j + 3 * k) % 4 == 2] = 2
    _save(nifti, labels, path)
    return labels


def _reconvert(tmp_path: Path, output_dir: Path) -> nib.Nifti1Image:
    """What a PACS user would get back: scan + convert the derived series with dcmtether."""
    dataset = tmp_path / "rescan"
    result = scan(output_dir)
    [series] = result.series
    assert series.status is Status.SUPPORTED, series.reasons
    write_manifest(dataset, result)
    assert all(o.ok for o in convert_dataset(dataset))
    [row] = output_rows(dataset)
    return nib.load(dataset / row["nifti_path"])


# --- maps --------------------------------------------------------------------------------------


@pytest.mark.parametrize("spec", ["axial", "oblique", "flip-both-sagittal", "descending"])
def test_float_map_round_trips_through_derived_series(tmp_path, spec):
    nifti, _ = _source(tmp_path, make_series(SPECS[spec]))
    values = _float_map(nifti, tmp_path / "map.nii.gz")
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    result = derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "out")
    assert len(result.paths) == 5
    assert 0 < result.max_error <= (values.max() - values.min()) / 65535
    back = _reconvert(tmp_path, tmp_path / "out")
    np.testing.assert_allclose(back.affine, nib.load(nifti).affine, atol=1e-3)
    np.testing.assert_allclose(back.get_fdata(), values, atol=result.max_error * 1.001)


def test_integer_map_is_exact(tmp_path):
    nifti, _ = _source(tmp_path, make_series(SPECS["oblique"]))
    i, j, k = np.indices(nib.load(nifti).shape[:3])
    stored = (i + 10 * j + 100 * k - 50).astype(np.int16)
    _save(nifti, stored, tmp_path / "map.nii.gz", scaling=(0.5, 2.0))
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    result = derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "out")
    assert result.max_error == 0
    back = _reconvert(tmp_path, tmp_path / "out")
    np.testing.assert_array_equal(back.get_fdata(), stored * 0.5 + 2.0)


def test_label_map_pixels_are_label_values(tmp_path):
    nifti, _ = _source(tmp_path, make_series(SPECS["sagittal"]))
    labels = _labels(nifti, tmp_path / "labels.nii.gz")
    meta = derived_mr.load_metadata(_metadata(tmp_path, SEG_META))
    result = derived_mr.to_derived_mr(nifti, tmp_path / "labels.nii.gz", meta, tmp_path / "out")
    assert result.kind == "labels" and result.max_error == 0
    back = _reconvert(tmp_path, tmp_path / "out")
    np.testing.assert_array_equal(np.asarray(back.dataobj.get_unscaled()), labels)
    ds = pydicom.dcmread(result.paths[0])
    assert "RescaleSlope" not in ds and ds.BitsAllocated == 16


@pytest.mark.parametrize("kind", ["echo", "dynamic", "diffusion"])
def test_map_of_4d_source_round_trips_through_derived_series(tmp_path, kind):
    nifti, _ = _source(tmp_path, make_4d(SPECS["oblique"], kind=kind))
    values = _float_map(nifti, tmp_path / "map.nii.gz")
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    result = derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "out")
    assert len(result.paths) == 5  # one image per slice, not per source image
    back = _reconvert(tmp_path, tmp_path / "out")
    np.testing.assert_allclose(back.affine, nib.load(nifti).affine, atol=1e-3)
    np.testing.assert_allclose(back.get_fdata(), values, atol=result.max_error * 1.001)


# --- header ------------------------------------------------------------------------------------


COPIED = (
    "PatientID",
    "StudyInstanceUID",
    "FrameOfReferenceUID",
    "ImagePositionPatient",
    "ImageOrientationPatient",
    "PixelSpacing",
)


@pytest.fixture
def derived(tmp_path) -> tuple[list[Path], Path]:
    """Derived map images of a source with private tags and an overlay; (paths, source dir)."""
    series = make_series()
    for ds in series.datasets:
        block = ds.private_block(0x0029, "SIEMENS CSA HEADER", create=True)
        block.add_new(0x10, "OB", b"\x01\x02")
        ds.add_new(0x60000010, "US", 6)  # OverlayRows
        ds.WindowCenter, ds.WindowWidth = 100, 200
    nifti, src = _source(tmp_path, series)
    _float_map(nifti, tmp_path / "map.nii.gz")
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    result = derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "out")
    return result.paths, src


def test_derived_header(derived):
    paths, src = derived
    sources = {pydicom.dcmread(p).SOPInstanceUID: pydicom.dcmread(p) for p in src.iterdir()}
    series_uids = set()
    for path in paths:
        ds = pydicom.dcmread(path)
        source = sources[ds.SourceImageSequence[0].ReferencedSOPInstanceUID]
        assert ds.SourceImageSequence[0].ReferencedSOPClassUID == source.SOPClassUID
        assert ds.SOPClassUID == "1.2.840.10008.5.1.4.1.1.4"  # MR Image Storage
        assert list(ds.ImageType)[:2] == ["DERIVED", "SECONDARY"]
        for keyword in COPIED:
            assert ds[keyword].value == source[keyword].value, keyword
        assert ds.SOPInstanceUID.startswith("2.25.") and ds.SOPInstanceUID != source.SOPInstanceUID
        assert ds.file_meta.MediaStorageSOPInstanceUID == ds.SOPInstanceUID
        assert ds.SeriesInstanceUID != source.SeriesInstanceUID
        series_uids.add(ds.SeriesInstanceUID)
        assert ds.SeriesNumber == 701
        assert ds.SeriesDescription == "ADC map RESEARCH USE ONLY"
        assert ds.ImageComments.startswith("RESEARCH USE ONLY")
        assert "Apparent Diffusion Coefficient" in ds.DerivationDescription
        assert ds.RescaleType == "mm2/s"
        assert ds.Manufacturer == "dcmtether" and ds.SoftwareVersions == __version__
        assert ds.BurnedInAnnotation == "NO"
        assert not any(elem.tag.is_private for elem in ds)
        assert 0x60000010 not in ds  # overlays describe the source pixels
        assert float(ds.WindowWidth) != 200  # recomputed for the new pixels
    assert len(series_uids) == 1
    assert sorted(int(pydicom.dcmread(p).InstanceNumber) for p in paths) == [1, 2, 3, 4, 5]


def test_uids_are_deterministic(tmp_path, derived):
    paths, _ = derived
    nifti = next((tmp_path / "dataset").rglob("*.nii.gz"))
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    again = derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "again")
    first = sorted(pydicom.dcmread(p).SOPInstanceUID for p in paths)
    assert sorted(pydicom.dcmread(p).SOPInstanceUID for p in again.paths) == first


#: The classic MR Image IOD has no Modality LUT module; like Philips, derived maps still carry
#: RescaleSlope/Intercept/Type so PACS show real values (deliberate).
RESCALE_DEVIATION = {
    ("General", keyword, ErrorCode.TagUnexpected)
    for keyword in ("RescaleSlope", "RescaleIntercept", "RescaleType")
}


@pytest.mark.network
def test_derived_images_validate_like_the_source(derived, iod_errors):
    paths, src = derived
    source_errors = set(iod_errors(next(src.iterdir())))
    for path in paths:
        assert set(iod_errors(path)) <= source_errors | RESCALE_DEVIATION


#: Values that describe one volume of each synthetic 4D kind (they differ between volumes).
PER_VOLUME = {
    "echo": ("EchoTime", "EchoNumbers"),
    "dynamic": ("TemporalPositionIdentifier", "TriggerTime"),
    "diffusion": ("DiffusionBValue",),
}


def _derived_4d(tmp_path: Path, kind: str) -> tuple[list[Path], Path, np.ndarray]:
    nifti, src = _source(tmp_path, make_4d(SPECS["oblique"], kind=kind))
    _float_map(nifti, tmp_path / "map.nii.gz")
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    result = derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "out")
    return result.paths, src, nib.load(nifti).affine


@pytest.mark.parametrize("kind", ["echo", "dynamic", "diffusion"])
def test_4d_source_header(tmp_path, kind):
    paths, src, affine = _derived_4d(tmp_path, kind)
    sources = [pydicom.dcmread(p) for p in src.iterdir()]
    at = defaultdict(list)  # slice position -> source images there, first volume first
    for ds in sorted(sources, key=lambda ds: int(ds.InstanceNumber)):
        at[voxel(ds, affine)].append(ds)
    for path in paths:
        ds = pydicom.dcmread(path)
        here = at[voxel(ds, affine)]
        assert [r.ReferencedSOPInstanceUID for r in ds.SourceImageSequence] == [
            s.SOPInstanceUID for s in here
        ]
        first = here[0]  # the template: geometry and shared values come from the first volume
        for keyword in (*COPIED, "RepetitionTime", "PatientName"):
            assert ds[keyword].value == first[keyword].value, keyword
        for keyword in PER_VOLUME[kind]:  # describe one volume only: written empty
            assert keyword in ds and ds[keyword].is_empty, keyword
        assert "DiffusionGradientOrientation" not in ds  # absent in the first volume (b0)
        assert ds.SeriesNumber == 701 and ds.SOPInstanceUID != first.SOPInstanceUID


@pytest.mark.network
def test_derived_images_of_4d_source_validate_like_the_source(tmp_path, iod_errors):
    paths, src, _ = _derived_4d(tmp_path, "echo")
    source_errors = set(iod_errors(next(src.iterdir())))
    for path in paths:
        assert set(iod_errors(path)) <= source_errors | RESCALE_DEVIATION


# --- enhanced (multi-frame) sources -------------------------------------------------------------


#: Enhanced-only elements a classic MR image must not carry.
ENHANCED_ONLY = (
    "SharedFunctionalGroupsSequence",
    "PerFrameFunctionalGroupsSequence",
    "NumberOfFrames",
    "DimensionOrganizationSequence",
    "DimensionIndexSequence",
    "ContentQualification",
    "VolumetricProperties",
    "PixelPresentation",
    "ComplexImageComponent",
    "AcquisitionContrast",
    "EchoPulseSequence",
    "SteadyStatePulseSequence",
    "Spoiling",
    "EchoPlanarPulseSequence",
    "MRTimingAndRelatedParametersSequence",
    "MRModifierSequence",
    "EffectiveEchoTime",
    "InversionTimes",
)


def _enhanced(classic, n_files: int = 1):
    """``make_enhanced`` plus what scanners write: timing and modifier functional groups, MR
    Pulse Sequence elements instead of ScanningSequence/SequenceVariant, and enhanced-only
    elements."""
    series = make_enhanced(classic, n_files=n_files)
    for ds in series.datasets:
        timing = Dataset()
        timing.RepetitionTime = ds.RepetitionTime
        timing.FlipAngle = DS("30")
        timing.EchoTrainLength = ds.EchoTrainLength
        modifier = Dataset()
        modifier.InversionRecovery = "YES"
        modifier.InversionTimes = [800.0]
        shared = ds.SharedFunctionalGroupsSequence[0]
        shared.MRTimingAndRelatedParametersSequence = [timing]
        shared.MRModifierSequence = [modifier]
        for keyword in (
            "RepetitionTime",
            "EchoTrainLength",
            "ScanningSequence",
            "SequenceVariant",
            "ScanOptions",
        ):
            delattr(ds, keyword)
        ds.EchoPulseSequence = "GRADIENT"
        ds.SteadyStatePulseSequence = "FREE_PRECESSION"
        ds.Spoiling = "NONE"
        ds.EchoPlanarPulseSequence = "NO"
        ds.ContentQualification = "RESEARCH"
        ds.VolumetricProperties = "VOLUME"
        ds.PixelPresentation = "MONOCHROME"
        ds.ComplexImageComponent = "MAGNITUDE"
        ds.AcquisitionContrast = "T1"
        organization = Dataset()
        organization.DimensionOrganizationUID = "2.25.1"
        ds.DimensionOrganizationSequence = [organization]
        dimension = Dataset()
        dimension.DimensionOrganizationUID = "2.25.1"
        dimension.DimensionIndexPointer = Tag("ImagePositionPatient")
        dimension.FunctionalGroupPointer = Tag("PlanePositionSequence")
        ds.DimensionIndexSequence = [dimension]
    return series


def _derived_enhanced(tmp_path: Path, series, map_values=_float_map):
    nifti, src = _source(tmp_path, series)
    values = map_values(nifti, tmp_path / "map.nii.gz")
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    result = derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "out")
    return nifti, src, values, result


@pytest.mark.parametrize("spec", ["axial", "oblique", "descending"])
def test_map_of_enhanced_source_round_trips_through_derived_series(tmp_path, spec):
    nifti, _, values, result = _derived_enhanced(tmp_path, _enhanced(make_series(SPECS[spec])))
    assert len(result.paths) == 5
    assert 0 < result.max_error <= (values.max() - values.min()) / 65535
    back = _reconvert(tmp_path, tmp_path / "out")
    np.testing.assert_allclose(back.affine, nib.load(nifti).affine, atol=1e-3)
    np.testing.assert_allclose(back.get_fdata(), values, atol=result.max_error * 1.001)


def test_labels_of_enhanced_source(tmp_path):
    nifti, _ = _source(tmp_path, _enhanced(make_series(SPECS["sagittal"])))
    labels = _labels(nifti, tmp_path / "labels.nii.gz")
    meta = derived_mr.load_metadata(_metadata(tmp_path, SEG_META))
    result = derived_mr.to_derived_mr(nifti, tmp_path / "labels.nii.gz", meta, tmp_path / "out")
    back = _reconvert(tmp_path, tmp_path / "out")
    np.testing.assert_array_equal(np.asarray(back.dataobj.get_unscaled()), labels)
    assert result.max_error == 0


ENHANCED_4D = {
    "one-file": 1,
    "one-file-per-volume": 3,
    "volumes-split-over-files": 5,  # 15 frames in 5 files of 3: every volume spans 2 files
}


@pytest.mark.parametrize("n_files", ENHANCED_4D.values(), ids=ENHANCED_4D.keys())
def test_map_of_enhanced_4d_source(tmp_path, n_files):
    series = _enhanced(make_4d(SPECS["oblique"], kind="echo"), n_files=n_files)
    nifti, src, values, result = _derived_enhanced(tmp_path, series)
    affine = nib.load(nifti).affine
    assert len(result.paths) == 5  # one image per slice
    views = source_views(src.iterdir())
    number = {
        ds.SOPInstanceUID: int(ds.InstanceNumber) for ds in map(pydicom.dcmread, src.iterdir())
    }
    at = defaultdict(list)  # slice position -> frames there, in acquisition (volume) order
    for (uid, frame), view in sorted(views.items(), key=lambda kv: (number[kv[0][0]], kv[0][1])):
        at[voxel(view, affine)].append(((uid, frame), view))
    uids = set()
    for path in result.paths:
        ds = pydicom.dcmread(path)
        here = at[voxel(ds, affine)]
        assert len(here) == 3
        assert [
            (r.ReferencedSOPInstanceUID, int(r.ReferencedFrameNumber))
            for r in ds.SourceImageSequence
        ] == [ref for ref, _ in here]
        assert {r.ReferencedSOPClassUID for r in ds.SourceImageSequence} == {EnhancedMRImageStorage}
        first = here[0][1]
        for keyword in ("ImagePositionPatient", "ImageOrientationPatient", "PixelSpacing"):
            assert ds[keyword].value == first[keyword].value, keyword
        assert ds.SliceThickness == first.SliceThickness
        assert "EchoTime" in ds and ds["EchoTime"].is_empty  # differs between the volumes
        assert float(ds.RepetitionTime) == 500 and float(ds.FlipAngle) == 30
        uids.add(ds.SOPInstanceUID)
    assert len(uids) == 5
    back = _reconvert(tmp_path, tmp_path / "out")
    np.testing.assert_allclose(back.affine, affine, atol=1e-3)
    np.testing.assert_allclose(back.get_fdata(), values, atol=result.max_error * 1.001)


def test_enhanced_derived_header(tmp_path):
    _, src, _, result = _derived_enhanced(tmp_path, _enhanced(make_series(SPECS["oblique"])))
    [source] = [pydicom.dcmread(p) for p in src.iterdir()]
    for path in result.paths:
        ds = pydicom.dcmread(path)
        assert ds.SOPClassUID == MRImageStorage and ds.file_meta.MediaStorageSOPClassUID == (
            MRImageStorage
        )
        assert list(ds.ImageType) == ["DERIVED", "SECONDARY", "OTHER"]
        for keyword in ENHANCED_ONLY:
            assert keyword not in ds, keyword
        for keyword in ("PatientID", "PatientName", "StudyInstanceUID", "FrameOfReferenceUID"):
            assert ds[keyword].value == source[keyword].value, keyword
        assert float(ds.EchoTime) == 15 and float(ds.RepetitionTime) == 500
        assert float(ds.FlipAngle) == 30 and float(ds.InversionTime) == 800
        assert int(ds.EchoTrainLength) == 1
        assert list(ds.ScanningSequence) == ["GR", "IR"]
        assert ds.SequenceVariant == "SS"
        assert "ScanOptions" in ds and ds["ScanOptions"].is_empty
        assert ds.MRAcquisitionType == "2D"
        assert ds.SeriesNumber == 701 and ds.ImageComments.startswith("RESEARCH USE ONLY")
        assert ds.Rows == source.Rows and ds.Columns == source.Columns
        assert not any(elem.tag.is_private for elem in ds)


def test_enhanced_uids_are_deterministic(tmp_path):
    nifti, _, _, result = _derived_enhanced(tmp_path, _enhanced(make_4d(), n_files=3))
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    again = derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "again")
    first = [pydicom.dcmread(p).SOPInstanceUID for p in result.paths]
    assert [pydicom.dcmread(p).SOPInstanceUID for p in again.paths] == first
    assert len(set(first)) == len(first)


def _view(**values) -> Dataset:
    view = Dataset()
    for keyword, value in values.items():
        setattr(view, keyword, value)
    return view


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"EchoPulseSequence": "SPIN"}, (["SE"], ["NONE"])),
        ({"EchoPulseSequence": "GRADIENT", "Spoiling": "RF"}, (["GR"], ["SP"])),
        ({"EchoPulseSequence": "BOTH"}, (["SE", "GR"], ["NONE"])),
        (
            {
                "EchoPulseSequence": "SPIN",
                "InversionRecovery": "YES",
                "EchoPlanarPulseSequence": "YES",
            },
            (["SE", "IR", "EP"], ["NONE"]),
        ),
        (
            {
                "EchoPulseSequence": "GRADIENT",
                "SteadyStatePulseSequence": "TIME_REVERSED",
                "SegmentedKSpaceTraversal": "PARTIAL",
                "MagnetizationTransfer": "ON_RESONANCE",
                "OversamplingPhase": "2D",
            },
            (["GR"], ["TRSS", "SK", "MTC", "OSP"]),
        ),
        (
            {
                "EchoPulseSequence": "GRADIENT",
                "SteadyStatePulseSequence": "NONE",
                "Spoiling": "NONE",
                "SegmentedKSpaceTraversal": "SINGLE",
                "MagnetizationTransfer": "NONE",
                "OversamplingPhase": "NONE",
            },
            (["GR"], ["NONE"]),
        ),
        ({"Spoiling": "RF"}, None),  # without EchoPulseSequence: left out
    ],
)
def test_sequence_codes_from_enhanced_pulse_sequence(values, expected):
    assert derived_mr.sequence_codes(_view(**values)) == expected


@pytest.mark.network
def test_derived_images_of_enhanced_source_validate_like_those_of_classic(tmp_path, iod_errors):
    classic = make_series(SPECS["oblique"])
    _, _, _, enhanced = _derived_enhanced(tmp_path / "enhanced", _enhanced(classic))
    _, _, _, reference = _derived_enhanced(tmp_path / "classic", classic)
    allowed = set(iod_errors(reference.paths[0])) | RESCALE_DEVIATION
    for path in enhanced.paths:
        assert set(iod_errors(path)) <= allowed


def _itk_image(directory: Path) -> nib.Nifti1Image:
    """What ITK/GDCM-based viewers (ITK-SNAP, Slicer) read, as a RAS NIfTI image."""
    reader = sitk.ImageSeriesReader()
    reader.SetFileNames(reader.GetGDCMSeriesFileNames(str(directory)))
    image = reader.Execute()
    lps = np.eye(4)
    lps[:3, :3] = np.asarray(image.GetDirection()).reshape(3, 3) @ np.diag(image.GetSpacing())
    lps[:3, 3] = image.GetOrigin()
    data = sitk.GetArrayFromImage(image).transpose(2, 1, 0)  # (z, y, x) -> (x, y, z)
    return nib.Nifti1Image(data.astype(np.float64), LPS_TO_RAS @ lps)


@pytest.mark.parametrize("n_files", [1, 5], ids=["one-file", "volumes-split-over-files"])
def test_itk_reads_derived_images_of_enhanced_4d_source(tmp_path, n_files):
    series = _enhanced(make_4d(SPECS["oblique"], kind="dynamic"), n_files=n_files)
    nifti, _, values, result = _derived_enhanced(tmp_path, series)
    itk = nib.as_closest_canonical(_itk_image(tmp_path / "out"))
    expected = nib.as_closest_canonical(nib.Nifti1Image(values, nib.load(nifti).affine))
    np.testing.assert_allclose(itk.affine, expected.affine, atol=1e-3)
    np.testing.assert_allclose(itk.get_fdata(), expected.get_fdata(), atol=result.max_error * 1.001)


def test_required_values_that_differ_between_volumes_are_kept(tmp_path):
    series = make_4d(SPECS["axial"], kind="echo")
    for ds in series.datasets:
        first = ds.EchoNumbers == 1
        ds.ScanningSequence = "SE" if first else "GR"
        ds.SequenceVariant = "NONE" if first else "SP"
    nifti, _ = _source(tmp_path, series)
    _float_map(nifti, tmp_path / "map.nii.gz")
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    result = derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "out")
    for path in result.paths:
        ds = pydicom.dcmread(path)
        # Type 1: must have a value, so the first volume's is used
        assert (ds.ScanningSequence, ds.SequenceVariant) == ("SE", "NONE")
        assert ds["EchoTime"].is_empty  # Type 2: still written empty


# --- errors ------------------------------------------------------------------------------------


def test_existing_output_is_never_overwritten(tmp_path, derived):
    paths, _ = derived
    nifti = next((tmp_path / "dataset").rglob("*.nii.gz"))
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    with pytest.raises(derived_mr.DerivedMRError, match="already exists"):
        derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "out")
    assert sorted(p for p in (tmp_path / "out").iterdir()) == sorted(paths)


def _drop_plane_position(source):
    ds, frame = source.volume_frames[2][0]
    del ds.PerFrameFunctionalGroupsSequence[frame].PlanePositionSequence


def _tilt_one_frame(source):
    ds, frame = source.volume_frames[1][-1]  # another volume's frame at slice 1
    item = Dataset()
    item.ImageOrientationPatient = [1, 0, 0, 0, 0.9, 0.43589]
    ds.PerFrameFunctionalGroupsSequence[frame].PlaneOrientationSequence = [item]


def _move_one_frame(source):
    ds, frame = source.volume_frames[3][0]
    plane = ds.PerFrameFunctionalGroupsSequence[frame].PlanePositionSequence[0]
    plane.ImagePositionPatient = [
        *plane.ImagePositionPatient[:2],
        plane.ImagePositionPatient[2] + 3,
    ]


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (_drop_plane_position, "source frames have no ImagePositionPatient"),
        (_tilt_one_frame, "source frames do not match the NIfTI geometry"),
        (_move_one_frame, "source frames do not match the NIfTI geometry"),
    ],
    ids=["no-plane-position", "tilted", "moved"],
)
def test_enhanced_source_that_cannot_be_flattened_is_rejected(
    tmp_path, monkeypatch, damage, message
):
    nifti, _ = _source(tmp_path, _enhanced(make_4d(SPECS["axial"])))
    _float_map(nifti, tmp_path / "map.nii.gz")
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    load_source = derived_mr.load_source

    def damaged(*args, **kwargs):  # after rebuild's own checks: only the flattening sees it
        source = load_source(*args, **kwargs)
        damage(source)
        return source

    monkeypatch.setattr(derived_mr, "load_source", damaged)
    with pytest.raises(derived_mr.DerivedMRError) as error:
        derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "out")
    assert str(error.value) == message
    assert not (tmp_path / "out").exists()


def test_undeclared_label_is_rejected(tmp_path):
    nifti, _ = _source(tmp_path, make_series())
    labels = _labels(nifti, tmp_path / "labels.nii.gz")
    labels[0, 0, 0] = 9
    _save(nifti, labels, tmp_path / "labels.nii.gz")
    meta = derived_mr.load_metadata(_metadata(tmp_path, SEG_META))
    with pytest.raises(derived_mr.DerivedMRError, match="not described"):
        derived_mr.to_derived_mr(nifti, tmp_path / "labels.nii.gz", meta, tmp_path / "out")


def test_metadata_must_be_a_seg_or_pmap_template(tmp_path):
    with pytest.raises(derived_mr.DerivedMRError, match="dcmqi"):
        derived_mr.load_metadata(_metadata(tmp_path, {"SeriesNumber": "1"}))
    both = copy.deepcopy(PMAP_META) | {"segmentAttributes": SEG_META["segmentAttributes"]}
    with pytest.raises(derived_mr.DerivedMRError, match="dcmqi"):
        derived_mr.load_metadata(_metadata(tmp_path, both))


# --- CLI ---------------------------------------------------------------------------------------


def test_cli_to_mr(tmp_path):
    nifti, _ = _source(tmp_path, make_series())
    _float_map(nifti, tmp_path / "map.nii.gz")
    args = [
        "to-mr",
        str(nifti),
        str(tmp_path / "map.nii.gz"),
        str(_metadata(tmp_path, PMAP_META)),
        str(tmp_path / "out"),
    ]
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == "Wrote 5 derived MR images (map)."
    assert lines[1].startswith("Quantized to 16 bits: max error ")
    assert "sub-" not in result.output and "Synth" not in result.output


@pytest.mark.network
def test_real_ge_adc_series_as_derived_mr(tmp_path, test_file):
    src = tmp_path / "src" / "adc"
    src.mkdir(parents=True)
    for i in range(20):  # the public copy is anonymized; naming needs a PatientName
        ds = pydicom.dcmread(test_file(f"dcmqi/paramaps/701-ADCb500/{i:06d}.dcm"))
        ds.PatientName = "Public^Adc"
        ds.save_as(src / f"{i:06d}.dcm")
    [row] = forward(tmp_path / "src", tmp_path / "dataset")
    nifti = tmp_path / "dataset" / row["nifti_path"]
    raw = np.asarray(nib.load(nifti).dataobj.get_unscaled())
    _save(nifti, raw, tmp_path / "map.nii.gz", scaling=(1e-6, 0.0))  # GE ADC: 1e-6 mm2/s
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    result = derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "out")
    assert len(result.paths) == 20
    back = _reconvert(tmp_path, tmp_path / "out")
    np.testing.assert_allclose(back.affine, nib.load(nifti).affine, atol=1e-3)
    expected = nib.load(tmp_path / "map.nii.gz").get_fdata()
    np.testing.assert_allclose(back.get_fdata(), expected, rtol=1e-6, atol=result.max_error + 1e-12)


# --- old or damaged tether.json (all single-series commands) -----------------------------------


def _set_version_1(doc):
    doc["format_version"] = 1


def _index_out_of_range(doc):
    doc["instances"][0]["index"] = [99]


def _index_used_twice(doc):
    doc["instances"][1]["index"] = doc["instances"][0]["index"]


def _index_not_a_number(doc):
    doc["instances"][0]["index"] = ["first"]


def _no_pixel(doc):
    del doc["pixel"]


def _no_instances(doc):
    doc["instances"] = []


def _instance_without_elements(doc):
    del doc["instances"][0]["elements"]


DAMAGED_TETHER = {
    "version-1": (_set_version_1, "tether format version 1 is not supported"),
    "broken-json": (None, "tether.json is not readable"),
    "index-out-of-range": (_index_out_of_range, "instance indices do not match"),
    "index-used-twice": (_index_used_twice, "instance indices do not match"),
    "index-not-a-number": (_index_not_a_number, "not a tether document"),
    "no-pixel": (_no_pixel, "not a tether document"),
    "no-instances": (_no_instances, "not a tether document"),
    "instance-without-elements": (_instance_without_elements, "not a tether document"),
}


@pytest.mark.parametrize("command", ["to-dcm", "to-seg", "to-pmap", "to-mr"])
@pytest.mark.parametrize("damage", DAMAGED_TETHER.values(), ids=DAMAGED_TETHER.keys())
def test_damaged_tether_json_is_a_one_line_error(tmp_path, command, damage):
    change, message = damage
    nifti, _ = _source(tmp_path, make_series())
    _float_map(nifti, tmp_path / "map.nii.gz")
    _labels(nifti, tmp_path / "labels.nii.gz")
    tether_path = nifti.with_name(nifti.name.removesuffix(".nii.gz") + ".tether.json")
    if change is None:
        tether_path.write_text(tether_path.read_text("utf-8")[:200], "utf-8")
    else:
        doc = json.loads(tether_path.read_text("utf-8"))
        change(doc)
        tether_path.write_text(json.dumps(doc), "utf-8")
    seg_meta = tmp_path / "seg.json"
    seg_meta.write_text(json.dumps(SEG_META), "utf-8")
    pmap_meta = tmp_path / "pmap.json"
    pmap_meta.write_text(json.dumps(PMAP_META), "utf-8")
    args = {
        "to-dcm": [tmp_path / "out"],
        "to-seg": [tmp_path / "labels.nii.gz", seg_meta, tmp_path / "seg.dcm"],
        "to-pmap": [tmp_path / "map.nii.gz", pmap_meta, tmp_path / "pm.dcm"],
        "to-mr": [tmp_path / "map.nii.gz", pmap_meta, tmp_path / "out"],
    }[command]

    result = CliRunner().invoke(main, [command, str(nifti), *map(str, args)])

    assert isinstance(result.exception, SystemExit), repr(result.exception)  # no traceback
    assert result.exit_code == 1
    [line] = result.output.splitlines()
    assert line.startswith("Error: ") and message in line
    assert "sub-" not in line and "Synth" not in line and "IM_0" not in line
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())
    assert not (tmp_path / "seg.dcm").exists() and not (tmp_path / "pm.dcm").exists()


def test_failed_write_leaves_nothing_behind(tmp_path, monkeypatch):
    nifti, _ = _source(tmp_path, make_series())
    _float_map(nifti, tmp_path / "map.nii.gz")
    meta = derived_mr.load_metadata(_metadata(tmp_path, PMAP_META))
    save_as = pydicom.Dataset.save_as
    calls = []

    def failing(self, path, *args, **kwargs):
        calls.append(path)
        save_as(self, path, *args, **kwargs)
        if len(calls) == 3:
            raise OSError("disk full")  # after the file was created

    monkeypatch.setattr(pydicom.Dataset, "save_as", failing)
    with pytest.raises(OSError, match="disk full"):
        derived_mr.to_derived_mr(nifti, tmp_path / "map.nii.gz", meta, tmp_path / "out")
    assert list((tmp_path / "out").iterdir()) == []


def test_integer_map_with_long_slope_is_reported_as_rounded_not_quantized(tmp_path):
    nifti, _ = _source(tmp_path, make_series())
    i, j, k = np.indices(nib.load(nifti).shape[:3])
    stored = (60000 + i + 10 * j + 100 * k).astype(np.uint16)
    # a float32 slope: its exact value does not fit a 16-character DS
    _save(nifti, stored, tmp_path / "map.nii.gz", scaling=(np.float32(1 / 3), 0.0))
    args = [
        "to-mr",
        str(nifti),
        str(tmp_path / "map.nii.gz"),
        str(_metadata(tmp_path, PMAP_META)),
        str(tmp_path / "out"),
    ]
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[1].startswith("Rescale rounded to DS precision: max error ")
    assert "uantized" not in result.output
    comments = pydicom.dcmread(tmp_path / "out" / "MR_0001.dcm").ImageComments
    assert "rescale rounded to DS precision, max error " in comments
    assert "quantized" not in comments
