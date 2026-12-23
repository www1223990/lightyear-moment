# PyInstaller spec for 光年一瞬 / Lightyear Moment.
# Build (from repository root, after `pip install .[exe]`):
#   pyinstaller packaging/lightyear-moment.spec --noconfirm --clean
# Output: packaging/dist/lightyear-moment.exe (Windows) or lightyear-moment (POSIX)
# The bundle includes the real observation files and sealed protected records so
# the executable can run the offline demo and protected-hash checks out of the box.
from pathlib import Path

# SPECPATH is the directory containing this spec file (packaging/).
REPO_ROOT = Path(SPECPATH).resolve().parent


def _collect_tree(rel: str):
    """Return (absolute_source, destination_directory) pairs for PyInstaller 6.

    PyInstaller 6 treats the second ``datas`` element as a destination
    *directory* and appends the source basename, so every entry must point at
    the directory that should contain the file.
    """
    root = REPO_ROOT / rel
    items = []
    if root.is_file():
        return [(str(root), ".")]
    for p in sorted(root.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo"):
            parent = (Path(rel) / p.relative_to(root)).parent.as_posix()
            items.append((str(p), parent or "."))
    return items


datas = []
for rel in [
    "data_raw",
    "pulsar_entropy/outputs",
    "pulsar_entropy/reports",
    "pulsar_entropy/data/downloads",
    "outputs",
    "reports",
]:
    datas.extend(_collect_tree(rel))
for rel in [
    "dice_output.txt", "report.json", "validation_report.json", "dice_control_urandom.txt",
    "README.md", "LICENSE", "DATA_LICENSE.md", "NOTICE", "PROVENANCE.md", "CHANGELOG.md",
    "examples/lightyear-moment.toml", "examples/batch.toml",
]:
    p = REPO_ROOT / rel
    if p.exists():
        # PyInstaller 6 treats the second datas item as a destination directory.
        datas.append((str(p), "."))

# Exclude the precomputed release manifest itself from the bundled reports copy
# (it contains hashes of the repo, not needed at runtime and can be large).
datas = [
    (src, dst)
    for src, dst in datas
    if Path(dst, Path(src).name).as_posix() != "reports/repo_manifest.json"
]

a = Analysis(
    [str(REPO_ROOT / "packaging" / "pyinstaller_entry.py")],
    pathex=[str(REPO_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=["lightyear_moment.cli", "pulsar_entropy"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tests", "tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="lightyear-moment",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)