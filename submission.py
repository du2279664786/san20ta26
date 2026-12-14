"""Submit a verified result if it improves on Kaggle."""

import json
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from kaggle_sources import COMPETITION, call

OFFICIAL_PUZZLES_SHA256 = "b0c70d849eca078a0e1cf9a4f7b47fd40b7435663f6f84de6725f84724500428"
HISTORY_LIMIT = 200
DAILY_SUBMISSIONS = 5


def save_journal(path, attempts):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(attempts, stream, indent=2)
            stream.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def status_of(row):
    return str(row.get("status", "")).rsplit(".", 1)[-1].lower()


def utc_day():
    return datetime.now(timezone.utc).date().isoformat()


def submission_day(row):
    raw = str(row.get("date") or row.get("dateSubmitted") or "")
    day = raw[:10]
    if len(day) == 10 and day[4] == "-" and day[7] == "-":
        return day
    return None


def automatic_submissions_today(history, day):
    return sum(
        str(row.get("description") or "").startswith(("Santa independent ", "Santa assisted "))
        and status_of(row) != "error"
        and submission_day(row) == day
        for row in history
    )


def public_score(row):
    value = row.get("publicScore")
    if value in (None, ""):
        return None
    try:
        score = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError(f"Unexpected Kaggle public score: {value!r}") from error
    if not score.is_finite() or score < 0 or score != score.to_integral_value():
        raise ValueError(f"Unexpected Kaggle public score: {value!r}")
    return int(score)


def consider_submission(args, output, csv_path, report, *, assisted=False):
    """Read the remote state first; only the explicit submit flag can upload."""
    track = "assisted" if assisted else "independent"
    if report["track"] != track or report["puzzles_sha256"] != OFFICIAL_PUZZLES_SHA256:
        raise ValueError("Submission requires the independent track and the official scored puzzles.csv.")
    sha = report["sha256"]
    score = report["final"]
    message = f"Santa {track} {score} sha256:{sha}"
    if assisted:
        if not report.get("credits") or report["puzzles"] != 1000:
            raise ValueError("Missing assisted provenance or coverage.")
        authors = sorted({source.split("/")[0] for source in report["credits"]})
        message += " via " + " + ".join(authors) + ", credits in run report"
    journal = output / "submissions.json"
    attempts = json.loads(journal.read_text()) if journal.is_file() else {}
    raw = call(args, "competitions", "submissions", COMPETITION,
               "--page-size", str(HISTORY_LIMIT), "--format", "json", "-q").strip()
    history = [] if raw == "No submissions found" else json.loads(raw)
    if not isinstance(history, list) or any(not isinstance(row, dict) for row in history):
        raise ValueError("Unrecognized Kaggle submissions response.")
    remote = {row.get("description"): row for row in history}
    dirty = False
    for attempt in attempts.values():
        matched = remote.get(attempt["message"])
        if matched is not None:
            resolved = "scoring_error" if status_of(matched) == "error" else "accepted"
            if attempt.get("status") != resolved or attempt.get("ref") != matched.get("ref"):
                attempt.update(status=resolved, ref=matched.get("ref"))
                dirty = True
    if dirty and args.submit:
        save_journal(journal, attempts)
    existing = next((row for row in history if f"sha256:{sha}" in str(row.get("description"))), None)
    if sha in attempts or existing is not None:
        previous = existing or {}
        return {"status": "skipped", "reason": "candidate already attempted", "score": score,
                "kaggle_best": min((s for row in history if (s := public_score(row)) is not None), default=None),
                "ref": previous.get("ref"), "actual": public_score(previous)}
    if len(history) >= HISTORY_LIMIT:
        return {"status": "skipped", "reason": "Kaggle history reached the listing limit", "score": score}
    if any(attempt["status"] == "unconfirmed" for attempt in attempts.values()):
        return {"status": "skipped", "reason": "a previous upload has not been confirmed", "score": score}
    scores = []
    for row in history:
        scored = public_score(row)
        if scored is not None:
            scores.append(scored)
        elif status_of(row) != "error":
            return {"status": "skipped", "reason": "a Kaggle submission is awaiting a score", "score": score}
    scores.extend(attempt["score"] for attempt in attempts.values() if attempt["status"] == "accepted")
    best = min(scores, default=None)
    result = {"score": score, "kaggle_best": best, "sha256": sha}
    if best is not None and score >= best:
        return {**result, "status": "skipped", "reason": "score did not improve"}
    if assisted:
        if not report["fresh"] or report["benchmark"] is None:
            return {**result, "status": "skipped", "reason": "missing fresh public benchmark"}
        if score > report["benchmark"]:
            return {**result, "status": "skipped", "reason": "behind verified public benchmark"}
        if best is None:
            return {**result, "status": "skipped", "reason": "no confirmed account score"}
    if automatic_submissions_today(history, utc_day()) >= DAILY_SUBMISSIONS:
        return {**result, "status": "skipped", "reason": "daily submission limit reached"}

    quota = json.loads(call(args, "competitions", "submission-limits", COMPETITION, "--json", "-q"))
    remaining = quota.get("numAllowedNow", quota.get("num_allowed_now"))
    if type(remaining) is not int:
        raise ValueError("Unrecognized Kaggle submission quota response.")
    if remaining < 1:
        return {**result, "status": "skipped", "reason": "no Kaggle submission quota"}
    if not args.submit:
        return {**result, "status": "would_submit", "remaining": remaining}

    attempt = {"status": "unconfirmed", "score": score, "message": message}
    attempts[sha] = attempt
    save_journal(journal, attempts)
    try:
        response = call(args, "competitions", "submit", COMPETITION,
                        "-f", str(csv_path.resolve()), "-m", message, "-q")
        match = re.search(r"^Submission ref:\s*(\d+)\s*$", response, re.MULTILINE)
        if not match and "Successfully submitted" not in response:
            raise ValueError("Kaggle did not confirm accepting the CSV.")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise ValueError(f"Kaggle upload unconfirmed. Check history before retrying. {error}") from error
    attempt.update(status="accepted", ref=int(match[1]) if match else None)
    save_journal(journal, attempts)
    return {**result, "status": "accepted", "ref": attempt["ref"]}
