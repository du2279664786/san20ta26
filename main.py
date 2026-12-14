"""Validate, merge and optionally benchmark Santa 2026 programs."""

import argparse
import contextlib
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOOLS = Path(os.environ.get("SANTA_TOOLS_DIR", ROOT.parent / "tools")).resolve()
HANSEN = TOOLS / "Santa_2026"
sys.path[:0] = [str(HANSEN), str(TOOLS / "santa-2026-codex-pipeline")]

import elf
import machine
import frontier_cache
from kaggle_sources import sync
from search import compare
from submission import OFFICIAL_PUZZLES_SHA256, consider_submission

CODE_HASHES = {path.name: elf.sha256(path) for path in (
    Path(__file__), ROOT / "kaggle_sources.py", ROOT / "frontier_cache.py", ROOT / "reviewed_sources.json", ROOT / "search.py", ROOT / "submission.py",
    Path(elf.__file__), Path(machine.__file__),
)}


def digest(program):
    return hashlib.sha256(json.dumps(program, separators=(",", ":")).encode()).hexdigest()


def merge(source, label, puzzles, best, alternatives, notes, public_lengths=None, known=None):
    """Read a full file or patch, retaining valid rows even if some fail."""
    reader = None
    try:
        file_hash = elf.sha256(source)
        if file_hash in notes["files"]:
            notes.setdefault("duplicates", {})[label] = notes["files"][file_hash]
            return
        remembered = known.get(file_hash) if known else None
        if remembered and (not label.startswith("dataset:") or remembered.get("lengths")):
            notes["files"][file_hash] = label
            notes.setdefault("verified_files", []).append(dict(remembered, source=label))
            notes["hash_hits"] = notes.get("hash_hits", 0) + 1
            return
        with source.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, strict=True)
            fields = reader.fieldnames or []
            if not {"id", "program"}.issubset(fields):
                return
            notes["files"][file_hash] = label
            valid = {}
            for row in reader:
                key = row.get("id")
                try:
                    raw = row.get("program")
                    if key not in puzzles or raw is None or None in row or len(raw.encode()) > elf.MAX_BYTES:
                        raise ValueError("unknown puzzle or malformed row")
                    program = json.loads(raw)
                    if (type(program) is not list or len(program) > elf.MAX_STEPS
                            or any(type(op) is not list or len(op) != 4
                                   or type(op[0]) is not str or op[0] not in elf.OPERATORS
                                   for op in program)):
                        raise ValueError("invalid instruction list")
                    program = tuple(map(tuple, program))
                    elf.check(puzzles[key], program)
                except (ValueError, RecursionError) as error:
                    notes["rejected"] += 1
                    if len(notes["examples"]) < 20:
                        notes["examples"].append([label, reader.line_num, key, str(error)])
                    continue
                valid[key] = min(len(program), valid.get(key, len(program)))
                if public_lengths is not None:
                    public_lengths[key] = min(len(program), public_lengths.get(key, len(program)))
                offer(key, program, {"source": label, "file_sha256": file_hash}, puzzles, best, alternatives)
            record = {
                "source": label, "sha256": file_hash, "puzzles": len(valid),
                "score": sum(valid.values()) if len(valid) == len(puzzles) else None,
            }
            record["lengths"] = valid  # A dataset may mirror a Notebook byte for byte.
            notes.setdefault("verified_files", []).append(record)
    except (csv.Error, UnicodeError, OSError) as error:
        notes["file_errors"].append([label, reader.line_num if reader else 0, str(error)])


def offer(key, program, origin, puzzles, best, alternatives):
    previous = best.get(key)
    if previous is None:
        best[key] = (program, origin)
        return
    if previous[0] == program:
        return
    if len(program) < len(previous[0]):
        best[key] = (program, origin)
        program, origin = previous
    winner = best[key][0]
    if len(program) > len(winner) + 5:
        if winner == previous[0]:
            return
        # A shorter winner can shrink the valid window for the saved alternatives.
    puzzle = puzzles[key]
    targets = set(puzzle.targets)
    shortlist = sorted([*alternatives.get(key, []), (program, origin)], key=lambda item: len(item[0]))
    seen = {frozenset(s.output for s in elf.replay(puzzle, winner) if s.output not in targets)}
    selected = []
    for candidate, provenance in shortlist:
        if len(candidate) > len(winner) + 5:
            continue
        signature = frozenset(s.output for s in elf.replay(puzzle, candidate) if s.output not in targets)
        if not signature or signature in seen:
            continue
        seen.add(signature)
        selected.append((candidate, provenance))
        if len(selected) == 3:
            break
    alternatives[key] = selected


def lengths(pool):
    return {key: len(candidate[0]) for key, candidate in pool.items()}


@contextlib.contextmanager
def file_lock(path):
    """Lock one track on both macOS and the Windows runner."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            if handle.seek(0, os.SEEK_END) == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def run_hansen(args, resume):
    args.baseline.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-B", str(HANSEN / "run.py"),
               "--puzzles", str(args.puzzles.resolve()), "--output", str(args.baseline.resolve()),
               "--profile", args.profile, "--jobs", str(args.jobs)]
    if resume:
        command.append("--resume")
    subprocess.run(command, cwd=HANSEN, check=True)


def hansen_will_run(args):
    """Match the early exits in improve_with_hansen."""
    if args.profile == "quick" and not (args.bootstrap or args.hansen_only):
        return False
    if args.profile == "quick" and args.baseline.exists() and not args.hansen_only:
        return False
    return True


def improve_with_hansen(args, latest):
    """Build or resume a Hansen profile. Quick keeps the current one-shot behavior."""
    if not hansen_will_run(args):
        return
    if not args.baseline.exists() and latest.exists():
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(latest / "submission.csv", args.baseline)
    if not args.baseline.exists() and not args.bootstrap:
        raise ValueError("Hansen needs --bootstrap or an existing baseline.")
    run_hansen(args, args.baseline.exists() and args.profile != "quick")


def publish_latest(pointer, stage, latest):
    """Point latest at stage. Windows cannot replace an existing directory link."""
    pointer.symlink_to(stage.name, target_is_directory=True)
    if os.name == "nt" and (latest.is_symlink() or latest.exists()):
        if latest.is_symlink():
            latest.unlink()
        else:
            shutil.rmtree(latest)
    pointer.replace(latest)


def submit_saved_result(args, output, puzzles):
    latest = output / "latest"
    csv_path = latest / "submission.csv"
    report = json.loads((latest / "report.json").read_text())
    if report["sha256"] != elf.sha256(csv_path):
        raise ValueError("The saved CSV does not match its report.")
    score = elf.score(list(puzzles.values()), elf.read_submission(csv_path))
    if score != report["final"] or machine.score(machine.load_puzzles(args.puzzles), machine.load_programs(csv_path)) != score:
        raise ValueError("Independent verification disagrees with the saved result.")
    decision = consider_submission(args, output, csv_path, report)
    print(json.dumps({"kaggle_submission": decision}, ensure_ascii=False))
    return 0


def run(args, output, puzzles):
    latest = output / "latest"
    puzzle_hash = elf.sha256(args.puzzles)
    best, alternatives = {}, {}
    state = {}
    recent = set()
    notes = {"files": {}, "rejected": 0, "examples": [], "file_errors": []}
    if latest.exists():
        state = json.loads((latest / "report.json").read_text())
        if state["puzzles_sha256"] != puzzle_hash or state["sha256"] != elf.sha256(latest / "submission.csv"):
            raise ValueError("Previous result does not match this input. Use a different --out directory.")
        verified = elf.read_submission(latest / "submission.csv")
        elf.score(list(puzzles.values()), verified)
        best = {key: (program, state["origins"][key]) for key, program in verified.items()}
        recent = set(state.get("recent_merge_ids", []))
        for key, variants in json.loads((latest / "alternatives.json").read_text()).items():
            for program, origin in variants:
                try:
                    program = tuple(tuple(op) for op in program)
                    elf.check(puzzles[key], program)
                    offer(key, program, origin, puzzles, best, alternatives)
                except (KeyError, ValueError, TypeError):
                    raise ValueError(f"Invalid saved alternative for {key}") from None
    prior = lengths(best)
    improve_with_hansen(args, latest)
    if args.hansen_only:
        print(json.dumps({"hansen": args.profile, "baseline": str(args.baseline.resolve())}, ensure_ascii=False))
        return 0
    if args.baseline.is_file():
        baseline = elf.read_submission(args.baseline)
        elf.score(list(puzzles.values()), baseline)
        source = {"source": str(args.baseline), "file_sha256": elf.sha256(args.baseline)}
        for key, program in baseline.items():
            offer(key, program, source, puzzles, best, alternatives)
    before = prior or lengths(best)
    validator = digest([puzzle_hash, CODE_HASHES])
    index = frontier_cache.restore(state, args.out / "assisted/latest", validator) if args.sync else {}
    if args.sync and args.light and (not index or not (args.out / "assisted/latest/report.json").is_file()):
        args.light = False
        args.discussion_limit = 20
    remote, sync_report = sync(args, index) if args.sync else ([], [])
    frontier_cache.replay(index, sync_report, notes)
    local = [(path, str(path)) for source in args.candidate
             for path in ([source] if source.is_file() else sorted(source.rglob("*.csv")))]
    if args.track == "public" and args.reference is not None:
        local.append((args.reference, str(args.reference)))
    public_lengths = {} if args.track == "public" else None
    known = {f["sha256"]: f for row in index.values() for f in row["verified"]}
    for path, label in [*local, *remote]:
        merge(path, label, puzzles, best, alternatives, notes, public_lengths, known)
    if missing := puzzles.keys() - best.keys():
        raise ValueError(f"{len(missing)} puzzles without a valid program. Supply --baseline or --bootstrap. "
                         f"Source errors: {sync_report}")
    merged = lengths(best)
    cache_report = frontier_cache.snapshot(index, sync_report, notes, state, prior, merged, best) if args.sync else {}
    recent = {key for key in merged if key in before and merged[key] < before[key]} or recent
    experiment, wins = compare(args, puzzles, best, alternatives, recent, merged, HANSEN)
    for key, (program, origin) in wins.items():
        offer(key, program, origin, puzzles, best, alternatives)
    final = lengths(best)
    total_before = sum(before.values()) if len(before) == len(puzzles) else None
    report = {
        "track": args.track, "puzzles": len(puzzles), "puzzles_sha256": puzzle_hash,
        "code_sha256": CODE_HASHES,
        "before": total_before, "merged": sum(merged.values()), "final": sum(final.values()),
        "merge_gain": None if total_before is None else total_before - sum(merged.values()),
        "search_gain": sum(merged.values()) - sum(final.values()), "experiment": experiment,
        "recent_merge_ids": sorted(recent),
        "reference_score": args.reference_score,
        "public_input_puzzles": len(public_lengths) if public_lengths is not None else None,
        "public_input_score": sum(public_lengths.values())
        if public_lengths is not None and len(public_lengths) == len(puzzles) else None,
        "light": args.light, "sync": sync_report, "inputs": notes, "validator": validator, **cache_report,
        "public_input_scope": "new files only" if cache_report.get("reuse_count") or notes.get("hash_hits") else "all",
        "changes": [{"id": key, "before": before.get(key), "after_merge": merged[key],
                     "after_search": final[key], "source": best[key][1]}
                    for key in puzzles if before.get(key) != final[key]],
        "origins": {key: value[1] for key, value in best.items()},
    }
    stage = Path(tempfile.mkdtemp(prefix="run-", dir=output))
    pointer = stage.with_suffix(".link")
    try:
        csv_path = stage / "submission.csv"
        score = elf.write_submission(csv_path, list(puzzles.values()), {key: value[0] for key, value in best.items()})
        if score != report["final"] or machine.score(machine.load_puzzles(args.puzzles), machine.load_programs(csv_path)) != score:
            raise ValueError("Independent verification disagrees")
        report["sha256"] = elf.sha256(csv_path)
        (stage / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        (stage / "alternatives.json").write_text(json.dumps(alternatives, ensure_ascii=False) + "\n")
        publish_latest(pointer, stage, latest)
    except BaseException:
        pointer.unlink(missing_ok=True)
        try:
            published = latest.resolve() == stage.resolve()
        except OSError:
            published = False
        if not published:
            shutil.rmtree(stage, ignore_errors=True)
        raise
    print(json.dumps({key: report[key] for key in ("track", "puzzles", "before", "merged", "final",
                                                    "merge_gain", "search_gain", "sha256")}, ensure_ascii=False))
    print(latest / "submission.csv")
    print(latest / "report.json")
    partial = any(entry.get("error") for entry in sync_report) or notes["file_errors"] or experiment.get("error")
    if args.submit or args.check_submit:
        if partial:
            decision = {"status": "skipped", "reason": "local run had errors"}
        else:
            decision = consider_submission(args, output, csv_path, report)
        print(json.dumps({"kaggle_submission": decision}, ensure_ascii=False))
    return 2 if partial else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--puzzles", type=Path, default=ROOT / "data/puzzles.csv")
    parser.add_argument("--baseline", type=Path, default=ROOT / "data/independent.csv")
    parser.add_argument("--track", choices=("independent", "public"), default="independent")
    parser.add_argument("--out", type=Path, default=ROOT / "out")
    parser.add_argument("--cache", type=Path, default=ROOT / "downloads")
    parser.add_argument("--bootstrap", action="store_true", help="Construct a baseline when none exists.")
    parser.add_argument("--profile", choices=("quick", "standard", "deep"), default="quick")
    parser.add_argument("--jobs", type=int, default=2, help="Worker count for a Hansen profile.")
    parser.add_argument("--hansen-only", action="store_true",
                        help="Run Hansen and exit before merging, so a time limit can still save a finished stage.")
    parser.add_argument("--candidate", type=Path, action="append", default=[], help="Trusted CSV or a directory of CSVs.")
    parser.add_argument("--sync", action="store_true", help="Download fixed Kaggle sources to the public track.")
    parser.add_argument("--light", action="store_true", help="Check only versioned inputs in a warm pool.")
    parser.add_argument("--discussion-limit", type=int, default=10)
    parser.add_argument("--discover", type=int, default=0, metavar="N", help="Also inspect new Kaggle sources.")
    parser.add_argument("--discover-recent", type=int, default=None, metavar="N",
                        help="Notebooks sorted by last run. Defaults to --discover.")
    parser.add_argument("--discover-score", type=int, default=None, metavar="N",
                        help="Notebooks sorted by ascending score. Defaults to --discover.")
    parser.add_argument("--experiment", action="store_true", help="Run the Wang comparison.")
    parser.add_argument("--search-workers", type=int, default=1, help="Number of puzzles to search in parallel.")
    parser.add_argument("--seed-batch", type=int, default=0, help="Rotate the Wang seeds between runs.")
    parser.add_argument("--cohort", choices=("sample", "slack"), default="sample")
    parser.add_argument("--limit", type=int, default=None, help="Slack cohort size. Default 40.")
    parser.add_argument("--offset", type=int, default=0,
                        help="Rotate the slack window by this many ranked puzzles.")
    parser.add_argument("--reference", type=Path, default=None,
                        help="Use verified lengths for ranking. Only the public track may adopt these programs.")
    parser.add_argument("--holdout", action="store_true", help="Exclude the last experiment's topic IDs.")
    parser.add_argument("--seconds", type=int, default=30, help="Time limit per solver invocation.")
    parser.add_argument("--kaggle", default=os.environ.get("SANTA_KAGGLE", "kaggle"))
    submission = parser.add_mutually_exclusive_group()
    submission.add_argument("--check-submit", action="store_true", help="Check upload eligibility without submitting.")
    submission.add_argument("--submit", action="store_true", help="Submit your verified independent result if it improves.")
    parser.add_argument("--saved-result", action="store_true",
                        help="Use the saved report and CSV for the submission decision without updating the pool.")
    args = parser.parse_args()
    if (args.submit or args.check_submit) and args.track != "independent":
        parser.error("Kaggle upload and preview are available on the independent track only.")
    if args.submit and args.candidate:
        parser.error("Imported candidates cannot be submitted automatically.")
    if args.saved_result and not (args.submit or args.check_submit):
        parser.error("Use --saved-result with --submit or --check-submit.")
    discovering = args.discover or args.discover_recent or args.discover_score
    if args.sync and args.track != "public" or discovering and not args.sync:
        parser.error("Use --track public --sync for Kaggle collection.")
    if (args.seconds < 1 or args.discover < 0 or args.jobs < 1 or args.search_workers < 1 or args.seed_batch < 0
            or (args.limit is not None and args.limit < 1)
            or (args.discover_recent is not None and args.discover_recent < 0)
            or (args.discover_score is not None and args.discover_score < 0)
            or args.offset < 0
            or (args.holdout and not args.experiment)
            or (args.cohort == "slack" and not args.experiment)):
        parser.error("Invalid experiment or discovery options.")
    if any(not path.exists() for path in args.candidate):
        parser.error("Each --candidate path must exist.")
    if args.reference is not None and not args.reference.is_file():
        parser.error("--reference must be an existing CSV file.")
    if not args.puzzles.exists() and (args.saved_result or args.sync or args.bootstrap or args.profile != "quick"
                                      or args.hansen_only or args.experiment):
        from kaggle_sources import competition_data

        competition_data(args)
    puzzles = {p.id: p for p in elf.read_puzzles(args.puzzles)}
    args.reference_lengths = {}
    args.reference_score = None
    if args.reference is not None:
        reference_programs = elf.read_submission(args.reference)
        args.reference_score = elf.score(list(puzzles.values()), reference_programs)
        args.reference_lengths = {key: len(program) for key, program in reference_programs.items()}
    if set(puzzles) != {f"scored_{i:04d}" for i in range(1, 1001)}:
        raise ValueError("Expected 1,000 unique official scored IDs.")
    if (args.submit or args.check_submit) and elf.sha256(args.puzzles) != OFFICIAL_PUZZLES_SHA256:
        raise ValueError("Kaggle upload and preview require the official scored puzzles.csv.")
    output = args.out / args.track
    output.mkdir(parents=True, exist_ok=True)
    with file_lock(output / ".lock"):
        if args.saved_result:
            return submit_saved_result(args, output, puzzles)
        return run(args, output, puzzles)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
