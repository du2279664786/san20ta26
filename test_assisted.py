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

    def test_recent_window_refills_after_overlap(self):
        import kaggle_sources as ks
        args = SimpleNamespace(discover=0, discover_score=2, discover_recent=2)
        sources, report = {}, []
        rows = [{"ref": "a/"+name} for name in "abcd"]
        with patch.object(ks,"read_json",side_effect=[rows[:2],rows,[],[]]) as read:
            ks.discover(args,sources,report)
        self.assertEqual(len(sources), 4)
        self.assertEqual(read.call_args_list[1].args[-1], "4")
        self.assertEqual(report[1]["refs"], ["a/c","a/d"])

    def test_medal_comparison_uses_strict_improvement_over_ties(self):
        import zipfile
        path = self.out/"board.zip"
        with zipfile.ZipFile(path,"w") as z:
            z.writestr("scores.csv","Score\n"+"90\n"*50+"100\n"*60+"200\n"*890)
        stats = assisted.standing(path,100)
        self.assertEqual((stats["ahead"],stats["tied"]), (50,60))
        self.assertEqual((stats["to_beat_bronze"],stats["to_beat_silver"]), (1,11))
