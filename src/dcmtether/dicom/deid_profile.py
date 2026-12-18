"""De-identification profile: DICOM PS3.15 Annex E, Basic Application Level Confidentiality
Profile with the Retain Device Identity and description options.

Pure header knowledge, no I/O. The table itself is in :mod:`dcmtether.dicom.deid_table`;
:mod:`dcmtether.convert.anonymize` applies the profile to tether documents.

Actions:

- ``X``: remove the element.
- ``Z``: keep the element with an empty value.
- ``D``: replace the value with a dummy (pseudonym, shifted date, placeholder) of the same VR.
- ``U``: replace the UID with a consistent new UID (same input, same output).

Elements not in the table are kept, except private elements (removed by the profile, decided
by the caller) and the repeating groups in :data:`~dcmtether.dicom.deid_table.REPEATING`
(curve and overlay data).
"""

from dcmtether.dicom.deid_table import ACTIONS, REPEATING

__all__ = [
    "ACTIONS",
    "DESCRIPTIONS",
    "DEVICE_IDENTITY",
    "DUMMY",
    "EMPTY",
    "REMOVE",
    "REPEATING",
    "UID",
    "action",
]

REMOVE = "X"
EMPTY = "Z"
DUMMY = "D"
UID = "U"

#: Retain Device Identity option (``--keep-device``): scanner and part identifiers. AE titles,
#: locations and free-text device descriptions are not part of it.
DEVICE_IDENTITY: frozenset[int] = frozenset(
    {
        0x00081010,  # StationName
        0x00160051,  # LensSerialNumber
        0x00181000,  # DeviceSerialNumber
        0x00181002,  # DeviceUID
        0x00181004,  # PlateID
        0x00181005,  # GeneratorID
        0x00181007,  # CassetteID
        0x00181008,  # GantryID
        0x00181009,  # UniqueDeviceIdentifier
        0x0018100B,  # ManufacturerDeviceClassUID
        0x00181010,  # SecondaryCaptureDeviceID
        0x00181011,  # HardcopyCreationDeviceID
        0x00185011,  # TransducerIdentificationSequence
        0x0018700A,  # DetectorID
        0x00189371,  # XRayDetectorID
        0x00203401,  # ModifyingDeviceID
        0x30080105,  # SourceSerialNumber
        0x3010001B,  # DeviceAlternateIdentifier
        0x3010002D,  # DeviceLabel
        0x30100043,  # ManufacturerDeviceIdentifier
    }
)

#: Descriptions kept with ``--keep-descriptions``: study, series and protocol text. Comments
#: (free text, often with names) are never kept.
DESCRIPTIONS: frozenset[int] = frozenset(
    {
        0x00081030,  # StudyDescription
        0x0008103E,  # SeriesDescription
        0x00082111,  # DerivationDescription
        0x00181030,  # ProtocolName
        0x00189424,  # AcquisitionProtocolDescription
        0x00400254,  # PerformedProcedureStepDescription
    }
)


def action(tag: int, *, keep_device: bool = False, keep_descriptions: bool = False) -> str | None:
    """Return the profile action for a public tag.

    Args:
        tag: The element tag as an integer (``0xGGGGEEEE``).
        keep_device: Keep the elements of :data:`DEVICE_IDENTITY`.
        keep_descriptions: Keep the elements of :data:`DESCRIPTIONS`.

    Returns:
        ``X``, ``Z``, ``D`` or ``U``, or ``None`` if the element is kept unchanged. Private
        tags return ``None`` too: the caller decides on them.
    """
    if (keep_device and tag in DEVICE_IDENTITY) or (keep_descriptions and tag in DESCRIPTIONS):
        return None
    found = ACTIONS.get(tag)
    if found is not None:
        return found
    for base, mask, repeating in REPEATING:
        if tag & mask == base:
            return repeating
    return None
