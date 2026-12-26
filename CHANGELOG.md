# Changelog

All notable changes to **光年一瞬 / Lightyear Moment** are recorded here.

## [Unreleased] — 2026-12-26

### Added — FAST single-pulse online source (J1922+3745)

- Added `lightyear_moment/sources/fast_public.py` (`source="fast"`): queries the public ScienceDB file-tree API for the FAST single-pulse PSRFITS dataset (DOI `10.57760/sciencedb.o00138.00019`, CC BY 4.0), selects one `formal_snr6` `.pazi` archive by filename, probes its size with a tiny GET Range request (HEAD is unsupported), and downloads **only that single file** (~16.9 MB) on demand; the full 4.27 GB dataset is never downloaded.
- Added catalog entry `J1922+3745` (alias `J1922+37`) with published FAST timing coordinates/period from Liu et al. 2026 (arXiv:2603.16145), `online_sources=["fast","csiro"]`, and `fast_dataset_id`; built-in catalog is now 137 entries (2 local + 8 historical reference + 127 public online-source entries).
- Wired `fast` through `online.resolve_online_observation`, `automation.run_job`, CLI `--source auto|csiro|nanshan|ctpa|fast`, and Studio source menus/labels. Downloaded `.pazi` files are validated by the existing PSRFITS adapter (`SRC_NAME=J1922+3745`, `TELESCOP=FAST`, 1 SUBINT, 4 Stokes, 1024 channels, 2048 phase bins), hashed locally, cached per target with a verified sidecar, and supported by offline `cache_fallback` plus single-file anniversary mode.
- Relaxed the time-slicer ISO-rounding tolerance from 1e-8 to 2e-8 days (~1.7 ms) so 1.9 s FAST archives can slice from their millisecond-rounded start timestamp without a spurious out-of-coverage error.
- Added `tests/test_fast_public.py` (7 tests) and updated catalog counts/Studio tests; full core suite: 139 tests OK, Studio: 16 tests OK.

### Added — near-real-time online mode for multisource (NMDB / GOES)

- Added `lightyear_moment/multisource/online.py`: anonymous stdlib HTTP fetching of public near-real-time feeds for `NMDB_OULU`, `NMDB_APTY`, `NMDB_NAIN` (`https://www.nmdb.eu/rt/realtime.txt`) and `GOES18_XRSB` / `GOES19_XRSB` (NOAA SWPC `xrays-1-day.json` primary/secondary), with explicit timeouts, bounded response sizes, limited retries for 429/5xx, and strict parsing/quality filtering (NMDB station + finite countrate; GOES XRS-B energy/satellite/electron contamination/finite positive flux/UTC-minute dedupe).
- Online snapshots are immutable and content-addressed under `~/LightyearMoment/multisource_online_cache/<SOURCE>/` (override with `LIGHTYEAR_MULTISOURCE_ONLINE_CACHE_DIR`, `--online-cache-dir`, or Web `online_cache_dir`): raw bytes and normalized NMDB CSV are written atomically, re-read for SHA-256 verification, recorded in `lightyear-moment.online-snapshot/v1` manifests, and reused without rewriting when the upstream bytes are unchanged. Network failures never fall back to local snapshots and never create empty cache/state directories.
- `SourceSpec` / `source_summary` now expose `data_role` (`near_real_time` for NMDB and GOES; `archive` for Parkes and IceCube), `online_supported`, `online_url`, and `online_mode_note`; requesting online mode for Parkes or IceCube is rejected explicitly.
- `load_source`, `preview_source_window`, and `generate_from_source` accept `online`, `online_cache_dir`, `online_timeout`, `online_retries`, and `fetched_at`; preview/generation results carry `data_mode`, `data_role`, coverage bounds, and full `online_fetch` provenance. Deduplication, late/revision policy (in-snapshot duplicate minute keeps last value; already-committed minutes are never re-ingested even if upstream revises them; out-of-order observations are rejected), whitening, rejection sampling, output formats, and `state_version=4` are unchanged.
- CLI `multisource` adds `--online`, `--online-cache-dir`, `--online-timeout`, `--online-retries` and prints online data mode/snapshot summaries.
- Added `tests/test_multisource_online.py` (5 tests: capability metadata/archive rejection, NMDB mock snapshot + cache reuse + incremental dedupe + preview parity, GOES quality filters, network failure no fallback/no state, invalid payload + cache tamper detection). Full core suite: `121 tests OK`.

### Added — China public pulsar sources & expanded catalog

- Added `sources/china.py` with anonymous XAO Nanshan 25 m TAP search, multi-file `.FTp` PSRFITS download/validation/cache, and NADC CTPA DR1 polarization-profile archive download/extraction; both sources verify cached file size and SHA-256 on offline fallback and record full provenance.
- Added `sources/ctpa.py` adapter (`adapter="ctpa"`) exposing CTPA DR1 `I/L/V/psi/psi_err` 2048-bin profiles as five phase-bin blocks, explicitly marked as processed integrated polarization profiles with no wall-clock time axis.
- Added `data/pulsar_catalog_extra.json` and `catalog_data.py`: 126 additional real public-source pulsars verified from XAO Nanshan (72 new objects) and CTPA DR1 (54 new profiles), bringing the offline built-in catalog to 136 entries (2 local real files + 8 historical references + 126 public online-source entries).
- Wired `--source auto|csiro|nanshan|ctpa` through CLI, `online.resolve_online_observation` and `automation.run_job`; `generate` supports Nanshan multi-file aggregation, while `anniversary` rejects aggregated Nanshan and no-time-axis CTPA inputs instead of fabricating an anchor.
- Previously catalog-only `J0534+2200` now uses Nanshan public `.FTp` files; `J2145-0750`, `J2124-3358` and expanded entries are routable to verified public online sources. Added `tests/test_china_sources.py`.

### Added — fifth-stage multi-source integration

- Imported cloud-hosted snapshots without overwriting existing files: `phase4/` (stateful five-source experiment), `icecube_random/` (real ODF files, parser/code and historical outputs), and `audit/` (fifth-stage asset/accessibility/quality audit tables, evidence, scripts and `audit/reports/`).
- Added `lightyear_moment/multisource/` implementing one persistent-state interface over 8 audited real sources: NMDB OULU/APTY/NAIN, GOES-18/19 XRS-B, Parkes J0437/J1022 PSRFITS, and IceCube ODF q/t events.
- Added per-source durable state (`state_version=4`): monotonic 64-bit block counter, pending raw/whitened bytes, processed identity set, segment records, input/output accounting; supports migration from cloud phase4 `state_version=3` state.
- Exact identity deduplication: UTC timestamps for 1-minute time series; PSRFITS file SHA-256 + SUBINT row; IceCube file SHA-256 + event index + real start tick. No interpolation, gap fill, or repeated-input padding.
- Added `InsufficientSourceData` rejection that leaves committed state untouched and logs exact batch counts; out-of-order new observations are rejected.
- Added CLI command `python -m lightyear_moment multisource` (`--list-sources`, `--source`, `--start`, `--end`, `--count`, `--ingest-only`, `--state-dir`, `--out`, `--report`).
- Multi-source persistent-state output now supports `decimal`, `dice` (legacy default), and inclusive `range` via `generate_from_source(..., out_format=..., range_min=..., range_max=...)` and CLI `--format/--range-min/--range-max`; the existing rejection-sampling helpers are reused unchanged, state availability checks are format-aware, and `preview_source_window` reports format-aware capacity estimates.
- Added `tests/test_multisource.py` (9 tests) and `scripts/verify_multisource_integration.py`; real-data verification report at `reports/phase5_multisource_verification.json`.
- Added `docs/phase5_integration.md` and `audit/README.md`.

### Preserved

- `sha256_counter_whiten_v2` block formula and `generate_dice` rejection mapping are unchanged; local pulsar pipeline v1 domain label remains `lightyear-moment:v1:whiten:sha256-ctr`.
- Multi-source state uses the legacy cloud v2 domain label explicitly so cloud counters remain continuous and the 1000-digit `NMDB_OULU` phase4 output is reproduced byte-for-byte.
- No changes to sealed historical outputs/reports or protected artifact hashes; 84 duplicate groups remain untouched.

## [1.0.0] — 2026-12-23

Consolidates stages 0–3 into a clean, transferable, release-ready repository.

### Added

- Official project identity: 中文名 **光年一瞬**, English repository **lightyear-moment**, Python package **lightyear_moment**, version **1.0.0**.
- Repository standard files: `README.md`, `LICENSE` (MIT), `.gitignore`, `pyproject.toml`, `requirements.txt`, `CITATION.cff`, `PROVENANCE.md`, `CHANGELOG.md`.
- Documentation under `docs/`: architecture, data sources, and honesty boundaries/threat model.
- Compatibility package `pulsar_entropy/` (import shim + `python -m pulsar_entropy` + console script `pulsar-entropy`) forwarding to `lightyear_moment`; historical protected data/outputs/reports remain at their original paths.
- Public root `outputs/` and `reports/` trees with historical sealed copies plus `reports/repo_manifest.json`.
- Repository/compatibility tests: legacy import/CLI aliases, versioned domain labels, protected-artifact count/hashes, public mirror equality, required docs, manifest verification.
- Release tooling: `scripts/build_repo_manifest.py`, clean delivery archive `lightyear-moment-v1.0.0.tar.gz` and `.sha256`.

### Changed

- Main package namespace renamed from `pulsar_entropy` to `lightyear_moment`; CLI help and report `package` fields updated.
- New default whitening/expansion/fusion domain-separation labels use versioned `lightyear-moment:v1:*` (`whiten`, `csprng-expand`, `merge/hash-mix`) and reports include a version note.
- Protected artifact registry expanded from the stage-2/3 23 entries to all 33 sealed historical artifacts (stage 0–3); all hashes verified unchanged.
- Final-summary test discovery now targets repository-root `tests/`.

### Hardening (priority release review)

- Added `.gitattributes` to mark raw `.rf` files as binary and protected `outputs/**`, `reports/**`, stage-0 artifacts as `-text`, preventing Windows EOL normalization from changing sealed SHA-256 values.
- Added protected-output guards across CLI/API (`ensure_output_writable`): default CLI outputs now use UTC-timestamped new filenames; explicitly targeting a protected historical artifact is refused unless `--force` / `allow_protected_overwrite=True` is supplied.
- Added `DATA_LICENSE.md` and `NOTICE` to separate MIT code licensing from third-party observation attribution/redistribution boundaries (CSIRO DAP collection `csiro:77994`, `dataObjectId 2981037v001`).
- Added metadata-only sidecar `data_raw/paf_241017_160822_B02.rf.provenance.json` for the primary J0437-4715 file, explicitly leaving CSIRO collection/dataObjectId as `null` (no fabricated provenance).
- Added `scripts/verify_observations.py` for size/SHA-256 verification of both real observations and optional hash-checked download.
- Added regression tests for `.gitattributes`, overwrite guards/default CLI paths, primary sidecar honesty, data license/NOTICE and verification script (total 74 tests).

### Catalog & UX (non-cryptographic)

- Expanded offline `BUILTIN_PULSARS` catalog from 2 to 10 real pulsars: kept the 2 local-observation sources (J0437-4715, J1022+1001) and added 8 ATNF Pulsar Catalogue v2.9.0 catalog-only reference entries (J0835-4510/Vela, J0534+2200/Crab, J1921+2153, J1713+0747, J2145-0750, J0737-3039A, J1909-3744, J2124-3358) with per-entry coordinates, periods and provenance.
- Anniversary selection now explicitly generates only from entries with a local real observation file; catalog-only higher-altitude entries are skipped and disclosed in `selected_pulsar.catalog_only_entries_skipped_above`.
- Added `python -m lightyear_moment catalog [--json]` to list catalog entries, provenance and local observation availability.
- Documented that each CLI run uses a fresh in-memory private salt, so generated streams are not reproducible across runs; added two catalog/CLI regression tests (total 76 tests).

### Source acquisition, streaming & distribution (post-1.0 extensions)

- **Source registry & downloader** (`sources/registry.py`, CLI `acquire`): built-in `SOURCE_CATALOG` for both real CSIRO files with expected sizes/SHA-256; local/cache lookup (`LIGHTYEAR_CACHE_DIR` or `.cache/lightyear-moment`), HTTP Range resume, bounded retries, size/SHA-256 verification after download, explicit 401/403/404 manual-download fallback without retry loops, `--offline` local verification, and `--install` that refuses to overwrite protected files.
- **TOML config & batch runner** (`configfile.py`, CLI `batch`, global `--config`): validated `[defaults]`/`[[jobs]]`, relative paths resolved against the config file, sequential execution, `.cache/.../batch_state.json` `--resume` cache keyed on config SHA-256/report/output (never stores salts/seeds).
- **Chunked streaming generation** (`streaming.py`, `StreamingSHA256CounterWhiten` in `core/whiten.py`): single-source PSRFITS + `direct_extract` + `sequential`; plans slice without loading payload (`slice_source(read_data=False)`), reads row-aligned chunks and incrementally whitens with the same SHA-256-CTR formula as batch; `--streaming auto|on|off`, threshold/rows options; reports `streaming.enabled`, `full_raw_payload_loaded_in_memory=false`, `salt_persisted=false`.
- **Packaging & distribution**: wheel/sdist via `python scripts/build_dist.py`, console scripts `lightyear-moment` and `pulsar-entropy`, optional extras `catalogue`/`packaging`/`exe`, `Dockerfile` + `.dockerignore`, PyInstaller one-file spec `packaging/lightyear-moment.spec` with bundled real observations and protected records.
- Added `examples/lightyear-moment.toml`, `examples/batch.toml`, `tests/test_extensions.py`; regression suite now 89 tests.
- No cryptographic claims changed: still an experimental physical-entropy RNG with the same honesty boundaries.

### Online-first auto jobs & separate Web UI

- Added `sources/online.py`: online-first CSIRO DAP source resolver supporting both exact registered records and dynamic `pulsarName` searches for arbitrary catalog pulsars; selects real raw PSRFITS files within a size cap, downloads to cache with resume/retry, computes/verifies SHA-256, records provenance from actual response fields, and never persists presigned URLs.
- Added `automation.py::run_job` and CLI `run` command: one-command workflow from online lookup/download/verification to generation/anniversary and a self-contained job folder (`result.txt`, `report.json`, `provenance.json`). Registered local/cache copies are auxiliary fallback only and are labeled via `source_status`.
- Extended `anchor.run_anniversary` with optional `pulsar_name`, `source_overrides`, and optional observer coordinates; explicit pulsar selection is recorded separately from highest-altitude selection and honours the same `observed_window` / `phase_extrapolated` rules.
- Added separate companion project `lightyear-moment-studio` (local standard-library Web UI): simple parameter form, background job progress, result preview, file links and "open output folder"; depends on the core package and contains no duplicated entropy/parser logic.
- Added 7 core tests for online resolution/auto jobs (total 96 tests) and 4 UI tests in the companion project.

### Preserved (never modified)

- Stage 0: `dice_output.txt`, `report.json`, `validation_report.json`, `dice_control_urandom.txt`.
- Stage 1: `data_raw/paf_241017_160822_B02.rf` (J0437-4715, Parkes PSRFITS), `pulsar_entropy/data/downloads/paf_241013_233305_B01.rf` (J1022+1001, CSIRO DAP `csiro:77994` / `2981037v001`), `pulsar_entropy/reports/stage1_sources.json`.
- Stage 2: all 8 outputs and 8 reports generated with historical `pulsar-entropy:v2:*` labels.
- Stage 3: 100,000-digit decimal validation report + 2-gram/segment/Gap CSVs, `os.urandom` control, anniversary observed/extrapolated outputs and reports, `final_summary.json`.
- Honesty boundaries: first-hand raw observations only (no timing residuals/synthetic/ordinary random masquerading); `.fil`/SigMF fixture-only status kept explicit; `phase_extrapolated` never presented as `observed_window`; no private salt/seed/raw payload written or printed.

### Stage history merged into 1.0.0

- Stage 0: initial dice experiment and validation on raw Parkes observation.
- Stage 1: PSRFITS parser, `.fil`/SigMF parser adapters (fixture-verified), time/length slicing, protected-source reports.
- Stage 2: purification, multi-source fusion, SHA-256/HKDF whitening, unbiased decimal/dice/range mapping, 1-based indexing, reports.
- Stage 3: decimal randomness validator suite, independent `os.urandom` control comparison, Anchor/Anniversary Mode with strict honesty boundaries, end-to-end tests and final summary.