#!/usr/bin/env python3
"""Put one job the candidate found themselves on the job list, for /add-job.

The job list is job_scraper/seen_jobs.json, the same file /scrape fills and
/rank scores. This tool keeps that file out of the conversation, as
scrape_state.py and rank_state.py do, and does two things:

  find   Is this posting already on the list? Matched by its link (case,
         `www.`, a trailing slash, the fragment and tracking parameters
         ignored; LinkedIn job links compared by job number), and, when
         --company and --title are given, by company and title the way /scrape
         dedupes. It also says whether the company and role are already in
         job_search_tracker.csv. Run it before reading the page, and again
         with --company/--title once the posting has been read. When the job
         it finds is one the candidate didn't add and /scrape or /rank set it
         aside (`skipped`) or it has `expired`, it records the lookup on that
         entry (`"looked_up": "YYYY-MM-DD"`), so the exporter lists it in the
         snapshot with its `folderStatus`. Nothing else is ever written.
  add    Store the job once, as `new`, marked as added by the candidate
         (`"added_by": "candidate"`, which the exporter writes as the
         snapshot's `addedBy`). It refuses a job that `find` would match, so a
         second add of the same posting adds nothing. /rank's own
         `rank_state.py apply` then scores it like every other job.
  clean  Delete /add-job's two working files, job_scraper/add-job.json and
         job_scraper/add-job-score.json (next to the job list), and nothing
         else. /add-job runs it at the end of every run, whatever step the run
         ended at. Both files are git-ignored.

Usage:
  python3 tools/add_job.py find --url URL [--company TEXT --title TEXT]
  python3 tools/add_job.py add --job JOB.json
  python3 tools/add_job.py clean

JOB.json is one object: title and company (required), url (an http(s) link,
or null for posting text pasted without one), location, posted_date and
deadline (YYYY-MM-DD or null), and how it was read: "read": "link" or "pasted".

Both print one JSON object on stdout:
  find  {"found": false, "in_tracker": false}
        {"found": true, "key": ..., "title": ..., "company": ..., "url": ...,
         "status": ..., "matched_by": "url" | "company_title", "in_tracker": ...}
  add   {"added": true, "key": ...}
        {"added": false, "reason": "already_on_list", "existing": {...find's fields}}
        (a refusal records the lookup as find does)
  clean {"removed": [the working files it deleted, by name]}

Exit 0 on success (a duplicate is a success that adds nothing); 1 on a bad
job file or state. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from job_key import make_key  # noqa: E402
from rank_state import STATE, TRACKER, load_state, norm, save_state, tracker_pairs  # noqa: E402

ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Query parameters that name the posting itself; every other one is tracking.
KEEP_QUERY = {"gh_jid", "ashby_jid", "jk", "vjk", "jobid", "job_id", "id", "token", "for", "currentjobid"}
LINKEDIN_JOB = re.compile(r"/jobs/view/(?:[^/]*?-)?(\d{6,})/?$")
# A job board's own job number names one posting wherever the link points: a careers page
# with ?gh_jid=123 and job-boards.greenhouse.io/<board>/jobs/123 are the same job.
GREENHOUSE_PATH = re.compile(r"/jobs/(\d+)/?$")
JOB_UUID = re.compile(r"/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:/|$)")
READ_HOW = ("link", "pasted")
# A job on the list that isn't a match: the candidate looking one up is recorded, so the
# snapshot can show it (JobSleuth's `folderStatus`). Only for jobs the candidate didn't add.
LOOKED_UP_STATUSES = ("skipped", "expired")


def link_identity(url: str | None) -> str | None:
    """A link reduced to what names the posting, for comparing two links."""
    if not isinstance(url, str) or not url.strip():
        return None
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    query = dict((k.lower(), v) for k, v in parse_qsl(parts.query))
    if host.endswith("linkedin.com"):
        m = LINKEDIN_JOB.search(parts.path)
        job = m.group(1) if m else query.get("currentjobid")
        if job:
            return f"linkedin.com/jobs/view/{job}"
    if query.get("gh_jid", "").isdigit():
        return f"greenhouse:{query['gh_jid']}"
    if host.endswith("greenhouse.io") and (m := GREENHOUSE_PATH.search(parts.path)):
        return f"greenhouse:{m.group(1)}"
    if host.endswith("greenhouse.io") and query.get("token", "").isdigit():
        return f"greenhouse:{query['token']}"
    if re.fullmatch(r"[0-9a-f-]{36}", query.get("ashby_jid", "").lower()):
        return f"ashby:{query['ashby_jid'].lower()}"
    if host in ("jobs.ashbyhq.com", "jobs.lever.co", "jobs.eu.lever.co") and (m := JOB_UUID.search(parts.path.lower())):
        return f"{'ashby' if 'ashby' in host else 'lever'}:{m.group(1)}"
    kept = sorted((k, v) for k, v in query.items() if k in KEEP_QUERY)
    path = parts.path.rstrip("/")
    return f"{host}{path}" + (f"?{urlencode(kept)}" if kept else "")


def describe(key: str, entry: dict, matched_by: str, tracker: set) -> dict:
    return {
        "found": True,
        "key": key,
        "title": entry.get("title"),
        "company": entry.get("company"),
        "url": entry.get("url"),
        "status": entry.get("status"),
        "matched_by": matched_by,
        "in_tracker": (norm(entry.get("company")), norm(entry.get("title"))) in tracker,
    }


def find(seen: dict, tracker: set, url: str | None, company: str | None, title: str | None) -> dict:
    wanted = link_identity(url)
    pair = (norm(company), norm(title)) if company and title else None
    if wanted:
        for key, entry in seen.items():
            if isinstance(entry, dict) and link_identity(entry.get("url")) == wanted:
                return describe(key, entry, "url", tracker)
    if pair:
        for key, entry in seen.items():
            if isinstance(entry, dict) and (norm(entry.get("company")), norm(entry.get("title"))) == pair:
                return describe(key, entry, "company_title", tracker)
    return {"found": False, "in_tracker": bool(pair and pair in tracker)}


def _date(job: dict, field: str):
    value = job.get(field)
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not ISO.match(value.strip()):
        raise ValueError(f"{field} must be YYYY-MM-DD or null")
    date.fromisoformat(value.strip())
    return value.strip()


def entry_from(job: dict, today: date) -> dict:
    if not isinstance(job, dict):
        raise ValueError("the job file must hold one JSON object")
    for field in ("title", "company"):
        if not isinstance(job.get(field), str) or not job[field].strip():
            raise ValueError(f"job needs a non-empty {field}")
    url = job.get("url")
    if url not in (None, ""):
        parts = urlsplit(str(url).strip())
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"job has an invalid posting link: {url}")
        url = str(url).strip()
    else:
        url = None
    read = job.get("read")
    if read not in READ_HOW:
        raise ValueError(f"read must be one of {', '.join(READ_HOW)}")
    location = job.get("location")
    portal = (urlsplit(url).hostname or "").lower().removeprefix("www.") if url else "pasted"
    return {
        "title": " ".join(job["title"].split()),
        "company": " ".join(job["company"].split()),
        "url": url,
        "location": " ".join(location.split()) if isinstance(location, str) and location.strip() else None,
        "first_seen": today.isoformat(),
        "posted_date": _date(job, "posted_date"),
        "deadline": _date(job, "deadline"),
        "status": "new",
        "portal": portal,
        "source": read,
        "added_by": "candidate",
    }


def note_lookup(seen: dict, result: dict, today: date) -> bool:
    """Record on a skipped or expired entry the candidate didn't add that they looked it up today.
    True when the entry changed, so the caller saves the list; a second lookup the same day changes nothing."""
    entry = seen.get(result.get("key")) if result.get("found") else None
    if not isinstance(entry, dict) or entry.get("status") not in LOOKED_UP_STATUSES or entry.get("added_by") == "candidate":
        return False
    if entry.get("looked_up") == today.isoformat():
        return False
    entry["looked_up"] = today.isoformat()
    return True


WORKING_FILES = ("add-job.json", "add-job-score.json")


def clean(folder: Path) -> dict:
    removed = []
    for name in WORKING_FILES:
        path = folder / name
        if path.is_file():
            path.unlink()
            removed.append(name)
    return {"removed": removed}


def run(args) -> dict:
    if args.command == "clean":
        return clean(args.state.parent)
    doc, seen = load_state(args.state) if args.state.exists() else ({"seen": {}}, None)
    if seen is None:
        seen = doc["seen"]
    tracker = tracker_pairs(args.tracker)
    if args.command == "find":
        if not args.url and not (args.company and args.title):
            raise ValueError("find needs --url, or --company and --title")
        result = find(seen, tracker, args.url, args.company, args.title)
        if note_lookup(seen, result, args.today):
            save_state(args.state, doc)
        return result

    try:
        job = json.loads(Path(args.job).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read the job file {args.job}: {exc}") from exc
    entry = entry_from(job, args.today)
    existing = find(seen, tracker, entry["url"], entry["company"], entry["title"])
    if existing["found"]:
        if note_lookup(seen, existing, args.today):
            save_state(args.state, doc)
        return {"added": False, "reason": "already_on_list", "existing": existing}
    key = make_key(entry["company"], entry["title"], entry["url"] or "")
    if key in seen:
        return {"added": False, "reason": "already_on_list", "existing": describe(key, seen[key], "key", tracker)}
    seen[key] = entry
    args.state.parent.mkdir(parents=True, exist_ok=True)
    save_state(args.state, doc)
    return {"added": True, "key": key, "in_tracker": existing["in_tracker"]}


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="add_job.py", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("find", "add", "clean"))
    parser.add_argument("--url")
    parser.add_argument("--company")
    parser.add_argument("--title")
    parser.add_argument("--job", type=Path)
    parser.add_argument("--state", type=Path, default=STATE)
    parser.add_argument("--tracker", type=Path, default=TRACKER)
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    args = parser.parse_args(argv)
    if args.command == "add" and args.job is None:
        parser.error("add needs --job")
    try:
        print(json.dumps(run(args), ensure_ascii=False))
    except ValueError as exc:
        print(f"add_job: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
