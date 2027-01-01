#!/usr/bin/env python3
"""Export the job-search workspace as a plain-data JSON snapshot for the JobSleuth app.

Reads the same sources as build_dashboard.py (job_search_tracker.csv,
job_scraper/seen_jobs.json, company_research/*.json, documents/applications/*/outcome.md)
through that script's own loaders, and writes one JSON document that matches
jobsleuth/schema/snapshot.schema.json.

The contract with the app is: every value is text, a number, a boolean, an ISO
date or an http(s) URL. Nothing is HTML. Text that came from a job posting or a
web page is passed through verbatim and the app renders it as text, so markup in
a posting can never become markup in the app. URLs that are not http(s) are
dropped (null). Document paths are emitted only when they stay inside cv/ or
cover_letters/.

Usage:
  python tools/export_snapshot.py                      # -> reports/jobsleuth-snapshot.json
  python tools/export_snapshot.py --out -              # -> stdout
  python tools/export_snapshot.py --floor 150 --target 190 --optimum 230   # instead of pay_targets.json

Pay targets come from pay_targets.json in the workspace (written by /setup), unless
all three are given here. With neither, nothing is written and it says how to set them.

Exit codes: 0 written, 2 refused (bad arguments, output path, or a snapshot that
fails the schema; nothing is written in that case).
Stdlib only, Python 3.10+.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_dashboard as bd  # noqa: E402  (the repo's own loaders; stdlib only)
import rank_state  # noqa: E402  (the weights behind rank_score; stdlib only)

SCHEMA_VERSION = "1.1.0"
TOOL_REPO = Path(__file__).resolve().parent.parent
SCHEMA_PATH = TOOL_REPO / "jobsleuth" / "schema" / "snapshot.schema.json"
DOC_DIRS = ("cv", "cover_letters")
GATE_WORDS = ("PASS", "FAIL", "FLAG")
WORK_ARRANGEMENTS = ("remote", "hybrid", "onsite", "unstated")
NAME_RE = re.compile(r"^\s*-\s*\*\*Name:\*\*\s*(.+?)\s*$", re.M)


# ---------------------------------------------------------------- value helpers

def text(v) -> str:
    return "" if v is None else str(v).strip()


def opt_text(v) -> str | None:
    s = text(v)
    return s if s and s.lower() != "none" else None


def url(v) -> str | None:
    return bd.safe_url(text(v))


def iso(v) -> str | None:
    d = bd.parse_iso(text(v))
    return d.isoformat() if d else None


def as_int(v) -> int | None:
    try:
        n = float(text(v))
    except ValueError:
        return None
    return int(round(n)) if math.isfinite(n) else None


def office_days(e: dict) -> int | None:
    """Office days a week, only for a hybrid or onsite job whose posting stated them (1-5)."""
    if e.get("work_arrangement") not in ("hybrid", "onsite"):
        return None
    n = e.get("office_days")
    return n if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 5 else None


def posting_check(e: dict) -> str | None:
    """What /rank recorded from posting_guard: clean, flagged (a ⚠ verdict) or not_run (any other
    note, such as "not run: ..."). None when nothing was recorded, which says nothing either way."""
    guard = text(e.get("guard"))
    if not guard:
        return None
    if "⚠" in guard:
        return "flagged"
    return "clean" if guard.lower().startswith("clean") else "not_run"


def fit_parts(e: dict) -> dict | None:
    """The four parts of the fit score as /rank stored them. None when they weren't saved, aren't four
    numbers from 0 to 100, or no longer add up to the stored score, so parts never explain another total."""
    parts = e.get("rank_scores")
    try:
        if rank_state.overall_score(parts) != as_int(e.get("rank_score")):
            return None
    except ValueError:
        return None
    return {dim: parts[dim] for dim in rank_state.WEIGHTS}


def text_list(v) -> list[str]:
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        return []
    return [text(s) for s in v if text(s)]


def stable_id(prefix: str, *parts) -> str:
    raw = "\x1f".join(bd.norm(text(p)) for p in parts)
    return prefix + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def document(root: Path, tex_path) -> dict | None:
    """The compiled PDF beside a tracker .tex path, as a repo-relative path.

    Refuses anything that resolves outside cv/ or cover_letters/ (absolute
    paths, ../ traversal, symlinks pointing elsewhere)."""
    rel = text(tex_path)
    if not rel:
        return None
    try:
        pdf = (root / rel).with_suffix(".pdf").resolve()
        inside = pdf.relative_to(root.resolve())
    except (ValueError, OSError):
        return None
    if len(inside.parts) < 2 or inside.parts[0] not in DOC_DIRS:
        return None
    return {"path": inside.as_posix(), "compiled": pdf.is_file()}


# ---------------------------------------------------------------- pay

class Targets:
    def __init__(self, floor: int, target: int, optimum: int):
        self.floor, self.target, self.optimum = floor, target, optimum


def pay_block(p: dict | None, t: Targets) -> dict | None:
    """Pay range in USD thousands plus a verdict code; the app words the verdict
    from `targets`, so nothing here assumes one candidate's numbers."""
    if not p:
        return None
    lo, hi = p["lo"], p["hi"]
    if p["total_comp"]:
        verdict = "total_comp_below_floor" if hi < t.floor else "total_comp"
    elif hi < t.floor:
        verdict = "below_floor"
    elif hi >= t.optimum:
        verdict = "optimum"
    elif hi >= t.target:
        verdict = "target"
    else:
        verdict = "floor"
    return {"min": lo, "max": hi, "single": bool(p["single"]), "totalComp": bool(p["total_comp"]),
            "basis": opt_text(p.get("basis")), "verdict": verdict, "minBelowFloor": lo < t.floor}


# ---------------------------------------------------------------- sections

def candidate_name(root: Path) -> str | None:
    p = root / "CLAUDE.md"
    if not p.is_file():
        return None
    m = NAME_RE.search(p.read_text(encoding="utf-8", errors="replace"))
    name = m.group(1).strip() if m else ""
    return None if not name or "[" in name or "PLACEHOLDER" in name.upper() else name


def export_jobs(ranked: list[dict], t: Targets) -> list[dict]:
    return [job_row(e, t) for e in ranked]


def job_row(e: dict, t: Targets) -> dict:
    """One job as the snapshot gives it, from a job-list entry carrying load_ranked's _loc, _tracked and _co_tracked."""
    strengths, gaps = text_list(e.get("strengths")), text_list(e.get("gaps"))
    loc_flag = None
    if e.get("_loc") == "FLAG":
        lr = bd.location_reason({"strengths": strengths, "gaps": gaps})
        loc_flag = {"category": lr[0], "reason": lr[1]} if lr else {"category": "location", "reason": None}
    lang = None
    if text(e.get("language_gate")) == "FLAG":
        lang = {"note": opt_text(e.get("language_note"))}
    loc = text(e.get("location"))
    return {
        "id": stable_id("j", e.get("company"), e.get("title"), e.get("url")),
        "title": text(e.get("title")),
        "company": text(e.get("company")),
        "location": None if not loc or loc in GATE_WORDS else loc,
        "url": url(e.get("url")),
        "score": as_int(e.get("rank_score")),
        # Left out for a job ranked before /rank saved them.
        **({"scores": parts} if (parts := fit_parts(e)) else {}),
        "verdict": opt_text(e.get("rank_verdict")),
        "postedDate": iso(e.get("posted_date")),
        "deadline": iso(e.get("deadline")),
        "rankDate": iso(e.get("rank_date")),
        "portal": opt_text(e.get("portal")),
        "strengths": strengths,
        "gaps": gaps,
        "pay": pay_block(bd.parse_pay("; ".join(strengths + gaps)), t),
        "locationVerdict": e.get("_loc") if e.get("_loc") in GATE_WORDS else None,
        # How the job is worked (rank.md Step 2); jobs ranked before the field existed read as unstated.
        "workArrangement": e.get("work_arrangement") if e.get("work_arrangement") in WORK_ARRANGEMENTS else "unstated",
        "officeDays": office_days(e),
        # Left out when nothing was recorded, so an older job never reads as unchecked.
        **({"postingCheck": check} if (check := posting_check(e)) else {}),
        # A job the candidate added from a posting link (/add-job). Left out for every other job,
        # which the app shows as found by Find jobs, as it does for snapshots from before the field.
        **({"addedBy": "candidate"} if e.get("added_by") == "candidate" else {}),
        "locationFlag": loc_flag,
        "languageFlag": lang,
        "tracked": "role" if e.get("_tracked") else ("company" if e.get("_co_tracked") else None),
    }


# Jobs that aren't on the ranked list but the candidate asked about (JobSleuth #270, #271).
UNSCORED_STATUSES = ("new", "unreachable")
FOLDER_STATUSES = ("skipped", "expired")


def location_gate(v: dict) -> str | None:
    """The location verdict the way load_ranked reads it."""
    return v.get("location_verdict") or (v.get("location") if v.get("location") in GATE_WORDS else None)


def tracked_marks(v: dict, tracker: list[dict]) -> dict:
    """load_ranked's _tracked and _co_tracked for one entry: the same role, or another role at the same company,
    is already in the tracker."""
    co, ti = bd.norm(v.get("company", "")), bd.norm(v.get("title", ""))
    pairs = {(bd.norm(r["company"]), bd.norm(r["role"])) for r in tracker}
    role = (co, ti) in pairs or any(
        co == c and (set(ti.split()) >= set(r.split()) or set(r.split()) >= set(ti.split())) for c, r in pairs)
    return {"_tracked": role, "_co_tracked": co in {c for c, _ in pairs}}


def unscored(row: dict) -> dict:
    row.update(score=None, verdict=None)
    row.pop("scores", None)
    return row


def asked_jobs(root: Path, tracker: list[dict], t: Targets) -> list[dict]:
    """Jobs the ranked list leaves out that the candidate asked about, after the ranked jobs, in list order:
    - added with /add-job and ruled out by a rule: `ruledOut` "location" (locationVerdict null, locationFlag names
      the rule) or "language" (languageFlag's note);
    - added with /add-job and not scored yet (`new` or `unreachable`): score and verdict null;
    - not added by the candidate, `skipped` or `expired`, and looked up with /add-job (`looked_up`, add_job.py
      records it): `folderStatus`; a skipped job has score and verdict null, an expired one keeps its score.
    A job the candidate added that has expired stays out, as before."""
    p = root / "job_scraper" / "seen_jobs.json"
    if not p.is_file():
        return []
    seen = json.loads(p.read_text(encoding="utf-8")).get("seen", {})
    rows = []
    for v in seen.values():
        if not isinstance(v, dict):
            continue
        status, added, loc = v.get("status"), v.get("added_by") == "candidate", location_gate(v)
        e = {**v, **tracked_marks(v, tracker), "_loc": None if loc == "FAIL" else loc}
        if added and status == "ranked" and (loc == "FAIL" or v.get("language_gate") == "FAIL"):
            row = job_row(e, t)
            if loc == "FAIL":
                lr = bd.location_reason({"strengths": row["strengths"], "gaps": row["gaps"]})
                row.update(ruledOut="location", locationVerdict=None,
                           locationFlag={"category": lr[0], "reason": lr[1]} if lr else {"category": "location", "reason": None})
            else:
                row.update(ruledOut="language", languageFlag={"note": opt_text(v.get("language_note"))})
        elif added and status in UNSCORED_STATUSES:
            row = unscored(job_row(e, t))
        elif not added and status in FOLDER_STATUSES and bd.parse_iso(text(v.get("looked_up"))):
            row = job_row(e, t)
            row["folderStatus"] = status
            if status == "skipped":
                unscored(row)
        else:
            continue
        rows.append(row)
    return rows


def export_applications(root: Path, tracker: list[dict], outcomes: list[dict], t: Targets) -> list[dict]:
    apps = []
    for r in tracker:
        sent = r["_bucket"] != "Drafted"
        outcome = bd.match_outcome(r, outcomes) if sent else None
        apps.append({
            "id": r["_id"],
            "date": iso(r.get("date")),
            "company": text(r.get("company")),
            "role": text(r.get("role")),
            "sector": opt_text(r.get("sector")),
            "roleType": opt_text(r.get("role_type")),
            "channel": opt_text(r.get("channel")),
            "status": text(r.get("status")).lower(),
            "bucket": r["_bucket"],
            "unknownStatus": bool(r["_unknown_status"]),
            "contact": opt_text(r.get("contact_person")),
            "fit": as_int(r.get("fit_rating")),
            "notes": text(r.get("notes")),
            "source": url(r.get("source")),
            "deadline": iso(r.get("deadline")),
            "cv": document(root, r.get("cv_file")),
            "coverLetter": document(root, r.get("cover_letter_file")),
            "pay": pay_block(bd.parse_pay(r.get("notes", "")), t),
            "stageReached": bd.stage_reached(r, outcome) if sent else 0,
            "outcomeStages": list(outcome["stages"]) if outcome else [],
        })
    return apps


def export_followups(tracker: list[dict], today: date) -> tuple[list[dict], list[str]]:
    fus, skipped = bd.followups(tracker, today)
    return [{
        "applicationId": e["_id"], "sent": e["_sent"].isoformat(), "daysSent": e["_days_sent"],
        "daysQuiet": e["_days_quiet"], "followupsSent": e["_followups"], "due": bool(e["_due"]),
        "action": e["_action"],
    } for e in fus], skipped


def export_drafts(tracker: list[dict], today: date) -> list[dict]:
    out = []
    for r in tracker:
        if r["_bucket"] != "Drafted":
            continue
        d0, dl = bd.parse_iso(r.get("date", "")), bd.parse_iso(r.get("deadline", ""))
        age = (today - d0).days if d0 else None
        out.append({"applicationId": r["_id"], "ageDays": age,
                    "deadlineDays": (dl - today).days if dl else None,
                    "stale": age is not None and age >= bd.DRAFT_STALE_DAYS})
    out.sort(key=lambda d: (d["deadlineDays"] if d["deadlineDays"] is not None else 10**6, -(d["ageDays"] or 0)))
    return out


def export_closing(tracker: list[dict], ranked_all: list[dict], jobs_by_obj: dict, today: date) -> dict:
    items, n_tracker, n_ranked = [], 0, 0
    for r in tracker:
        if r["_bucket"] not in bd.OPEN_BUCKETS:
            continue
        dl = bd.parse_iso(r.get("deadline", ""))
        if dl:
            n_tracker += 1
            items.append({"deadline": dl, "where": "tracker", "applicationId": r["_id"], "jobId": None,
                          "company": text(r.get("company")), "title": text(r.get("role")),
                          "url": url(r.get("source")), "status": r["_bucket"], "score": as_int(r.get("fit_rating"))})
    for e in ranked_all:
        dl = bd.parse_iso(text(e.get("deadline")))
        if not dl:
            continue
        n_ranked += 1
        if e.get("_tracked"):
            continue  # its tracker row speaks for it
        items.append({"deadline": dl, "where": "ranked", "applicationId": None, "jobId": jobs_by_obj.get(id(e)),
                      "company": text(e.get("company")), "title": text(e.get("title")),
                      "url": url(e.get("url")), "status": "not applied", "score": as_int(e.get("rank_score"))})
    for c in items:
        c["days"] = (c["deadline"] - today).days
    items = sorted((c for c in items if c["days"] <= bd.CLOSING_WINDOW_DAYS), key=lambda c: c["deadline"])
    for c in items:
        c["deadline"] = c["deadline"].isoformat()
    open_rows = sum(1 for r in tracker if r["_bucket"] in bd.OPEN_BUCKETS)
    return {"items": items, "coverage": {"trackerWithDeadline": n_tracker, "trackerOpen": open_rows,
                                         "rankedWithDeadline": n_ranked, "rankedTotal": len(ranked_all)}}


def export_research(research: list[dict], tracker: list[dict], today: date) -> tuple[list[dict], list[dict]]:
    by_co: dict[str, list[dict]] = {}
    for r in tracker:
        by_co.setdefault(bd.norm(r.get("company", "")), []).append(r)
    out, alerts, seen = [], [], set()
    for d in research:
        co = text(d.get("company"))
        key = bd.norm(co)
        seen.add(key)
        fd = bd.parse_iso(text(d.get("fetched_date")))
        age = (today - fd).days if fd else None
        stale = age is None or age > bd.RESEARCH_TTL_DAYS
        apps = by_co.get(key, [])
        open_ids = [a["_id"] for a in apps if a["_bucket"] in bd.OPEN_BUCKETS]
        if stale and open_ids:
            alerts.append({"company": co, "reason": "stale" if fd else "undated", "ageDays": age,
                           "openApplicationIds": open_ids})
        sources = []
        for name, s in (d.get("sources") or {}).items():
            if not isinstance(s, dict):
                continue
            urls = [u for u in (url(x) for x in text(s.get("url")).split(";")) if u]
            sources.append({"name": text(name).replace("_", " ").title(), "notes": text(s.get("notes")), "urls": urls})
        ben = d.get("benefits") if isinstance(d.get("benefits"), dict) else None
        benefits = None
        if ben:
            items = {}
            for k, _label in bd.BENEFIT_ITEMS:
                it = (ben.get("items") or {}).get(k) or {}
                if not isinstance(it, dict):
                    it = {}
                basis = it.get("basis") if it.get("basis") in bd.BENEFIT_BASIS else "unknown"
                items[k] = {"value": text(it.get("value")), "basis": basis, "url": url(it.get("url"))}
            benefits = {"checkedDate": iso(ben.get("checked_date")), "region": opt_text(ben.get("region")),
                        "notes": text(ben.get("notes")), "items": items,
                        "askRecruiter": text_list(ben.get("ask_recruiter"))}
        out.append({"company": co, "fetchedDate": fd.isoformat() if fd else None, "ageDays": age, "stale": stale,
                    "unreadable": bool(d.get("_error")), "applicationIds": [a["_id"] for a in apps],
                    "openApplicationIds": open_ids, "sources": sources,
                    "networkNote": text(d.get("network_contacts_note")), "benefits": benefits})
    for key, apps in by_co.items():
        open_ids = [a["_id"] for a in apps if a["_bucket"] in bd.OPEN_BUCKETS]
        if key and key not in seen and open_ids:
            alerts.append({"company": text(apps[0].get("company")), "reason": "missing", "ageDays": None,
                           "openApplicationIds": open_ids})
    return out, alerts


def export_stats(apps: list[dict]) -> dict:
    sent = [a for a in apps if a["bucket"] != "Drafted"]
    funnel = [("Applied", len(sent)), ("Interview", sum(1 for a in sent if a["stageReached"] >= 2)),
              ("Offer", sum(1 for a in sent if a["stageReached"] >= 3)),
              ("Hired", sum(1 for a in sent if a["stageReached"] >= 4))]
    final = [a for a in sent if a["status"] in bd.CLOSED or a["bucket"] == "Hired"]
    rej = [a for a in sent if a["status"] in bd.TRUE_REJECTIONS]
    buckets = Counter(a["bucket"] for a in apps)
    return {
        "buckets": {k: buckets.get(k, 0) for k in bd.BUCKET_ORDER},
        "sent": len(sent),
        "funnel": [{"stage": s, "count": n} for s, n in funnel],
        "pastScreenPct": round(100 * funnel[1][1] / len(sent)) if sent else None,
        "rejectionPct": round(100 * len(rej) / len(final)) if final else None,
        "bySector": dict(Counter(a["sector"] or "(none)" for a in sent).most_common()),
        "byChannel": dict(Counter(a["channel"] or "(none)" for a in sent).most_common()),
    }


# ---------------------------------------------------------------- build

def build(root: Path, today: date, t: Targets, generated_at: str) -> dict:
    bd.ROOT = root  # the loaders read bd.ROOT at call time
    tracker = bd.load_tracker()
    for i, r in enumerate(tracker):
        r["_id"] = stable_id("a", i, r.get("company"), r.get("role"))
    outcomes = bd.load_outcomes()
    ranked, meta = bd.load_ranked(10**9, tracker)
    jobs = export_jobs(ranked, t)
    jobs_by_obj = {id(e): j["id"] for e, j in zip(ranked, jobs)}
    jobs += asked_jobs(root, tracker, t)
    apps = export_applications(root, tracker, outcomes, t)
    followups, skipped = export_followups(tracker, today)
    research, alerts = export_research(bd.load_research(), tracker, today)
    st = meta.get("status", Counter()) if meta else Counter()
    warnings = [f"Unknown tracker status: {s}" for s in sorted({a["status"] for a in apps if a["unknownStatus"]})]
    warnings += [f"Follow-up skipped, date does not parse: {s}" for s in skipped]
    return {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": generated_at,
        "today": today.isoformat(),
        "candidate": {"name": candidate_name(root)},
        "targets": {"currency": "USD", "unit": "thousands", "floor": t.floor, "target": t.target, "optimum": t.optimum},
        "thresholds": {"followupDays": bd.FOLLOWUP_DAYS, "maxFollowups": bd.MAX_FOLLOWUPS,
                       "draftStaleDays": bd.DRAFT_STALE_DAYS, "closingWindowDays": bd.CLOSING_WINDOW_DAYS,
                       "researchTtlDays": bd.RESEARCH_TTL_DAYS},
        "ranking": {"eligible": meta.get("eligible", 0) if meta else 0, "vetoed": meta.get("vetoed", 0) if meta else 0,
                    "new": st.get("new", 0), "unreachable": st.get("unreachable", 0), "expired": st.get("expired", 0),
                    "scraped": bool(meta)},
        "jobs": jobs,
        "applications": apps,
        "followups": followups,
        "drafts": export_drafts(tracker, today),
        "closingSoon": export_closing(tracker, meta.get("all", []) if meta else [], jobs_by_obj, today),
        "research": research,
        "researchAlerts": alerts,
        "stats": export_stats(apps),
        "warnings": warnings,
    }


# ---------------------------------------------------------------- schema check (subset of JSON Schema 2020-12)

def validate(inst, schema: dict, root_schema: dict | None = None, path: str = "$") -> list[str]:
    """Supports $ref (#/$defs/...), type (incl. lists), enum, pattern, minimum,
    properties, required, additionalProperties, items. Enough for our own schema."""
    root_schema = root_schema or schema
    if "$ref" in schema:
        ref = schema["$ref"]
        assert ref.startswith("#/$defs/"), ref
        return validate(inst, root_schema["$defs"][ref[len("#/$defs/"):]], root_schema, path)
    errs: list[str] = []
    types = schema.get("type")
    if types:
        types = [types] if isinstance(types, str) else types
        checks = {"null": inst is None, "boolean": isinstance(inst, bool), "object": isinstance(inst, dict),
                  "array": isinstance(inst, list), "string": isinstance(inst, str),
                  "integer": isinstance(inst, int) and not isinstance(inst, bool),
                  "number": isinstance(inst, (int, float)) and not isinstance(inst, bool)}
        if not any(checks[t] for t in types):
            return [f"{path}: expected {'/'.join(types)}, got {type(inst).__name__}"]
    if inst is None:
        return errs
    if "enum" in schema and inst not in schema["enum"]:
        errs.append(f"{path}: {inst!r} not in {schema['enum']}")
    if isinstance(inst, str) and "pattern" in schema and not re.search(schema["pattern"], inst):
        errs.append(f"{path}: {inst!r} does not match {schema['pattern']}")
    if isinstance(inst, (int, float)) and not isinstance(inst, bool) and "minimum" in schema and inst < schema["minimum"]:
        errs.append(f"{path}: {inst} < {schema['minimum']}")
    if isinstance(inst, (int, float)) and not isinstance(inst, bool) and "maximum" in schema and inst > schema["maximum"]:
        errs.append(f"{path}: {inst} > {schema['maximum']}")
    if isinstance(inst, dict):
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in inst:
                errs.append(f"{path}: missing {k}")
        extra = schema.get("additionalProperties", True)
        for k, v in inst.items():
            if k in props:
                errs += validate(v, props[k], root_schema, f"{path}.{k}")
            elif extra is False:
                errs.append(f"{path}: unexpected key {k}")
            elif isinstance(extra, dict):
                errs += validate(v, extra, root_schema, f"{path}.{k}")
    if isinstance(inst, list) and "items" in schema:
        for i, v in enumerate(inst):
            errs += validate(v, schema["items"], root_schema, f"{path}[{i}]")
    return errs


# ---------------------------------------------------------------- cli

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", help="output file, or - for stdout (default: reports/jobsleuth-snapshot.json)")
    ap.add_argument("--root", help="workspace to read (default: this repo)")
    ap.add_argument("--today", help="YYYY-MM-DD; fixes 'today' and generatedAt for reproducible output")
    ap.add_argument("--floor", type=int, help="pay floor, thousands (default: pay_targets.json)")
    ap.add_argument("--target", type=int, help="pay target, thousands (default: pay_targets.json)")
    ap.add_argument("--optimum", type=int, help="pay optimum, thousands (default: pay_targets.json)")
    a = ap.parse_args(argv)

    def refuse(msg: str) -> int:
        sys.stderr.buffer.write(f"export_snapshot: {msg}\n".encode("utf-8"))
        return 2

    root = Path(a.root).resolve() if a.root else TOOL_REPO
    if not root.is_dir():
        return refuse(f"workspace not found: {root}")
    given = (a.floor, a.target, a.optimum)
    if all(v is None for v in given):
        saved = bd.load_pay_targets(root)
        if saved is None:
            return refuse(
                f"pay targets aren't set, so pay can't be judged. Run /setup --section goals to set them, "
                f"or write {bd.PAY_TARGETS_FILE} in the job-search folder as "
                '{"currency": "USD", "floor": 120, "target": 150, "optimum": 180} (yearly base pay, thousands).')
        a.floor, a.target, a.optimum = saved
    elif any(v is None for v in given):
        return refuse("give all three of --floor, --target and --optimum, or none to use pay_targets.json")
    if not (0 < a.floor <= a.target <= a.optimum):
        return refuse("pay targets must satisfy 0 < floor <= target <= optimum")
    if a.today:
        today = bd.parse_iso(a.today)
        if not today:
            return refuse(f"--today is not YYYY-MM-DD: {a.today}")
        generated_at = f"{today.isoformat()}T00:00:00Z"
    else:
        today = date.today()
        generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    out = None
    if a.out != "-":
        out = Path(a.out).resolve() if a.out else root / "reports" / "jobsleuth-snapshot.json"
        # Real data may only land in the workspace's gitignored reports/ folder, never in a tracked path.
        try:
            inside = out.relative_to(root)
        except ValueError:
            inside = None
        if inside is not None and inside.parts[0] != "reports":
            return refuse(f"refusing to write inside the workspace outside reports/: {inside.as_posix()}")

    snap = build(root, today, Targets(a.floor, a.target, a.optimum), generated_at)
    errors = validate(snap, json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))
    if errors:
        return refuse("snapshot fails the schema:\n  " + "\n  ".join(errors[:50]))

    data = (json.dumps(snap, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    if out is None:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        summary = f"wrote {out} ({len(snap['jobs'])} jobs, {len(snap['applications'])} applications, {len(snap['research'])} companies)\n"
        sys.stdout.buffer.write(summary.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
