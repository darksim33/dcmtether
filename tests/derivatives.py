"""Checks for derived objects of 4D sources, independent of the code under test.

Every source image (classic) or frame (enhanced) is placed in world space: its first pixel's
NIfTI voxel tells which slice position it shows. A derived frame must reference exactly the
images/frames at its position (every volume), and nothing else.
"""

import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

import numpy as np
import pydicom

from dcmtether.dicom import frames, orientation

#: (SOPInstanceUID, 1-based frame number for multi-frame instances, else ``None``)
Ref = tuple[str, int | None]


def source_views(paths: Iterable[Path]) -> dict[Ref, pydicom.Dataset]:
    """Every source image (classic) or frame view (enhanced), keyed by its reference."""
    views: dict[Ref, pydicom.Dataset] = {}
    for path in paths:
        ds = pydicom.dcmread(path)
        if "PerFrameFunctionalGroupsSequence" in ds:
            for number, view in enumerate(frames.frame_views(ds), start=1):
                views[(ds.SOPInstanceUID, number)] = view
        else:
            views[(ds.SOPInstanceUID, None)] = ds
    return views


def series_files(dataset: Path, root: Path, series_id: int) -> list[Path]:
    """The source files of one converted series (from the manifest)."""
    with sqlite3.connect(dataset / "manifest.sqlite") as db:
        rows = db.execute("SELECT path FROM instances WHERE series_id = ?", (series_id,))
        return sorted(root / path for (path,) in rows)


def voxel(view: pydicom.Dataset, affine: np.ndarray, atol: float = 1e-2) -> tuple[int, ...]:
    """NIfTI voxel of the image's first pixel, i.e. the slice position it shows."""
    ras = orientation.LPS_TO_RAS[:3, :3] @ np.asarray(view.ImagePositionPatient, float)
    ijk = np.linalg.solve(affine[:3, :3], ras - affine[:3, 3])
    np.testing.assert_allclose(ijk, np.rint(ijk), atol=atol)
    return tuple(int(v) for v in np.rint(ijk))


def frame_references(item: pydicom.Dataset) -> set[Ref]:
    """The source images/frames one derived frame references (Derivation Image Sequence)."""
    return {
        (
            str(ref.ReferencedSOPInstanceUID),
            int(ref.ReferencedFrameNumber) if "ReferencedFrameNumber" in ref else None,
        )
        for derivation in item.DerivationImageSequence
        for ref in derivation.SourceImageSequence
    }


def check_references(
    derived: pydicom.Dataset,
    views: dict[Ref, pydicom.Dataset],
    affine: np.ndarray,
    every_position: bool = True,
) -> list[pydicom.Dataset]:
    """Every frame of ``derived`` references all source images/frames at its position.

    ``every_position``: each position has a frame (not for SEGs, which omit empty frames).
    Returns one source view per derived frame (in frame order), for value checks.
    """
    at: dict[tuple[int, ...], set[Ref]] = defaultdict(set)
    for ref, view in views.items():
        at[voxel(view, affine)].add(ref)
    assert len({len(refs) for refs in at.values()}) == 1  # every volume at every position
    shown, seen = [], set()
    for item in derived.PerFrameFunctionalGroupsSequence:
        refs = frame_references(item)
        assert refs <= views.keys()
        [position] = {voxel(views[ref], affine) for ref in refs}
        assert refs == at[position]
        seen.add(position)
        shown.append(views[min(refs, key=lambda r: (r[0], r[1] or 0))])
    if every_position:
        assert seen == set(at)
    return shown
