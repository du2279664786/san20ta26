"""Transfer only the verified program pool between runner jobs."""

import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

FILES = ("submission.csv", "report.json", "alternatives.json")
OPTIONAL = ("submissions.json", "account-best.json")


def validate(source, track):
    report = json.loads((source / "report.json").read_text(encoding="utf-8"))
    with (source / "submission.csv").open("rb") as stream:
        sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    if report["track"] != track or report["sha256"] != sha256:
        raise ValueError("Checkpoint track or CSV SHA-256 does not match the report.")
    alternatives = json.loads((source / "alternatives.json").read_text(encoding="utf-8"))
    if not isinstance(alternatives, dict):
        raise ValueError("Invalid alternatives in the checkpoint.")
    return report


def export_state(output, track, directory):
    source = (output / track / "latest").resolve(strict=True)
    if directory.exists():
        raise ValueError("Choose a fresh export directory.")
    directory.mkdir(parents=True)
    try:
        for name in FILES:
            shutil.copyfile(source / name, directory / name)
        for name in OPTIONAL:
            if (output / track / name).is_file():
                shutil.copyfile(output / track / name, directory / name)
        return validate(directory, track)
    except BaseException:
        shutil.rmtree(directory)
        raise


def restore_state(output, track, directory):
    destination = output / track
    latest = destination / "latest"
    if latest.exists() or latest.is_symlink():
        raise ValueError("Restore into an empty track.")
    destination.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="run-restored-", dir=destination))
    try:
        for name in FILES:
            shutil.copyfile(directory / name, stage / name)
        report = validate(stage, track)
        latest.symlink_to(stage.name, target_is_directory=True)
        for name in OPTIONAL:
            if (directory / name).is_file():
                shutil.copyfile(directory / name, destination / name)
        return report
    except BaseException:
        if not latest.is_symlink():
            shutil.rmtree(stage)
        raise


def reconcile(output, incoming, puzzles_path):
    """Fold a concurrent independent winner into this run before publishing the shared pool."""
    import main as pipeline
    from submission import OFFICIAL_PUZZLES_SHA256, record_best, save_journal

    track = output / "independent"
    local = track / "latest"
    digest = pipeline.elf.sha256(puzzles_path)
    if digest != OFFICIAL_PUZZLES_SHA256:
        raise ValueError("Unexpected competition puzzles")
    puzzles = {p.id: p for p in pipeline.elf.read_puzzles(puzzles_path)}
    best, alternatives = {}, {}
    current = validate(local, "independent")
    for folder in (local, incoming):
        report = validate(folder, "independent")
        if report["puzzles_sha256"] != digest:
            raise ValueError("Checkpoint from different puzzles")
        rows = pipeline.elf.read_submission(folder / "submission.csv")
        if pipeline.elf.score(list(puzzles.values()), rows) != report["final"]:
            raise ValueError("Incorrect saved score")
        for key, tape in rows.items():
            pipeline.offer(key, tape, report["origins"][key], puzzles, best, alternatives)
        for key, variants in json.loads((folder / "alternatives.json").read_text()).items():
            for raw, origin in variants:
                tape = tuple(map(tuple, raw))
                pipeline.elf.check(puzzles[key], tape)
                pipeline.offer(key, tape, origin, puzzles, best, alternatives)
    # The newest committed journal is authoritative for attempts already reconciled.
    journal = track / "submissions.json"
    if (incoming / journal.name).exists():
        attempts = json.loads(journal.read_text()) if journal.exists() else {}
        attempts.update(json.loads((incoming / journal.name).read_text()))
        save_journal(journal, attempts)
    if (incoming / "account-best.json").exists():
        record_best(track, [record_best(incoming, [])])
    stage = Path(tempfile.mkdtemp(prefix="run-merged-", dir=track))
    csv = stage / "submission.csv"
    score = pipeline.elf.write_submission(csv, list(puzzles.values()), {k:v[0] for k,v in best.items()})
    if pipeline.machine.score(pipeline.machine.load_puzzles(puzzles_path), pipeline.machine.load_programs(csv)) != score:
        raise ValueError("Independent verification failed")
    current.update(concurrent_gain=current["final"]-score, final=score, sha256=pipeline.elf.sha256(csv),
                   origins={k:v[1] for k,v in best.items()})
    (stage / "report.json").write_text(json.dumps(current, indent=2))
    (stage / "alternatives.json").write_text(json.dumps(alternatives))
    pipeline.publish_latest(stage.with_suffix(".link"), stage, local)
    return current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("export", "restore", "reconcile"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--out", type=Path, default=Path(__file__).with_name("out"))
    parser.add_argument("--track", choices=("public", "independent", "assisted"), default="public")
    args = parser.parse_args()
    action = export_state if args.action == "export" else restore_state
    try:
        if args.action == "reconcile":
            if args.track != "independent":
                parser.error("Reconciliation is only for independent results")
            from kaggle_sources import competition_data
            args.puzzles = Path(__file__).with_name("data") / "puzzles.csv"
            if not args.puzzles.is_file():
                args.kaggle = "kaggle"
                competition_data(args)
            report = reconcile(args.out, args.directory, args.puzzles)
        else:
            report = action(args.out, args.track, args.directory)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Checkpoint error: {error}\n")
    print(json.dumps({"track": args.track, "instructions": report["final"], "sha256": report["sha256"]}))


if __name__ == "__main__":
    main()
