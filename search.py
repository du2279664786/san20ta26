"""Run Hansen's two Wang search variants against the same frozen inputs."""

import hashlib
import json
import os
import random
import shlex
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import chain
from pathlib import Path

import elf
from generative.wang.replay_search import encode

try:
    import resource
except ImportError:
    resource = None

MODES = ("incremental", "anneal_seeded")
SEEDS = (737049, 737050, 737051)
ROUNDS = 350


def build(hansen, destination, modes=MODES):
    source = hansen / "generative/wang"
    command = shlex.split(os.environ.get("CXX", "c++"))
    if not command:
        raise ValueError("CXX must name a C++20 compiler.")
    compiler = subprocess.run([*command, "--version"], check=True, capture_output=True, text=True, timeout=15)
    key = hashlib.sha256(compiler.stdout.encode())
    key.update("\0".join(command).encode())
    for file in sorted(source.iterdir()):
        if file.suffix in {".cpp", ".inc"}:
            key.update(file.name.encode())
            key.update(file.read_bytes())
    scheduler = Path(__file__).with_name("reschedule.cpp")
    local = {"reschedule": scheduler, "closure_pair": scheduler.with_name("neighborhoods.cpp"),
             "recipes": scheduler.with_name("neighborhoods.cpp")}
    if "closure_pair" in modes or "recipes" in modes:
        key.update(local["recipes"].read_bytes())
    if "reschedule" in modes:
        key.update(scheduler.read_bytes())
    build_dir = destination / key.hexdigest()[:16]
    build_dir.mkdir(parents=True, exist_ok=True)
    binaries = {}
    for mode in modes:
        binary = build_dir / mode
        if not binary.is_file():
            with tempfile.TemporaryDirectory(dir=build_dir) as temp:
                compiled = Path(temp) / mode
                file = local.get(mode, source / (mode + ".cpp"))
                flags = ["-DCLOSURE_PAIR"] if mode == "closure_pair" else []
                result = subprocess.run([*command, *flags, "-std=c++20", "-O3", "-I", str(source), str(file),
                                         "-o", str(compiled)], capture_output=True, text=True, timeout=180)
                if result.returncode:
                    raise ValueError(f"{mode} build failed: {result.stderr.strip()[-600:]}")
                compiled.replace(binary)
        binaries[mode] = binary
    return binaries


def held_out(args):
    excluded = set()
    if not args.holdout:
        return excluded
    reports = sorted((args.out / args.track).glob("run-*/report.json"),
                     key=lambda p: p.stat().st_mtime_ns, reverse=True)
    for path in reports:
        previous = json.loads(path.read_text())["experiment"].get("cohorts", {})
        if previous:
            excluded.update(key for group in previous.values() for key in group)
            break
    if not excluded:
        raise ValueError("--holdout needs an earlier experiment.")
    return excluded


def lower_bound(puzzle):
    return len(set(puzzle.targets) - set(puzzle.seeds))


def slack_gap(key, puzzles, merged, reference):
    """Rank puzzles still behind a public length, then puzzles furthest from the simple bound."""
    if key in reference and merged[key] > reference[key]:
        return merged[key] - reference[key]
    return merged[key] - lower_bound(puzzles[key])


def slack_cohort(args, puzzles, merged):
    """Search the puzzles with the largest remaining gap, one rotating window at a time."""
    excluded = held_out(args)
    reference = getattr(args, "reference_lengths", None) or {}
    ranked = sorted((key for key in set(merged) - excluded if slack_gap(key, puzzles, merged, reference) > 0),
                    key=lambda key: (-slack_gap(key, puzzles, merged, reference), key))
    limit = 40 if args.limit is None else args.limit
    offset = getattr(args, "offset", 0) or 0
    if not ranked:
        picked = []
    else:
        start = offset % len(ranked)
        picked = [ranked[(start + index) % len(ranked)] for index in range(min(limit, len(ranked)))]
    tight = sum(slack_gap(key, puzzles, merged, reference) <= 0 for key in merged)
    return {"slack": picked}, tight


def cohort(args, puzzles, alternatives, recent, merged):
    excluded = held_out(args)
    tight = {key for key, count in merged.items() if count == lower_bound(puzzles[key])}
    remaining = set(merged) - excluded - tight
    rng = random.Random(SEEDS[0] + args.seed_batch)

    def select(keys):
        values = sorted(remaining.intersection(keys))
        picked = rng.sample(values, min(10, len(values)))
        remaining.difference_update(picked)
        return picked

    result = {
        "recent": select(recent),
        "diverse": select(key for key, variants in alternatives.items()
                          if any(len(program) == merged[key] for program, _ in variants)),
        "random": select(remaining),
    }
    deficit = 30 - sum(map(len, result.values()))
    result["random"] += rng.sample(sorted(remaining), min(deficit, len(remaining)))
    return result, len(tight)


def search_one(exe, puzzle, mode, parents, seed, seconds, rounds=ROUNDS):
    result = subprocess.run([str(exe.resolve())], input=encode(puzzle, mode, rounds, seed, parents),
                            text=True, capture_output=True, timeout=seconds, check=True)
    words = result.stdout.split()
    if not words or not words[0].isdigit() or int(words[0]) * 4 + 1 != len(words):
        raise ValueError("Bad solver output")
    tape = tuple((words[i], *(int(value) for value in words[i+1:i+4]))
                 for i in range(1, len(words), 4))
    elf.check(puzzle, tape)
    if len(tape) > len(parents[0]):
        raise ValueError("Solver returned a longer program")
    return tape


def compare_puzzle(key, puzzle, base, variants, binaries, seeds, seconds, measure_cpu):
    trials = {}
    for mode in MODES:
        parents = [base]
        if mode == "anneal_seeded":
            parents.extend(program for program, _ in variants)
        hashes = [hashlib.sha256(json.dumps(program, separators=(",", ":")).encode()).hexdigest()
                  for program in parents]
        earned = base
        winning_seed = None
        errors = []
        timeouts = 0
        cpu_seconds = 0.0
        started = time.monotonic()
        start_cpu = resource.getrusage(resource.RUSAGE_CHILDREN) if measure_cpu else None
        for seed in seeds:
            try:
                tape = search_one(binaries[mode], puzzle, mode, parents, seed, seconds)
                if len(tape) < len(earned):
                    earned, winning_seed = tape, seed
            except subprocess.TimeoutExpired:
                timeouts += 1
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                errors.append([key, seed, str(error)])
        if start_cpu is not None:
            end_cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
            cpu_seconds = end_cpu.ru_utime + end_cpu.ru_stime - start_cpu.ru_utime - start_cpu.ru_stime
        trials[mode] = (earned, winning_seed, hashes, errors, timeouts, cpu_seconds, time.monotonic() - started)
    return key, trials


def compare(args, puzzles, best, alternatives, recent, merged, hansen):
    if not args.experiment:
        return {}, {}
    try:
        if args.cohort == "slack":
            groups, tight_count = slack_cohort(args, puzzles, merged)
        else:
            groups, tight_count = cohort(args, puzzles, alternatives, recent, merged)
        binaries = build(hansen, args.out / "bin")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {"error": str(error)}, {}
    seeds = tuple(seed + args.seed_batch * len(SEEDS) for seed in SEEDS)
    binary_hashes = {mode: elf.sha256(path) for mode, path in binaries.items()}
    measure_cpu = resource is not None and args.search_workers == 1
    arms = {mode: {"trials": 0, "cpu_seconds": 0.0, "solver_seconds": 0.0, "timeouts": 0, "errors": []}
            for mode in MODES}
    rows = {}
    changes = {}

    def search(key):
        return compare_puzzle(key, puzzles[key], best[key][0], alternatives.get(key, []),
                              binaries, seeds, args.seconds, measure_cpu)

    with ThreadPoolExecutor(max_workers=args.search_workers) as executor:
        for key, trials in executor.map(search, chain.from_iterable(groups.values())):
            base, origin = best[key]
            rows[key] = {}
            for mode, (earned, seed, hashes, errors, timeouts, cpu_seconds, elapsed) in trials.items():
                arm = arms[mode]
                arm["trials"] += len(seeds)
                arm["cpu_seconds"] += cpu_seconds
                arm["solver_seconds"] += elapsed
                arm["timeouts"] += timeouts
                arm["errors"].extend(errors)
                rows[key][mode] = {"steps": len(earned), "parent_sha256": hashes}
                if len(earned) < len(changes.get(key, (base,))[0]):
                    changes[key] = (earned, {"source": f"Wang {mode}", "binary_sha256": binary_hashes[mode],
                                            "seed": seed, "parent_sha256": hashes,
                                            "parent_sources": [origin] + (
                                                [provenance for _, provenance in alternatives.get(key, [])]
                                                if mode == "anneal_seeded" else [])})
            if len(rows) % 5 == 0:
                print(f"Search: {len(rows)} puzzles compared", flush=True)
    for mode, arm in arms.items():
        arm["saved"] = sum(merged[key] - trials[mode]["steps"] for key, trials in rows.items())
        arm["improved"] = sum(merged[key] > trials[mode]["steps"] for key, trials in rows.items())
        other = next(other for other in MODES if other != mode)
        arm["unique_saved"] = sum(max(0, trials[other]["steps"] - trials[mode]["steps"]) for trials in rows.values())
        cpu_seconds = arm["cpu_seconds"]
        solver_seconds = arm["solver_seconds"]
        arm["saved_per_core_hour"] = round(arm["saved"] * 3600 / cpu_seconds, 2) if cpu_seconds else None
        arm["saved_per_solver_hour"] = round(arm["saved"] * 3600 / solver_seconds, 2) if solver_seconds else None
        arm["cpu_seconds"] = round(cpu_seconds, 3) if measure_cpu else None
        arm["solver_seconds"] = round(solver_seconds, 3)
    report = {"cohorts": groups, "at_simple_lower_bound": tight_count, "seeds": seeds,
              "rounds": ROUNDS, "timeout_seconds": args.seconds, "workers": args.search_workers,
              "binary_sha256": binary_hashes, "arms": arms, "rows": rows}
    if any(arm["errors"] for arm in arms.values()):
        report["error"] = "Some solver trials failed. See arms for details."
    return report, changes
