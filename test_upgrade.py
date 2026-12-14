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

    def test_known_dataset_without_lengths_is_reread(self):
        csv = self.path / "in.csv"
        csv.write_text("id,program\n")
        sha = main.elf.sha256(csv)
        notes = {"files": {}, "rejected": 0, "examples": [], "file_errors": []}
        main.merge(csv, "dataset:a/b@1/x.csv", {}, {}, {}, notes,
                   known={sha: {"sha256": sha, "source": "old", "puzzles": 0}})
        self.assertEqual(notes["verified_files"][0]["lengths"], {})
        self.assertNotIn("hash_hits", notes)

    def test_unreviewed_dataset_without_lengths_is_downloaded(self):
        def fake(args, *parts):
            if parts[1] == "status":
                return '{"currentVersionNumber": 2}'
            if parts[1] == "metadata":
                target = Path(parts[parts.index("-p") + 1])
                (target / "dataset-metadata.json").write_text('{"licenses":[{"name":"CC0-1.0"}]}')
                return ""
            target = Path(parts[parts.index("-p") + 1])
            (target / "result.csv").write_text("id,program\n")
            return ""
        with patch.object(ks, "call", side_effect=fake) as mocked:
            _, receipt, status = ks.collect_source(
                NS(), "dataset", "new/one", "2", self.path, {"version": "2", "verified": [{"sha256": "a"}]})
        self.assertEqual((receipt["version"], status), ("2", "downloaded"))
        self.assertIn("download", [call.args[2] for call in mocked.call_args_list])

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
        # Multi-parent support: p0 has no shared non-target node (4 is only used by 8=4+4),
        # so closure_pair cannot shorten p0 alone, but should still shorten via alt_tape in parents[1].
        puzzle = main.elf.Puzzle("c2", (2, 3, 5), (6, 8), 50)
        p0 = (("*", 0, 1, 3), ("*", 0, 0, 4), ("+", 4, 4, 5))
        alt_tape = (("+", 0, 0, 3), ("+", 3, 0, 4), ("*", 3, 0, 5))
        self.assertEqual(len(search.search_one(binaries["closure_pair"], puzzle, "closure_pair", [p0], 777, 5, 1000)), len(p0))
        result = search.search_one(binaries["closure_pair"], puzzle, "closure_pair", [p0, alt_tape], 777, 5, 1000)
        self.assertLess(main.elf.check(puzzle, result), len(p0))

    def test_assisted_passes_alternatives_to_neighborhood_modes(self):
        keys = [f"scored_{i:04d}" for i in range(1, 3)]
        base = (("+", 0, 1, 2), ("+", 0, 0, 3))
        alt = (("+", 0, 0, 2), ("+", 0, 1, 3))
        best = {k: (base, {"source": "a"}) for k in keys}
        alternatives = {keys[0]: [(alt, {"source": "b"})]}
        args = NS(out=self.path, workers=1, batch=1, limit=2, rounds=50)
        seen_parents = {}
        def solve(exe, puzzle, mode, parents, seed, seconds, rounds):
            if puzzle == keys[0]:
                seen_parents[mode] = parents
            return base
        with patch.object(search, "build", return_value={m: Path(__file__) for m in
                ("reschedule", "incremental", "anneal_seeded", "closure_pair", "recipes")}), \
             patch.object(search, "search_one", side_effect=solve), patch.object(main, "offer"), \
             patch.object(assisted, "plan", return_value=keys):
            assisted.optimize(args, {k: k for k in keys}, best, alternatives, set(), {}, {})
        for mode in ("reschedule", "anneal_seeded", "closure_pair", "recipes"):
            self.assertEqual(seen_parents[mode], [base, alt], mode)
        self.assertEqual(seen_parents["incremental"], [base])

    def test_same_parents_and_single_winner_with_partial_probes(self):
        keys = [f"scored_{i:04d}" for i in range(1, 41)]
        base = (("+", 0, 1, 2), ("+", 0, 0, 3))
        best = {k: (base, {}) for k in keys}
        args = NS(out=self.path, workers=1, batch=7, limit=40, rounds=100)
        def solve(exe, puzzle, mode, parents, seed, seconds, rounds):
            self.assertEqual((parents[0], seconds), (base, 40))
            if mode == "recipes" and puzzle == keys[0]:
                raise ValueError("bad tape")
            if mode in ("anneal_seeded", "closure_pair"):
                return base[:1]
            return base
        with patch.object(search, "build", return_value={m:Path(__file__) for m in
                ("reschedule", "incremental", "anneal_seeded", "closure_pair", "recipes")}), \
             patch.object(search, "search_one", side_effect=solve), patch.object(main, "offer"), \
             patch.object(assisted, "plan", return_value=keys):
            result = assisted.optimize(args, {k:k for k in keys}, best, {}, set(), {}, {"recipes": 1})
        stats = result["stats"]
        self.assertEqual((stats["anneal_seeded"]["saved"], stats["closure_pair"]["saved"]), (40, 0))
        self.assertEqual((stats["closure_pair"]["tested"], stats["recipes"]["tested"]), (8, 40))
        self.assertIn("bad tape", result["trials"][keys[0]]["recipes"]["error"])
        self.assertEqual(len({t["seed"] for t in result["trials"][keys[0]].values()}), 1)

    def test_backoff_keeps_verified_version_hits(self):
        fixed = self.path / "fixed"
        fixed.write_text("")
        args = NS(cache=self.path, discover=1, discover_recent=0, discover_score=1)
        def discover(args, sources, report):
            sources.clear()
            sources.update({("kernel","a/"+name):"1" for name in "abc"})
        index = {"kernel:a/c": {"version":"1", "verified":[{"score":123}]}}
        with patch.object(ks, "FIXED", fixed), patch.object(ks, "discover", discover), \
             patch.object(ks, "call", side_effect=ValueError("429 rate limit")) as call, \
             patch.object(ks.time, "sleep") as sleep:
            _, rows = ks.sync(args, index)
        sleep.assert_called_once_with(60)
        self.assertEqual(call.call_count, 2)
        self.assertEqual(rows[-1]["status"], "reused")
        self.assertIn("skipped", rows[-2]["error"])

    def test_non_program_notebook_is_not_a_valid_score(self):
        row = dict(source="kernel:a/b", version="v", status="review")
        index = frontier_cache.snapshot({}, [row], {"file_errors":[]}, {}, {}, {}, {})["source_index"]
        self.assertEqual(index["kernel:a/b"]["verified"], [])
        self.assertEqual(index["kernel:a/b"]["status"], "review")

    def test_topics_isolate_bad_response(self):
        args=NS(discover=1, discover_score=0, discover_recent=0, discussion_limit=20)
        report=[]
        with patch.object(ks,"read_json",side_effect=[[],[{"id":1},{"id":2}],ValueError("invalid"),{}]) as read:
            ks.discover(args,{},report)
        self.assertNotIn("--page-size", read.call_args_list[1].args)
        self.assertEqual(read.call_count, 4)
        self.assertEqual(report[-1]["source"], "discussion 1")

    def test_concurrent_improvements_survive_in_both_directions(self):
        path = self.path / "puzzles.csv"
        path.write_text('id,starting_values,targets,value_limit,registers\n'
                        'a,"[2,3]",[6],20,48\nb,"[2,3]",[6],20,48\n')
        digest = main.elf.sha256(path)
        short = (("+",1,1,2),)
        long = (("+",0,0,2),("+",2,0,3))
        local = self.path / "independent"
        for name, tapes in [("old",(short,long)), ("other",(long,short))]:
            folder = local / name
            folder.mkdir(parents=True)
            csv = folder / "submission.csv"
            main.elf.write_submission(csv, main.elf.read_puzzles(path), dict(zip("ab", tapes)))
            (folder / "alternatives.json").write_text("{}")
            (folder / "report.json").write_text(json.dumps(dict(track="independent", final=3,
                puzzles_sha256=digest, sha256=main.elf.sha256(csv), origins={k:{"source":name} for k in "ab"})))
        (local / "latest").symlink_to("old",target_is_directory=True)
        with patch.object(sub,"OFFICIAL_PUZZLES_SHA256",digest):
            merged=cloud_state.reconcile(self.path,local/"other",path)
        self.assertEqual(merged["final"],2)
        self.assertEqual(merged["origins"]["b"]["source"],"other")
