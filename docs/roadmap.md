# Roadmap

Ideas for later versions. Nothing here is scheduled or promised; the order is not a priority.
What works today is described in [supported inputs](supported-inputs.md).

## More inputs

- **Siemens mosaic**: unpack the tiles into slices, and pack them again for `to-dcm`.
- **Volumes that only InstanceNumber tells apart** (e.g. GE fMRI): use the instance order as a
  last-resort volume key.
- **Enhanced MR files with several image planes**: one multi-frame file whose frames lie in
  several planes, written as one NIfTI per plane. Needs a tether format that can assign single
  frames of a file to different outputs.

## More of the dataset layout

- **More datatype folders and suffixes.** Today there are `anat/` and `dwi/`. Candidates,
  following BIDS names where they fit:
  - `func/` (fMRI, `bold`), `fmap/` (field maps), `perf/` (ASL);
  - QSM/SWI: multi-echo GRE as `MEGRE` with `part-mag` / `part-phase`, scanner-reconstructed
    maps as `Chimap` / `swi`.
- **`.bval` / `.bvec` files** next to diffusion series and merged diffusion files, with the
  gradients rotated into the NIfTI frame (GE and Philips gradients are listed unconverted in
  the sidecar today). Where the DICOM has a b-matrix (listed as `DiffusionBMatrix` in the
  sidecar), also a file of its own next to the NIfTI, one row per volume; also for merged files.

## Derivatives

- Derivatives of **enhanced (multi-frame) 4D sources whose volumes are split over several
  files**, and `to-mr` from enhanced sources.
- Derivatives on a **grid other than the source's** (e.g. a cropped or resampled label map).
- **Batch derivatives**: convert everything under `dataset/derivatives/<tool>/` to SEG,
  Parametric Map or derived MR in one go.

## Working with whole datasets

- **Dataset-wide `to-dcm`**: rebuild every converted series into `OUTPUT/<series id>/`,
  optionally followed by `compare`.
- **BIDS exporter** for subsets that need strict BIDS compliance.
- **More of the anonymized export** (`anonymize` exists since #19): derivatives under
  `derivatives/` (SEG, Parametric Map, derived MR, with their references remapped like the
  series'), defacing of head MRI, and a check for burned-in text.

## Packaging

- **Docker image** that also carries dcm2niix and dciodvfy for checks.
