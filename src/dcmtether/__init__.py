"""DCMtether: lossless DICOM ⇄ NIfTI round trips for MRI series (research use only).

The names in ``__all__`` are the Python API (docs/api.md); everything else is internal.
"""

from importlib.metadata import version

__version__ = version("dcmtether")

# After __version__: the modules below import it from here.
from dcmtether.api import (
    AnonymizeResult,
    ConversionResult,
    DcmResult,
    RunResult,
    ScanSummary,
    SeriesInfo,
    anonymize,
    compare,
    merge_series,
    run,
    scan,
    to_dcm,
    to_mr,
    to_nii,
    to_pmap,
    to_seg,
)
from dcmtether.convert.anonymize import AnonymizeError, Exported, NotExported
from dcmtether.convert.comparison import Difference, Report
from dcmtether.convert.forward import ConversionError, Outcome
from dcmtether.convert.manifest import ManifestError
from dcmtether.convert.merge import MergedGroup, MergeError, MergeResult
from dcmtether.convert.reverse import ReverseError
from dcmtether.core.errors import DcmtetherError
from dcmtether.core.uids import UidError
from dcmtether.derived.base import DerivedError
from dcmtether.derived.mr import DerivedMRResult
from dcmtether.derived.pmap import PmapResult
from dcmtether.derived.seg import SegResult
from dcmtether.dicom.scanning import Status
from dcmtether.dicom.tether import TetherError

__all__ = [
    "AnonymizeError",
    "AnonymizeResult",
    "ConversionError",
    "ConversionResult",
    "DcmResult",
    "DcmtetherError",
    "DerivedError",
    "DerivedMRResult",
    "Difference",
    "Exported",
    "ManifestError",
    "MergeError",
    "MergeResult",
    "MergedGroup",
    "NotExported",
    "Outcome",
    "PmapResult",
    "Report",
    "ReverseError",
    "RunResult",
    "ScanSummary",
    "SegResult",
    "SeriesInfo",
    "Status",
    "TetherError",
    "UidError",
    "__version__",
    "anonymize",
    "compare",
    "merge_series",
    "run",
    "scan",
    "to_dcm",
    "to_mr",
    "to_nii",
    "to_pmap",
    "to_seg",
]
