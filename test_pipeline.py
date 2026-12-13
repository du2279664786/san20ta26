"""End-to-end checks for partial patches and atomic publication."""

import csv
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cloud_state

MAIN = Path(__file__).with_name("main.py")


def write_csv(path, columns, rows):
    with path.open("w", newline="") as target:
        writer = csv.writer(target)
        writer.writerow(columns)
        writer.writerows(rows)


class PipelineTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.puzzles = self.directory / "puzzles.csv"
        self.baseline = self.directory / "baseline.csv"
        self.patch = self.directory / "patch.csv"
        self.output = self.directory / "out"
        self.latest = self.output / "public/latest"
        ids = [f"scored_{i:04d}" for i in range(1, 1001)]
        write_csv(self.puzzles, ("id", "starting_values", "targets", "value_limit", "registers"),
                  ((key, "[2,3]", "[6]", 20, 48) for key in ids))
        write_csv(self.baseline, ("id", "program"),
                  ((key, json.dumps([["+", 1, 1, 2], ["+", 0, 0, 3]])) for key in ids))
        write_csv(self.patch, ("id", "program"), [
            (ids[0], json.dumps([["*", 0, 1, 2]])),
            (ids[1], json.dumps([["+", 0, 0, 2]])),
            (ids[2], "not JSON"),
            (ids[3], json.dumps([["+", 1, 1, 2]])),
        ])

    def run_main(self, *extra):
        return subprocess.run([sys.executable, "-B", str(MAIN), "--puzzles", str(self.puzzles),
                               "--baseline", str(self.baseline), "--candidate", str(self.patch),
                               "--out", str(self.output), "--track", "public", *extra],
                              text=True, capture_output=True, timeout=25)

    def report(self):
        return json.loads((self.latest / "report.json").read_text())

    def test_valid_patch_rows_win_and_repeated_input_has_no_gain(self):
        run = self.run_main("--candidate", str(self.patch))
        self.assertEqual(run.returncode, 0, run.stderr)
        report = self.report()
        self.assertEqual((report["before"], report["final"], report["merge_gain"]), (2000, 1998, 2))
        self.assertEqual(report["inputs"]["rejected"], 2)
        self.assertEqual([row["id"] for row in report["changes"]], ["scored_0001", "scored_0004"])
        second = self.run_main()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.report()["merge_gain"], 0)
        self.assertEqual(self.report()["sha256"], report["sha256"])

    def test_mismatched_puzzles_preserve_previous_submission(self):
        run = self.run_main()
        self.assertEqual(run.returncode, 0, run.stderr)
        first = self.latest.resolve()
        self.puzzles.write_text(self.puzzles.read_text().replace(",20,48", ",19,48"))
        second = self.run_main()
        self.assertEqual(second.returncode, 1, second.stderr)
        self.assertIn("Previous result does not match", second.stderr)
        self.assertEqual(self.latest.resolve(), first)

    def test_cloud_checkpoint_can_resume_in_an_empty_directory(self):
        first = self.run_main()
        self.assertEqual(first.returncode, 0, first.stderr)
        checkpoint = self.directory / "checkpoint"
        cloud_state.export_state(self.output, "public", checkpoint)
        self.assertTrue(all(item.is_file() and not item.is_symlink() for item in checkpoint.iterdir()))
        restarted = self.directory / "other-runner"
        cloud_state.restore_state(restarted, "public", checkpoint)
        run = self.run_main("--out", str(restarted))
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads((restarted / "public/latest/report.json").read_text())
        self.assertEqual((report["before"], report["final"], report["merge_gain"]), (1998, 1998, 0))
        self.assertEqual(report["sha256"], self.report()["sha256"])
        (checkpoint / "submission.csv").write_text("corrupt")
        failed = self.directory / "corrupt-runner"
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            cloud_state.restore_state(failed, "public", checkpoint)
        self.assertFalse((failed / "public/latest").exists())

    def test_kaggle_dataset_zip_and_notebook_output_can_supply_a_patch(self):
        cli = self.directory / "kaggle"
        fake = cli.with_suffix(".py")
        remote_patch = self.directory / "remote-patch.csv"
        self.patch.rename(remote_patch)
        self.patch.write_text("id,program\n")
        fake.write_text(
            "import pathlib, shutil, sys, zipfile\n"
            "kind, operation, ref, *args = sys.argv[1:]\n"
            f"patch = pathlib.Path({str(remote_patch)!r})\n"
            "dest = pathlib.Path(args[args.index('-p') + 1])\n"
            "if kind == 'datasets' and operation == 'download':\n"
            "    with zipfile.ZipFile(dest / 'download.zip', 'w') as archive:\n"
            "        archive.write(patch, '../remote-answer.csv')\n"
            "elif kind == 'kernels' and operation == 'output':\n"
            "    shutil.copyfile(patch, dest / 'submission.csv')\n"
            "else:\n"
            "    sys.exit(1)\n"
        )
        cli.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, str(fake)]) + ' "$@"\n')
        cli.chmod(0o755)
        run = self.run_main("--sync", "--kaggle", str(cli), "--cache", str(self.directory / "cache"))
        self.assertEqual(run.returncode, 0, run.stderr)
        report = self.report()
        self.assertEqual(report["merge_gain"], 2)
        self.assertTrue(any(entry["source"].startswith("kernel:") for entry in report["sync"]))
        self.assertTrue(report["origins"]["scored_0001"]["source"].startswith("dataset:"))


if __name__ == "__main__":
    unittest.main()
