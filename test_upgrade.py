"""Offline regression cases for incremental refresh, search and upload safety."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch, Mock

import assisted
import cloud_state
import frontier_cache
import kaggle_sources as ks
import main
import search
import submission as sub


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)

    def test_multiple_pages_including_older_best(self):
        def item(i):
            return NS(ref=i, status=NS(name="COMPLETE"), public_score=str(130000-i), date=None, description="")
        client = Mock()
        client.list_submissions.side_effect = [
            NS(submissions=[item(i) for i in range(1,201)], next_page_token="second"),
            NS(submissions=[item(201)], next_page_token="")]
        req = NS()
        history = sub.paged_history(client, req)
        self.assertEqual(req.page_token, "second")
        self.assertEqual(min(map(sub.public_score, history)), 129799)
        with patch.object(sub, "call", return_value=json.dumps(history[:200])), patch.object(
                sub, "sdk_history", return_value=history):
            self.assertEqual(len(sub.read_history(NS())), 201)

    def test_repeated_page_never_unlocks_upload(self):
        row = NS(ref=1, status=NS(name="COMPLETE"), public_score="123", date=None, description="")
        client = Mock()
        client.list_submissions.return_value = NS(submissions=[row], next_page_token="again")
        with self.assertRaises(ValueError):
            sub.paged_history(client, NS())

    def test_best_survives_new_runner(self):
        root = self.path / "old/assisted"
        latest = root / "latest"
        latest.mkdir(parents=True)
        (latest/"submission.csv").write_text("id,program")
        (latest/"alternatives.json").write_text("{}")
        (latest/"report.json").write_text(json.dumps(dict(track="assisted",
            sha256=main.elf.sha256(latest/"submission.csv"))))
        sub.record_best(root,[124470])
        cloud_state.export_state(root.parent,"assisted",self.path/"state")
        cloud_state.restore_state(self.path/"new","assisted",self.path/"state")
        self.assertEqual(sub.record_best(self.path/"new/assisted",[124472]),124470)

    def test_version_hit_skips_network_and_replays_verified_score(self):
        source = "kernel:a/b"
        f = dict(source=source+"@1/result.csv",sha256="b"*64,puzzles=1000,score=124470)
        index = {source: dict(version="1", verified=[f])}
        with patch.object(ks,"call") as call:
            _,_,status=ks.collect_source(NS(),"kernel","a/b","1",self.path,index[source])
            call.assert_not_called()
        self.assertEqual(status,"reused")
        notes={"files":{}}
        frontier_cache.replay(index,[dict(status=status,source=source)],notes)
        self.assertEqual(notes["verified_files"],[f])
        self.assertEqual(frontier_cache.restore({"validator":"v1","source_index":index},self.path,"v2"),{})

    def test_missing_assisted_pool_refetches_dataset(self):
        ref=next(iter(ks.REVIEWED))
        state={"validator":"ok","source_index":{"dataset:"+ref:{"version":"3"}}}
        self.assertFalse(frontier_cache.restore(state,self.path,"ok"))

    def test_changed_version_replaces_snapshot(self):
        def fake(args,*parts):
            target = Path(parts[parts.index("-p")+1])
            (target/"result.csv").write_text("id,program")
        with patch.object(ks,"call",side_effect=fake):
            _,receipt,status=ks.collect_source(NS(),"kernel","a/b","2",self.path,{"version":"1"})
        self.assertEqual((receipt["version"],status),("2","downloaded"))

    def test_hash_reuse_across_sources(self):
        csv=self.path/"in.csv"
        csv.write_text("id,program")
        sha=main.elf.sha256(csv)
        notes={"files":{}}
        main.merge(csv,"kernel:x/y@2/data.csv",{}, {},{},notes,known={sha:dict(score=14,sha256=sha)})
        self.assertEqual(notes["hash_hits"],1)
        self.assertEqual(notes["verified_files"][0]["score"],14)

    def test_license_rechecked_on_hit(self):
        def metadata(args,*parts):
            (Path(parts[-1])/"dataset-metadata.json").write_text('{"licenses":[{"name":"other"}]}')
            return ""
        ref=next(iter(ks.REVIEWED))
        with patch.object(ks,"call") as mocked:
            mocked.side_effect=lambda args,*parts: '{"currentVersionNumber":42}' if parts[1]=="status" else metadata(args,*parts)
            with self.assertRaisesRegex(ValueError,"license"):
                ks.collect_source(NS(),"dataset",ref,None,self.path,{"version":"42"})

    def test_expanded_discovery(self):
        args=NS(discover=20, discover_score=50, discover_recent=30, discussion_limit=20)
        rows=[dict(ref="a/k"+str(i),lastRunTime="v1") for i in range(80)]
        ds=[dict(ref="b/d"+str(i)) for i in range(20)]
        topics=[dict(id=i) for i in range(20)]
        sources,report={},[]
        with patch.object(ks,"read_json",side_effect=[rows[:50],rows,ds,topics]+[{}]*20) as fetch:
            ks.discover(args,sources,report)
        self.assertEqual((len(sources),fetch.call_count),(100,24))
        self.assertEqual([len(x["refs"]) for x in report],[50,30,20])

    @unittest.skipUnless(os.environ.get("CXX"),"requires C++20")
    def test_solvers_shorten_known_programs(self):
        binaries=search.build(main.HANSEN,self.path,("closure_pair","recipes"))
        cases=[
            ("closure_pair",main.elf.Puzzle("c",(2,3,5),(6,8),50),
             (("+",0,0,3),("+",3,0,4),("*",3,0,5))),
            ("recipes",main.elf.Puzzle("r",(2,3),(10,15),50),
             (("+",0,0,2),("+",1,1,3),("+",2,3,4),("*",1,1,5),("+",5,3,6)))]
        for mode,puzzle,tape in cases:
            result=search.search_one(binaries[mode],puzzle,mode,[tape],777,5,1000)
            self.assertLess(main.elf.check(puzzle,result),len(tape))
