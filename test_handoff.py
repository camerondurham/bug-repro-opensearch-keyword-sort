"""Offline checks for Lucene handoff evidence. No Java or network required."""
import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lucene.handoff import plot, replay

HERE = Path(replay.__file__).resolve().parent
EVIDENCE = HERE / "evidence"


class RetainedEvidenceTest(unittest.TestCase):
    @unittest.skipUnless(EVIDENCE.exists(), "No saved run")
    def test_saved_report_and_harness(self):
        self.assertEqual(replay.report(EVIDENCE), (EVIDENCE / "summary.md").read_text())
        self.assertEqual(plot.plot(EVIDENCE), (HERE / "pairs.svg").read_text())
        sources = json.loads((EVIDENCE / "environment.json").read_text())["source_sha256"]
        for name in ("Pages.java", "run.py", "fallback.patch", "../run.sh"):
            path = HERE / name
            self.assertEqual(sources[path.name], sha256(path.read_bytes()).hexdigest(), name)


class HandoffReplayTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        tiny = patch.multiple(replay, ROUNDS=2, BATCHES=2, WARM=1, CHECKED=48000)
        tiny.start()
        self.addCleanup(tiny.stop)
        probes = ["arm,case,starts,updates,jumps,handoffs,opens,comparisons,digest"]
        forks = ["round,position,arm,checked,gcs,gc_ms,jit_ms,steal_pct,throttled_us"]
        samples = ["round,position,arm,case,batch,wall_ns,cpu_ns,bytes"]
        for arm in ("pr", "fallback"):
            for case in replay.CASES:
                counters = "0,0,0,0,0,500"
                if case == "switch":
                    counters = "0,0,0,0,2000,98304" if arm == "pr" else "4,12,4,4,2000,49152"
                probes.append(f"{arm},{case},{counters}," + "a" * 64)
        # The median paired ratio is 1.25. Dividing the two medians would give 1.
        for r, pos, arm, ns in [(1, 1, "pr", 8000), (1, 2, "fallback", 4000),
                                (2, 1, "fallback", 8000), (2, 2, "pr", 4000)]:
            forks.append(f"{r},{pos},{arm},48000,0,0,12,1.5,0")
            for b in range(2):
                i = r + b - 1
                for case in replay.CASES[i:] + replay.CASES[:i]:
                    samples.append(f"{r},{pos},{arm},{case},{b},{ns},800,1024")
        (self.root / "forks.csv").write_text("\n".join(forks))
        (self.root / "probes.csv").write_text("\n".join(probes))
        with gzip.open(self.root / "samples.csv.gz", "wt") as f:
            f.write("\n".join(samples))
        self.env = {
            **replay.PINS, "smoke": False, "throttle_available": False,
            "state_class_sha256": {name: str(i) * 64 for i, name in enumerate(
                                   ("pr", "fallback", "probe-pr", "probe-fallback"))},
            "source_sha256": {**replay.INPUTS, "plain.tsv": "a" * 64, "shuffled.tsv": "a" * 64},
        }
        self.seal()

    def seal(self):
        (self.root / "environment.json").write_text(json.dumps(self.env))
        manifest = "".join(f"{sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
                           for p in self.root.iterdir() if p.name not in ("SHA256SUMS", "summary.md"))
        (self.root / "SHA256SUMS").write_text(manifest)

    def test_paired_summary_and_checksums(self):
        text = replay.report(self.root)
        self.assertIn("| plain | 1.5 | 1.5 | 1.250 | 0.500–2.000 | 1/2 |", text)
        self.assertEqual(plot.plot(self.root).count(">+25.0%</text>"), len(replay.CASES))
        self.assertIn("throttling was unavailable", text)
        (self.root / "summary.md").write_text(text + "changed")
        with self.assertRaisesRegex(ValueError, "Saved summary"):
            replay.report(self.root)
        (self.root / "forks.csv").write_text("")
        with self.assertRaisesRegex(ValueError, "checksum"):
            replay.report(self.root)

    def test_required_files(self):
        (self.root / "SHA256SUMS").unlink()
        with self.assertRaisesRegex(ValueError, "Missing SHA256SUMS"):
            replay.report(self.root)
        (self.root / "probes.csv").unlink()
        self.seal()
        with self.assertRaisesRegex(ValueError, "Incomplete evidence"):
            replay.report(self.root)

    def test_invalid_environment(self):
        for obj, key, value, problem in [
            (self.env, "smoke", True, "Full benchmark"),
            (self.env, "pr", "main", "Lucene revisions"),
            (self.env["state_class_sha256"], "probe-pr", "0" * 64, "comparator hashes"),
            (self.env["source_sha256"], "shuffled.tsv", "b" * 64, "Unmatched shuffled input"),
        ]:
            with self.subTest(problem=problem), patch.dict(obj, {key: value}):
                self.seal()
                with self.assertRaisesRegex(ValueError, problem):
                    replay.report(self.root)

    def test_matched_controls_use_same_oracle(self):
        path = self.root / "probes.csv"
        rows = path.read_text().splitlines()
        path.write_text("\n".join(r.replace("a" * 64, "b" * 64) if ",exact," in r else r for r in rows))
        self.seal()
        with self.assertRaisesRegex(ValueError, "Unmatched shuffled oracles"):
            replay.report(self.root)

    def test_invalid_rows(self):
        for name, before, after, problem in [
            ("forks.csv", "2,1,fallback", "2,1,pr", "Expected fork"),
            ("forks.csv", "48000", "47999", "Invalid check count"),
            ("samples.csv.gz", "plain,0", "source,0", "Expected sample"),
            ("samples.csv.gz", "8000,800", "0,800", "Invalid measurement"),
            ("probes.csv", "a" * 64, "b" * 64, "Oracle differs"),
            ("probes.csv", "4,12,4,4", "4,12,4,0", "positive control"),
            ("probes.csv", "exact,0,0,0,0,0", "exact,0,0,0,0,1", "exact counts"),
        ]:
            with self.subTest(problem=problem):
                path = self.root / name
                original = path.read_bytes()
                opener = gzip.open if name.endswith(".gz") else open
                with opener(path, "rt") as f:
                    rows = f.read()
                with opener(path, "wt") as f:
                    f.write(rows.replace(before, after, 1))
                self.seal()  # Check the content even if the manifest was regenerated.
                with self.assertRaisesRegex(ValueError, problem):
                    replay.report(self.root)
                path.write_bytes(original)
