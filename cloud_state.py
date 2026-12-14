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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("export", "restore"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--out", type=Path, default=Path(__file__).with_name("out"))
    parser.add_argument("--track", choices=("public", "independent", "assisted"), default="public")
    args = parser.parse_args()
    action = export_state if args.action == "export" else restore_state
    try:
        report = action(args.out, args.track, args.directory)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Checkpoint error: {error}\n")
    print(json.dumps({"track": args.track, "instructions": report["final"], "sha256": report["sha256"]}))


if __name__ == "__main__":
    main()
