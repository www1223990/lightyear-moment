# Changelog

All notable changes to **光年一瞬 / Lightyear Moment** are recorded here.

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