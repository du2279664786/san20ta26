"""Build an attributed candidate independently of the discovery pool's program contents."""
import argparse
import csv
import io
import json
import os
import subprocess
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import main
import search
from main import elf, machine, ROOT, HANSEN, OFFICIAL_PUZZLES_SHA256
from submission import consider_submission, public_score, status_of, record_best
from kaggle_sources import call, COMPETITION, REVIEWED

SOURCES = REVIEWED
ACTIVE = ("downloaded", "cached", "reused")
PROBE = 8
TRIAL = ("closure_pair", "recipes")
ADMITTED_LICENSES = ("apache-2.0", "cc0-1.0")


def week_saved(events, now):
    total = {}
    for event in events:
        if event["at"] < now - 7 * 86400:
            continue
        for mode, saved in event.get("saved", {}).items():
            total[mode] = total.get(mode, 0) + saved
    return total


def arm_keys(mode, keys, week):
    """Keep an unproven rewrite on a short probe. Wang always takes the full sample."""
    if mode in TRIAL and week.get(mode, 0) <= 0:
        return keys[:PROBE]
    return list(keys)


def admission_candidates(report, lengths, reviewed, cache, previous):
    """List licensed datasets that beat the candidate. Admission stays manual."""
    remembered = {(item["ref"], str(item.get("version"))): item.get("credit_members", [])
                  for item in previous or []}
    current = {row["source"]: str(row.get("version")) for row in report.get("sync", [])
               if row.get("status") in ACTIVE}
    queued = []
    for source, entry in report.get("source_index", {}).items():
        if not source.startswith("dataset:"):
            continue
        ref = source.split(":", 1)[1]
        if ref in reviewed or ("sync" in report and current.get(source) != str(entry.get("version"))):
            continue
        names = [str(name).lower() for name in entry.get("licenses") or []]
        if len(names) != 1 or names[0] not in ADMITTED_LICENSES:
            continue
        files, improvements = [], {}
        for item in entry.get("verified", []):
            shorter = steps = 0
            for key, size in (item.get("lengths") or {}).items():
                if key in lengths and size < lengths[key]:
                    improvements[key] = max(improvements.get(key, 0), lengths[key]-size)
                    shorter += 1
                    steps += lengths[key] - size
            if not shorter:
                continue
            member = item["source"].split("@", 1)[-1]
            filename = member.split("/", 1)[1] if "/" in member else member
            files.append({"file": filename, "shorter": shorter, "steps": steps, "rows": item.get("puzzles")})
        if not files:
            continue
        version = str(entry.get("version"))
        credits = credit_members(cache, ref) or remembered.get((ref, version), [])
        queued.append({"ref": ref, "version": version, "license": names[0], "files": files,
                       "credit_members": credits, "shorter": len(improvements), "steps": sum(improvements.values()),
                       "status": "awaiting review"})
    queued.sort(key=lambda item: -item["steps"])
    return queued


def credit_members(cache, ref):
    if cache is None:
        return []
    archive = cache / "dataset" / ref / "latest" / (ref.split("/")[1] + ".zip")
    if not archive.is_file():
        return []
    try:
        with zipfile.ZipFile(archive) as bundle:
            names = [name for name in bundle.namelist()
                     if "credit" in name.lower() or "notice" in name.lower() or name.lower().endswith("sources.csv")]
    except zipfile.BadZipFile:
        return []
    return names[:8]


def load_source(cache, ref, puzzles):
    spec = SOURCES[ref]
    license_id, filename = spec["license"], spec["file"]
    folder = (cache / "dataset" / ref / "latest").resolve(strict=True)
    receipt = json.loads((folder / "source.json").read_text())
    version = str(receipt["version"])
    if (not version.isdigit() or receipt["owner"] != ref.split("/")[0]
            or [v.lower() for v in receipt["licenses"]] != [license_id]):
        raise ValueError(f"Unverified version or license for {ref}")
    archive = folder / (ref.split("/")[1] + ".zip")
    source = f"{ref}/versions/{version}"
    credit = {"license": license_id, "url": "https://www.kaggle.com/datasets/" + source,
              "archive_sha256": elf.sha256(archive)}
    with zipfile.ZipFile(archive) as z:
        def read(name, size):
            if z.getinfo(name).file_size > size:
                raise ValueError(f"Oversized member {name}")
            return z.read(name)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / filename
            path.write_bytes(read(filename, 8_000_000))
            programs = elf.read_submission(path)
            credit["sha256"] = elf.sha256(path)
            credit["score"] = elf.score(list(puzzles.values()), programs)
        if spec.get("credits") == "per-puzzle":
            credit["notice"] = read("CREDITS.md", 100_000).decode("utf-8-sig")
            rows = list(csv.DictReader(io.StringIO(read("sources.csv", 500_000).decode("utf-8-sig"))))
            authors = {r["id"]: r["source"] for r in rows}
            if (not credit["notice"].strip() or len(rows) != len(programs) or authors.keys() != programs.keys()
                    or any(not r["source"].strip() or int(r["instructions"]) != len(programs[r["id"]]) for r in rows)):
                raise ValueError("Invalid per-puzzle credits")
            credit["authors"] = authors
    return source, credit, programs


def benchmark(public, puzzles):
    report = json.loads((public / "report.json").read_text())
    path = public / "submission.csv"
    if (report["track"] != "public" or report["puzzles_sha256"] != OFFICIAL_PUZZLES_SHA256
            or report["sha256"] != elf.sha256(path)
            or elf.score(list(puzzles.values()), elf.read_submission(path)) != report["final"]):
        raise ValueError("Wrong public checkpoint")
    rows = report["sync"]
    refs = next((r["refs"] for r in rows if r["source"] == "discover kernels scoreAscending" and "refs" in r), [])
    current = {r["source"] for r in rows if r.get("status") in ACTIVE}
    hits = sum(f"kernel:{ref}" in current for ref in set(refs))
    files = report["inputs"].get("verified_files", [])
    scores = [f["score"] for f in files if f["score"] is not None]
    verified = {f["source"]: f["score"] for f in files if f["score"] is not None}
    for label, original in report["inputs"].get("duplicates", {}).items():
        if original in verified:
            verified[label] = verified[original]
    notebook_scores = {}
    for name in refs:
        found = [v for label, v in verified.items() if label.startswith(("kernel:"+name+"@", "kernel:"+name+"/"))
                 and "kernel:"+name in current]
        if found:
            notebook_scores[name] = min(found)
    if scores and report["final"] > min(scores):
        raise ValueError("Public fusion regressed against a verified input")
    recent = next((r["refs"] for r in rows if r["source"] == "discover kernels dateRun" and "refs" in r), [])
    return report, {"backoffs": sum(r.get("status") == "backoff" for r in rows),
                    "skipped_downloads": sum(r.get("error", "").startswith("download skipped") for r in rows),
                    "listed": len(refs), "reused": report.get("reuse_count", 0),
                    "hash_hits": report["inputs"].get("hash_hits", 0), "week": report.get("week", {}), "recent_unique": len(set(recent)-set(refs)), "downloaded": hits,
                    "source_errors": sum("error" in r for r in rows),
                    "full_files": len(scores), "best_file": min(scores, default=None),
                    "top_scores": notebook_scores}


def plan(puzzles, best, alternatives, changed, visits, batch, limit):
    # Reserve half the budget for the least visited puzzles. Spend the rest
    # on new records, alternative graphs and large gaps over the simple bound.
    slack = {k: len(p[0]) - search.lower_bound(puzzles[k]) for k, p in best.items()}
    eligible = [k for k in best if slack[k] > 0]
    tie = {k: main.digest([batch, k]) for k in eligible}
    priority = sorted(eligible, key=lambda k: (k not in changed, not alternatives.get(k),
                                                visits.get(k, 0), -slack[k], tie[k]))
    coverage = sorted(eligible, key=lambda k: (visits.get(k, 0), tie[k]))
    return list(dict.fromkeys(priority[:limit//2] + coverage))[:limit]


def optimize(args, puzzles, best, alternatives, changed, visits, week):
    modes = ("reschedule", "anneal_seeded", "incremental", *TRIAL)
    binaries = search.build(HANSEN, args.out / "bin", modes)
    hashes = {k: elf.sha256(v) for k,v in binaries.items()}
    stats, trials = {}, {}

    def compete(arms, keys, rounds):
        # Freeze all parents until every arm has returned. Attribute ties once.
        winners = {}
        for mode in arms:
            selected = arm_keys(mode, keys, week)
            stat = stats[mode] = dict(tested=len(selected), failures=0, saved=0, standalone=0, timeouts=0,
                                     rounds=rounds, seconds_limit=40, solver_seconds=0)
            def worker(key):
                seed = (args.batch * 1009 + int(key[-4:])) % 2**32
                parents = [best[key]]
                if mode in ("anneal_seeded", "reschedule", "closure_pair", "recipes"):
                    parents += alternatives.get(key, [])
                tapes = [p[0] for p in parents]
                start = time.monotonic()
                try:
                    result = search.search_one(binaries[mode], puzzles[key], mode, tapes, seed, 40, rounds)
                except subprocess.TimeoutExpired:
                    return key, None, time.monotonic()-start, "timeout"
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    return key, None, time.monotonic()-start, type(error).__name__ + ": " + str(error)[:160]
                duration = time.monotonic()-start
                if len(result) >= len(tapes[0]):
                    return key, (), duration, None
                return key, (result, {"source": mode, "binary_sha256": hashes[mode],
                                      "seed": seed, "rounds": rounds,
                                      "parent_sha256": [main.digest(p) for p in tapes],
                                      "parent_sources": [p[1] for p in parents]}), duration, None
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                for key, win, elapsed, error in pool.map(worker, selected):
                    stat["solver_seconds"] += elapsed
                    gain = len(best[key][0])-len(win[0]) if win else 0
                    trials.setdefault(key, {})[mode] = {
                        "seconds": round(elapsed, 4), "gain": gain, "timeout": error == "timeout",
                        "error": error, "seed": (args.batch * 1009 + int(key[-4:])) % 2**32,
                        "baseline": len(best[key][0]), "saved": 0}
                    if error:
                        stat["timeouts" if error == "timeout" else "failures"] += 1
                    elif win:
                        stat["standalone"] += gain
                        if key not in winners or len(win[0]) < len(winners[key][0]):
                            winners[key] = win
        for key, (tape, origin) in winners.items():
            saved = len(best[key][0])-len(tape)
            stats[origin["source"]]["saved"] += saved
            trials[key][origin["source"]]["saved"] = saved
            main.offer(key, tape, origin, puzzles, best, alternatives)
        for mode in arms:
            print(mode, stats[mode], flush=True)

    compete(modes[:1], sorted(puzzles), 1500000)
    keys = plan(puzzles, best, alternatives, changed, visits, args.batch, args.limit)
    compete(modes[1:], keys, args.rounds)
    for key in keys:
        visits[key] = visits.get(key, 0) + 1
    return {"stats": stats, "deep_ids": keys, "trials": trials, "binary_sha256": hashes}


def build(args, output):
    public = args.out / "public/latest"
    puzzles_path = ROOT / "data/puzzles.csv"
    if elf.sha256(puzzles_path) != OFFICIAL_PUZZLES_SHA256:
        raise ValueError("Expected official data")
    puzzles = {p.id: p for p in elf.read_puzzles(puzzles_path)}
    ref, coverage = benchmark(public, puzzles)
    best, alternatives, credits, visits = {}, {}, {}, {}
    latest = output / "latest"
    if latest.exists():
        prev = json.loads((latest / "report.json").read_text())
        path = latest / "submission.csv"
        if (prev["track"] != "assisted" or prev["sha256"] != elf.sha256(path)
                or prev["puzzles_sha256"] != OFFICIAL_PUZZLES_SHA256):
            raise ValueError("Invalid assisted checkpoint")
        programs = elf.read_submission(path)
        if elf.score(list(puzzles.values()), programs) != prev["final"]:
            raise ValueError("Invalid previous score")
        best = {k: (p, prev["origins"][k]) for k, p in programs.items()}
        credits, visits = prev["credits"], prev["visits"]
        for key, rows in json.loads((latest / "alternatives.json").read_text()).items():
            for tape, origin in rows:
                tape = tuple(map(tuple, tape))
                elf.check(puzzles[key], tape)
                main.offer(key, tape, origin, puzzles, best, alternatives)
    prior = main.lengths(best)
    loaded, unavailable = [], []
    for name, spec in SOURCES.items():
        entry = next((r for r in ref["sync"] if r["source"] == "dataset:"+name and
                      r.get("status") in ACTIVE), None)
        if entry is None:
            unavailable.append(name)
            continue
        identity = f"{name}/versions/{entry['version']}"
        if entry["status"] == "reused":
            if (identity not in credits or credits[identity]["license"] != spec["license"]
                    or [v.lower() for v in entry["licenses"]] != [spec["license"]]):
                raise ValueError("Unverified cached source " + name)
            loaded.append(identity)
            continue
        try:
            source, credit, programs = load_source(args.cache, name, puzzles)
        except (OSError, KeyError, ValueError, TypeError, csv.Error, zipfile.BadZipFile) as exc:
            print("::warning::Reviewed source excluded", name, type(exc).__name__)
            unavailable.append(name)
            continue
        if source != identity:
            raise ValueError("Version changed during refresh: " + name)
        if source in credits and credits[source]["sha256"] != credit["sha256"]:
            raise ValueError(f"Changed version contents: {source}")
        credits[source] = credit
        loaded.append(source)
        for key, tape in programs.items():
            main.offer(key, tape, {"source": source}, puzzles, best, alternatives)
    coverage["unavailable"] = unavailable
    if not loaded:
        raise ValueError("No refreshed reviewed dataset. Retain the last checkpoint.")
    merged = main.lengths(best)
    changed = {k for k in prior if merged[k] < prior[k]}
    contribution = {name: 0 for name in loaded}
    for key in changed:
        contribution[best[key][1]["source"]] += prior[key]-merged[key]
    now = time.time()
    algo_events = [event for event in (prev.get("algo_events", []) if prior else [])
                   if event["at"] >= now - 7 * 86400]
    if getattr(args, "light", False) and prior and ref.get("light"):
        experiment = {"stats": {}, "deep_ids": [], "light": True}
    else:
        experiment = optimize(args, puzzles, best, alternatives, changed, visits, week_saved(algo_events, now))
        gained = {mode: stat["saved"] for mode, stat in experiment["stats"].items()}
        algo_events.append({"at": now, "saved": gained})
    queued = admission_candidates(ref, main.lengths(best), SOURCES, args.cache,
                                  prev.get("admission_candidates") if prior else None)
    final = main.lengths(best)
    if any(final[k] > v for k,v in prior.items()) or sum(final.values()) > min(credits[s]["score"] for s in loaded):
        raise ValueError("Regression in assisted pool")
    stage = Path(tempfile.mkdtemp(prefix="run-", dir=output))
    path = stage / "submission.csv"
    score = elf.write_submission(path, list(puzzles.values()), {k: v[0] for k,v in best.items()})
    if score != machine.score(machine.load_puzzles(puzzles_path), machine.load_programs(path)):
        raise ValueError("Two verifiers disagree")
    before = sum(prior.values()) if prior else None
    # Keep the first provider of a new winning row, not every identical mirror.
    events = [e for e in (prev.get("gain_events", []) if prior else []) if e["at"] >= now - 7*86400]
    if any(contribution.values()):
        events.append({"at": now, "saved": {k:v for k,v in contribution.items() if v}})
    weekly = {}
    for event in events:
        for source, gain in event["saved"].items():
            refname = source.split("/versions/")[0]
            weekly[refname] = weekly.get(refname, 0) + gain
    report = {"track": "assisted", "gain_events": events, "algo_events": algo_events, "admission_candidates": queued,
              "week_gain": weekly, "puzzles": len(puzzles), "puzzles_sha256": elf.sha256(puzzles_path),
              "sha256": elf.sha256(path), "before": before, "merged": sum(merged.values()), "final": score,
              "search_gain": sum(merged.values())-score, "benchmark": ref["final"], "coverage": coverage,
              "fresh": bool(coverage["top_scores"]), "source_gain": contribution,
              "built_at": time.time(), "current_sources": loaded, "credits": credits, "visits": visits, "experiment": experiment,
              "origins": {k:v[1] for k,v in best.items()}, "batch": args.batch,
              "code_sha256": {**main.CODE_HASHES, "assisted.py": elf.sha256(__file__),
                              "reschedule.cpp": elf.sha256(ROOT / "reschedule.cpp"),
                              "neighborhoods.cpp": elf.sha256(ROOT / "neighborhoods.cpp")}}
    (stage / "report.json").write_text(json.dumps(report, indent=2))
    (stage / "alternatives.json").write_text(json.dumps(alternatives))
    main.publish_latest(stage.with_suffix(".link"), stage, latest)
    return report


def summary(lines):
    body = "\n".join(lines) + "\n"
    print(body, flush=True)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as stream:
            stream.write(body)


def describe(report):
    coverage = report["coverage"]
    nb = coverage["top_scores"]
    better = sum(v < report["final"] for v in nb.values())
    tie = "并列" if report["final"] in nb.values() else ""
    position = f"{tie}第 {1+better} / {len(nb)+1}" if nb else "无完整样本，暂停上传"
    return [
        "### Santa 2026 公开辅助路线",
        f"- 高分列表 {coverage['listed']} 个，取得 CSV 的来源 {coverage['downloaded']} 个，"
        f"全渠道可覆盖 1000 题的不同文件 {coverage['full_files']} 份，来源异常 {coverage['source_errors']} 个。",
        f"- 本轮高分 Notebook 中能完整复验 {len(nb)} 份，候选加入样本后{position}。",
        f"- 本轮完整文件最佳 {coverage['best_file']}，公开逐题融合及历史最佳 {report['benchmark']}。",
        f"- 有来源记录的候选，上轮 {report['before']}，本轮融合 {report['merged']}，搜索后 {report['final']}。"
        f" 相对公开基准 {report['final'] - report['benchmark']:+d} 步（越低越好）。",
        f"- 近期去重补充 {coverage['recent_unique']} 个，复用 {coverage['reused']} 个来源，"
        f"另有 {coverage['hash_hits']} 个文件命中历史哈希。已核验数据集可用 {len(report['current_sources'])}/{len(SOURCES)}。",
        f"- 限流退避 {coverage['backoffs']} 次，受限跳过 {coverage['skipped_downloads']} 个来源。",
        "- 本轮融合贡献 " + (", ".join(f"{name.split('/')[0]} {gain}" for name,gain in report["source_gain"].items() if gain) or "0"),
        "- 近七天参赛来源净贡献（步） " + (", ".join(f"{ref} {n}" for ref,n in report["week_gain"].items()) or "暂无"),
        "- 近七天公开来源净贡献（步） " + (", ".join(f"{name} {gain}" for name,gain in
            list(coverage["week"].get("saved", {}).items())[:5]) or "暂无"),
        "- 搜索去重净收益（步） " + (", ".join(f"{name} {stat['saved']}" for name,stat in
            report["experiment"]["stats"].items()) or "轻量同步"),
        "- 深搜题数 " + (", ".join(f"{name} {stat['tested']}" for name,stat in report["experiment"]["stats"].items()
            if name != "reschedule") or "轻量同步"),
        "- 待审核数据集 " + (", ".join(
            f"{item['ref']} {item['steps']}步" for item in report.get("admission_candidates", [])[:5]
        ) or "暂无") + "。核对文件名和署名后再写入 reviewed_sources.json。",
        f"- 深搜累计覆盖 {len(report['visits'])}/1000 题。逐题来源与搜索记录见 report.json。",
    ]


def confirm(args, decision):
    for delay in (3, 7, 15, 30, 45):
        time.sleep(delay)
        rows = json.loads(call(args, "competitions", "submissions", COMPETITION,
                               "--page-size", "20", "--format", "json", "-q"))
        for row in rows:
            if f"sha256:{decision['sha256']}" not in str(row.get("description")):
                continue
            decision["ref"] = row.get("ref")
            if status_of(row) == "error":
                decision.update(status="scoring_error")
                return
            if public_score(row) is not None:
                decision.update(status="scored", actual=public_score(row))
                return
    decision["status"] = "accepted_pending"


def standing(path, score):
    with zipfile.ZipFile(path) as z:
        entry = next(e for e in z.infolist() if e.filename.endswith(".csv"))
        if entry.file_size > 32_000_000:
            raise ValueError("Unexpected leaderboard size")
        with z.open(entry) as raw:
            rows = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig"))
            scores = sorted(int(row["Score"]) for row in rows)
    if len(scores) < 1000:
        raise ValueError("Expected at least 1,000 teams")
    bronze, silver = scores[len(scores)//10-1], scores[len(scores)//20-1]
    return {"teams": len(scores), "ahead": sum(x < score for x in scores), "tied": scores.count(score),
            "bronze": bronze, "silver": silver, "to_beat_bronze": max(0,score-bronze+1),
            "to_beat_silver": max(0,score-silver+1)}


def show_standing(args, score):
    try:
        with tempfile.TemporaryDirectory() as d:
            call(args, "competitions", "leaderboard", COMPETITION, "-d", "-p", d, "-q")
            stats = standing(Path(d) / (COMPETITION + ".zip"), score)
    except (OSError, ValueError, subprocess.SubprocessError, KeyError, StopIteration, zipfile.BadZipFile):
        summary(["- 暂时无法获取排行榜，不影响本次提交判断。"])
        return None
    summary([f"- 公开榜共 {stats['teams']} 队，优于候选 {stats['ahead']} 队，同分 {stats['tied']} 队。",
             f"- 当前前 10% 参考分 {stats['bronze']}，前 5% 参考分 {stats['silver']}。"
             f"要严格超过这两条线，候选还需分别减少 {stats['to_beat_bronze']} 和 {stats['to_beat_silver']} 步。"
             "仅供参考，最终奖牌看比赛结算。"])
    return stats


def decide(args, output, report):
    path = output / "latest/submission.csv"
    if time.time() - report["built_at"] > 7200 or report["built_at"] > time.time() + 60:
        raise ValueError("Refresh the benchmark before submission")
    puzzles = ROOT / "data/puzzles.csv"
    if (elf.sha256(puzzles) != OFFICIAL_PUZZLES_SHA256 or elf.sha256(path) != report["sha256"]
            or elf.score(elf.read_puzzles(puzzles), elf.read_submission(path)) != report["final"]
            or machine.score(machine.load_puzzles(puzzles), machine.load_programs(path)) != report["final"]):
        raise ValueError("Assisted result failed re-verification")
    decision = consider_submission(args, output, path, report, assisted=True)
    if decision["status"] == "accepted":
        confirm(args, decision)
        if decision["status"] == "scored":
            record_best(output, [decision["actual"]])
    summary([f"- Kaggle 决策 `{decision['status']}`，原因 {decision.get('reason','—')}，"
             f"账号提交前最佳 {decision.get('kaggle_best','—')}，提交编号 {decision.get('ref','—')}，"
             f"实际得分 {decision.get('actual','—')}。"])
    print(json.dumps({"kaggle_submission": decision}), flush=True)
    decision["standings"] = show_standing(args, report["final"])
    (output / "decision.json").write_text(json.dumps(decision, indent=2))
    if decision["status"] == "scoring_error" or decision.get("actual") not in (None, report["final"]):
        raise ValueError("Kaggle score differs from local verification or scoring failed")


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "out")
    parser.add_argument("--cache", type=Path, default=ROOT / "downloads")
    parser.add_argument("--batch", type=int, default=1)
    parser.add_argument("--light", action="store_true", help="Only refresh, merge and verify a warm pool.")
    parser.add_argument("--limit", type=int, default=40)
    parser.add_argument("--rounds", type=int, default=1000)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--kaggle", default=os.environ.get("SANTA_KAGGLE", "kaggle"))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--submit", action="store_true")
    group.add_argument("--check-submit", action="store_true")
    args = parser.parse_args()
    if min(args.limit, args.rounds, args.workers) < 1:
        parser.error("Invalid search settings")
    output = args.out / "assisted"
    with main.file_lock(output / ".lock"):
        if args.submit or args.check_submit:
            puzzles = ROOT / "data/puzzles.csv"
            if not puzzles.exists():
                from kaggle_sources import competition_data
                args.puzzles = puzzles
                competition_data(args)
            report = json.loads((output / "latest/report.json").read_text())
            decide(args, output, report)
        else:
            summary(describe(build(args, output)))


if __name__ == "__main__":
    cli()
