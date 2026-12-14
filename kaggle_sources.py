"""Read public Kaggle outputs as data and cache successful downloads."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
COMPETITION = "santa-2026"
TOOLS = Path(os.environ.get("SANTA_TOOLS_DIR", ROOT.parent / "tools")).resolve()
FIXED = TOOLS / "kaggle-competitions/santa-2026/requests/public_sources.txt"
MAX_CSV_SIZE = 32 * 1024 * 1024
REF = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+")


REVIEWED = json.loads((ROOT / "reviewed_sources.json").read_text())
for name, spec in REVIEWED.items():
    if not REF.fullmatch(name) or not spec.get("license") or not spec.get("file"):
        raise ValueError("Invalid reviewed dataset specification")


class NoCSVOutputs(ValueError):
    pass


def call(args, *command):
    result = subprocess.run([args.kaggle, *command], check=False, text=True,
                            capture_output=True, timeout=120)
    if result.returncode:
        error = (result.stderr or result.stdout).strip().splitlines()
        last = error[-1] if error else f"Kaggle exited {result.returncode}"
        message = next((line for line in error if "429" in line or "Client Error" in line), last)
        # A failing CLI can print a signed download URL in its traceback.
        if "ConnectionPool" in message or "url:" in message.lower():
            raise ValueError("429 rate limit" if "429" in message else "connection failed")
        raise ValueError(re.sub(r"https?://\S+", "[URL]", message)[:240])
    return result.stdout


def competition_data(args):
    args.puzzles.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.puzzles.parent) as directory:
        stage = Path(directory)
        try:
            call(args, "competitions", "download", COMPETITION, "-p", directory)
            with zipfile.ZipFile(stage / (COMPETITION + ".zip")) as archive:
                files = [(stage / "puzzles.csv", args.puzzles),
                         (stage / "sample_submission.csv", args.puzzles.with_name("sample_submission.csv"))]
                for temporary, _ in files:
                    temporary.write_bytes(archive.read(temporary.name))
            for temporary, target in files:
                temporary.replace(target)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, subprocess.SubprocessError) as error:
            raise ValueError(f"Official data download failed. Place puzzles.csv at {args.puzzles}. {error}") from error


def read_json(args, *command):
    return json.JSONDecoder().raw_decode(call(args, *command, "--format", "json").lstrip())[0]


def discover(args, sources, report):
    def bounded(value):
        return min(max(value, 0), 100)

    dataset_limit = bounded(args.discover)
    recent_limit = bounded(args.discover if args.discover_recent is None else args.discover_recent)
    score_limit = bounded(args.discover if args.discover_score is None else args.discover_score)
    seen = set()
    for sort, limit in (("scoreAscending", score_limit), ("dateRun", recent_limit)):
        if limit <= 0:
            continue
        try:
            rows = read_json(args, "kernels", "list", "--competition", COMPETITION,
                             "--sort-by", sort, "--page-size", str(limit + len(seen)))
            refs = []
            for row in rows:
                ref = row.get("ref") or ""
                if REF.fullmatch(ref) and ref not in seen:
                    sources["kernel", ref] = row.get("lastRunTime")
                    refs.append(ref)
                    seen.add(ref)
                if len(refs) >= limit:
                    break
            report.append({"source": f"discover kernels {sort}", "status": "listed", "refs": refs})
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            report.append({"source": f"discover kernels {sort}", "error": str(error)})
    try:
        rows = read_json(args, "datasets", "list", "-s", "santa 2026", "--sort-by", "updated",
                         "--page-size", str(max(1, dataset_limit)))
        report.append({"source": "discover datasets", "status": "listed",
                       "refs": [r.get("ref") for r in rows[:dataset_limit]]})
        for row in rows[:dataset_limit]:
            ref = row.get("ref", "")
            if REF.fullmatch(ref):
                sources["dataset", ref] = row.get("lastUpdated")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        report.append({"source": "discover datasets", "error": str(error)})
    from discover_santa_discussion import candidate_links
    from urllib.parse import urlsplit

    try:
        count = bounded(getattr(args, "discussion_limit", 10))
        if not count:
            return
        topics = read_json(args, "competitions", "topics", "list", COMPETITION,
                           "--sort-by", "new", "-q")
        for topic in topics[:count]:
            try:
                topic_id = str(topic["id"])
                result = read_json(args, "competitions", "topics", "show", COMPETITION, topic_id)
                sections = [result.get("topic", {}), *result.get("comments", [])]
                for section in sections:
                    for link, kind in candidate_links(section.get("content") or ""):
                        if kind in {"dataset", "notebook"}:
                            ref = "/".join(urlsplit(link).path.split("/")[2:4])
                            if REF.fullmatch(ref):
                                sources.setdefault(("kernel" if kind == "notebook" else kind, ref), None)
                        elif kind in {"github", "csv"}:
                            entry = {"source": link, "topic": topic_id, "status": "review"}
                            if entry not in report:
                                report.append(entry)
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                report.append({"source": f"discussion {topic.get('id', '?')}", "error": str(error)})
                if "429" in str(error):
                    break
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        report.append({"source": "discover discussion", "error": str(error)})


def archive_csvs(stage):
    for index, package in enumerate(sorted(stage.rglob("*.zip"))):
        with zipfile.ZipFile(package) as archive, tempfile.TemporaryDirectory(dir=stage) as members:
            extracted = Path(members)
            archived = []
            remaining = MAX_CSV_SIZE * 4
            for position, entry in enumerate(archive.infolist()):
                if (not entry.filename.lower().endswith(".csv") or entry.is_dir()
                        or entry.file_size > min(remaining, MAX_CSV_SIZE)):
                    continue
                # Use generated paths on disk, and retain the original member name for provenance.
                dest = extracted / f"{position}.csv"
                with archive.open(entry) as source, dest.open("wb") as output:
                    shutil.copyfileobj(source, output)
                archived.append((dest, entry.filename))
                remaining -= entry.file_size
            folder = stage / f"zip-members-{index}"
            folder.mkdir()
            for dest, name in archived:
                path = folder / dest.name
                dest.replace(path)
                yield path, f"{package.name}/{name}"


def has_lengths(previous):
    return any(isinstance(item, dict) and item.get("lengths") for item in previous.get("verified", []))


def collect_source(args, kind, ref, version, cache, previous=None):
    directory = cache / kind / Path(ref)
    directory.mkdir(parents=True, exist_ok=True)
    current = directory / "latest"
    download_ref = ref
    if kind == "dataset":
        if (getattr(args, "light", False) and ref not in REVIEWED and version
                and previous and has_lengths(previous) and previous.get("listed_at") == version):
            return None, previous, "reused"
        try:
            output = call(args, "datasets", "status", ref, "--format", "json(current_version_number)")
            metadata = json.loads(output)
            number = metadata.get("currentVersionNumber", metadata.get("current_version_number"))
            if str(number).isdigit() and int(number) > 0:
                version = str(number)
                download_ref = f"{ref}/{version}"
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
            if isinstance(error, FileNotFoundError) or "429" in str(error):
                raise
    # Report entries are only reused alongside the verified, cumulative pool.
    # A missing version, changed validator or lost assisted checkpoint forces a fetch.
    if version and previous and str(previous["version"]) == str(version):
        # Unreviewed datasets need per-puzzle lengths before a later runner can
        # compare them without downloading the archive again.
        if not (kind == "dataset" and ref not in REVIEWED and not has_lengths(previous)):
            if kind == "dataset" and ref in REVIEWED:
                with tempfile.TemporaryDirectory() as temp:
                    call(args, "datasets", "metadata", ref, "-p", temp)
                    info = json.loads((Path(temp) / "dataset-metadata.json").read_text())
                    names = [x["name"].lower() for x in info.get("info", info).get("licenses", [])]
                    if names != [REVIEWED[ref]["license"]]:
                        raise ValueError("Reviewed dataset license changed")
            return None, previous, "reused"
    if current.exists() and version and not (kind == "dataset" and ref in REVIEWED):
        snapshot = current.resolve()
        previous = json.loads((snapshot / "source.json").read_text())
        if previous["version"] == version:
            return snapshot, previous, "cached"
    stage = Path(tempfile.mkdtemp(prefix="download-", dir=directory))
    try:
        licenses = []
        if kind == "dataset":
            call(args, "datasets", "download", download_ref, "-p", str(stage), "-q")
            try:
                call(args, "datasets", "metadata", ref, "-p", str(stage))
                metadata = json.loads((stage / "dataset-metadata.json").read_text())
                licenses = [x["name"] for x in metadata.get("info", metadata).get("licenses", [])
                            if isinstance(x, dict) and x.get("name")]
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        else:
            call(args, "kernels", "output", ref, "-p", str(stage), "-q",
                 "--file-pattern", r"(?i)\.(csv|zip)$")
        files = {str(p.relative_to(stage)): str(p.relative_to(stage))
                 for p in sorted(stage.rglob("*.csv")) if p.is_file() and p.stat().st_size <= MAX_CSV_SIZE}
        files.update((str(p.relative_to(stage)), member) for p, member in archive_csvs(stage))
        if not files:
            raise NoCSVOutputs("no CSV outputs")
        receipt = {"version": version, "owner": ref.split("/")[0], "licenses": licenses, "files": files}
        (stage / "source.json").write_text(json.dumps(receipt))
        pointer = directory / (stage.name + ".link")
        pointer.symlink_to(stage.name)
        pointer.replace(current)
        return stage, receipt, "downloaded"
    except BaseException:
        shutil.rmtree(stage)
        raise


def sync(args, index=None):
    index = index or {}
    sources = {tuple(line.split()): None for line in FIXED.read_text().splitlines()
               if line.strip() and not line.lstrip().startswith("#")}
    candidates, report = [], []
    if args.discover or args.discover_recent or args.discover_score:
        priority = {("dataset", ref): None for ref in REVIEWED}
        priority.update({key: value for key, value in sources.items() if key[0] == "dataset"})
        discover(args, priority, report)
        sources = {**priority, **{key: value for key, value in sources.items() if key not in priority}}
    if getattr(args, "light", False) and index:
        # Unversioned fixed kernels and forum links are checked in full rounds.
        sources = {k:v for k,v in sources.items()
                   if v or (k[0] == "dataset" and k[1] in REVIEWED)}
    cache = args.cache
    blocked = False
    backed_off = False
    for (kind, ref), version in sources.items():
        source_id = f"{kind}:{ref}"
        receipt_path = cache / kind / Path(ref) / "latest"
        try:
            previous = index.get(source_id)
            same_kernel = (kind == "kernel" and version and previous
                           and str(previous.get("version")) == str(version))
            if same_kernel and previous.get("status") == "review":
                if time.time() - previous["seen"] < 86400:
                    report.append({"source": source_id, "version": version, "status": "review_cached"})
                    continue
                previous = None
                same_kernel = False
            if blocked and not same_kernel:
                raise ValueError("download skipped after rate limit or missing CLI")
            try:
                path, receipt, status = collect_source(args, kind, ref, version, cache, previous)
            except (ValueError, subprocess.TimeoutExpired) as error:
                if "429" in str(error) and not backed_off:
                    backed_off = True
                    report.append({"source": source_id, "status": "backoff", "seconds": 60})
                    time.sleep(60)
                elif isinstance(error, subprocess.TimeoutExpired) or "connection failed" in str(error):
                    time.sleep(2)
                else:
                    raise
                path, receipt, status = collect_source(args, kind, ref, version, cache, previous)
            report.append({"source": source_id, "owner": receipt.get("owner"), "listed_at": version,
                           "version": receipt["version"], "licenses": receipt.get("licenses", []), "status": status})
            if status == "reused":
                continue
        except (OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
            entry = {"source": source_id, "used_cache": receipt_path.exists()}
            if isinstance(error, NoCSVOutputs):
                entry["status"] = "review"
                entry["version"] = version
                entry["reason"] = str(error)
            else:
                entry["error"] = str(error)
            report.append(entry)
            blocked |= isinstance(error, FileNotFoundError) or "429" in str(error)
            if not receipt_path.exists():
                continue
            path = receipt_path.resolve()
            receipt = json.loads((path / "source.json").read_text())
        label = source_id + (f"@{receipt['version']}" if receipt["version"] else "")
        candidates.extend((path / name, f"{label}/{member}") for name, member in receipt["files"].items())
    return candidates, report
