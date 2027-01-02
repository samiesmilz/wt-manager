"""What deleting gives back, on real files: never more than is true."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wsback as B

MB = 1 << 20


@unittest.skipUnless(sys.platform == "darwin", "APFS only")
class AtLeast(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(os.path.realpath(d.name))

    def file(self, rel, mb=2):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "wb") as f:
            f.write(os.urandom(mb * MB))
            f.flush()
            os.fsync(f.fileno())        # blocks are not given out until it lands
        return p

    def clone(self, a, rel):
        b = self.root / rel
        b.parent.mkdir(parents=True, exist_ok=True)
        if subprocess.run(["cp", "-c", str(a), str(b)], stderr=subprocess.DEVNULL).returncode:
            self.skipTest("no clones on this volume")
        return b

    def back(self, rel, **kw):
        return B.at_least([str(self.root / rel)], **kw)

    def test_a_file_of_its_own_counts_in_full(self):
        self.file("a/f")
        self.assertEqual(self.back("a"), 2 * MB)

    def test_a_clone_of_something_outside_gives_nothing_back(self):
        self.clone(self.file("main/f"), "a/f")
        self.assertEqual(self.back("a"), 0)

    def test_hard_links_count_once_and_only_when_every_name_goes(self):
        f = self.file("a/f")
        os.link(f, self.root / "a/g")
        self.assertEqual(self.back("a"), 2 * MB)
        (self.root / "store").mkdir()
        os.link(f, self.root / "store/f")
        self.assertEqual(self.back("a"), 0)

    def test_what_is_copied_out_first_is_not_promised(self):
        keep = self.file("a/.env")
        self.file("a/out")
        self.assertEqual(self.back("a", keep=[str(keep)]), 2 * MB)

    def test_a_symlink_is_never_followed(self):
        self.file("elsewhere/f")
        (self.root / "a").mkdir()
        (self.root / "a/link").symlink_to(self.root / "elsewhere")
        self.assertEqual(self.back("a"), 0)

    def test_out_of_time_or_missing_answers_low_not_wrong(self):
        self.file("a/f")
        self.assertEqual(self.back("a", deadline=time.monotonic() - 1), 0)
        self.assertEqual(self.back("gone"), 0)


if __name__ == "__main__":
    unittest.main()
