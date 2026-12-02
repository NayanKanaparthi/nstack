"""Issue 27: never delete or overwrite anything that existed before this build, enforced at the merge.

Real git projects in /tmp (tests_v2/v3b_support.py), a real build, the real owner approval, the real contract gate
and the real driver's merge (drive._Driver.merge_and_test through tests_v2/v3_engine_probe.py, which takes the real
steps one at a time). The probe hands the merge the piece's changed files directly, so these tests reach the
merge's own guard even though the driver's own-files check would usually stop the round first.
"""

import unittest

from tests_v2 import v3b_support as sup
from tests_v2.test_v3_rt3_merge import probe

NOTES = "These notes were here before the build.\n"


class Base(unittest.TestCase):
    def project(self):
        project = sup.Project("fx-x3-", pieces=("price",))
        self.addCleanup(project.close)
        (project.repo / "NOTES.md").write_text(NOTES)
        sup.git(project.repo, "add", "-A")
        sup.git(project.repo, "commit", "-q", "-m", "a file the owner had before the build")
        project.new_build()
        self.assertEqual(project.approve().returncode, 0)
        return project

    def assert_kept(self, project, out, words):
        self.assertTrue(out["gate"]["ok"], out["gate"])
        self.assertEqual(out["merged"], [], "a merge that removes or replaces a file from before the build went through")
        refused = out["verdicts"][-1]
        self.assertEqual(refused["verdict"], "rejected")
        said = " ".join(refused["sent_back"])
        self.assertIn("KEEP", said)
        self.assertIn("NOTES.md (%s)" % words, said)
        self.assertEqual(sup.git(project.repo, "show", "HEAD:NOTES.md").stdout, NOTES)


class KeepWhatWasThere(Base):
    def test_a_merge_that_deletes_a_file_from_before_the_build_is_refused(self):
        project = self.project()
        out = probe(project, files={"price.py": sup.PRICE_GOOD}, delete=["NOTES.md"], gate=True)
        self.assert_kept(project, out, "deleted")

    def test_a_merge_that_replaces_a_file_from_before_the_build_is_refused(self):
        project = self.project()
        out = probe(project, files={"price.py": sup.PRICE_GOOD, "NOTES.md": "overwritten\n"}, gate=True)
        self.assert_kept(project, out, "replaced")
        project2 = self.project()
        out = probe(project2, files={"price.py": sup.PRICE_GOOD}, links={"NOTES.md": "price.py"}, gate=True)
        self.assert_kept(project2, out, "replaced")

    def test_files_the_piece_owns_and_files_the_build_made_still_merge(self):
        project = self.project()
        out = probe(project, files={"price.py": sup.PRICE_GOOD}, gate=True)
        self.assertEqual(len(out["merged"]), 1, out)
        self.assertTrue(project.main_has("NOTES.md"))


if __name__ == "__main__":
    unittest.main()
