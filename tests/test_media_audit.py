import os
import tempfile
import unittest
from pathlib import Path

from servarr_bootstrap.media_audit import audit_cross_seed_links


class MediaAuditTests(unittest.TestCase):
    def test_audit_ignores_managed_and_recent_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            stale = root / "stale.mkv"
            managed = root / "managed.mkv"
            for path in (stale, managed):
                path.write_bytes(b"data")
            now = max(stale.stat().st_ctime, managed.stat().st_ctime) + 7200

            result = audit_cross_seed_links(root, {managed}, minimum_age_hours=1, now=now)

            self.assertEqual(result.stale_files, (stale,))
            self.assertEqual(result.logical_bytes, 4)
            self.assertEqual(result.recoverable_bytes, 4)

    def test_audit_ignores_recent_links(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            recent = root / "recent.mkv"
            recent.write_bytes(b"data")

            result = audit_cross_seed_links(
                root,
                set(),
                minimum_age_hours=1,
                now=recent.stat().st_ctime + 60,
            )

            self.assertEqual(result.stale_files, ())

    def test_recoverable_size_counts_inode_only_when_all_links_are_stale(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            stale = root / "stale.mkv"
            outside = root.parent / f"{root.name}-managed.mkv"
            stale.write_bytes(b"payload")
            os.link(stale, outside)
            try:
                result = audit_cross_seed_links(
                    root,
                    {outside},
                    minimum_age_hours=1,
                    now=stale.stat().st_ctime + 7200,
                )
            finally:
                outside.unlink(missing_ok=True)

            self.assertEqual(result.logical_bytes, 7)
            self.assertEqual(result.recoverable_bytes, 0)


if __name__ == "__main__":
    unittest.main()
