"""De-identification profile: the Annex E table and the two retain options (no data)."""

import pytest
from pydicom.datadict import dictionary_has_tag, tag_for_keyword

from dcmtether.dicom import deid_profile as profile

#: Elements of the 2026c table that pydicom 3.0 does not know yet; still removed by tag.
NEWER_THAN_PYDICOM = frozenset(
    {
        0x00081301,  # PrincipalDiagnosisCodeSequence
        0x00081302,  # PrimaryDiagnosisCodeSequence
        0x00081303,  # SecondaryDiagnosesCodeSequence
        0x00081304,  # HistologicalDiagnosesCodeSequence
        0x00100011,  # PersonNamesToUseSequence
        0x00100012,  # NameToUse
        0x00100013,  # NameToUseComment
        0x00100014,  # ThirdPersonPronounsSequence
        0x00100015,  # PronounCodeSequence
        0x00100016,  # PronounComment
        0x00100041,  # GenderIdentitySequence
        0x00100042,  # SexParametersForClinicalUseCategoryComment
        0x00100043,  # SexParametersForClinicalUseCategorySequence
        0x00100044,  # GenderIdentityCodeSequence
        0x00100045,  # GenderIdentityComment
        0x00100046,  # SexParametersForClinicalUseCategoryCodeSequence
        0x00100047,  # SexParametersForClinicalUseCategoryReference
        0x00102162,  # EthnicGroups
        0x0040A034,  # EffectiveStartDateTime
        0x0040A035,  # EffectiveStopDateTime
        0x0040B034,  # AnnotationDateTime
        0x0040B036,  # SegmentDefinitionDateTime
        0x0040B03B,  # MontageName
        0x0040B03F,  # MontageChannelLabel
        0x0040E012,  # DisplayURI
    }
)


def _tag(keyword: str) -> int:
    return tag_for_keyword(keyword)


class TestTable:
    """The constant itself."""

    def test_tags_known_to_pydicom(self):
        """Every tag is in the pydicom dictionary, except the documented newer ones."""
        unknown = {tag for tag in profile.ACTIONS if not dictionary_has_tag(tag)}
        assert unknown <= NEWER_THAN_PYDICOM

    def test_actions_valid(self):
        """Only the four resolved actions occur."""
        actions = {profile.REMOVE, profile.EMPTY, profile.DUMMY, profile.UID}
        assert set(profile.ACTIONS.values()) <= actions
        assert {action for _, _, action in profile.REPEATING} <= actions

    def test_no_private_tags(self):
        """The table lists public elements only; private ones are decided by the caller."""
        assert not any((tag >> 16) % 2 for tag in profile.ACTIONS)

    def test_options_are_subsets(self):
        """The retain options only name elements the table acts on."""
        assert profile.DEVICE_IDENTITY <= profile.ACTIONS.keys()
        assert profile.DESCRIPTIONS <= profile.ACTIONS.keys()


class TestAction:
    """``action`` for single tags."""

    @pytest.mark.parametrize(
        ("keyword", "expected"),
        [
            ("PatientName", "Z"),
            ("PatientID", "D"),
            ("PatientBirthDate", "Z"),
            ("PatientAge", "X"),
            ("StudyDate", "Z"),
            ("SeriesDate", "D"),
            ("AccessionNumber", "Z"),
            ("InstitutionName", "D"),
            ("StudyInstanceUID", "U"),
            ("SeriesInstanceUID", "U"),
            ("SOPInstanceUID", "U"),
            ("FrameOfReferenceUID", "U"),
            ("ReferencedImageSequence", "U"),
        ],
    )
    def test_identifying_elements(self, keyword, expected):
        """Identifying elements get the action of the standard (combined codes resolved)."""
        assert profile.action(_tag(keyword)) == expected

    @pytest.mark.parametrize(
        "keyword",
        ["SOPClassUID", "TransferSyntaxUID", "Manufacturer", "Rows", "EchoTime", "PixelData"],
    )
    def test_technical_elements_kept(self, keyword):
        """Elements outside the table are kept."""
        assert profile.action(_tag(keyword)) is None

    @pytest.mark.parametrize(
        ("tag", "expected"),
        [(0x60003000, "X"), (0x601E3000, "X"), (0x60024000, "X"), (0x50020010, "X")],
        ids=["overlay-data", "overlay-data-last-group", "overlay-comments", "curve"],
    )
    def test_repeating_groups(self, tag, expected):
        """Overlay data and comments and all curve elements match through their mask."""
        assert profile.action(tag) == expected

    def test_overlay_geometry_kept(self):
        """Overlay elements outside the table (here OverlayRows) are kept."""
        assert profile.action(0x60000010) is None

    def test_private_tag_not_decided(self):
        """Private tags are left to the caller."""
        assert profile.action(0x00191010) is None

    @pytest.mark.parametrize("keyword", ["StationName", "DeviceSerialNumber", "DeviceUID"])
    def test_keep_device(self, keyword):
        """``keep_device`` keeps device identity; without it the element is replaced."""
        assert profile.action(_tag(keyword)) is not None
        assert profile.action(_tag(keyword), keep_device=True) is None

    @pytest.mark.parametrize("keyword", ["SeriesDescription", "ProtocolName", "StudyDescription"])
    def test_keep_descriptions(self, keyword):
        """``keep_descriptions`` keeps study, series and protocol text."""
        assert profile.action(_tag(keyword)) is not None
        assert profile.action(_tag(keyword), keep_descriptions=True) is None

    @pytest.mark.parametrize("keyword", ["ImageComments", "PatientComments", "StationAETitle"])
    def test_options_never_keep_free_text_or_ae_titles(self, keyword):
        """Comments and AE titles stay removed with both options."""
        assert profile.action(_tag(keyword), keep_device=True, keep_descriptions=True) == "X"
