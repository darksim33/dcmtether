# Supported inputs

dcmtether never converts "best effort": every series is classified with a reason, and only
series that round-trip without guessing are converted. Reasons are printed by `scan`/`run` and
stored in the manifest.

## Converted

| Input | Notes |
|---|---|
| MR Image Storage, one regular stack | equal orientation, matrix, pixel spacing; even slice spacing (0.01 mm tolerance) |
| 4D series (multi-echo, diffusion, dynamics) | volumes at identical positions, told apart by EchoNumbers, TemporalPositionIdentifier/Index, DiffusionBValue + gradient, AcquisitionNumber, EffectiveEchoTime, ComplexImageComponent, EchoTime, InversionTime (enhanced MR: also InversionTimes) or TriggerTime (or a combination) |
| Diffusion maps calculated by the scanner (ADC, eADC, FA, trace-weighted) | stored in `dwi/` with their own suffix; colour FA maps are not converted |
| Classic diffusion with b-values only in private tags | Siemens, GE, Philips vendor tags (see [formats](formats.md#sidecar-stemjson)) |
| Series with several image planes (localizers) | one NIfTI per plane (`chunk-<n>`) if every plane is a regular stack |
| Enhanced MR (multi-frame) | geometry and per-frame values from the functional groups; one series may span several files |
| Transfer syntaxes | Implicit/Explicit VR Little Endian, Explicit VR Big Endian; lossless RLE, JPEG Lossless, JPEG-LS Lossless, JPEG 2000 Lossless (rebuilt uncompressed) |
| Rescale | uniform within each volume (may differ between volumes) |

## Not converted (reason given)

| Input | Why |
|---|---|
| Lossy JPEG / JPEG-LS near-lossless / lossy JPEG 2000 | decoders may differ: voxels are not reproducible |
| Siemens mosaic | not unpacked yet |
| Missing slices, uneven spacing, sheared stacks, mixed slice thickness | would need resampling or guessing |
| Volumes no attribute tells apart (e.g. GE fMRI) | the volume of each image would be a guess |
| Enhanced MR file whose frames lie in several image planes | a chunk is made of whole files; frames of one file cannot go to different chunks yet |
| Rescale differing within one volume | NIfTI has one scaling per volume at most |
| Mixed SOP classes, transfer syntaxes, frames of reference or studies in one series | not one image series |
| Non-MR SOP classes, colour images, Legacy Converted Enhanced MR, multi-frame classic MR | out of scope |
| Missing PatientName or StudyDate | file names are built from them |
| Header values NaN/Inf | not storable in JSON |

Some of these are on the [roadmap](roadmap.md).

## Derivatives

`to-seg`, `to-pmap` and `to-mr` take 3D and 4D sources, including merged NIfTIs that have a
`*.tether.json`. The derivative is 3D and must lie on the source NIfTI grid (for a 4D source:
its first three axes). Not supported yet:

- SEG and Parametric Map: enhanced (multi-frame) sources with a volume split over several
  files.

See [4D sources](usage.md#4d-sources).
