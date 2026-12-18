"""Anonymized export (issue #19), on synthetic datasets only.

Every identifying value is planted through named constants, so the tests can search the export
for them without printing any.
"""

import gzip
import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import nibabel as nib
import pydicom
import pytest
from click.testing import CliRunner
from pydicom.dataset import Dataset
from pydicom.sequence import Sequence
from pydicom.uid import MRImageStorage, UID_dictionary
from synthetic import SeriesSpec, make_series, write_series

from dcmtether import api, report
from dcmtether.cli import main
from dcmtether.convert import anonymize as anon
from dcmtether.convert import manifest
from dcmtether.convert.forward import _SIDECAR_KEYWORDS
from dcmtether.dicom import tether

#: Planted values. Names are joined at runtime so no source line looks like a real name.
NAME_A = "^".join(("Plantedfamily", "Plantedgiven"))
NAME_B = "^".join(("Otherfamily", "Othergiven"))
ID_A, ID_B = "PLANTED-ID-A", "PLANTED-ID-B"
FIRST_DATE, SECOND_DATE, OTHER_DATE = "20240311", "20240925", "20230105"
INSTITUTION = "Planted Clinic Institute"
STATION = "PLANTEDSTATION"
DESCRIPTION = "PLANTEDDESCRIPTION"
OPERATOR = "^".join(("Plantedoperator", "Person"))
PRIVATE_VALUE = "PLANTED-PRIVATE-VALUE"
#: A SeriesInstanceUID under another organisation's root (as ``--uid-source`` writes them).
ORG_ROOT_UID = ".".join(("1", "2", "826", "0", "1", "3680043", "10", "999", "77"))


def _series(seed, number, name, patient, study_date, study_uid=None, **extra):
    values = {
        "PatientName": name,
        "PatientID": patient,
        "StudyDate": study_date,
        "SeriesDate": study_date,
        "InstitutionName": INSTITUTION,
        "StationName": STATION,
        "OperatorsName": OPERATOR,
        **extra,
    }
    if study_uid is not None:
        values["StudyInstanceUID"] = study_uid
    series = make_series(
        SeriesSpec(seed=seed, series_number=number, series_description=DESCRIPTION, extra=values)
    )
    for ds in series.datasets:
        ds.private_block(0x0019, "PLANTED CREATOR", create=True).add_new(0x10, "LO", PRIVATE_VALUE)
    return series


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    """Subject A with two studies (the second one under an org root UID) and subject B, whose
    series references an image of subject A's first series."""
    root = tmp_path_factory.mktemp("anon")
    first = _series(1, 3, NAME_A, ID_A, FIRST_DATE)
    second = _series(2, 4, NAME_A, ID_A, SECOND_DATE, SeriesInstanceUID=ORG_ROOT_UID)
    reference = Dataset()
    reference.ReferencedSOPClassUID = MRImageStorage
    reference.ReferencedSOPInstanceUID = first.datasets[0].SOPInstanceUID
    other = _series(3, 5, NAME_B, ID_B, OTHER_DATE, ReferencedImageSequence=Sequence([reference]))
    for folder, series in (("a1", first), ("a2", second), ("b1", other)):
        write_series(series, root / "src" / folder)
    return root, [first, second, other]


@pytest.fixture(scope="module")
def dataset(source):
    root, _ = source
    result = api.run(root / "src", root / "dataset", log=False)
    assert result is not None
    return root / "dataset"


@pytest.fixture(scope="module")
def exported(dataset, source):
    root, _ = source
    before = _tree_hashes(dataset)
    result = anon.anonymize(dataset, root / "export")
    return result, before


def _tree_hashes(folder: Path, skip=("manifest.sqlite",)) -> dict[str, str]:
    return {
        p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p.name not in skip
    }


def _contents(folder: Path) -> list[tuple[str, bytes]]:
    files = []
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            data = p.read_bytes()
            files.append(
                (
                    p.relative_to(folder).as_posix(),
                    gzip.decompress(data) if p.suffix == ".gz" else data,
                )
            )
    return files


def _planted(source) -> dict[str, str]:
    root, series = source
    planted = {
        "name A family": NAME_A.split("^")[0],
        "name A given": NAME_A.split("^")[1],
        "name B family": NAME_B.split("^")[0],
        "patient id A": ID_A,
        "patient id B": ID_B,
        "first date": FIRST_DATE,
        "second date": SECOND_DATE,
        "other date": OTHER_DATE,
        "institution": INSTITUTION,
        "station": STATION,
        "operator": OPERATOR.split("^")[0],
        "description": DESCRIPTION,
        "private value": PRIVATE_VALUE,
        "private creator": "PLANTED CREATOR",
        "source path": str(root),
    }
    for n, s in enumerate(series):
        for k, ds in enumerate(s.datasets):
            planted[f"series {n} sop uid {k}"] = str(ds.SOPInstanceUID)
        planted[f"series {n} series uid"] = str(s.datasets[0].SeriesInstanceUID)
        planted[f"series {n} study uid"] = str(s.datasets[0].StudyInstanceUID)
        planted[f"series {n} frame uid"] = str(s.datasets[0].FrameOfReferenceUID)
    return planted


def _documents(export: Path) -> dict[str, dict]:
    return {
        p.relative_to(export).as_posix(): tether.load(p)
        for p in sorted(export.rglob(f"*{tether.TETHER_SUFFIX}"))
    }


def _first(document: dict) -> pydicom.Dataset:
    return tether.rebuild_datasets(document)[0]


class TestExport:
    """The export of the module's dataset."""

    def test_everything_exported(self, exported):
        """All three series are exported, as NIfTI, sidecar and tether each."""
        result, _ = exported
        assert result.ok
        assert sorted(e.series_ids for e in result.exported) == [(1,), (2,), (3,)]
        assert (result.n_subjects, result.n_sessions) == (2, 3)
        files = sorted(p.name for p in result.output.rglob("*") if p.is_file())
        assert len(files) == 9

    def test_no_planted_value_anywhere(self, exported, source):
        """No planted value is in any exported file name or file content (NIfTI decompressed)."""
        result, _ = exported
        leaks = sorted(
            what
            for name, data in _contents(result.output)
            for what, value in _planted(source).items()
            if value.encode() in data or value in name
        )
        assert leaks == []

    def test_scan_finds_planted_values_in_dataset(self, exported, dataset, source):
        """Control: the same scan over the original dataset finds the planted values."""
        found = {
            what
            for name, data in _contents(dataset)
            for what, value in _planted(source).items()
            if value.encode() in data or value in name
        }
        assert {"name A family", "patient id A", "first date", "private value"} <= found
        assert {"series 1 series uid", "institution", "source path"} <= found

    def test_bids_style_names(self, exported):
        """Names hold pseudonyms and the series number only."""
        result, _ = exported
        paths = sorted(e.path for e in result.exported)
        assert paths == [
            "sub-001/ses-01/anat/sub-001_ses-01_ser-03_T1w.nii.gz",
            "sub-001/ses-02/anat/sub-001_ses-02_ser-04_T1w.nii.gz",
            "sub-002/ses-01/anat/sub-002_ses-01_ser-05_T1w.nii.gz",
        ]

    def test_original_untouched(self, exported, dataset):
        """Every dataset file but the manifest is byte-identical after the export."""
        _, before = exported
        assert _tree_hashes(dataset) == before

    def test_only_mapping_added_to_manifest(self, exported, dataset):
        """The manifest gained pseudonyms for both subjects and all three sessions."""
        with closing(manifest.open_manifest(dataset)) as db:
            mapping = manifest.anon_mapping(db)
        assert mapping.key is not None and len(mapping.key) == 32
        assert sorted(s.label for s in mapping.subjects.values()) == ["sub-001", "sub-002"]
        assert len(mapping.sessions) == 3
        assert all(
            anon.MIN_OFFSET_DAYS <= s.date_offset_days <= anon.MAX_OFFSET_DAYS
            for s in mapping.subjects.values()
        )

    def test_headers_pseudonymous(self, exported):
        """PatientName/ID hold the pseudonym; markers are set; identifying elements are gone."""
        result, _ = exported
        for path, document in _documents(result.output).items():
            ds = _first(document)
            label = path.split("/")[0]
            assert str(ds.PatientName) == label
            assert ds.PatientID == label
            assert ds.PatientIdentityRemoved == "YES"
            assert ds.LongitudinalTemporalInformationModified == "MODIFIED"
            codes = [item.CodeValue for item in ds.DeidentificationMethodCodeSequence]
            assert codes == ["113100", "113107"]
            assert "PatientBirthDate" not in ds
            assert "SeriesDescription" not in ds
            assert str(ds.OperatorsName) == anon.DUMMY_TEXT
            assert ds.InstitutionName == anon.DUMMY_TEXT
            assert not any(elem.tag.is_private for elem in ds)
            assert all(i["file_name"].startswith("IM-") for i in document["instances"])

    def test_study_interval_kept(self, exported, dataset):
        """Both studies of subject A move by the stored offset, so their interval stays."""
        result, _ = exported
        with closing(manifest.open_manifest(dataset)) as db:
            offsets = {
                s.label: s.date_offset_days for s in manifest.anon_mapping(db).subjects.values()
            }
        documents = _documents(result.output)
        dates = {
            path.split("/")[1]: _first(doc).StudyDate
            for path, doc in documents.items()
            if path.startswith("sub-001/")
        }
        assert dates == {
            "ses-01": anon._shift_date(FIRST_DATE, offsets["sub-001"]),
            "ses-02": anon._shift_date(SECOND_DATE, offsets["sub-001"]),
        }

    def test_uids_replaced_consistently(self, exported, source):
        """UIDs are new 2.25 UIDs (also the org-root one); a reference follows its target."""
        result, _ = exported
        documents = _documents(result.output)
        first = tether.rebuild_datasets(documents[next(p for p in documents if "ser-03" in p)])
        second = _first(documents[next(p for p in documents if "ser-04" in p)])
        other = _first(documents[next(p for p in documents if "ser-05" in p)])
        assert second.SeriesInstanceUID.startswith("2.25.")
        assert second.SeriesInstanceUID != ORG_ROOT_UID
        assert first[0].StudyInstanceUID != second.StudyInstanceUID
        _, series = source
        source_first = next(
            ds
            for ds in series[0].datasets
            if ds.SOPInstanceUID == series[0].datasets[0].SOPInstanceUID
        )
        target = next(
            ds.SOPInstanceUID for ds in first if ds.InstanceNumber == source_first.InstanceNumber
        )
        referenced = other.ReferencedImageSequence[0]
        assert referenced.ReferencedSOPInstanceUID == target
        assert referenced.ReferencedSOPClassUID == MRImageStorage
        assert first[0].SOPClassUID == MRImageStorage
        assert first[0].file_meta.MediaStorageSOPInstanceUID == first[0].SOPInstanceUID

    def test_all_instance_uids_are_new(self, exported):
        """Every UID in the export is either a standard UID or a ``2.25.`` UID."""
        result, _ = exported
        uids = set()
        for document in _documents(result.output).values():
            for ds in tether.rebuild_datasets(document):
                for elem in ds.iterall():
                    if elem.VR == "UI" and elem.value:
                        uids.update(elem.value if elem.VM > 1 else [elem.value])
        assert all(u in UID_dictionary or u.startswith("2.25.") for u in uids)

    def test_sidecar_allowlisted(self, exported):
        """Sidecars keep acquisition values and lose descriptions and name sources."""
        result, _ = exported
        for path in result.output.rglob("*.json"):
            if path.name.endswith(tether.TETHER_SUFFIX):
                continue
            sidecar = json.loads(path.read_text())
            assert "SeriesDescription" not in sidecar
            assert sidecar["EchoTime"] == 0.015
            assert sidecar["DcmTether"]["Anonymized"] is True
            assert not {"NameSource", "FirstNameSource"} & sidecar["DcmTether"].keys()

    def test_nifti_voxels_unchanged(self, exported, dataset):
        """The exported NIfTI has the original voxels and affine."""
        result, _ = exported
        exported_path = result.output / next(
            e.path for e in result.exported if e.series_ids == (1,)
        )
        with closing(manifest.open_manifest(dataset)) as db:
            original = db.execute("SELECT nifti_path FROM outputs WHERE series_id = 1").fetchone()[
                0
            ]
        a, b = nib.load(dataset / original), nib.load(exported_path)
        assert (a.get_fdata() == b.get_fdata()).all()
        assert (a.affine == b.affine).all()
        assert b.header["descrip"].tobytes().strip(b"\0") == b""

    def test_rebuilt_dicom_is_pseudonymous(self, exported, source, tmp_path):
        """``to-dcm`` on an exported NIfTI writes DICOM with none of the planted values."""
        result, _ = exported
        nifti = result.output / result.exported[0].path
        written = api.to_dcm(nifti, tmp_path / "dcm", log=False).paths
        assert len(written) == 5
        ds = pydicom.dcmread(written[0])
        assert str(ds.PatientName) == "sub-001"
        data = b"".join(Path(p).read_bytes() for p in written)
        assert [w for w, v in _planted(source).items() if v.encode() in data] == []


class TestRepeatedExport:
    def test_second_export_identical(self, exported, dataset, tmp_path):
        """A second export into a new folder is byte-identical (pseudonyms, offsets, UIDs)."""
        result, _ = exported
        again = anon.anonymize(dataset, tmp_path / "again")
        assert _tree_hashes(again.output, skip=()) == _tree_hashes(result.output, skip=())


class TestOptions:
    def test_keep_device_and_descriptions(self, exported, dataset, tmp_path):
        """With both options, StationName and SeriesDescription are kept, and marked."""
        result = anon.anonymize(
            dataset, tmp_path / "kept", keep_device=True, keep_descriptions=True
        )
        document = _documents(result.output)[next(iter(_documents(result.output)))]
        ds = _first(document)
        assert ds.StationName == STATION
        assert ds.SeriesDescription == DESCRIPTION
        assert "113109" in [item.CodeValue for item in ds.DeidentificationMethodCodeSequence]
        assert str(ds.OperatorsName) == anon.DUMMY_TEXT


class TestRefusals:
    @pytest.mark.parametrize(
        ("where", "message"),
        [
            (lambda d, t: d / "export", "OUTPUT must not lie inside DATASET"),
            (lambda d, t: d.parent, "DATASET must not lie inside OUTPUT"),
        ],
        ids=["inside-dataset", "contains-dataset"],
    )
    def test_nested_folders(self, dataset, tmp_path, where, message):
        """OUTPUT and DATASET must not contain each other."""
        with pytest.raises(anon.AnonymizeError, match=message):
            anon.anonymize(dataset, where(dataset, tmp_path))

    def test_output_not_empty(self, dataset, tmp_path):
        """A non-empty OUTPUT is refused and left as it is."""
        (tmp_path / "out").mkdir()
        (tmp_path / "out" / "keep.txt").write_text("x")
        with pytest.raises(anon.AnonymizeError, match="not an empty folder"):
            anon.anonymize(dataset, tmp_path / "out")
        assert [p.name for p in (tmp_path / "out").iterdir()] == ["keep.txt"]


@pytest.fixture
def fresh_dataset(source, tmp_path):
    root, _ = source
    api.run(root / "src", tmp_path / "dataset", log=False)
    return tmp_path / "dataset"


def test_cross_subject_merged_file_refused(fresh_dataset, tmp_path):
    """A merged file holding series of two subjects is not exported; the rest is."""
    with sqlite3.connect(fresh_dataset / manifest.MANIFEST_NAME) as db:
        db.execute("UPDATE series SET merged_into = 1 WHERE id = 3")
        db.execute("DELETE FROM outputs WHERE series_id = 3")
    result = anon.anonymize(fresh_dataset, tmp_path / "export")
    assert [(n.series_ids, n.reason) for n in result.not_exported] == [
        ((1, 3), "merged file spans several subjects")
    ]
    assert [e.series_ids for e in result.exported] == [(2,)]


def test_failed_export_leaves_nothing(fresh_dataset, tmp_path, monkeypatch):
    """An error during the export removes the partial OUTPUT and stores no pseudonyms."""

    def broken(data):
        raise RuntimeError("disk full")

    monkeypatch.setattr(anon, "anonymize_nifti", broken)
    with pytest.raises(RuntimeError):
        anon.anonymize(fresh_dataset, tmp_path / "export")
    assert not (tmp_path / "export").exists()
    with closing(manifest.open_manifest(fresh_dataset)) as db:
        assert manifest.anon_mapping(db) == manifest.AnonMapping()


def test_sidecar_keys_all_decided():
    """Every top-level key the forward conversion writes is exported or deliberately dropped."""
    written = {key for _, key, _ in _SIDECAR_KEYWORDS}
    assert written <= anon.SIDECAR_KEYS | anon.SIDECAR_DESCRIPTION_KEYS


class TestHelpers:
    @pytest.mark.parametrize(
        ("value", "days", "expected"),
        [
            ("20240301", 1, "20240229"),
            ("20240301120000.5", 366, "20230301120000.5"),
            ("2024", 1, None),
            ("2024.03.01", 1, None),
            ("20241332", 1, None),
        ],
        ids=["leap-day", "datetime", "year-only", "old-format", "invalid"],
    )
    def test_shift_date(self, value, days, expected):
        """Dates and the date part of a DT move back; anything else is not a date."""
        assert anon._shift_date(value, days) == expected

    def test_new_uid(self):
        """Same key and UID, same result; valid and at most 64 characters."""
        key = bytes(32)
        uid = anon.new_uid(key, "2.25.1")
        assert uid == anon.new_uid(key, "2.25.1") != anon.new_uid(bytes([1] * 32), "2.25.1")
        assert uid.startswith("2.25.") and len(uid) <= 64


# --- entry layer -------------------------------------------------------------------------------


def test_api_logs_ids_and_counts_only(fresh_dataset, source, tmp_path):
    """``api.anonymize`` logs one record per exported file set, by series id, and no values."""
    result = api.anonymize(fresh_dataset, tmp_path / "export")
    assert result.ok
    records = [
        json.loads(line)
        for path in (fresh_dataset / "logs").glob("*.jsonl")
        for line in path.read_text().splitlines()
    ]
    mine = [r for r in records if r["command"] == "anonymize"]
    assert [r["event"] for r in mine] == ["start", "anonymized", "anonymized", "anonymized", "end"]
    assert mine[-1]["outputs"] == 3
    assert mine[-1]["n_skipped"] == result.n_files_skipped
    text = "".join(path.read_text() for path in (fresh_dataset / "logs").glob("*.jsonl"))
    assert [w for w, v in _planted(source).items() if v in text] == []


def test_cli_exports_and_reports(fresh_dataset, tmp_path):
    """``dcmtether anonymize`` writes the export and prints counts, no paths."""
    result = CliRunner().invoke(main, ["anonymize", str(fresh_dataset), str(tmp_path / "export")])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[0] == "Exported 3 file sets for 2 subjects (3 sessions)."
    assert "burned-in text" in result.output
    assert str(tmp_path) not in result.output
    assert len(list((tmp_path / "export").rglob("*.nii.gz"))) == 3


def test_cli_exit_code_when_not_exported(fresh_dataset, tmp_path):
    """Exit code 1 if a converted series cannot be exported."""
    with sqlite3.connect(fresh_dataset / manifest.MANIFEST_NAME) as db:
        db.execute("UPDATE series SET merged_into = 1 WHERE id = 3")
        db.execute("DELETE FROM outputs WHERE series_id = 3")
    result = CliRunner().invoke(main, ["anonymize", str(fresh_dataset), str(tmp_path / "export")])
    assert result.exit_code == 1
    assert "Not exported: series #1, #3: merged file spans several subjects." in result.output


def test_cli_refuses_non_empty_output(fresh_dataset, tmp_path):
    """A refusal is an error message, not a traceback."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "x").write_text("x")
    result = CliRunner().invoke(main, ["anonymize", str(fresh_dataset), str(tmp_path / "out")])
    assert result.exit_code == 1
    assert "Error: OUTPUT exists and is not an empty folder" in result.output


def test_cli_passes_options(fresh_dataset, tmp_path, monkeypatch):
    """Both flags reach the export."""
    seen = {}

    def fake(dataset, output, **options):
        seen.update(options)
        return anon.AnonymizeResult(Path(output), (), (), (), 0, 0, 0)

    monkeypatch.setattr(anon, "anonymize", fake)
    args = ["anonymize", str(fresh_dataset), str(tmp_path / "o"), "--keep-device"]
    result = CliRunner().invoke(main, [*args, "--keep-descriptions"])
    assert result.exit_code == 0, result.output
    assert seen["keep_device"] and seen["keep_descriptions"]


def test_report_lines():
    """Counts, problems by series id, not converted series, skipped files and the warning."""
    result = anon.AnonymizeResult(
        output=Path("x"),
        exported=(anon.Exported((1,), 1, "a"),),
        not_exported=(anon.NotExported((4, 5), "merged file spans several subjects"),),
        not_converted=(2, 3),
        n_subjects=1,
        n_sessions=1,
        n_files_skipped=4,
    )
    assert report.anonymize_lines(result) == [
        "Exported 1 file set for 1 subject (1 session).",
        "Not exported: series #4, #5: merged file spans several subjects.",
        "Not converted, so not exported: series #2, #3.",
        "Not copied: 4 other files of the dataset (manifest, logs, README, derivatives, ...).",
        "Check the export before sharing: burned-in text and faces in the images are not removed.",
    ]
    assert not report.anonymize_ok(result)


# --- chosen pseudonyms ---------------------------------------------------------------------------


def _dataset_of(source, tmp_path: Path, *folders: str) -> Path:
    """A dataset converted from some source folders (a1, a2: subject A; b1: subject B)."""
    root, _ = source
    src = tmp_path / "some-src"
    for folder in folders:
        shutil.copytree(root / "src" / folder, src / folder)
    api.run(src, tmp_path / "dataset", log=False)
    return tmp_path / "dataset"


def _csv(tmp_path: Path, text: str, encoding: str = "utf-8") -> Path:
    path = tmp_path / "pseudonyms.csv"
    path.write_text(text, encoding=encoding)
    return path


def _stored(dataset: Path) -> manifest.AnonMapping:
    with closing(manifest.open_manifest(dataset)) as db:
        return manifest.anon_mapping(db)


class TestChosenPseudonyms:
    """Subject and session pseudonyms given by the user, on the first anonymization only."""

    def test_single_subject_labels(self, source, tmp_path):
        """Folder and file names use the chosen labels; PatientName/ID get the bare value."""
        dataset = _dataset_of(source, tmp_path, "a1")
        result = anon.anonymize(
            dataset, tmp_path / "export", subject_label="STUDY042", session_label="BASE"
        )
        assert result.ok
        assert [e.path for e in result.exported] == [
            "sub-STUDY042/ses-BASE/anat/sub-STUDY042_ses-BASE_ser-03_T1w.nii.gz"
        ]
        for document in _documents(tmp_path / "export").values():
            ds = _first(document)
            assert str(ds.PatientName) == "STUDY042"
            assert ds.PatientID == "STUDY042"
        mapping = _stored(dataset)
        assert [(s.label, s.header_value) for s in mapping.subjects.values()] == [
            ("sub-STUDY042", "STUDY042")
        ]
        assert list(mapping.sessions.values()) == ["ses-BASE"]

    def test_later_export_reuses_them(self, source, tmp_path):
        """A later export without options gives the same files."""
        dataset = _dataset_of(source, tmp_path, "a1")
        first = anon.anonymize(dataset, tmp_path / "first", subject_label="STUDY042")
        second = anon.anonymize(dataset, tmp_path / "second")
        assert _tree_hashes(first.output, skip=()) == _tree_hashes(second.output, skip=())

    def test_session_label_alone(self, source, tmp_path):
        """The subject is numbered as usual."""
        dataset = _dataset_of(source, tmp_path, "a1")
        result = anon.anonymize(dataset, tmp_path / "export", session_label="BASE")
        assert [e.path.rsplit("/", 2)[0] for e in result.exported] == ["sub-001/ses-BASE"]

    def test_subject_label_needs_one_subject(self, fresh_dataset, tmp_path):
        with pytest.raises(anon.AnonymizeError, match="exactly one subject"):
            anon.anonymize(fresh_dataset, tmp_path / "export", subject_label="STUDY042")
        assert not (tmp_path / "export").exists()
        assert _stored(fresh_dataset).is_empty()

    def test_session_label_needs_one_session(self, source, tmp_path):
        dataset = _dataset_of(source, tmp_path, "a1", "a2")
        with pytest.raises(anon.AnonymizeError, match="exactly one session"):
            anon.anonymize(dataset, tmp_path / "export", session_label="BASE")
        assert not (tmp_path / "export").exists()

    @pytest.mark.parametrize("label", ["sub-STUDY042", "STUDY_042", "", "Stüdy"])
    def test_invalid_label(self, fresh_dataset, tmp_path, label):
        with pytest.raises(anon.AnonymizeError, match="letters and digits only"):
            anon.anonymize(fresh_dataset, tmp_path / "export", subject_label=label)

    def test_refused_after_earlier_anonymization(self, fresh_dataset, tmp_path):
        """Stored pseudonyms are fixed: choosing them now is refused and changes nothing."""
        anon.anonymize(fresh_dataset, tmp_path / "first")
        before = _stored(fresh_dataset)
        table = _csv(tmp_path, f"patient_id,subject\n{ID_A},STUDY001\n{ID_B},STUDY002\n")
        for options in ({"subject_label": "X1"}, {"session_label": "X1"}, {"pseudonyms": table}):
            with pytest.raises(anon.AnonymizeError, match="anonymized before"):
                anon.anonymize(fresh_dataset, tmp_path / "again", **options)
            assert not (tmp_path / "again").exists()
        assert _stored(fresh_dataset) == before

    def test_file_and_label_not_combined(self, fresh_dataset, tmp_path):
        table = _csv(tmp_path, f"patient_id,subject\n{ID_A},STUDY001\n")
        with pytest.raises(anon.AnonymizeError, match="cannot be combined"):
            anon.anonymize(fresh_dataset, tmp_path / "export", subject_label="X1", pseudonyms=table)

    @pytest.mark.parametrize(
        ("delimiter", "encoding"), [(",", "utf-8"), (";", "utf-8-sig")], ids=["comma", "excel"]
    )
    def test_pseudonym_file(self, fresh_dataset, tmp_path, delimiter, encoding):
        """Subjects by PatientID; listed sessions as given, the others numbered; rows for
        patients not in the dataset are ignored."""
        rows = [
            ("patient_id", "subject", "session_date", "session"),
            (ID_A, "STUDY001", FIRST_DATE, "BASE"),
            (ID_A, "STUDY001", "", ""),
            (ID_B, "STUDY002", OTHER_DATE, "FU1"),
            ("SOMEONE-ELSE", "STUDY099", "", ""),
        ]
        text = "\n".join(delimiter.join(row) for row in rows) + "\n"
        result = anon.anonymize(
            fresh_dataset, tmp_path / "export", pseudonyms=_csv(tmp_path, text, encoding)
        )
        assert result.ok
        assert sorted(e.path.rsplit("/", 2)[0] for e in result.exported) == [
            "sub-STUDY001/ses-01",
            "sub-STUDY001/ses-BASE",
            "sub-STUDY002/ses-FU1",
        ]
        values = {_first(d).PatientID for d in _documents(tmp_path / "export").values()}
        assert values == {"STUDY001", "STUDY002"}
        assert sorted(s.label for s in _stored(fresh_dataset).subjects.values()) == [
            "sub-STUDY001",
            "sub-STUDY002",
        ]

    def test_pseudonym_file_subjects_only(self, fresh_dataset, tmp_path):
        table = _csv(tmp_path, f"patient_id,subject\n{ID_A},STUDY001\n{ID_B},STUDY002\n")
        result = anon.anonymize(fresh_dataset, tmp_path / "export", pseudonyms=table)
        assert sorted(e.path.rsplit("/", 2)[0] for e in result.exported) == [
            "sub-STUDY001/ses-01",
            "sub-STUDY001/ses-02",
            "sub-STUDY002/ses-01",
        ]

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            (f"patient_id,subject\n{ID_A},S1\n", "series #3: PatientID has no row"),
            (
                f"patient_id,subject\n{ID_A},S1\n{ID_B},s1\n",
                "row 3: subject pseudonym already given to another patient_id in row 2",
            ),
            (
                f"patient_id,subject\n{ID_A},S1\nSOMEONE-ELSE,S1\n",
                "row 3: subject pseudonym already given to another patient_id in row 2",
            ),
            (f"patient_id,subject\n{ID_A},S1\n{ID_B},S2\n{ID_A},S1\n", "row 4: repeats row 2"),
            (
                f"patient_id,subject,session_date,session\n{ID_A},S1,{FIRST_DATE},B\n"
                f"{ID_B},S2,,\n{ID_A},S1,{FIRST_DATE},B\n",
                "row 4: repeats row 2",
            ),
            (f"patient_id,subject\n{ID_A},S1\n{ID_A},S2\n", "row 3: another subject pseudonym"),
            (f"patient_id,subject\n{ID_A},sub-1\n", "row 2: a subject pseudonym must"),
            ("patient_id,subject\n,S1\n", "row 2: patient_id is empty"),
            (f"patient_id,subject\n{ID_A},S1,extra\n", "row 2: wrong number of fields"),
            ("id,subject\nX,Y\n", "needs the columns"),
            ("", "needs the columns"),
            (
                f"patient_id,subject,session_date,session\n{ID_A},S1,{FIRST_DATE},\n",
                "row 2: give both",
            ),
            (
                f"patient_id,subject,session_date,session\n{ID_A},S1,2024-03-11,B\n",
                "row 2: session_date is not",
            ),
            (
                f"patient_id,subject,session_date,session\n{ID_A},S1,{FIRST_DATE},B\n"
                f"{ID_A},S1,{SECOND_DATE},B\n",
                "row 3: session pseudonym used twice",
            ),
            (
                f"patient_id,subject,session_date,session\n{ID_A},S1,{FIRST_DATE},B\n"
                f"{ID_A},S1,{SECOND_DATE},b\n",
                "row 3: session pseudonym used twice",
            ),
        ],
        ids=[
            "missing-patient",
            "same-pseudonym-case",
            "same-pseudonym-other-dataset",
            "repeated-row",
            "repeated-session-row",
            "contradicting-rows",
            "prefixed",
            "empty-id",
            "extra-field",
            "wrong-columns",
            "empty-file",
            "half-session",
            "bad-date",
            "session-twice",
            "session-twice-case",
        ],
    )
    def test_pseudonym_file_refused(self, fresh_dataset, tmp_path, text, message):
        """Refused before anything is written; messages name rows and series ids, no values."""
        with pytest.raises(anon.AnonymizeError, match=message) as info:
            anon.anonymize(fresh_dataset, tmp_path / "export", pseudonyms=_csv(tmp_path, text))
        assert ID_A not in str(info.value) and ID_B not in str(info.value)
        assert not (tmp_path / "export").exists()
        assert _stored(fresh_dataset).is_empty()

    def test_pseudonym_file_needs_patient_id(self, fresh_dataset, tmp_path):
        with sqlite3.connect(fresh_dataset / manifest.MANIFEST_NAME) as db:
            db.execute("UPDATE series SET patient_id = '' WHERE id = 3")
        table = _csv(tmp_path, f"patient_id,subject\n{ID_A},S1\n{ID_B},S2\n")
        with pytest.raises(anon.AnonymizeError, match="series #3: PatientID is missing"):
            anon.anonymize(fresh_dataset, tmp_path / "export", pseudonyms=table)

    def test_two_subjects_with_one_patient_id(self, fresh_dataset, tmp_path):
        """Two dataset subjects (different names) with one PatientID cannot share a pseudonym."""
        with sqlite3.connect(fresh_dataset / manifest.MANIFEST_NAME) as db:
            db.execute("UPDATE series SET patient_id = ? WHERE id = 3", (ID_A,))
        table = _csv(tmp_path, f"patient_id,subject\n{ID_A},S1\n")
        with pytest.raises(anon.AnonymizeError, match="series #1, #3: two subjects"):
            anon.anonymize(fresh_dataset, tmp_path / "export", pseudonyms=table)
        assert not (tmp_path / "export").exists()

    def test_several_rows_per_patient_allowed(self, fresh_dataset, tmp_path):
        """A subject-only row next to session rows of the same patient is not a repeat."""
        table = _csv(
            tmp_path,
            "patient_id,subject,session_date,session\n"
            f"{ID_A},S1,,\n{ID_A},S1,{FIRST_DATE},B\n{ID_A},S1,{SECOND_DATE},F\n{ID_B},S2,,\n",
        )
        result = anon.anonymize(fresh_dataset, tmp_path / "export", pseudonyms=table)
        assert sorted(e.path.rsplit("/", 2)[0] for e in result.exported) == [
            "sub-S1/ses-B",
            "sub-S1/ses-F",
            "sub-S2/ses-01",
        ]

    @pytest.mark.parametrize(
        ("chosen", "numbered"), [("STUDY042", "sub-001"), ("001", "sub-002")], ids=["text", "001"]
    )
    def test_new_subject_after_chosen_is_numbered(self, source, tmp_path, chosen, numbered):
        """A subject added to the dataset later gets the next free number."""
        root, _ = source
        src = tmp_path / "src"
        shutil.copytree(root / "src" / "a1", src / "a1")
        api.run(src, tmp_path / "dataset", log=False)
        anon.anonymize(tmp_path / "dataset", tmp_path / "first", subject_label=chosen)
        shutil.copytree(root / "src" / "b1", src / "b1")
        api.run(src, tmp_path / "dataset", log=False)
        result = anon.anonymize(tmp_path / "dataset", tmp_path / "second")
        assert result.ok
        assert sorted(e.path.split("/")[0] for e in result.exported) == sorted(
            [f"sub-{chosen}", numbered]
        )


def test_api_chosen_pseudonyms_not_logged(source, tmp_path):
    """Neither the pseudonym file's PatientIDs nor the chosen values reach log or report."""
    dataset = _dataset_of(source, tmp_path, "a1")
    table = _csv(tmp_path, f"patient_id,subject\n{ID_A},STUDYLOGCHECK\n")
    result = api.anonymize(dataset, tmp_path / "export", pseudonyms=table)
    assert result.ok
    text = "".join(path.read_text() for path in (dataset / "logs").glob("*.jsonl"))
    text += "\n".join(report.anonymize_lines(result))
    assert "STUDYLOGCHECK" not in text and ID_A not in text


def test_cli_passes_pseudonym_options(fresh_dataset, tmp_path, monkeypatch):
    seen: list[dict] = []

    def fake(dataset, output, **options):
        seen.append(options)
        return anon.AnonymizeResult(Path(output), (), (), (), 0, 0, 0)

    monkeypatch.setattr(anon, "anonymize", fake)
    table = _csv(tmp_path, "patient_id,subject\n")
    base = ["anonymize", str(fresh_dataset), str(tmp_path / "o")]
    for extra in (["--subject-label", "S1", "--session-label", "B1"], ["--pseudonyms", str(table)]):
        result = CliRunner().invoke(main, [*base, *extra])
        assert result.exit_code == 0, result.output
    assert (seen[0]["subject_label"], seen[0]["session_label"], seen[0]["pseudonyms"]) == (
        "S1",
        "B1",
        None,
    )
    assert seen[1]["pseudonyms"] == table and seen[1]["subject_label"] is None


def test_cli_pseudonym_refusal_is_an_error_message(fresh_dataset, tmp_path):
    args = ["anonymize", str(fresh_dataset), str(tmp_path / "o"), "--subject-label", "STUDY042"]
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 1
    assert "Error: a chosen pseudonym needs a dataset with exactly one subject" in result.output
