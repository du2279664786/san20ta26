import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import assisted
import submission


class AssistedTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.report = dict(track="assisted", puzzles=1000, credits={"a/d/versions/1": {}},
                           puzzles_sha256=submission.OFFICIAL_PUZZLES_SHA256,
                           sha256="a"*64, final=124472, benchmark=124472, fresh=True)
        self.history = json.dumps([dict(publicScore="124832", status="complete")])

    def check(self, submit=False):
        return submission.consider_submission(SimpleNamespace(submit=submit), self.out,
                                              self.out/"submission.csv", self.report, assisted=True)

    def test_match_public_and_beat_account_is_enough(self):
        with patch("submission.call", side_effect=[self.history, '{"numAllowedNow": 10}']) as api:
            self.assertEqual(self.check()["status"], "would_submit")
            self.assertEqual(api.call_count, 2)

    def test_stale_or_lagging_candidate_never_uploaded(self):
        with patch("submission.call", return_value=self.history) as api:
            self.report["fresh"] = False
            self.assertEqual(self.check(True)["status"], "skipped")
            self.report.update(fresh=True, final=124473)
            self.assertIn("behind", self.check(True)["reason"])
            self.assertEqual(api.call_count, 2)

    def test_no_credits_no_upload(self):
        self.report["credits"] = {}
        with self.assertRaises(ValueError):
            self.check(True)

    def test_same_content_after_changing_credits_does_not_repeat(self):
        with patch("submission.call", return_value=json.dumps([{"description":"old sha256:"+"a"*64}])):
            self.assertIn("already", self.check(True)["reason"])

    def test_scheduled_windows_rotate(self):
        keys = list("abcdef")
        puzzles = {k:SimpleNamespace(seeds=(1,), targets=(2,)) for k in keys}
        pool = {k:([1,2], {}) for k in keys}
        visits = {}
        for batch in range(3):
            selected = assisted.plan(puzzles,pool,{},set(),visits,batch,2)
            self.assertEqual(len(selected), 2)
            visits.update({k:1 for k in selected})
        self.assertEqual(set(keys), set(visits))

    def test_confirm_only_uses_the_right_candidate(self):
        decision = dict(status="accepted", sha256="a"*64)
        history = [{"ref": 10, "description":"sha256:"+"b"*64,"publicScore":"120000"},
                   {"ref": 11, "description":"sha256:"+"a"*64,"publicScore":"124472"}]
        with patch("assisted.call", return_value=json.dumps(history)), patch("assisted.time.sleep"):
            assisted.confirm(None,decision)
        self.assertEqual((decision["ref"],decision["actual"],decision["status"]), (11,124472,"scored"))

    def test_source_license_change_blocks_ingestion(self):
        ref = next(iter(assisted.SOURCES))
        folder = self.out/"dataset"/ref/"latest"
        folder.mkdir(parents=True)
        (folder/"source.json").write_text(json.dumps(dict(version="1",owner="ishankarnick",licenses=["other"])))
        with self.assertRaisesRegex(ValueError,"license"):
            assisted.load_source(self.out,ref,{})
