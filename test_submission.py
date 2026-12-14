"""Check upload decisions without using an actual Kaggle submission."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import submission


class SubmissionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name)
        self.csv = self.output / "submission.csv"
        self.csv.write_text("id,program\n")
        self.report = {"track": "independent", "puzzles_sha256": submission.OFFICIAL_PUZZLES_SHA256,
                       "sha256": "d" * 64, "final": 120000}
        self.history = json.dumps([{"publicScore": "121000.000", "status": "complete"}])
        self.quota = '{"numAllowedNow": 2}'

    def consider(self, submit=True):
        return submission.consider_submission(
            SimpleNamespace(submit=submit), self.output, self.csv, self.report,
        )

    def test_preview_reads_quota_and_never_uploads(self):
        with patch.object(submission, "call", side_effect=[self.history, self.quota]) as api:
            result = self.consider(submit=False)
        self.assertEqual(result["status"], "would_submit")
        self.assertEqual([call.args[2] for call in api.call_args_list], ["submissions", "submission-limits"])
        self.assertFalse((self.output / "submissions.json").exists())

    def test_equal_score_or_no_quota_skips_upload(self):
        same_score = json.dumps([{"publicScore": "120000", "status": "complete"}])
        with patch.object(submission, "call", return_value=same_score) as api:
            self.assertEqual(self.consider()["reason"], "score did not improve")
        self.assertEqual(api.call_count, 1)
        self.report["final"] -= 1  # Still beats the persisted account best.
        with patch.object(submission, "call", side_effect=[self.history, '{"numAllowedNow":0}']) as api:
            self.assertEqual(self.consider()["reason"], "no Kaggle submission quota")
        self.assertEqual(api.call_count, 2)

    def test_accepted_candidate_cannot_be_sent_twice(self):
        with patch.object(submission, "call",
                          side_effect=[self.history, self.quota, "Submission ref: 123\n", self.history]) as api:
            self.assertEqual(self.consider()["ref"], 123)
            self.assertEqual(self.consider()["reason"], "candidate already attempted")
        self.assertEqual(sum(call.args[2] == "submit" for call in api.call_args_list), 1)

    def test_unconfirmed_upload_blocks_retries(self):
        with patch.object(submission, "call", side_effect=[self.history, self.quota, ValueError("timeout")]):
            with self.assertRaisesRegex(ValueError, "upload unconfirmed"):
                self.consider()
        self.report["sha256"] = "c" * 64
        with patch.object(submission, "call", return_value=self.history) as api:
            self.assertEqual(self.consider()["reason"], "a previous upload has not been confirmed")
        self.assertEqual(api.call_count, 1)

    def test_five_automatic_submissions_fill_the_day(self):
        day = "2026-12-13"
        rows = [
            {"description": f"Santa independent {130000 - index} sha256:{index}",
             "publicScore": str(130000 - index), "status": "complete", "date": f"{day}T01:00:00Z"}
            for index in range(5)
        ]
        self.report["final"] = 100000
        self.report["sha256"] = "e" * 64
        with patch.object(submission, "utc_day", return_value=day), patch.object(
                submission, "call", return_value=json.dumps(rows)) as api:
            self.assertEqual(self.consider()["reason"], "daily submission limit reached")
        self.assertEqual(api.call_count, 1)

    def test_public_track_and_pending_submission_are_blocked(self):
        self.report["track"] = "public"
        with patch.object(submission, "call") as api:
            with self.assertRaisesRegex(ValueError, "independent track"):
                self.consider()
            api.assert_not_called()
        self.report["track"] = "independent"
        with patch.object(submission, "call", return_value='[{"status":"pending"}]') as api:
            self.assertIn("awaiting a score", self.consider()["reason"])
        self.assertEqual(api.call_count, 1)
