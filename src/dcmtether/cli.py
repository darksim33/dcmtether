"""Command-line interface (see docs/usage.md): the commands of :mod:`dcmtether.api`, printed.

Output and logs never name patients, UIDs or paths: series are referred to by manifest id.
Commands that work on a dataset append structured records to ``DATASET/logs/dcmtether_<time>.jsonl``
(:mod:`dcmtether.convert.log`). The wording of the output lives in :mod:`dcmtether.report`.
"""

import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

import click
from tqdm import tqdm

from dcmtether import __version__, api, report
from dcmtether.api import ScanSummary
from dcmtether.convert.manifest import ManifestUpdate
from dcmtether.convert.merge import MergeError, parse_ids
from dcmtether.core.errors import DcmtetherError

_existing_dir = click.Path(exists=True, file_okay=False, path_type=Path)
_existing_file = click.Path(exists=True, dir_okay=False, path_type=Path)
_output_dir = click.Path(file_okay=False, path_type=Path)
_verbose = click.option("--verbose", "-v", is_flag=True, help="Also list every series.")
_bids = click.option(
    "--BIDS",
    "--bids",
    "bids",
    is_flag=True,
    help="BIDS-style file names (sub-..._ses-..._acq-..._ser-NN_<suffix>) instead of "
    "<LastnameFirstname>_<NN>_<ProtocolName>; fixed for a dataset on its first conversion.",
)
_full_name = click.option(
    "--full-name",
    "-f",
    is_flag=True,
    help="With --BIDS: the full patient name in subject labels instead of 5+5 letters (the "
    "default names always use it); fixed for a dataset on its first conversion.",
)
_body_part = click.option(
    "--body-part",
    "-b",
    is_flag=True,
    help="List every scanned series with its BodyPartExamined.",
)


def _progress(iterable: Iterable, **kwargs) -> Iterable:
    """Progress bar on stderr, only on a terminal (``TQDM_DISABLE=1`` turns it off); it is
    removed when done, so the summary on stdout reads as without it."""
    return tqdm(iterable, file=sys.stderr, leave=False, disable=None, dynamic_ncols=True, **kwargs)


#: GPL notice for --version (dcmtether is not interactive).
_NOTICE = (
    "%(prog)s %(version)s  Copyright (C) 2026 Thomas Thiel\n"
    "This program comes with ABSOLUTELY NO WARRANTY. It is free software under\n"
    "GPL-3.0-or-later, and you are welcome to redistribute it under its conditions;\n"
    "see the LICENSE file or <https://www.gnu.org/licenses/>. Research use only."
)


@contextmanager
def _errors() -> Iterator[None]:
    """Expected failures become one-line errors (exit code 1); their messages are safe."""
    try:
        yield
    except DcmtetherError as exc:
        raise click.ClickException(str(exc)) from None


def _echo(lines: list[str]) -> None:
    for line in lines:
        click.echo(line)


@click.group(help="Lossless DICOM <-> NIfTI round trips for MRI series. Research use only.")
@click.version_option(__version__, prog_name="dcmtether", message=_NOTICE)
def main() -> None:
    pass


# --- scanning and conversion -------------------------------------------------------------------


@main.command()
@click.argument("source", type=_existing_dir)
@click.argument("dataset", type=_output_dir)
@_body_part
def scan(source: Path, dataset: Path, body_part: bool) -> None:
    """Index DICOM series under SOURCE and classify them (headers only).

    Writes the manifest to the DATASET directory.
    """
    with _errors():
        summary = api.scan(source, dataset, progress=_progress)
    _echo(report.scan_lines(summary, body_part=body_part))
    click.echo("Manifest written.")


@main.command("to-nii")
@click.argument("dataset", type=_existing_dir)
@_bids
@_full_name
@_verbose
def to_nii(dataset: Path, bids: bool, full_name: bool, verbose: bool) -> None:
    """Convert scanned series in DATASET to NIfTI + tether.json.

    Converts every 'supported' or 'split' series not converted yet; failed ones are retried.
    Files are named <LastnameFirstname>_<NN>_<ProtocolName> in sub-<FullName>/ses-<StudyDate>/ (or
    BIDS-style with --BIDS). File and folder names contain patient names and study dates, so
    the dataset must not be shared as is.
    """
    with _errors():
        result = api.to_nii(dataset, bids=bids, full_name=full_name, progress=_progress)
    _echo(report.conversion_lines(result, verbose))
    if not result.ok:
        raise click.exceptions.Exit(1)


@main.command()
@click.argument("source", type=_existing_dir)
@click.option(
    "--output",
    "-o",
    "dataset",
    type=_output_dir,
    help="Dataset directory (default: SOURCE itself).",
)
@_bids
@_full_name
@_body_part
@_verbose
def run(
    source: Path,
    dataset: Path | None,
    bids: bool,
    full_name: bool,
    body_part: bool,
    verbose: bool,
) -> None:
    """Scan SOURCE and convert it into a dataset; safe to run again.

    The dataset is written into SOURCE unless --output names another directory. The first run
    creates it. Later runs (same SOURCE and output) add new series, rescan series that are not
    converted yet and retry failed ones; converted series are never touched (if their source
    files changed, that is reported).
    """

    def scanned(summary: ScanSummary, update: ManifestUpdate) -> None:
        _echo(report.update_lines(summary, update, body_part))

    with _errors():
        result = api.run(
            source,
            dataset,
            bids=bids,
            full_name=full_name,
            progress=_progress,
            _scanned=scanned,
        )
    _echo(report.conversion_lines(result.conversion, verbose))
    if not result.ok:
        raise click.exceptions.Exit(1)


def _series_ids(ctx, param, value: str | None) -> list[int] | None:
    try:
        return parse_ids(value)
    except MergeError as exc:
        raise click.BadParameter(str(exc)) from None


@main.command()
@click.argument("dataset", type=_existing_dir)
@click.option(
    "--ids",
    callback=_series_ids,
    help="Merge these series (manifest ids, e.g. 4,5,6) instead of finding groups.",
)
@click.option(
    "--in-place",
    is_flag=True,
    help="Write the merged files beside the converted series instead of derivatives/merged.",
)
@click.option(
    "--replace",
    is_flag=True,
    help="As --in-place, then remove the single series' files (only with a merged tether.json).",
)
def merge(dataset: Path, ids: list[int] | None, in_place: bool, replace: bool) -> None:
    """Merge series of one measurement into one 4D NIfTI (experimental).

    For scanners that write one series per b-value (e.g. IVIM). Without --ids, groups are found
    automatically. Writes DATASET/derivatives/merged/, or beside the converted series with
    --in-place; --replace also removes the single series. Exit code 1 if a named group was not
    merged, or a group was not replaced.
    """
    with _errors():
        result = api.merge_series(
            dataset, ids, in_place=in_place, replace=replace, progress=_progress
        )
    _echo(report.merge_lines(result))
    if not report.merge_ok(result, ids is not None):
        raise click.exceptions.Exit(1)


@main.command()
@click.argument("dataset", type=_existing_dir)
@click.argument("output", type=_output_dir)
@click.option(
    "--keep-device",
    is_flag=True,
    help="Keep device identifiers (station name, serial numbers; Retain Device Identity).",
)
@click.option(
    "--keep-descriptions",
    is_flag=True,
    help="Keep study, series and protocol descriptions (also in file names and sidecars).",
)
@click.option(
    "--subject-label",
    metavar="LABEL",
    help="Subject pseudonym instead of sub-001 (letters and digits, without 'sub-'); "
    "dataset with one subject, first anonymization only.",
)
@click.option(
    "--session-label",
    metavar="LABEL",
    help="Session pseudonym instead of ses-01 (letters and digits, without 'ses-'); "
    "dataset with one session, first anonymization only.",
)
@click.option(
    "--pseudonyms",
    type=_existing_file,
    metavar="CSV",
    help="Pseudonyms by PatientID: CSV with the columns patient_id,subject"
    "[,session_date,session]; first anonymization only.",
)
def anonymize(
    dataset: Path,
    output: Path,
    keep_device: bool,
    keep_descriptions: bool,
    subject_label: str | None,
    session_label: str | None,
    pseudonyms: Path | None,
) -> None:
    """Write a de-identified copy of DATASET into OUTPUT (new or empty folder).

    DICOM PS3.15 Annex E Basic profile; dates are moved back by a random offset per subject.
    Only the converted series are exported (NIfTI, sidecar, tether.json) under pseudonyms
    sub-001/ses-01, which the manifest keeps for later exports. On the first anonymization of
    a dataset they can be chosen instead (--subject-label/--session-label, or --pseudonyms).
    The exported tether.json files still rebuild DICOM with to-dcm. Burned-in text and faces
    in the images are not removed: check the export before sharing. Exit code 1 if a converted
    series could not be exported.
    """
    with _errors():
        result = api.anonymize(
            dataset,
            output,
            keep_device=keep_device,
            keep_descriptions=keep_descriptions,
            subject_label=subject_label,
            session_label=session_label,
            pseudonyms=pseudonyms,
            progress=_progress,
        )
    _echo(report.anonymize_lines(result))
    if not report.anonymize_ok(result):
        raise click.exceptions.Exit(1)


# --- reverse and comparison --------------------------------------------------------------------


@main.command("to-dcm")
@click.argument("nifti", type=_existing_file)
@click.argument("output", type=_output_dir)
def to_dcm(nifti: Path, output: Path) -> None:
    """Rebuild DICOM from a NIfTI file and its *.tether.json.

    Reads NIFTI (plus the matching *.tether.json next to it) and writes DICOM files to OUTPUT,
    under their original names relative to the series' source directory. Existing files are
    never overwritten.
    """
    with _errors():
        result = api.to_dcm(nifti, output)
    _echo(report.dcm_lines(result))


@main.command()
@click.argument("original", type=_existing_dir)
@click.argument("rebuilt", type=_existing_dir)
def compare(original: Path, rebuilt: Path) -> None:
    """Compare ORIGINAL and REBUILT DICOM series element by element.

    Instances are paired by SOPInstanceUID. Exit code 0 if identical, 1 if not.
    """
    result = api.compare(original, rebuilt)
    _echo(report.compare_lines(result))
    if not result.identical:
        raise click.exceptions.Exit(1)


# --- derivatives -------------------------------------------------------------------------------


def _uid_options(command):
    """``--uid-root`` / ``--uid-source`` for the commands that write derivatives."""
    command = click.option(
        "--uid-source",
        is_flag=True,
        help="Use the source series UID up to its last dot as UID root (another organisation's "
        "root; not strictly DICOM-conformant).",
    )(command)
    return click.option(
        "--uid-root",
        metavar="ROOT",
        help="Organisation UID root for the new UIDs (default: synthetic 2.25.<hash>).",
    )(command)


@main.command("to-seg")
@click.argument("nifti", type=_existing_file)
@click.argument("labels", type=_existing_file)
@click.argument("metadata", type=_existing_file)
@click.argument("output", type=click.Path(dir_okay=False, path_type=Path))
@_uid_options
def to_seg_command(
    nifti: Path,
    labels: Path,
    metadata: Path,
    output: Path,
    uid_root: str | None,
    uid_source: bool,
) -> None:
    """Write a DICOM SEG for the label map LABELS on the grid of NIFTI.

    NIFTI is a converted source (with its *.tether.json); LABELS must have the same shape and
    affine. METADATA is a dcmqi segmentation template (JSON). Writes OUTPUT (a new file).
    Research use only.
    """
    with _errors():
        result = api.to_seg(
            nifti, labels, metadata, output, uid_root=uid_root, uid_source=uid_source
        )
    _echo(report.seg_lines(result))


@main.command("to-pmap")
@click.argument("nifti", type=_existing_file)
@click.argument("map_nifti", metavar="MAP", type=_existing_file)
@click.argument("metadata", type=_existing_file)
@click.argument("output", type=click.Path(dir_okay=False, path_type=Path))
@_uid_options
def to_pmap_command(
    nifti: Path,
    map_nifti: Path,
    metadata: Path,
    output: Path,
    uid_root: str | None,
    uid_source: bool,
) -> None:
    """Write a DICOM Parametric Map for MAP (e.g. ADC, QSM) on the grid of NIFTI.

    NIFTI is a converted source (with its *.tether.json); MAP must have the same shape and
    affine. METADATA is a dcmqi parametric map template (JSON: quantity, units, method).
    Writes OUTPUT (a new file). Research use only.
    """
    with _errors():
        result = api.to_pmap(
            nifti, map_nifti, metadata, output, uid_root=uid_root, uid_source=uid_source
        )
    _echo(report.pmap_lines(result))


@main.command("to-mr")
@click.argument("nifti", type=_existing_file)
@click.argument("derivative", type=_existing_file)
@click.argument("metadata", type=_existing_file)
@click.argument("output", type=_output_dir)
@_uid_options
def to_mr_command(
    nifti: Path,
    derivative: Path,
    metadata: Path,
    output: Path,
    uid_root: str | None,
    uid_source: bool,
) -> None:
    """Write DERIVATIVE as derived MR images (one per source slice) into OUTPUT.

    Fallback for PACS without SEG/Parametric Map support. DERIVATIVE lies on the grid of
    NIFTI; METADATA is a dcmqi SEG template (label map: label values as pixels) or parametric
    map template (map: float maps are quantized to 16 bits). Research use only.
    """
    with _errors():
        result = api.to_mr(
            nifti, derivative, metadata, output, uid_root=uid_root, uid_source=uid_source
        )
    _echo(report.mr_lines(result))
