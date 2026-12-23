import unittest

from lightyear_moment.config import PROJECT_ROOT, PROTECTED_ARTIFACTS
from lightyear_moment.sources.base import sha256_file


class TestLegacyArtifactsUntouched(unittest.TestCase):
    """Stage-0 deliverables must remain byte-identical after stage-1 work."""

    def test_protected_artifacts_hashes(self):
        for rel, expected in PROTECTED_ARTIFACTS.items():
            p = PROJECT_ROOT / rel
            self.assertTrue(p.exists(), f"missing protected artifact: {p}")
            self.assertEqual(sha256_file(str(p)), expected, f"{rel} was modified!")


if __name__ == "__main__":
    unittest.main()