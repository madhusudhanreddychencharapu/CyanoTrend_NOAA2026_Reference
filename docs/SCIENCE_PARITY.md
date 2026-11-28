# Science reference and parity status

## Current scientific reference

NOAA TM NOS NCCOS 366 (2026), doi:10.25923/v03z-gc36, is the current science
reference for this repository. It supersedes NOAA TM NOS NCCOS 296. Where the
code and the reference differ, the reference is the target. Section and page
numbers cited in the code are printed page numbers from TM 366.

The earlier Colab/Python notebook (v2.6.8) was only the starting point for the
pipeline. It is historical. It is not a target for new science decisions, and
the code is not required to reproduce its numbers, hashes or deviations.
Where the notebook and TM 366 disagree, TM 366 wins.

## Rules implemented from TM 366 (2026)

- Cloud mask v1.3 (Appendix B2, pp. 61-62): turbidity signal from the 442 nm
  constants; cldtmp uses cloud_albedo, with rhos_865 only where cloud_albedo is
  NaN; cldtmp is reduced by 3 x signal where the signal is positive; cloud if
  cldtmp > 0.08; scum exceptions; glint cloud if rhos_865 - cloud_albedo > 0.25.
  A negative cloud_albedo is kept as a value and is not replaced by rhos_865.
- CI clear-water correction (Section 3.1 p. 17, Eq. 7 p. 22, Appendix C2
  pp. 68-69): Kd < 0.31. Invalid Kd (rhos_885 < 0.005) is treated as non-detect.
- Turbidity screen (Appendix D p. 69): ss620 > 0 or rhos_560 < rhos_620 makes
  CI non-detect.
- Adjacency flag (Section 3.2 and Appendix B2): CI > 0 and MCI < 0, with MCI
  from Eq. 5.
- Mixed-pixel masks (Appendix B2 p. 62): land/water, dry lake, and snow/ice.
  Dry lake uses 0.15 for rhos_560 as the OLCI implementation, not the 0.015
  printed in Eq. 20 (p. 41). Mixed pixels are invalid for all products
  (Table 2 p. 34, "Invalid or mixed").

## Inputs and outputs (L2Gen and NetCDF)

rhos_443 and rhos_510 are Sentinel-3 OLCI bands. They are required inputs for
every L2Gen run, and their absence is an error, not a fallback. The pipeline
does not skip the TM 366 tests or switch to another cloud method when they are
missing. cloud_albedo is also required when CLOUD_MASK_METHOD is HABS.

Both bands are written to:

- the per-scene lake-pixel compact NetCDF (after the nine analysis bands), and
- the 300 m science share NetCDF.

The nine analysis bands are unchanged: 490, 560, 620, 665, 681, 709, 754, 865
and 885 (written as rhos_884 in L2Gen output).

The merged daily product is not changed in this revision. It is built from the
nine analysis bands. Adding rhos_443 and rhos_510 there would change the daily
format and the "all nine bands valid" rule (daily/grid.py). This is an open
decision (see below).

## Schema and configuration hash

The compact-file schema is `global-efficient-v2.6.5` (`COMPACT_SCHEMA` in
settings.py). It was bumped from v2.6.4 when rhos_443 and rhos_510 became output
bands and the TM 366 rules were applied. The schema string is part of the
processing configuration hash, so compact files written under v2.6.4 are not
reused.

The current hash for (min area 1.3, USA) is `672f84fd3512afd3`. The test
`tests/test_source_contract.py::test_configuration_hash` pins it.

## Notebook contract (historical)

`docs/notebook_function_contract.json` holds, for each copied function, three
kinds of entry:

- `sha256`: a hash of the normalized AST of the function as it is now in this
  repository. It changes whenever the function body changes.
- `notebook_sha256`: a hash of the same function as written in the notebook
  cell. It is recorded only for functions that deliberately differ from it.
- `deviation`: a text note that explains the difference. These notes are
  only in the JSON file.

Under TM 366, several functions differ from the notebook on purpose
(extract_lake_only_netcdf, the compact writer, and processing_config_hash).
Their `sha256` values no longer match, and the deviation text still refers to
TM 296. The contract test `test_notebook_function_bodies_remain_equivalent`
therefore fails for those entries. This contract is not a requirement. It is
kept only as a record of the notebook origin, and it will be updated or retired
in a separate decision (see below).

The AST hash depends on the Python version. Use Python 3.10 when checking the
contract. The container runs 3.13, so its AST results are not reliable.

## Open decisions

1. Daily product: should rhos_443 and rhos_510 be added to the daily NetCDF and
   CSV? This would change DAILY_COLUMNS.md (58 columns) and the "all nine bands
   valid" rule. Not done.
2. Notebook contract: update the three hashes and rewrite the TM 296 deviation
   text, or mark the contract test historical and retire it. Not done.
3. TM 296 wording: remove remaining TM 296 references in code and docs once
   decision 2 is made.

## Earlier notebook-era evidence (historical)

The Colab configuration hash 58f41b2c1318eaf1 was reproduced for USA, minimum
area 1.3 and the old threshold. The earlier final share writer reproduced 41
numeric reference columns for 791 shared lakes at rtol=1e-12, atol=1e-15. The
4,540 additional global lakes are Canada-labelled in the supplied older CSV.
These results are kept as history. They do not certify the current TM 366
pipeline.

No fresh Linux L2Gen run has been checked against TM 366 with these changes.
Keep L1 identity, HydroLAKES geometry and order, windows, L2 parameters,
binary, LUT and ancillary versions, and package versions aligned for end-to-end
validation. Dependencies remain version ranges. No pins or OCSSW upgrades were
introduced.

## Operational notes

Independent process per scene; windows run sequentially within a scene. One
staging download per scene, a saved queue, three attempts, a single master
writer, a previous-successful-master backup, locks and recovery, and CLI
telemetry are retained. A separate process owns each export context. Filenames,
timestamps and checksums do not match any earlier export. Native outputs stay
alongside the three-file published ZIP. An empty native scene completes without
a fabricated NetCDF or share ZIP.
