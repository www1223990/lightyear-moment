"""Shared configuration / constants for lightyear_moment (光年一瞬)."""
from __future__ import annotations

from pathlib import Path, PurePosixPath
import os

__version__ = "1.0.0"

# ---------------------------------------------------------------------------
# Paths (repository / source-checkout layout)
# ---------------------------------------------------------------------------
PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent            # repository root: lightyear-moment/
REPO_ROOT = PROJECT_ROOT

# Historical protected real source is kept at its original path inside the
# compatibility archive package ``pulsar_entropy/`` so sealed reports and
# integrity checks stay backward-compatible.
LEGACY_ARCHIVE_DIR = PROJECT_ROOT / "pulsar_entropy"
DATA_DIR = LEGACY_ARCHIVE_DIR / "data"
DOWNLOADS_DIR = DATA_DIR / "downloads"

# Public, user-facing output/report trees live at the repository root.
OUTPUTS_DIR = PROJECT_ROOT / "outputs"
REPORTS_DIR = PROJECT_ROOT / "reports"

# Existing, read-only stage-0 artifacts live at the repository root.
LEGACY_DICE_FILE = PROJECT_ROOT / "dice_output.txt"
LEGACY_REPORT_FILE = PROJECT_ROOT / "report.json"
LEGACY_VALIDATION_FILE = PROJECT_ROOT / "validation_report.json"
LEGACY_RAW_RF = PROJECT_ROOT / "data_raw" / "paf_241017_160822_B02.rf"

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
DEFAULT_OUTPUT_DIGITS = 100_000
DEFAULT_MAD_K = 4.0
# Quantisation modes for ``core.purify.purify_payload``.  The legacy mode is
# the default so existing generation pipelines and sealed outputs remain
# byte-for-byte compatible; the non-clipping modes are opt-in assessment and
# experiment options.
DEFAULT_QUANTIZATION_MODE = "legacy_int16_clip"
QUANTIZATION_MODES = ("legacy_int16_clip", "int32_diff_low8", "mod16_wrap")
MOD16_OUTPUT_MODES = ("low8", "u16le")
DEFAULT_WHITEN_CHUNK_BYTES = 64      # raw bytes consumed per SHA-256 block
DEFAULT_WHITEN_OUTPUT_BYTES = 32     # SHA-256 digest size
DEFAULT_SALT_BYTES = 32
DICE_FACES = 6
DIGIT_ACCEPT_LIMIT = 252             # 252 = 256 - (256 % 6)

# MJD / UTC helpers constant
MJD_UNIX_EPOCH = 40587.0
SECONDS_PER_DAY = 86400.0

SUPPORTED_SOURCE_SUFFIXES = (".rf", ".fits", ".fil", ".sigmf-data", ".sigmf-meta")

# ---------------------------------------------------------------------------
# Read-only historical artifacts: paths are relative to PROJECT_ROOT and MUST
# remain byte-identical to the sealed stage-0/1/2/3 records.
# ---------------------------------------------------------------------------
PROTECTED_ARTIFACTS = {
    # Stage 0
    "dice_output.txt": "fdfe5b693843e39c00909a84fff4e9afdf19b753d3f95935b16562edb5096d93",
    "report.json": "4bc08e730a3c3f61a0809a81cc4eaf5f364bf4d57b83a625b93676bb207cd143",
    "validation_report.json": "42c800e45d29ac44c5007fa87a32f04b162ff829124d6b525cc94b0a8c175c96",
    "dice_control_urandom.txt": "f9c1d9e1d431d310ae3cebe85e9fe3cdd8762d8163631096b40cb90bb23a19c9",
    # Stage 1 real primary + extra observation and source report
    "data_raw/paf_241017_160822_B02.rf": "5a9e43e56903896c4574bfbceac58fc9051ca1f2e2dfa431f51ea80a06845b3d",
    "pulsar_entropy/data/downloads/paf_241013_233305_B01.rf": "99c927e5a077a5e772b0e3e75a269e93ed2c6d0d1e7d58514655d33e735fe239",
    "pulsar_entropy/reports/stage1_sources.json": "b6a06fa82d929c3964716d55830079e3e7913c7bd6633c82d07e291566adb25b",
    # Stage 2 outputs
    "pulsar_entropy/outputs/stage2_decimal_10000.txt": "4810bc1d64aa30edcf28b944b34ba8e946547233c9a0385821cf5ef9cb65edfc",
    "pulsar_entropy/outputs/stage2_decimal_100000.txt": "9ea1128952a972236bee931054fc229fedc6943c49c2b79c38d4645e7b5cb06f",
    "pulsar_entropy/outputs/stage2_decimal_10000_csprng_expand.txt": "51f9aaafe13b976e5b1ed3faa75fe00f216fe1f62c66ce3fa62843b12ba05bfd",
    "pulsar_entropy/outputs/stage2_leading_zero_false_1000.txt": "d5c1fc151b396c5b78ba52e980b9473fcffd38d3c4f830e67a6796de032ffa0c",
    "pulsar_entropy/outputs/stage2_multisource_hashmix_1000.txt": "53340b9d8b315f0364883c755739f36b5e6d484f23245a3b007f5ec05b199124",
    "pulsar_entropy/outputs/stage2_multisource_sequential_1000.txt": "57cf17ef65b4a8b67831e4fd4ab380eb867f66d2dc66e89335fdbbfd20367eb2",
    "pulsar_entropy/outputs/stage2_range_1_100_1000.txt": "2886f055b6dfbc7be5ff93255e57a1d90ff4e13efa3d4393c0d63a999b814437",
    "pulsar_entropy/outputs/stage2_take_520_8.txt": "c40383e54096d2a7ecc4ee19650834fef93b3aa113ab8fb26135bee30e94345f",
    # Stage 2 reports
    "pulsar_entropy/reports/stage2_decimal_10000.json": "40f3990ee1361ec6489e80683748367b0d3954c1e14464b1cbb48a7b100524b9",
    "pulsar_entropy/reports/stage2_decimal_100000.json": "24e8dc3d77b3dfa4ed700f567bdd3f948a3ff002ddc5418604275cedba1710a9",
    "pulsar_entropy/reports/stage2_decimal_10000_csprng_expand.json": "68b6665bd9842a4535089c34522ba9029e297770c4a2ffaaa79f207da2c0906d",
    "pulsar_entropy/reports/stage2_leading_zero_false_1000.json": "58be8a7920b8455f5b492370e073475fbb43c10d9042f9f211b0938f8b0217e2",
    "pulsar_entropy/reports/stage2_multisource_hashmix_1000.json": "cf1bb99c7b9ddc3939f67fcd56d4600597380b57233df55fa3de670aa7aa515e",
    "pulsar_entropy/reports/stage2_multisource_sequential_1000.json": "9ad4b85fc5e2c26e01af290444ac93abd02c13f8b8b52eba1a2cf08571da0748",
    "pulsar_entropy/reports/stage2_range_1_100_1000.json": "aea5d63065d32e42c8250163e8ea9724c15b6b968831ec2b28697d6191d2a996",
    "pulsar_entropy/reports/stage2_take_520_8.json": "3c80e45283ce695d01f106b492d64b01bb54f66b202bed2bb4abcb507821155b",
    # Stage 3 outputs
    "pulsar_entropy/outputs/decimal_control_urandom.txt": "4f870915e38a1e7406c164266ddf9462606eb218cb78b1ef1a84bc11617edc99",
    "pulsar_entropy/outputs/anniversary_observed.txt": "1c4242a95bf1899ef34fbbef7f86b88b94428115c805d0993fbd3a6a8651b67c",
    "pulsar_entropy/outputs/anniversary_phase_extrapolated.txt": "619275a47c132ff1768d4881f58739ee6b1455969674194c044346bc619556ef",
    # Stage 3 reports
    "pulsar_entropy/reports/decimal_validation.json": "cbb8027cd68b232176ef6d0bf133d2d2cea9a7287e90c404ccec07211a8a15cc",
    "pulsar_entropy/reports/decimal_validation_2gram.csv": "52c80e0784158de8e468aaf86fca4e804bd939e521728a8d85938ad2aae5ff1b",
    "pulsar_entropy/reports/decimal_validation_segments.csv": "415650a822d1d5f58c5117007c4ba7d3b8e11c8afb65fc38a5a3565a1f0128dd",
    "pulsar_entropy/reports/decimal_validation_gaps.csv": "42b4f6e2afe30232824066e02103c14d8e5f94d0b61c7b5fc051785709ce993d",
    "pulsar_entropy/reports/anniversary_observed.json": "4f7aa6b441ea66247a0e955dd0bf2b36121e65f988c99c677e94fc6dcd6c2735",
    "pulsar_entropy/reports/anniversary_phase_extrapolated.json": "01d9c1f958ffc422e9112756a30eb81e58d8f88df56876f0d0430d78f8a022b6",
    "pulsar_entropy/reports/final_summary.json": "f33f10b88c9ae57b5b46e0f1081f94da077a32f2ad6759f07efd968fed6702cb",
}

# ---------------------------------------------------------------------------
# Protected-output guard helpers
# ---------------------------------------------------------------------------
def protected_path_map() -> dict[Path, str]:
    """Resolve every protected historical artifact plus its public mirror path.

    Returns mapping ``resolved_path -> repo-relative label``.  Historical files
    live under ``pulsar_entropy/outputs|reports``; their public copies live at
    repository-root ``outputs|reports`` and must be protected as well.
    """
    root = PROJECT_ROOT.resolve()
    out: dict[Path, str] = {}
    for rel in PROTECTED_ARTIFACTS:
        p = (root / rel).resolve()
        out[p] = rel
        parts = PurePosixPath(rel).parts
        if len(parts) >= 3 and parts[0] == "pulsar_entropy" and parts[1] in ("outputs", "reports"):
            mirror_rel = f"{parts[1]}/{parts[-1]}"
            out[(root / mirror_rel).resolve()] = mirror_rel
    return out


def protected_target(path: str | os.PathLike | None) -> str | None:
    """Return the repo-relative protected label if ``path`` is protected."""
    if path is None:
        return None
    try:
        rp = Path(os.path.abspath(os.fspath(path))).resolve()
    except (TypeError, OSError, ValueError):
        return None
    return protected_path_map().get(rp)


def ensure_output_writable(path: str | os.PathLike | None, *, force: bool = False,
                           label: str = "output") -> None:
    """Refuse to overwrite a protected historical artifact unless forced."""
    rel = protected_target(path)
    if rel is not None and not force:
        raise ValueError(
            f"refusing to overwrite protected historical {label} '{rel}' "
            f"(choose a new path or pass --force / allow_protected_overwrite=True)")


# ---------------------------------------------------------------------------
# Domain-separation labels (versioned v1 for the renamed release).
# Historical sealed stage-2/3 outputs used ``pulsar-entropy:v2:...`` and are
# preserved byte-for-byte; they are not regenerated or retroactively altered.
# ---------------------------------------------------------------------------
WHITEN_DOMAIN_LABEL = "lightyear-moment:v1:whiten:sha256-ctr"
CSPRNG_INFO_LABEL = "lightyear-moment:v1:csprng-expand:hkdf-sha256"
MERGE_HASH_MIX_LABEL = "lightyear-moment:v1:merge:hash-mix"

STAGE2_WHITEN_DOMAIN = WHITEN_DOMAIN_LABEL.encode("ascii")
STAGE2_CSPRNG_INFO = CSPRNG_INFO_LABEL.encode("ascii")
MERGE_HASH_MIX_DOMAIN = MERGE_HASH_MIX_LABEL.encode("ascii")

DOMAIN_LABEL_NOTE = (
    "New v1.0.0 generation uses versioned 'lightyear-moment:v1:*' domain labels. "
    "Sealed historical stage-2/3 outputs and reports were produced with the earlier "
    "'pulsar-entropy:v2:*' labels and remain untouched with their original SHA-256."
)

DEFAULT_MERGE_BLOCK_BYTES = 64
DEFAULT_WHITEN_MARGIN_BYTES = 2048
DEFAULT_CSPRNG_SEED_MIN_SAMPLES = 4096
DEFAULT_CSPRNG_SEED_MAX_SAMPLES = 262144