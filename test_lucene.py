"""Replay Lucene evidence without network, Docker or a JDK."""
import gzip
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

BENCH = Path(__file__).resolve().parent / "lucene"
EVIDENCE = BENCH / "evidence"


class LuceneEvidenceTests(unittest.TestCase):
    def replay(self, folder):
        return subprocess.run([sys.executable, BENCH / "replay.py", folder],
                              text=True, capture_output=True)

    def test_both_saved_summaries(self):
        for name in ("run-1", "run-2"):
            with self.subTest(name=name):
                folder = EVIDENCE / name
                result = self.replay(folder)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, (folder / "summary.md").read_text())

    def test_reject_bad_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "case"
            for name, change, message in [
                ("samples.csv.gz", lambda rows: rows[:-1], "Expected"),
                ("ordered.csv.gz", lambda rows: rows + [rows[-1]], "Extra rows"),
                ("samples.csv.gz", lambda rows: [rows[0], "1,2," + rows[1][4:], *rows[2:]], "Expected"),
                ("probes.csv", lambda rows: [*rows, rows[-1]], "Invalid probe"),
                ("layout.csv", lambda rows: rows[1:], "Unexpected index layout"),
                ("environment.txt", lambda rows: ["Base main\n", *rows[1:]], "Unexpected Lucene revisions"),
            ]:
                with self.subTest(name=name, message=message):
                    shutil.copytree(EVIDENCE / "run-1", folder, dirs_exist_ok=True)
                    path = folder / name
                    opener = gzip.open if name.endswith(".gz") else open
                    with opener(path, "rt") as f:
                        edited = change(f.readlines())
                    with opener(path, "wt") as f:
                        f.writelines(edited)
                    result = self.replay(folder)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(message, result.stderr)
