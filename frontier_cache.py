"""Index verified inputs inside the cumulative public checkpoint, never remote code."""
import json
import time
from collections import Counter
from kaggle_sources import REVIEWED

WEEK = 7 * 86400


def restore(previous, assisted, digest):
    if previous.get("validator") != digest:
        return {}
    index = dict(previous.get("source_index", {}))
    path = assisted / "report.json"
    credits = json.loads(path.read_text()).get("credits", {}) if path.is_file() else {}
    for ref, spec in REVIEWED.items():
        name = "dataset:" + ref
        if name in index:
            entry = index[name]
            credit = credits.get(f"{ref}/versions/{entry['version']}", {})
            if credit.get("license") != spec["license"] or not credit.get("sha256"):
                del index[name]
    return index


def replay(index, rows, notes):
    """Retained best rows and variants already include every cached input."""
    for row in rows:
        if row.get("status") != "reused":
            continue
        for f in index[row["source"]]["verified"]:
            sha = f["sha256"]
            if sha in notes["files"]:
                notes.setdefault("duplicates", {})[f["source"]] = notes["files"][sha]
            else:
                notes["files"][sha] = f["source"]
                notes.setdefault("verified_files", []).append(f)


def snapshot(index, rows, notes, previous, before, merged, best):
    now = int(time.time())
    by_label = {f["source"]: f for f in notes.get("verified_files", [])}
    for label, original in notes.get("duplicates", {}).items():
        if original in by_label:
            by_label[label] = dict(by_label[original], source=label)
    events = [e for e in previous.get("source_events", []) if e["at"] >= now - WEEK]
    gains, failures = Counter(), Counter()
    for key, length in merged.items():
        if key in before and length < before[key]:
            source = best[key][1]["source"].split("@")[0]
            if source.startswith(("dataset:", "kernel:")):
                gains["/".join(source.split("/")[:2])] += before[key] - length
    for row in rows:
        source, version = row["source"], row.get("version")
        if "error" in row:
            failures[source] += 1
        if not version or row.get("status") not in ("downloaded", "cached", "reused", "review"):
            continue
        prefix = f"{source}@{version}/"
        files = [f for name, f in by_label.items() if name.startswith(prefix)]
        if any(msg[0].startswith(prefix) for msg in notes["file_errors"]):
            failures[source] += 1
            continue
        if files:
            index[source] = {**row, "verified": files, "seen": now}
        elif source.startswith("kernel:"):
            index[source] = {"source": source, "version": version, "verified": [],
                             "status": "review", "seen": now}
    if gains or failures:
        events.append({"at": now, "saved": dict(gains), "errors": dict(failures)})
    totals = {}
    for category in ("saved", "errors"):
        count = Counter()
        for event in events:
            count.update(event[category])
        totals[category] = dict(count.most_common())
    return {"source_index": {k:v for k,v in index.items() if v["seen"] >= now - WEEK},
            "source_events": events, "week": totals,
            "reuse_count": sum(r.get("status") == "reused" for r in rows)}
