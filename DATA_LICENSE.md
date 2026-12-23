# Data License & Attribution / 原始观测数据许可与归属

## Scope

The MIT License in [`LICENSE`](LICENSE) applies to the **software and documentation** in this repository authored by 光年一瞬 / lightyear-moment contributors. It does **not** relicense third-party raw astronomical observations.

## Raw observations included for reproducibility

| File | Target | Source / attribution |
|---|---|---|
| `data_raw/paf_241017_160822_B02.rf` | J0437-4715 | Parkes 64 m PSRFITS observation, project `P737`, backend `Boreas`, frontend `CRYOPAF`; metadata verified from PSRFITS header and sealed stage-1 report. No original CSIRO DAP sidecar was present; collection/dataObjectId are deliberately not fabricated. |
| `pulsar_entropy/data/downloads/paf_241013_233305_B01.rf` | J1022+1001 | CSIRO Data Access Portal, collection `csiro:77994`, `dataObjectId` `2981037v001`, landing URL <https://data.csiro.au/collection/csiro:77994>. |

These raw data remain subject to the terms of the originating observatory / CSIRO Data Access Portal and the project that produced them. They are retained here only to keep the sealed experiment, SHA-256 provenance records, offline tests and demos reproducible.

## Attribution and reuse requirements

- Preserve [`PROVENANCE.md`](PROVENANCE.md), this file, the `.rf.provenance.json` sidecars and all protected SHA-256 records when redistributing the repository or archive.
- Cite CSIRO Data Access Portal / Parkes 64 m PSRFITS and the relevant collection identifiers when using or describing the observations.
- Before any commercial reuse, public mirroring outside this repository, or redistribution beyond reproducibility, verify the current CSIRO Data Access Portal terms and obtain permission where required.
- Do not represent the raw observations as authored or owned by this project, and do not use synthetic fixtures or timing residuals as substitutes for them.

## Takedown / replacement policy

If a data rights holder requests removal or modification of a raw observation file, the maintainers should replace the binary with a download/verification instruction (see `scripts/verify_observations.py` and `PROVENANCE.md`) and keep the historical SHA-256 record, rather than fabricating replacement data.

## No warranty

The raw observations are provided “as is” for reproducibility and research/educational use, without warranty of fitness for any particular purpose. See `LICENSE` for the software warranty disclaimer.