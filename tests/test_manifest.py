import json
import sqlite3
from contextlib import closing

import pytest
from synthetic import SeriesSpec, make_localizer, make_series, write_series

from dcmtether import __version__
from dcmtether.convert import manifest
from dcmtether.convert.manifest import MANIFEST_NAME, SCHEMA_VERSION, write_manifest
from dcmtether.dicom.scanning import scan


@pytest.fixture
def scanned(tmp_path):
    write_series(make_series(SeriesSpec(series_number=1)), tmp_path / "src" / "patient" / "t1")
    write_series(make_localizer(), tmp_path / "src" / "patient" / "loc")
    (tmp_path / "src" / "readme.txt").write_text("not dicom")
    return scan(tmp_path / "src")


def _rows(db, sql):
    db.row_factory = sqlite3.Row
    return [dict(r) for r in db.execute(sql)]


def test_manifest_contents(tmp_path, scanned):
    path = write_manifest(tmp_path / "dataset", scanned)
    assert path == tmp_path / "dataset" / MANIFEST_NAME
    assert not path.with_suffix(".sqlite.partial").exists()

    with sqlite3.connect(path) as db:
        meta = dict(db.execute("SELECT key, value FROM meta"))
        series = _rows(db, "SELECT * FROM series ORDER BY id")
        instances = _rows(db, "SELECT * FROM instances ORDER BY path")
        skipped = _rows(db, "SELECT * FROM skipped_files")

    assert meta["schema_version"] == str(SCHEMA_VERSION)
    assert meta["tool_version"] == __version__
    assert meta["source_root"] == str((tmp_path / "src").resolve())

    assert [s["id"] for s in series] == [1, 2]
    by_dir = {s["source_dir"]: s for s in series}
    assert set(by_dir) == {"patient/t1", "patient/loc"}
    t1, loc = by_dir["patient/t1"], by_dir["patient/loc"]
    assert (t1["status"], json.loads(t1["reasons"])) == ("supported", [])
    assert loc["status"] == "split"
    assert t1["n_instances"] == 5
    assert t1["modality"] == "MR"
    assert t1["sop_class_uid"] == "1.2.840.10008.5.1.4.1.1.4"
    assert t1["transfer_syntax_uid"] == "1.2.840.10008.1.2.1"
    assert t1["manufacturer"] == "dcmtether-synthetic"
    assert t1["implementation_class_uid"]
    assert json.loads(t1["geometry"])["n_positions"] == 5

    assert len(instances) == 8
    assert {i["path"] for i in instances if i["series_id"] == t1["id"]} == {
        f"patient/t1/IM_000{n}" for n in range(1, 6)
    }
    assert skipped == [{"path": "readme.txt", "reason": "not a DICOM file"}]


def test_series_uid_is_unique(tmp_path, scanned):
    scanned.series.append(scanned.series[0])
    with pytest.raises(sqlite3.IntegrityError):
        write_manifest(tmp_path / "dataset", scanned)
    assert not (tmp_path / "dataset" / MANIFEST_NAME).exists()


def test_existing_manifest_is_never_overwritten(tmp_path, scanned):
    path = write_manifest(tmp_path / "dataset", scanned)
    before = path.read_bytes()
    with pytest.raises(FileExistsError, match=r"^manifest already exists in DATASET$"):
        write_manifest(tmp_path / "dataset", scanned)
    assert path.read_bytes() == before


def test_upgrade_from_v2_moves_outputs(tmp_path):
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    with closing(sqlite3.connect(dataset / MANIFEST_NAME)) as db, db:
        db.executescript(manifest._SCHEMA_V1)
        db.executescript(manifest._UPGRADES[2])
        db.execute("INSERT INTO meta VALUES ('schema_version', '2')")
        db.execute(
            "INSERT INTO series (id, series_instance_uid, status, reasons, n_instances, "
            "source_dir, geometry, nifti_path, tether_path, sidecar_path, conversion_status) "
            "VALUES (1, '2.25.1', 'supported', '[]', 5, 'a', '{}', 'x.nii.gz', 'x.tether.json', "
            "'x.json', 'converted')"
        )
    db = manifest.open_manifest(dataset)
    try:
        outputs = _rows(db, "SELECT * FROM outputs")
        columns = {r["name"] for r in _rows(db, "PRAGMA table_info(series)")}
    finally:
        db.close()
    assert outputs == [
        {
            "series_id": 1,
            "chunk": 1,
            "nifti_path": "x.nii.gz",
            "tether_path": "x.tether.json",
            "sidecar_path": "x.json",
            "n_volumes": 1,
        }
    ]
    assert "nifti_path" not in columns
    assert {"conversion_status", "merged_into"} <= columns


def test_a_converted_series_cannot_be_marked_failed(tmp_path):
    write_series(make_series(), tmp_path / "src")
    dataset = tmp_path / "dataset"
    write_manifest(dataset, scan(tmp_path / "src"))
    db = manifest.open_manifest(dataset)
    try:
        output = manifest.Output(1, "a.nii.gz", "a.tether.json", "a.json", 1)
        names = manifest.Names("Sub", "20260101", "stem", None, "P1", "Sub")
        manifest.record_converted(db, 1, names, [output])
        manifest.record_failed(db, 1, "cannot read header")
        assert _rows(db, "SELECT conversion_status, conversion_error FROM series") == [
            {"conversion_status": "converted", "conversion_error": None}
        ]
        assert len(_rows(db, "SELECT * FROM outputs")) == 1
    finally:
        db.close()


def _schema_6(dataset):
    """A manifest as dcmtether wrote it before anonymized exports (schema 6)."""
    dataset.mkdir()
    with closing(sqlite3.connect(dataset / MANIFEST_NAME)) as db, db:
        db.executescript(manifest._SCHEMA_V1)
        for version in range(2, 7):
            db.executescript(manifest._UPGRADES[version])
        db.execute("INSERT INTO meta VALUES ('schema_version', '6')")


#: Synthetic pseudonyms; the dataset labels are made up as well.
MAPPING = manifest.AnonMapping(
    key=bytes(range(32)),
    subjects={
        "SubjectA": manifest.AnonSubject("sub-001", 400),
        "SubjectB": manifest.AnonSubject("sub-002", 35),
    },
    sessions={("SubjectA", "s1"): "ses-01", ("SubjectA", "s2"): "ses-02"},
)


class TestAnonMapping:
    """Schema 7: pseudonyms of anonymized exports."""

    def test_upgrade_from_v6_adds_empty_tables(self, tmp_path):
        """An old manifest gets the tables, empty, and no key."""
        _schema_6(tmp_path / "dataset")
        with closing(manifest.open_manifest(tmp_path / "dataset")) as db:
            version = db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            mapping = manifest.anon_mapping(db)
        assert version[0] == "7"
        assert mapping == manifest.AnonMapping()

    def test_new_manifest_has_the_tables(self, tmp_path, scanned):
        """New manifests reach schema 7 through the same upgrade."""
        write_manifest(tmp_path / "dataset", scanned)
        with closing(manifest.open_manifest(tmp_path / "dataset")) as db:
            assert manifest.anon_mapping(db) == manifest.AnonMapping()

    def test_stored_and_read_back(self, tmp_path):
        """Key, subjects and sessions come back as stored, also after reopening."""
        _schema_6(tmp_path / "dataset")
        with closing(manifest.open_manifest(tmp_path / "dataset")) as db:
            manifest.add_anon_mapping(db, MAPPING)
        with closing(manifest.open_manifest(tmp_path / "dataset")) as db:
            assert manifest.anon_mapping(db) == MAPPING

    def test_chosen_pseudonym_keeps_its_header_value(self, tmp_path):
        """A chosen pseudonym stores the PatientName/ID value; numbered ones use the label."""
        _schema_6(tmp_path / "dataset")
        chosen = manifest.AnonMapping(
            key=bytes(32),
            subjects={"SubjectA": manifest.AnonSubject("sub-STUDY042", 12, "STUDY042")},
        )
        with closing(manifest.open_manifest(tmp_path / "dataset")) as db:
            manifest.add_anon_mapping(db, chosen)
        with closing(manifest.open_manifest(tmp_path / "dataset")) as db:
            stored = manifest.anon_mapping(db)
        assert stored == chosen
        assert stored.subjects["SubjectA"].patient_value == "STUDY042"
        assert MAPPING.subjects["SubjectA"].patient_value == "sub-001"

    def test_is_empty(self):
        assert manifest.AnonMapping().is_empty()
        assert not manifest.AnonMapping(key=bytes(32)).is_empty()
        assert not MAPPING.is_empty()

    def test_later_export_adds_entries(self, tmp_path):
        """A second call adds new subjects and sessions without a key."""
        _schema_6(tmp_path / "dataset")
        later = manifest.AnonMapping(
            subjects={"SubjectC": manifest.AnonSubject("sub-003", 90)},
            sessions={("SubjectA", "s3"): "ses-03"},
        )
        with closing(manifest.open_manifest(tmp_path / "dataset")) as db:
            manifest.add_anon_mapping(db, MAPPING)
            manifest.add_anon_mapping(db, later)
            stored = manifest.anon_mapping(db)
        assert stored.key == MAPPING.key
        assert stored.subjects == MAPPING.subjects | later.subjects
        assert stored.sessions == MAPPING.sessions | later.sessions

    @pytest.mark.parametrize(
        "clash",
        [
            manifest.AnonMapping(key=bytes(32)),
            manifest.AnonMapping(subjects={"SubjectA": manifest.AnonSubject("sub-009", 1)}),
            manifest.AnonMapping(subjects={"SubjectC": manifest.AnonSubject("sub-001", 1)}),
            manifest.AnonMapping(sessions={("SubjectA", "s1"): "ses-09"}),
            manifest.AnonMapping(sessions={("SubjectA", "s9"): "ses-01"}),
        ],
        ids=["second-key", "subject-again", "label-taken", "session-again", "session-label-taken"],
    )
    def test_stored_entries_never_replaced(self, tmp_path, clash):
        """A clash with a stored entry is refused and nothing of the call is stored."""
        _schema_6(tmp_path / "dataset")
        partly_new = manifest.AnonMapping(
            key=clash.key,
            subjects={"SubjectD": manifest.AnonSubject("sub-004", 7), **clash.subjects},
            sessions=clash.sessions,
        )
        with closing(manifest.open_manifest(tmp_path / "dataset")) as db:
            manifest.add_anon_mapping(db, MAPPING)
            with pytest.raises(manifest.ManifestError, match="cannot be replaced"):
                manifest.add_anon_mapping(db, partly_new)
            assert manifest.anon_mapping(db) == MAPPING
