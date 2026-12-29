# pylint: disable=missing-module-docstring,missing-class-docstring,missing-function-docstring

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import fsstats


class HistogramTests(unittest.TestCase):
    def test_logarithmic_buckets_and_weighted_values(self):
        histogram = fsstats.Histogram(0, 1, log_increment=1, integer_values=False)
        histogram.add(0.5)
        histogram.add(2)
        histogram.add(8, 2)

        self.assertEqual(histogram.bucket_counts, {0: 1, 1: 1, 3: 2})
        self.assertEqual(histogram.count, 4)
        self.assertEqual(histogram.total_value, 18.5)
        self.assertEqual(histogram.bucket_minimum(3), 8)

    def test_csv_output_handles_zero_weighted_total(self):
        histogram = fsstats.Histogram(0, 1, log_increment=1, integer_values=False)
        histogram.add(0)
        histogram.add(5, 0)
        output = io.StringIO()

        histogram.write_csv(output, "example", "KB")

        self.assertIn("histogram,example\n", output.getvalue())
        self.assertIn("0,2,1,1.000000,1.000000,0.000000,0.000000,0.000000", output.getvalue())
        self.assertNotIn("\n4,8,0,", output.getvalue())


class CommandLineTests(unittest.TestCase):
    def test_scan_writes_csv_and_json_checkpoint_and_can_resume(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "tree"
            root.mkdir()
            (root / "small.txt").write_bytes(b"abc")
            checkpoint = Path(temporary) / "scan.json"
            first_csv = Path(temporary) / "first.csv"
            resumed_csv = Path(temporary) / "resumed.csv"
            script = Path(fsstats.__file__)

            first = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "-i",
                    "0",
                    "-c",
                    str(checkpoint),
                    "-o",
                    str(first_csv),
                    str(root),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            stored = json.loads(checkpoint.read_text(encoding="utf-8"))
            self.assertEqual(stored["format"], "fsstats-python-checkpoint")
            self.assertIn("histograms", stored)
            self.assertIn("file size", first_csv.read_text(encoding="utf-8"))

            resumed = subprocess.run(
                [
                    sys.executable,
                    str(script),
                    "-r",
                    str(checkpoint),
                    "-i",
                    "0",
                    "-o",
                    str(resumed_csv),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            self.assertIn("Loaded checkpoint", resumed.stdout)
            first_rows = [
                line
                for line in first_csv.read_text(encoding="utf-8").splitlines()
                if not line.startswith("Filesystem ")
            ]
            resumed_rows = [
                line
                for line in resumed_csv.read_text(encoding="utf-8").splitlines()
                if not line.startswith("Filesystem ")
            ]
            self.assertEqual(first_rows, resumed_rows)

    def test_hardlinked_file_is_counted_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "tree"
            root.mkdir()
            original = root / "original"
            original.write_bytes(b"content")
            alias = root / "alias"
            try:
                os.link(original, alias)
            except OSError as error:
                self.skipTest(f"cannot create hard link: {error}")
            output = Path(temporary) / "report.csv"
            result = subprocess.run(
                [
                    sys.executable,
                    str(Path(fsstats.__file__)),
                    "-i",
                    "0",
                    "-o",
                    str(output),
                    str(root),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Skipped 1 duplicate hardlinked files", result.stdout)
            report = output.read_text(encoding="utf-8")
            self.assertIn("count,1,items", report)

    def test_symlink_to_directory_is_not_traversed(self):
        if not hasattr(os, "symlink"):
            self.skipTest("symbolic links are unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "tree"
            target = Path(temporary) / "target"
            root.mkdir()
            target.mkdir()
            (target / "must_not_be_seen").write_text("x", encoding="utf-8")
            try:
                os.symlink(target, root / "shortcut", target_is_directory=True)
            except OSError as error:
                self.skipTest(f"cannot create symbolic link: {error}")
            output = Path(temporary) / "report.csv"
            result = subprocess.run(
                [
                    sys.executable,
                    str(Path(fsstats.__file__)),
                    "-i",
                    "0",
                    "-o",
                    str(output),
                    str(root),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = output.read_text(encoding="utf-8")
            self.assertIn("symlink target length", report)
            self.assertNotIn("must_not_be_seen", report)


if __name__ == "__main__":
    unittest.main()
