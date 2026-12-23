"""Repository-level tests for lightyear_moment v1.0.0 (仓 repositoryization)."""
import importlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import lightyear_moment
from lightyear_moment.config import (
    CSPRNG_INFO_LABEL,
    MERGE_HASH_MIX_LABEL,
    OUTPUTS_DIR,
    PACKAGE_DIR,
    PROJECT_ROOT,
    PROTECTED_ARTIFACTS,
    REPORTS_DIR,
    WHITEN_DOMAIN_LABEL,
)
from lightyear_moment.sources.base import sha256_file


class TestRepositoryization(unittest.TestCase):
    def test_version_and_identity(self):
        self.assertEqual(lightyear_moment.__version__, "1.0.0")
        self.assertEqual(lightyear_moment.__project_name__, "光年一瞬")
        self.assertEqual(lightyear_moment.__english_name__, "lightyear-moment")
        self.assertEqual(PACKAGE_DIR.name, "lightyear_moment")

    def test_legacy_package_import_alias(self):
        legacy = importlib.import_module("pulsar_entropy")
        self.assertEqual(legacy.__version__, "1.0.0")
        legacy_config = importlib.import_module("pulsar_entropy.config")
        legacy_core = importlib.import_module("pulsar_entropy.core.purify")
        canonical_config = importlib.import_module("lightyear_moment.config")
        canonical_core = importlib.import_module("lightyear_moment.core.purify")
        self.assertIs(legacy_config, canonical_config)
        self.assertIs(legacy_core, canonical_core)

    def test_legacy_cli_module_forwarding(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(PROJECT_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        for mod in ("lightyear_moment", "pulsar_entropy"):
            proc = subprocess.run(
                [sys.executable, "-m", mod, "--help"],
                cwd=str(PROJECT_ROOT), env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("lightyear-moment", proc.stdout)

    def test_new_versioned_domain_labels(self):
        self.assertTrue(WHITEN_DOMAIN_LABEL.startswith("lightyear-moment:v1:"))
        self.assertTrue(CSPRNG_INFO_LABEL.startswith("lightyear-moment:v1:"))
        self.assertTrue(MERGE_HASH_MIX_LABEL.startswith("lightyear-moment:v1:"))

    def test_public_root_mirrors_match_legacy_outputs_and_reports(self):
        legacy_root = PROJECT_ROOT / "pulsar_entropy"
        for sub, pub in (("outputs", OUTPUTS_DIR), ("reports", REPORTS_DIR)):
            legacy_dir = legacy_root / sub
            for p in sorted(legacy_dir.iterdir()):
                if not p.is_file():
                    continue
                mirror = pub / p.name
                self.assertTrue(mirror.exists(), f"missing public mirror {mirror}")
                self.assertEqual(sha256_file(p), sha256_file(mirror), f"mirror mismatch {p.name}")

    def test_required_repository_files_exist(self):
        required = [
            "README.md", "LICENSE", ".gitignore", "pyproject.toml",
            "requirements.txt", "CITATION.cff", "PROVENANCE.md", "CHANGELOG.md",
            "docs/architecture.md", "docs/data_sources.md", "docs/honesty_boundaries.md",
            "data_raw/paf_241017_160822_B02.rf",
            "pulsar_entropy/data/downloads/paf_241013_233305_B01.rf",
            "lightyear_moment/compat_pulsar_entropy.py",
            "pulsar_entropy/__init__.py", "pulsar_entropy/__main__.py",
        ]
        for rel in required:
            self.assertTrue((PROJECT_ROOT / rel).exists(), f"missing {rel}")
        pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("lightyear-moment", pyproject)
        self.assertIn('version = "1.0.0"', pyproject)
        self.assertIn('lightyear-moment = "lightyear_moment.cli:main"', pyproject)
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        soul = ("尽管宇宙有 138 亿年，尽管脉冲星向我们发射了无数次信号，"
                "但是唯有那一次跨过数亿光年，见证了我们相遇。")
        self.assertIn(soul, readme)
        self.assertIn("光年一瞬", readme)
        self.assertIn("lightyear-moment", readme)

    def test_all_protected_artifacts_unchanged_now(self):
        self.assertEqual(len(PROTECTED_ARTIFACTS), 33)
        for rel, expected in PROTECTED_ARTIFACTS.items():
            self.assertTrue((PROJECT_ROOT / rel).exists(), f"missing protected {rel}")
            self.assertEqual(sha256_file(PROJECT_ROOT / rel), expected, rel)

    def test_repo_manifest_protected_artifacts_if_present(self):
        manifest_path = REPORTS_DIR / "repo_manifest.json"
        if not manifest_path.exists():
            self.skipTest("repo_manifest.json not generated yet")
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(data["package"], "lightyear_moment")
        self.assertEqual(data["package_version"], "1.0.0")
        self.assertTrue(data["protected_artifacts"]["all_unchanged"])
        self.assertEqual(set(data["protected_artifacts"]["artifacts"]), set(PROTECTED_ARTIFACTS))
        for rel, expected in PROTECTED_ARTIFACTS.items():
            self.assertEqual(sha256_file(PROJECT_ROOT / rel), expected)


if __name__ == "__main__":
    unittest.main()