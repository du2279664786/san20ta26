"""Verify or test-submit the validated independent CSV with a Kaggle API token."""

import argparse
import fcntl
import getpass
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
TOKEN_FILE = ROOT / ".runtime/kaggle-api-token"


def configure():
    if not sys.stdin.isatty():
        raise ValueError("Run setup in your own terminal to enter the token securely.")
    token = getpass.getpass("Kaggle API Token (hidden): ").strip()
    if not token or any(value.isspace() for value in token):
        raise ValueError("Enter a single non-empty API token.")
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=TOKEN_FILE.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(token + "\n")
        temporary.replace(TOKEN_FILE)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print("Kaggle API token saved locally.")


def validated_candidate():
    import main as pipeline
    from submission import OFFICIAL_PUZZLES_SHA256

    latest = (ROOT / "out/independent/latest").resolve()
    report = json.loads((latest / "report.json").read_text())
    puzzles = ROOT / "data/puzzles.csv"
    csv = latest / "submission.csv"
    if report["track"] != "independent" or pipeline.elf.sha256(puzzles) != OFFICIAL_PUZZLES_SHA256:
        raise ValueError("Expected an independent result on the official puzzles.")
    score = pipeline.elf.score(pipeline.elf.read_puzzles(puzzles), pipeline.elf.read_submission(csv))
    other = pipeline.machine.score(pipeline.machine.load_puzzles(puzzles), pipeline.machine.load_programs(csv))
    if score != other or score != report["final"] or pipeline.elf.sha256(csv) != report["sha256"]:
        raise ValueError("Saved result failed verification.")
    return csv, score, report["sha256"]


def submit(api, csv, score, sha):
    import requests
    from kagglesdk.competitions.types.competition_api_service import (
        ApiCreateSubmissionRequest,
        ApiListSubmissionsRequest,
        ApiStartSubmissionUploadRequest,
    )
    from submission import save_journal

    message = f"Santa token test {score} sha256:{sha}"
    history = ApiListSubmissionsRequest()
    history.competition_name = "santa-2026"
    history.page_size = 200
    for row in api.list_submissions(history).submissions or ():
        if row is not None and row.description == message:
            print(json.dumps({"ref": row.ref, "status": row.status.name, "score": row.public_score}))
            return
    journal = ROOT / "out/independent/token-test.json"
    if journal.exists():
        raise ValueError("A token test is already recorded locally. Check Kaggle history before retrying.")

    upload = ApiStartSubmissionUploadRequest()
    upload.competition_name = "santa-2026"
    upload.file_name = csv.name
    upload.content_length = csv.stat().st_size
    upload.last_modified_epoch_seconds = int(csv.stat().st_mtime)
    destination = api.start_submission_upload(upload)
    if urlsplit(destination.create_url).scheme != "https" or not destination.token:
        raise ValueError("Kaggle did not return a secure upload destination.")
    with csv.open("rb") as stream:
        response = requests.put(destination.create_url, data=stream, timeout=90, allow_redirects=False)
    if response.status_code not in (200, 201):
        raise ValueError(f"Kaggle file upload failed with HTTP {response.status_code}.")

    request = ApiCreateSubmissionRequest()
    request.competition_name = "santa-2026"
    request.blob_file_tokens = destination.token
    request.submission_description = message
    save_journal(journal, {"status": "unconfirmed", "description": message})
    reply = api.create_submission(request)
    if not reply.ref:
        raise ValueError("Kaggle did not return a submission ref. Check history before retrying.")
    save_journal(journal, {"status": "accepted", "description": message, "ref": reply.ref})
    print(json.dumps({"ref": reply.ref, "status": "accepted", "expected_score": score}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("setup", "check", "submit", "status"))
    parser.add_argument("--ref", type=int, help="Submission reference for status; defaults to the local token test.")
    args = parser.parse_args()
    if args.action == "setup":
        configure()
        return
    token = os.environ.get("KAGGLE_API_TOKEN", "").strip()
    if not token and TOKEN_FILE.is_file():
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError("Set KAGGLE_API_TOKEN or run the local setup command first.")

    from kagglesdk import KaggleClient, KaggleEnv
    from kagglesdk.competitions.types.competition_api_service import (
        ApiGetSubmissionLimitsRequest,
        ApiGetSubmissionRequest,
    )

    with KaggleClient(env=KaggleEnv.PROD, api_token=token) as client:
        api = client.competitions.competition_api_client
        if args.action == "status":
            ref = args.ref
            journal = ROOT / "out/independent/token-test.json"
            if ref is None and journal.exists():
                ref = json.loads(journal.read_text()).get("ref")
            if not ref:
                raise ValueError("Give the submission reference with --ref.")
            request = ApiGetSubmissionRequest()
            request.ref = ref
            row = api.get_submission(request)
            print(json.dumps({"ref": row.ref, "status": row.status.name, "score": row.public_score}))
            return
        request = ApiGetSubmissionLimitsRequest()
        request.competition_name = "santa-2026"
        remaining = api.get_submission_limits(request).num_allowed_now
        if args.action == "check":
            print(json.dumps({"auth": "KAGGLE_API_TOKEN", "remaining_submissions": remaining}))
        else:
            csv, score, sha = validated_candidate()
            with (ROOT / "out/independent/.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if remaining < 1:
                    raise ValueError("No remaining Kaggle submission quota.")
                submit(api, csv, score, sha)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
    except Exception as error:
        # HTTP errors can contain a temporary upload URL. Print only safe metadata.
        response = getattr(error, "response", None)
        status = getattr(response, "status_code", None)
        sys.exit(f"Kaggle token request failed ({type(error).__name__}"
                 + (f", HTTP {status})." if status else ")."))
