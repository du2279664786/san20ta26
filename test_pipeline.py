"""End-to-end checks for partial patches and atomic publication."""

import csv
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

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
        journal = self.output / "public" / "submissions.json"
        journal.write_text('{"kept": true}\n')
        checkpoint = self.directory / "checkpoint"
        cloud_state.export_state(self.output, "public", checkpoint)
        self.assertEqual((checkpoint / "submissions.json").read_text(), journal.read_text())
        self.assertTrue(all(item.is_file() and not item.is_symlink() for item in checkpoint.iterdir()))
        restarted = self.directory / "other-runner"
        cloud_state.restore_state(restarted, "public", checkpoint)
        self.assertEqual((restarted / "public/submissions.json").read_text(), journal.read_text())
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

    def test_slack_cohort_ranks_the_largest_gap_and_skips_the_bound(self):
        refused = subprocess.run([sys.executable, "-B", str(MAIN), "--cohort", "slack"],
                                 text=True, capture_output=True, timeout=20)
        self.assertNotEqual(refused.returncode, 0, refused.stderr)
        tools = Path(__file__).resolve().parent.parent / "tools" / "Santa_2026"
        sys.path.insert(0, str(tools))
        import search

        def puzzle(targets, seeds):
            return SimpleNamespace(targets=targets, seeds=seeds)

        puzzles = {
            "scored_0001": puzzle([6, 7, 8], [6]),
            "scored_0002": puzzle([6], []),
            "scored_0003": puzzle([6, 7], [6]),
        }
        merged = {"scored_0001": 9, "scored_0002": 1, "scored_0003": 4}
        args = SimpleNamespace(holdout=False, limit=1, offset=0)
        groups, tight = search.slack_cohort(args, puzzles, merged)
        self.assertEqual(groups["slack"], ["scored_0001"])
        self.assertEqual(tight, 1)
        args.offset = 1
        self.assertEqual(search.slack_cohort(args, puzzles, merged)[0]["slack"], ["scored_0003"])
        args.reference_lengths = {"scored_0001": 8, "scored_0003": 1}
        args.offset = 0
        self.assertEqual(search.slack_cohort(args, puzzles, merged)[0]["slack"], ["scored_0003"])
        tied = {"scored_0001": 8, "scored_0002": 1, "scored_0003": 1}
        self.assertEqual(search.slack_cohort(args, puzzles, tied)[0]["slack"], ["scored_0001"])

    def test_public_reference_cannot_replace_independent_programs(self):
        reference = self.directory / "reference.csv"
        ids = [f"scored_{i:04d}" for i in range(1, 1001)]
        write_csv(reference, ("id", "program"),
                  ((key, json.dumps([["*", 0, 1, 2]])) for key in ids))
        run = subprocess.run([sys.executable, "-B", str(MAIN), "--puzzles", str(self.puzzles),
                              "--baseline", str(self.baseline), "--reference", str(reference),
                              "--out", str(self.output), "--track", "independent"],
                             text=True, capture_output=True, timeout=25)
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads((self.output / "independent/latest/report.json").read_text())
        self.assertEqual((report["final"], report["reference_score"]), (2000, 1000))
        public = self.run_main("--reference", str(reference))
        self.assertEqual(public.returncode, 0, public.stderr)
        self.assertEqual(self.report()["final"], 1000)
        longer = self.directory / "longer.csv"
        write_csv(longer, ("id", "program"),
                  ((key, json.dumps([["+", 1, 1, 2], ["+", 0, 0, 3], ["+", 2, 3, 4]])) for key in ids))
        kept = subprocess.run([sys.executable, "-B", str(MAIN), "--puzzles", str(self.puzzles),
                               "--baseline", str(self.baseline), "--reference", str(longer),
                               "--out", str(self.directory / "kept"), "--track", "independent"],
                              text=True, capture_output=True, timeout=25)
        self.assertEqual(kept.returncode, 0, kept.stderr)
        kept_report = json.loads((self.directory / "kept/independent/latest/report.json").read_text())
        self.assertEqual((kept_report["final"], kept_report["reference_score"]), (2000, 3000))

    def test_long_candidate_preserves_a_valid_alternative(self):
        import main

        key = "scored_0001"
        puzzles = {puzzle.id: puzzle for puzzle in main.elf.read_puzzles(self.puzzles)}
        short = (("*", 0, 1, 2),)
        variant = (("+", 0, 0, 2), ("*", 0, 1, 3))
        best = {key: (short, {"source": "short"})}
        alternatives = {key: [(variant, {"source": "variant"})]}
        long = tuple(("+", 0, 0, index) for index in range(2, 9)) + (("*", 0, 1, 9),)
        main.elf.check(puzzles[key], long)
        main.offer(key, long, {"source": "long"}, puzzles, best, alternatives)
        self.assertEqual(alternatives[key], [(variant, {"source": "variant"})])

    def test_saved_submission_check_preserves_the_search_report(self):
        import main

        self.assertEqual(self.run_main().returncode, 0)
        args = SimpleNamespace(puzzles=self.puzzles)
        puzzles = {puzzle.id: puzzle for puzzle in main.elf.read_puzzles(self.puzzles)}
        original = (self.latest / "report.json").read_bytes()
        with mock.patch.object(main, "consider_submission", return_value={"status": "skipped"}) as check:
            self.assertEqual(main.submit_saved_result(args, self.latest.parent, puzzles), 0)
        check.assert_called_once()
        self.assertEqual((self.latest / "report.json").read_bytes(), original)
        (self.latest / "submission.csv").write_text("corrupt\n")
        with self.assertRaisesRegex(ValueError, "does not match"):
            main.submit_saved_result(args, self.latest.parent, puzzles)

    def test_windows_replaces_an_existing_directory_link(self):
        import main

        output = self.directory / "track"
        output.mkdir()
        old = output / "run-old"
        old.mkdir()
        (old / "submission.csv").write_text("old\n")
        latest = output / "latest"
        latest.symlink_to(old.name, target_is_directory=True)
        stage = output / "run-new"
        stage.mkdir()
        (stage / "submission.csv").write_text("new\n")
        pointer = stage.with_suffix(".link")
        with unittest.mock.patch("main.os.name", "nt"):
            main.publish_latest(pointer, stage, latest)
        self.assertEqual((latest / "submission.csv").read_text(), "new\n")
        self.assertEqual(latest.resolve(), stage.resolve())
        self.assertFalse(pointer.exists())


if __name__ == "__main__":
    unittest.main()
