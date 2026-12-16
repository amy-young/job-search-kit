#!/usr/bin/env python3
"""Build the job search dashboard (/html-report) as one self-contained HTML file.

Reads (never writes) the tracker, the /outcome archives, the ranked jobs in
job_scraper/seen_jobs.json and the company_research/ cache, and renders:
stat cards, inline-SVG charts, the applications table (with links to each
application's CV and cover letter PDFs), the top ranked matches, and the
company research cards.

Usage:
    python tools/build_dashboard.py [--out reports/application-dashboard.html] [--top 15]

Every value from a data file is HTML-escaped; only http(s) URLs become links.
No CDN, no external requests: the page renders offline.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import math
import os
import re
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STATUS_BUCKETS = {
    "drafted": "Drafted",
    "applied": "Active",
    "interview": "Interview",
    "offer": "Offer",
    "hired": "Hired",
}
CLOSED = {"rejected", "no_response", "no response", "offer_declined", "offer declined", "withdrawn"}
TRUE_REJECTIONS = {"rejected", "no_response", "no response"}
BUCKET_ORDER = ["Drafted", "Active", "Interview", "Offer", "Hired", "Rejected/Closed"]
BUCKET_COLOR = {
    "Drafted": "#64748b",
    "Active": "#3b82f6",
    "Interview": "#f59e0b",
    "Offer": "#8b5cf6",
    "Hired": "#22c55e",
    "Rejected/Closed": "#ef4444",
}
STAGE_RANK = {"Active": 1, "Interview": 2, "Offer": 3, "Hired": 4}

# Follow-up nudge threshold: same 10-day default as /outcome Step 2b.
FOLLOWUP_DAYS = 10
MAX_FOLLOWUPS = 2
# Pay targets (yearly base pay, thousands) from pay_targets.json, which /setup writes
# (Step 3 item 10). Never hard-coded here: they are the candidate's own numbers.
PAY_TARGETS_FILE = "pay_targets.json"


def load_pay_targets(root: Path) -> tuple[int, int, int] | None:
    """(floor, target, optimum) from <root>/pay_targets.json, or None when the file is
    missing or doesn't hold three whole numbers with 0 < floor <= target <= optimum."""
    try:
        d = json.loads((root / PAY_TARGETS_FILE).read_text(encoding="utf-8"))
        t = tuple(d[k] for k in ("floor", "target", "optimum"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in t) or not 0 < t[0] <= t[1] <= t[2]:
        return None
    return t  # type: ignore[return-value]


PAY_FLOOR, PAY_TARGET, PAY_OPTIMUM = load_pay_targets(ROOT) or (None, None, None)
# A money amount: $175K, 175K, $182,000, 182,800 (thousands, 2-3 leading digits).
_AMT = r"(?P<{0}d>\$)?(?P<{0}>(?<![\d,.])\d{{2,3}}(?:,\d{{3}})?(?!\d|,\d))\s*(?P<{0}k>[Kk]\b)?"
PAY_RANGE_RE = re.compile(
    _AMT.format("lo") + r"\s*(?:-|–|—|to)\s*" + _AMT.format("hi") + r"(?P<usd>\s*USD)?", re.I)
PAY_SINGLE_RE = re.compile(_AMT.format("v") + r"(?P<usd>\s*USD)?", re.I)
# Mentions of the candidate's own thresholds in ranking text ("below their $150K
# baseline", "the $180K bar", "optimal $210K+") are not posting pay.
PAY_REFERENCE_RE = re.compile(
    r"(?:optimal|optimum|target|baseline|floor)\s+(?:level\s+of\s+)?\$?\d{2,3}K\+?"
    r"|\$?\d{2,3}K\+?\s+(?:baseline|target|bar|floor|optimum|optimal|band|level)"
    r"|(?:below|above|under|over|clears?|reach(?:es)?|exceeds?)\s+(?:your\s+|her\s+|his\s+|their\s+|my\s+|the\s+)?\$?\d{2,3}K\b",
    re.I,
)
TOTAL_COMP_RE = re.compile(r"\b(OTE|on[- ]target|total comp(?:ensation)?|total cash|TC)\b", re.I)
FOLLOWED_UP_RE = re.compile(r"followed up (\d{4}-\d{2}-\d{2})", re.I)
# A drafted application not submitted after this many days is flagged.
DRAFT_STALE_DAYS = 7
# Deadlines this close (or already passed) are listed under Closing soon.
CLOSING_WINDOW_DAYS = 30
# Company research cache TTL, as set in 04-job-evaluation.md (Company Research Cache).
RESEARCH_TTL_DAYS = 30
OPEN_BUCKETS = {"Drafted", "Active", "Interview", "Offer"}


def esc(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def safe_url(u: str | None) -> str | None:
    u = (u or "").strip()
    return u if re.match(r"^https?://[^\s\"'<>]+$", u) else None


def link(u: str | None, text: str) -> str:
    s = safe_url(u)
    return f'<a href="{esc(s)}" target="_blank" rel="noopener noreferrer">{esc(text)}</a>' if s else esc(text)


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def cell(v) -> str:
    return esc(v) if (v is not None and str(v).strip()) else "&mdash;"


# ---------------------------------------------------------------- data

def load_tracker() -> list[dict]:
    p = ROOT / "job_search_tracker.csv"
    if not p.exists():
        return []
    with p.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in list(r):
            if r[k] is None:
                r[k] = ""
        r.setdefault("deadline", "")
        raw = (r.get("status") or "").strip().lower()
        r["_bucket"] = STATUS_BUCKETS.get(raw, "Rejected/Closed")
        r["_unknown_status"] = raw not in STATUS_BUCKETS and raw not in CLOSED
    return rows


def load_outcomes() -> list[dict]:
    out = []
    base = ROOT / "documents" / "applications"
    if not base.is_dir():
        return out
    for p in sorted(base.glob("*/outcome.md")):
        text = p.read_text(encoding="utf-8", errors="replace")
        stages = re.findall(r"^\s*[-*]\s*\[[xX]\]\s*(.+)$", text, re.M)
        out.append({"folder": p.parent.name, "stages": [s.strip() for s in stages]})
    return out


def stage_reached(row: dict, outcome: dict | None) -> int:
    rank = STAGE_RANK.get(row["_bucket"], 1 if row["_bucket"] == "Rejected/Closed" else 0)
    if outcome:
        joined = " ".join(outcome["stages"]).lower()
        if "hired" in joined:
            rank = max(rank, 4)
        elif "offer" in joined:
            rank = max(rank, 3)
        elif "interview" in joined or "screen" in joined:
            rank = max(rank, 2)
    return rank


def match_outcome(row: dict, outcomes: list[dict]) -> dict | None:
    key = norm(row.get("company", "")) + " " + norm(row.get("role", ""))
    ktoks = set(key.split())
    best, score = None, 0
    for o in outcomes:
        otoks = set(norm(o["folder"]).split())
        s = len(ktoks & otoks)
        if norm(row.get("company", "")) and norm(row.get("company", "")).split()[0] in otoks and s > score:
            best, score = o, s
    return best


def pdf_link(tex_path: str, out_dir: Path) -> str:
    """Link to the compiled PDF beside a tracker .tex path, relative to the report."""
    if not tex_path:
        return "&mdash;"
    pdf = (ROOT / tex_path).with_suffix(".pdf")
    if not pdf.exists():
        return '<span class="muted" title="PDF not compiled">no PDF</span>'
    try:
        rel = os.path.relpath(pdf, out_dir).replace(os.sep, "/")
    except ValueError:  # report on another drive (Windows): no relative path exists
        rel = pdf.resolve().as_uri()
    return f'<a href="{esc(rel)}" target="_blank">PDF</a>'


def load_ranked(top: int, tracker: list[dict]) -> tuple[list[dict], dict]:
    p = ROOT / "job_scraper" / "seen_jobs.json"
    if not p.exists():
        return [], {}
    seen = json.loads(p.read_text(encoding="utf-8")).get("seen", {})
    status = Counter(v.get("status") for v in seen.values())
    tracked = {(norm(r["company"]), norm(r["role"])) for r in tracker}
    tracked_co = {norm(r["company"]) for r in tracker}
    ranked = []
    for v in seen.values():
        if v.get("status") != "ranked":
            continue
        loc = v.get("location_verdict") or (v.get("location") if v.get("location") in ("PASS", "FAIL", "FLAG") else None)
        if loc == "FAIL" or v.get("language_gate") == "FAIL":
            continue
        e = dict(v)
        e["_loc"] = loc
        co, ti = norm(v.get("company", "")), norm(v.get("title", ""))
        e["_tracked"] = (co, ti) in tracked or any(
            co == c and (set(ti.split()) >= set(r.split()) or set(r.split()) >= set(ti.split()))
            for c, r in tracked
        )
        e["_co_tracked"] = co in tracked_co
        ranked.append(e)
    ranked.sort(key=lambda e: (-(e.get("rank_score") or 0), e.get("company", "")))
    vetoed = sum(
        1 for v in seen.values()
        if v.get("status") == "ranked" and (v.get("location_verdict") == "FAIL" or v.get("language_gate") == "FAIL")
    )
    meta = {"status": status, "eligible": len(ranked), "vetoed": vetoed, "all": ranked}
    return ranked[:top], meta


def load_research() -> list[dict]:
    base = ROOT / "company_research"
    out = []
    if not base.is_dir():
        return out
    for p in sorted(base.glob("*.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            out.append({"company": p.stem, "_error": "unreadable JSON"})
    return out


def parse_iso(s: str) -> date | None:
    try:
        return date.fromisoformat((s or "").strip())
    except ValueError:
        return None


def followups(tracker: list[dict], today: date) -> tuple[list[dict], list[str]]:
    """Sent, open applications with days since sent and days quiet.

    Mirrors /outcome Step 2b: the quiet clock restarts at the latest
    `followed up YYYY-MM-DD` note; only `applied` rows await a first response.
    """
    out, skipped = [], []
    for r in tracker:
        status = (r.get("status") or "").strip().lower()
        if status not in ("applied", "interview"):
            continue
        sent = parse_iso(r.get("date", ""))
        if not sent:
            skipped.append(f'{r.get("company", "")} ({r.get("date", "") or "no date"})')
            continue
        fu = sorted(d for d in (parse_iso(m) for m in FOLLOWED_UP_RE.findall(r.get("notes", ""))) if d)
        last = max([sent] + fu)
        days_sent, days_quiet = (today - sent).days, (today - last).days
        due = status == "applied" and days_quiet >= FOLLOWUP_DAYS
        if not due:
            action = "awaiting reply" if status == "applied" else "in interviews"
        elif len(fu) >= MAX_FOLLOWUPS:
            action = "2 follow-ups sent: decide on no_response (/outcome)"
        else:
            action = f"send follow-up {len(fu) + 1} of {MAX_FOLLOWUPS} (/outcome followup)"
        out.append({**r, "_sent": sent, "_days_sent": days_sent, "_days_quiet": days_quiet,
                    "_followups": len(fu), "_due": due, "_action": action})
    out.sort(key=lambda e: (not e["_due"], -e["_days_quiet"]))
    return out, skipped


def _thousands(num: str) -> int:
    n = int(num.replace(",", ""))
    return n // 1000 if "," in num else n


def _money_like(m: re.Match, *names: str) -> bool:
    """Reject bare numbers ("25-40%", "2 to 6 years"): need $, K, a thousands comma or USD."""
    return bool(m["usd"]) or any(m[f"{n}d"] or m[f"{n}k"] or "," in m[n] for n in names)


def parse_pay(text: str) -> dict | None:
    """Salary in USD thousands from free text (tracker notes or ranking strengths/gaps).

    Works one segment (";" or sentence) at a time so a total-comp label only
    applies to the figure it sits next to. Prefers the first range; falls back
    to the single figures in the first segment that has any ("tops out at
    $160,000", "$99,750 (L1) or $117,600 (L2)"), skipping mentions of the
    candidate's own thresholds.
    """
    segs = [s for s in re.split(r";|(?<=[.!?])\s+", text or "") if s.strip()]
    for seg in segs:
        for m in PAY_RANGE_RE.finditer(seg):
            if not _money_like(m, "lo", "hi"):
                continue
            lo, hi = sorted((_thousands(m["lo"]), _thousands(m["hi"])))
            if 40 <= lo and hi <= 1500:
                tc = TOTAL_COMP_RE.search(seg)
                return {"lo": lo, "hi": hi, "single": False, "total_comp": bool(tc), "basis": tc and tc.group(1)}
    for seg in segs:
        vals = [_thousands(m["v"]) for m in PAY_SINGLE_RE.finditer(PAY_REFERENCE_RE.sub(" ", seg)) if _money_like(m, "v")]
        vals = [v for v in vals if 40 <= v <= 1500]
        if vals:
            tc = TOTAL_COMP_RE.search(seg)
            return {"lo": min(vals), "hi": max(vals), "single": True, "total_comp": bool(tc), "basis": tc and tc.group(1)}
    return None


def pay_verdict(p: dict) -> tuple[str, str]:
    lo, hi = p["lo"], p["hi"]
    if p["total_comp"]:
        if hi < PAY_FLOOR:
            return "bad", "Total comp tops out below the floor"
        return "warn", "Total comp, not base: base is lower; ask for the base split"
    if hi < PAY_FLOOR:
        return "bad", f"Below the ${PAY_FLOOR}K floor (deal-breaker)"
    if lo >= PAY_OPTIMUM:
        return "great", f"Whole range at or above the ${PAY_OPTIMUM}K optimum"
    if hi >= PAY_OPTIMUM:
        return "great", f"Range reaches the ${PAY_OPTIMUM}K optimum"
    if hi >= PAY_TARGET:
        return "good", f"Reaches the ${PAY_TARGET}K target" + ("" if lo >= PAY_FLOOR else "; bottom is below the floor")
    return "warn", f"Clears the floor, tops out below the ${PAY_TARGET}K target"


def due_badge(e: dict) -> str:
    return f'<span class="flag hot">{e["_days_quiet"]}d quiet</span> ' if e["_due"] else ""


LOC_KW = re.compile(
    r"location|on-?site|onsite|office|hybrid|remote|relocat|travel|commut|time ?zone|reside|days a week"
    r"|in-person|in person|work mode|work arrangement|eligib|lists? only|only .{0,40} is listed", re.I)
LOC_CATEGORIES = [  # first match wins; tested against every FLAG entry in seen_jobs.json
    (re.compile(r"on-?site (?:4|four)|(?:4|four) days a week", re.I), "on-site 4+ days"),
    (re.compile(r"pay top is below|whose pay top|tops out below \$?\d{2,3}K", re.I), "pay below target for hybrid"),
    (re.compile(r"lists? only|only .{0,40} is listed|eligibility is unconfirmed", re.I), "location eligibility unclear"),
    (re.compile(r"(office days|work mode|work arrangement|remote eligibility|how many office)", re.I), "office days unstated"),
    (re.compile(r"travel", re.I), "heavy travel"),
]


def location_reason(e: dict) -> tuple[str, str] | None:
    """(short category, sentence) explaining a location FLAG, from the ranking notes.

    /rank stores no separate location note, so pick the strengths/gaps sentence
    that talks most about location, preferring gaps and explicit "flagged" wording.
    """
    def score(s: str) -> int:
        return (10 if re.match(r"\s*location", s, re.I) else 0) + \
               (4 if re.search(r"flag|unclear|unconfirmed|not stated|not say|does not|confirm", s, re.I) else 0) + \
               len(LOC_KW.findall(s))
    cands = [(score(s), k != "gaps", s) for k in ("gaps", "strengths") for s in (e.get(k) or []) if LOC_KW.search(s)]
    if not cands:
        return None
    s = min(cands, key=lambda t: (-t[0], t[1]))[2]
    cat = next((label for rx, label in LOC_CATEGORIES if rx.search(s)), "location")
    return cat, s


BENEFIT_ITEMS = [("pto", "PTO"), ("health", "Health"), ("retirement", "Retirement"),
                 ("parental_leave", "Parental leave"), ("equity", "Equity / bonus"), ("other", "Other")]
BENEFIT_BASIS = {"posting": ("posting", "b-post"), "company_page": ("company page", "b-co"),
                 "third_party": ("third-party, unverified", "b-3p"), "unknown": ("not published", "b-unk")}


def benefits_table(rows: list[tuple[str, dict]]) -> str:
    """Side-by-side benefits per company from the research cache's `benefits` block."""
    if not rows:
        return ""
    head = "".join(f"<th>{esc(co)}</th>" for co, _ in rows)
    body = []
    for key, label in BENEFIT_ITEMS:
        tds = []
        for _, b in rows:
            item = (b.get("items") or {}).get(key) or {}
            basis = item.get("basis") if item.get("basis") in BENEFIT_BASIS else "unknown"
            blabel, bcls = BENEFIT_BASIS[basis]
            src = link(item.get("url"), blabel) if safe_url(item.get("url")) else esc(blabel)
            val = esc(item.get("value", "")) if basis != "unknown" or item.get("value") else '<span class="muted">ask the recruiter</span>'
            tds.append(f'<td>{val}<div class="bsrc {bcls}">{src}</div></td>')
        body.append(f'<tr><th scope="row">{esc(label)}</th>{"".join(tds)}</tr>')
    return (
        '<h3 class="sub">Benefits at a glance</h3>'
        '<p class="muted small">From the research cache. Each cell says where it came from: the posting, the company\'s own page, '
        'or a third-party report (a lead, not the employer\'s statement). Specifics most employers keep for the offer stage, '
        'like the 401(k) match, leave length and premiums, are listed under each company\'s "Ask the recruiter".</p>'
        f'<div class="card tablewrap benefits"><table><thead><tr><th></th>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'
    )


def pay_range_text(p: dict) -> str:
    return f'${p["lo"]}K' if p["lo"] == p["hi"] else f'${p["lo"]}K&ndash;${p["hi"]}K'


def pay_badge(p: dict | None) -> str:
    """Compact pay chip for a ranked-match card."""
    if not p:
        return '<span class="flag pay-none" title="No pay range in the ranking notes">no pay listed</span>'
    cls, verdict = pay_verdict(p)
    label = pay_range_text(p) + (" total comp" if p["total_comp"] else "")
    return f'<span class="paychip pc-{cls}{" pc-tc" if p["total_comp"] else ""}" title="{esc(verdict)}">{label}</span>'


def basis_badge(p: dict) -> str:
    if not p["total_comp"]:
        return "base"
    b = esc(p["basis"])
    return f'<span class="flag" title="Listed as {b}; base salary is lower">total comp ({b})</span>'


def svg_pay(rows: list[dict]) -> str:
    """Range bars per posting against floor / target / optimum reference lines."""
    if not rows:
        return ""
    lo_ax = 100
    hi_ax = max(400, math.ceil(max(r["_pay"]["hi"] for r in rows) / 50) * 50)
    labw, plotw, rowh, top = 230, 440, 30, 44
    h = top + rowh * len(rows) + 22
    x = lambda v: labw + plotw * (min(max(v, lo_ax), hi_ax) - lo_ax) / (hi_ax - lo_ax)
    aria = esc("Salary ranges vs targets: " + "; ".join(
        f'{r["company"]} {r["_pay"]["lo"]}K to {r["_pay"]["hi"]}K{" total comp" if r["_pay"]["total_comp"] else ""}' for r in rows))
    out = [f'<svg role="img" aria-label="{aria}" viewBox="0 0 {labw + plotw + 20} {h}" class="chart paychart">'
           '<defs><pattern id="tc-stripe" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
           '<rect width="8" height="8" fill="#f59e0b"/><rect width="3.5" height="8" fill="#fde68a"/></pattern></defs>']
    # Labels alternate between two rows so neighbouring reference lines never collide.
    for i, (v, name) in enumerate(((PAY_FLOOR, "floor"), (PAY_TARGET, "target"), (PAY_OPTIMUM, "optimum"))):
        ly = top - 26 if i % 2 == 0 else top - 10
        out.append(f'<line x1="{x(v):.1f}" y1="{ly + 3}" x2="{x(v):.1f}" y2="{h - 18}" class="ref ref-{name}"/>'
                   f'<text x="{x(v):.1f}" y="{ly}" text-anchor="middle" class="svgtext small">${v}K {name}</text>')
    for v in range(lo_ax, hi_ax + 1, 50):
        out.append(f'<text x="{x(v):.1f}" y="{h - 4}" text-anchor="middle" class="svgtext tick">${v}K</text>')
    for i, r in enumerate(rows):
        p, y = r["_pay"], top + i * rowh
        lab = f'{r["company"]}: {r["role"]}'
        short = lab if len(lab) <= 34 else lab[:33] + "…"
        x0, x1 = x(p["lo"]), x(p["hi"])
        cls = f'bar-{r["_pay_class"]}' + (" bar-tc" if p["total_comp"] else "")
        out.append(f'<text x="{labw - 8}" y="{y + 17}" text-anchor="end" class="svgtext"><title>{esc(lab)}</title>{esc(short)}</text>')
        out.append(f'<rect x="{x0:.1f}" y="{y + 5}" width="{max(x1 - x0, 3):.1f}" height="16" rx="3" class="{cls}">'
                   f'<title>{esc(lab)}: ${p["lo"]}K to ${p["hi"]}K{" (total comp)" if p["total_comp"] else " base"}</title></rect>')
    out.append("</svg>")
    return "".join(out)


# ---------------------------------------------------------------- charts

def svg_doughnut(counts: dict[str, int], label: str) -> str:
    total = sum(counts.values())
    aria = esc(f"{label}: " + ", ".join(f"{v} {k}" for k, v in counts.items() if v) if total else f"{label}: no data")
    if not total:
        return f'<svg role="img" aria-label="{aria}" viewBox="0 0 200 200" class="chart"><circle cx="100" cy="100" r="70" fill="none" stroke="var(--grid)" stroke-width="28"/><text x="100" y="105" text-anchor="middle" class="svgtext">no data</text></svg>'
    parts, a0 = [], -math.pi / 2
    for k in BUCKET_ORDER:
        v = counts.get(k, 0)
        if not v:
            continue
        frac = v / total
        if frac >= 0.9999:
            parts.append(f'<circle cx="100" cy="100" r="70" fill="none" stroke="{BUCKET_COLOR[k]}" stroke-width="28"><title>{esc(k)}: {v}</title></circle>')
            break
        a1 = a0 + frac * 2 * math.pi
        x0, y0 = 100 + 70 * math.cos(a0), 100 + 70 * math.sin(a0)
        x1, y1 = 100 + 70 * math.cos(a1), 100 + 70 * math.sin(a1)
        large = 1 if frac > 0.5 else 0
        parts.append(
            f'<path d="M{x0:.2f},{y0:.2f} A70,70 0 {large} 1 {x1:.2f},{y1:.2f}" fill="none" stroke="{BUCKET_COLOR[k]}" stroke-width="28"><title>{esc(k)}: {v}</title></path>'
        )
        a0 = a1
    legend = "".join(
        f'<li><span class="sw" style="background:{BUCKET_COLOR[k]}"></span>{esc(k)} <b>{counts.get(k, 0)}</b></li>'
        for k in BUCKET_ORDER if counts.get(k, 0)
    )
    return (
        f'<div class="donut"><svg role="img" aria-label="{aria}" viewBox="0 0 200 200" class="chart">{"".join(parts)}'
        f'<text x="100" y="98" text-anchor="middle" class="svgbig">{total}</text>'
        f'<text x="100" y="118" text-anchor="middle" class="svgtext">total</text></svg>'
        f'<ul class="legend">{legend}</ul></div>'
    )


def svg_hbars(items: list[tuple[str, int]], label: str, color: str = "var(--accent)") -> str:
    aria = esc(f"{label}: " + ", ".join(f"{k} {v}" for k, v in items) if items else f"{label}: no data")
    if not items:
        return f'<svg role="img" aria-label="{aria}" viewBox="0 0 400 40" class="chart"><text x="0" y="24" class="svgtext">no data</text></svg>'
    mx = max(v for _, v in items) or 1
    rowh, labw, barw = 30, 150, 210
    h = rowh * len(items) + 6
    out = [f'<svg role="img" aria-label="{aria}" viewBox="0 0 400 {h}" class="chart">']
    for i, (k, v) in enumerate(items):
        y = i * rowh + 4
        w = barw * v / mx if v else 0
        short = k if len(k) <= 22 else k[:21] + "…"
        out.append(f'<text x="{labw - 8}" y="{y + 17}" text-anchor="end" class="svgtext"><title>{esc(k)}</title>{esc(short)}</text>')
        out.append(f'<rect x="{labw}" y="{y + 3}" width="{max(w, 0):.1f}" height="20" rx="3" fill="{color}"/>')
        out.append(f'<text x="{labw + w + 6:.1f}" y="{y + 18}" class="svgtext">{v}</text>')
    out.append("</svg>")
    return "".join(out)


# ---------------------------------------------------------------- render

def render(out_path: Path, top: int) -> dict:
    out_dir = out_path.parent
    tracker = load_tracker()
    outcomes = load_outcomes()
    ranked, rmeta = load_ranked(top, tracker)
    research = load_research()
    today = date.today().isoformat()

    sent = [r for r in tracker if r["_bucket"] != "Drafted"]
    drafted = [r for r in tracker if r["_bucket"] == "Drafted"]
    buckets = Counter(r["_bucket"] for r in tracker)
    unknown = sorted({r["status"] for r in tracker if r["_unknown_status"]})
    reach = []
    for r in sent:
        o = match_outcome(r, outcomes)
        r["_outcome"] = o
        reach.append(stage_reached(r, o))
    funnel = [("Applied", len(sent)), ("Interview", sum(1 for s in reach if s >= 2)),
              ("Offer", sum(1 for s in reach if s >= 3)), ("Hired", sum(1 for s in reach if s >= 4))]
    final = [r for r in sent if (r["status"] or "").strip().lower() in CLOSED or r["_bucket"] == "Hired"]
    rej = [r for r in sent if (r["status"] or "").strip().lower() in TRUE_REJECTIONS]
    past_screen = f"{round(100 * funnel[1][1] / len(sent))}%" if sent else "n/a"
    rej_rate = f"{round(100 * len(rej) / len(final))}%" if final else "n/a"

    sectors = Counter(r["sector"] or "(none)" for r in sent)
    channels = Counter(r["channel"] or "(none)" for r in sent)

    # ---- stat cards
    cards = [("Sent", len(sent), "var(--accent)"), ("Drafted", len(drafted), BUCKET_COLOR["Drafted"])]
    cards += [(k, buckets.get(k, 0), BUCKET_COLOR[k]) for k in ["Active", "Interview", "Offer", "Hired", "Rejected/Closed"]]
    cards_html = "".join(
        f'<div class="card stat" style="border-left-color:{c}"><div class="num">{n}</div><div class="lbl">{esc(k)}</div></div>'
        for k, n, c in cards
    )

    # ---- applications table
    rows_sorted = sorted(tracker, key=lambda r: r.get("company", ""))
    rows_sorted.sort(key=lambda r: r.get("date", ""), reverse=True)
    trs = []
    for r in rows_sorted:
        notes = r.get("notes", "")
        short = notes if len(notes) <= 80 else notes[:79] + "…"
        src = safe_url(r.get("source"))
        b = r["_bucket"]
        fit = r.get("fit_rating", "")
        trs.append(
            f'<tr data-status="{esc(b)}" data-sector="{esc(r.get("sector",""))}" '
            f'data-text="{esc(norm(r.get("company","") + " " + r.get("role","") + " " + r.get("sector","")))}">'
            f'<td class="nowrap">{cell(r.get("date"))}</td><td class="nowrap">{cell(r.get("deadline"))}</td>'
            f'<td>{cell(r.get("company"))}</td><td>{cell(r.get("role"))}</td><td>{cell(r.get("sector"))}</td>'
            f'<td class="num-cell">{cell(fit)}</td>'
            f'<td><span class="pill" style="background:{BUCKET_COLOR[b]}">{esc(b)}</span></td>'
            f'<td>{pdf_link(r.get("cv_file",""), out_dir)}</td><td>{pdf_link(r.get("cover_letter_file",""), out_dir)}</td>'
            f'<td title="{esc(notes)}">{cell(short)}</td>'
            f'<td>{link(src, "posting") if src else "&mdash;"}</td></tr>'
        )
    status_opts = "".join(f'<option>{esc(k)}</option>' for k in BUCKET_ORDER if buckets.get(k))
    sector_opts = "".join(f'<option>{esc(s)}</option>' for s in sorted({r.get("sector", "") for r in tracker if r.get("sector")}))

    # ---- ranked jobs
    rk = []
    for e in ranked:
        e["_pay"] = parse_pay("; ".join((e.get("strengths") or []) + (e.get("gaps") or [])))
    for i, e in enumerate(ranked, 1):
        flags = [pay_badge(e["_pay"])]
        loc_line = ""
        if e.get("_loc") == "FLAG":
            lr = location_reason(e)
            if lr:
                flags.append(f'<span class="flag" title="{esc(lr[1])}">location: {esc(lr[0])}</span>')
                loc_line = f'<div class="locwhy"><b>Location flag:</b> {esc(lr[1])}</div>'
            else:
                flags.append('<span class="flag" title="Location needs a judgment call">location</span>')
                loc_line = '<div class="locwhy"><b>Location flag:</b> no reason recorded in the ranking notes; check the posting.</div>'
        if e.get("language_gate") == "FLAG":
            flags.append(f'<span class="flag" title="{esc(e.get("language_note",""))}">language</span>')
        dl = e.get("deadline")
        if dl and re.match(r"^\d{4}-\d{2}-\d{2}$", str(dl)):
            days = (date.fromisoformat(dl) - date.today()).days
            if 0 <= days <= 7:
                flags.append(f'<span class="flag hot">closes in {days}d</span>')
        pd = e.get("posted_date")
        if pd and re.match(r"^\d{4}-\d{2}-\d{2}$", str(pd)):
            age = (date.today() - date.fromisoformat(pd)).days
            if age > 30:
                flags.append(f'<span class="flag">posted {age}d ago</span>')
        status = '<span class="pill" style="background:var(--good)">in tracker</span>' if e["_tracked"] else (
            '<span class="pill" style="background:var(--muted-pill)">company in tracker</span>' if e["_co_tracked"] else "")
        strengths = "".join(f"<li>{esc(s)}</li>" for s in (e.get("strengths") or []))
        gaps = "".join(f"<li>{esc(s)}</li>" for s in (e.get("gaps") or []))
        verdict = e.get("rank_verdict", "")
        vclass = "strong" if (e.get("rank_score") or 0) >= 75 else ("good" if (e.get("rank_score") or 0) >= 60 else "mod")
        rk.append(
            f'<div class="card job"><div class="jobhead"><span class="score {vclass}">{esc(e.get("rank_score",""))}</span>'
            f'<div class="jobtitle"><b>{link(e.get("url"), e.get("title",""))}</b>'
            f'<div class="muted">{esc(e.get("company",""))} · {esc(e.get("location") if e.get("location") not in ("PASS","FAIL","FLAG") else "")} · {esc(verdict)}'
            f'{" · posted " + esc(pd) if pd else ""}{" · deadline " + esc(dl) if dl else ""}</div>{loc_line}</div>'
            f'<div class="tags">{status}{"".join(flags)}</div></div>'
            f'<details><summary>Strengths and gaps</summary><div class="sg"><div><h4>Strengths</h4><ul>{strengths or "<li>&mdash;</li>"}</ul></div>'
            f'<div><h4>Gaps</h4><ul>{gaps or "<li>&mdash;</li>"}</ul></div></div></details></div>'
        )
    st = rmeta.get("status", Counter())
    rank_summary = (
        f'{rmeta.get("eligible", 0)} ranked jobs pass the location and language gates; showing the top {len(ranked)}. '
        f'{rmeta.get("vetoed", 0)} vetoed, {st.get("new", 0)} new (not yet ranked), {st.get("unreachable", 0)} unreachable, {st.get("expired", 0)} expired.'
        if rmeta else "No scraped jobs yet: run /scrape and /rank."
    )

    # ---- research cards
    apps_by_co = {}
    for r in tracker:
        apps_by_co.setdefault(norm(r.get("company", "")), []).append(r)
    rc, research_alerts, benefits_rows = [], [], []
    researched = set()
    for d in research:
        co = d.get("company", "")
        researched.add(norm(co))
        fetched = d.get("fetched_date", "")
        fd = parse_iso(str(fetched))
        age_days = (date.today() - fd).days if fd else None
        age = f"{age_days}d old" if age_days is not None else "fetch date does not parse"
        open_apps = [a for a in apps_by_co.get(norm(co), []) if a["_bucket"] in OPEN_BUCKETS]
        stale = age_days is None or age_days > RESEARCH_TTL_DAYS
        badge = ""
        if stale:
            badge = (f' <span class="flag hot">stale: past the {RESEARCH_TTL_DAYS}-day TTL</span>' if open_apps
                     else f' <span class="flag">stale: past the {RESEARCH_TTL_DAYS}-day TTL</span>')
            if open_apps:
                research_alerts.append((co, f"research {age}", open_apps))
        secs = []
        for name, s in (d.get("sources") or {}).items():
            if not isinstance(s, dict):
                continue
            urls = [u.strip() for u in str(s.get("url", "")).split(";") if u.strip()]
            ulinks = " ".join(link(u, re.sub(r"^https?://(www\.)?", "", u)[:48]) for u in urls if safe_url(u))
            secs.append(
                f'<div class="src"><h4>{esc(name.replace("_", " ").title())}</h4>'
                f'<p>{esc(s.get("notes", "")) or "&mdash;"}</p>{f"<p class=small>{ulinks}</p>" if ulinks else ""}</div>'
            )
        apps = apps_by_co.get(norm(co), [])
        app_list = "".join(f"<li>{esc(a.get('role',''))} <span class='muted'>({esc(a['_bucket'])}, fit {esc(a.get('fit_rating',''))})</span></li>" for a in apps)
        ben = d.get("benefits") if isinstance(d.get("benefits"), dict) else None
        ben_html = ""
        if ben:
            asks = "".join(f"<li>{esc(q)}</li>" for q in (ben.get("ask_recruiter") or []))
            ben_html = (
                f'<div class="src"><h4>Benefits ({esc(ben.get("region", ""))}, checked {esc(ben.get("checked_date", ""))})</h4>'
                f'<p>{esc(ben.get("notes", "")) or "&mdash;"}</p>'
                f'{f"<p class=small><b>Ask the recruiter:</b></p><ul class=apps>{asks}</ul>" if asks else ""}</div>'
            )
            benefits_rows.append((co, ben))
        rc.append(
            f'<details class="card research"><summary><b>{esc(co)}</b> <span class="muted">fetched {esc(fetched)} · {esc(age)} · {len(apps)} application(s)'
            f'{" · benefits on file" if ben else " · no benefits on file"}</span>{badge}</summary>'
            f'{f"<ul class=apps>{app_list}</ul>" if app_list else ""}'
            f'{"".join(secs)}{ben_html}'
            f'<div class="src"><h4>Network</h4><p>{esc(d.get("network_contacts_note", "")) or "&mdash;"}</p></div></details>'
        )
    for key, apps in apps_by_co.items():
        open_apps = [a for a in apps if a["_bucket"] in OPEN_BUCKETS]
        if key and key not in researched and open_apps:
            research_alerts.append((open_apps[0].get("company", ""), "no research cached", open_apps))
    if research_alerts:
        items = "".join(
            f'<li><b>{esc(co)}</b>: {esc(why)}; open: '
            f'{esc("; ".join(a.get("role", "") + " (" + a["_bucket"] + ")" for a in apps))}</li>'
            for co, why, apps in research_alerts
        )
        research_head = (
            f'<div class="card alert"><b>Refresh before you rely on it.</b> These companies have open applications and research that is '
            f'missing or older than the {RESEARCH_TTL_DAYS}-day cache TTL. /apply and /interview re-research on their next run; '
            f'refresh now if an interview is coming.<ul>{items}</ul></div>'
        )
    else:
        research_head = (f'<p class="muted">Every company with an open application has research fetched within the last '
                         f'{RESEARCH_TTL_DAYS} days.</p>' if any(a["_bucket"] in OPEN_BUCKETS for a in tracker) else "")
    research_head += benefits_table(benefits_rows)

    # ---- closing soon: tracker rows (open) and ranked jobs, by deadline
    today_d = date.today()
    closing, n_dl_tracker, n_dl_ranked = [], 0, 0
    for r in tracker:
        if r["_bucket"] not in OPEN_BUCKETS:
            continue
        dl = parse_iso(r.get("deadline", ""))
        if dl:
            n_dl_tracker += 1
            closing.append({"deadline": dl, "days": (dl - today_d).days, "company": r.get("company", ""),
                            "title": r.get("role", ""), "url": r.get("source"), "where": "tracker",
                            "status": r["_bucket"], "score": r.get("fit_rating", "")})
    ranked_all = rmeta.get("all", [])
    for e in ranked_all:
        dl = parse_iso(str(e.get("deadline") or ""))
        if not dl:
            continue
        n_dl_ranked += 1
        if e["_tracked"]:
            continue  # its tracker row speaks for it
        closing.append({"deadline": dl, "days": (dl - today_d).days, "company": e.get("company", ""),
                        "title": e.get("title", ""), "url": e.get("url"), "where": "ranked",
                        "status": "not applied", "score": e.get("rank_score", "")})
    closing = [c for c in closing if c["days"] <= CLOSING_WINDOW_DAYS]
    closing.sort(key=lambda c: c["deadline"])
    cl_trs = []
    for c in closing:
        if c["days"] < 0:
            when = f'<span class="flag hot">closed {-c["days"]}d ago</span>'
            step = "record as withdrawn (/outcome)" if c["where"] == "tracker" else "retire with the next /rank run"
        else:
            when = (f'<span class="flag hot">closes in {c["days"]}d</span>' if c["days"] <= 7
                    else f'<span class="flag">closes in {c["days"]}d</span>')
            if c["where"] == "tracker":
                step = "submit before the deadline" if c["status"] == "Drafted" else "already submitted"
            else:
                step = "decide: /apply or skip"
        cl_trs.append(
            f'<tr><td class="nowrap">{esc(c["deadline"].isoformat())}</td><td class="nowrap">{when}</td>'
            f'<td>{cell(c["company"])}</td><td>{link(c["url"], c["title"])}</td>'
            f'<td>{"tracker: " + esc(c["status"]) if c["where"] == "tracker" else "ranked match"}</td>'
            f'<td class="num-cell">{cell(c["score"])}</td><td class="nowrap">{esc(step)}</td></tr>'
        )
    coverage = (f'Deadlines on record: {n_dl_tracker} of {sum(1 for r in tracker if r["_bucket"] in OPEN_BUCKETS)} open tracker rows, '
                f'{n_dl_ranked} of {len(ranked_all)} ranked matches. Most postings state none, so an empty list here is not '
                f'proof that nothing is closing.')
    if cl_trs:
        closing_html = (
            f'<p class="muted">Deadlines passed or within {CLOSING_WINDOW_DAYS} days, from open tracker rows and every ranked match '
            f'(not just the top {len(ranked)}). {esc(coverage)}</p>'
            f'<div class="card tablewrap"><table><thead><tr><th>Deadline</th><th>When</th><th>Company</th><th>Role</th>'
            f'<th>Where</th><th>Score</th><th>Next step</th></tr></thead><tbody>{"".join(cl_trs)}</tbody></table></div>'
        )
    else:
        closing_html = f'<div class="card"><p class="muted" style="margin:0">Nothing closing within {CLOSING_WINDOW_DAYS} days. {esc(coverage)}</p></div>'

    # ---- follow-up reminders
    fus, fu_skipped = followups(tracker, today_d)
    due_n = sum(1 for e in fus if e["_due"])
    fu_trs = "".join(
        f'<tr class="{"due" if e["_due"] else ""}"><td>{cell(e.get("company"))}</td><td>{cell(e.get("role"))}</td>'
        f'<td class="nowrap">{esc(e["_sent"].isoformat())}</td><td class="num-cell">{e["_days_sent"]}</td>'
        f'<td class="num-cell">{e["_days_quiet"]}</td><td class="num-cell">{e["_followups"]}</td>'
        f'<td>{cell(e.get("channel"))}</td><td>{cell(e.get("contact_person"))}</td>'
        f'<td class="nowrap">{due_badge(e)}{esc(e["_action"])}</td></tr>'
        for e in fus
    )
    drafted_n = len(drafted)
    if fus:
        fu_lead = (f'{due_n} of {len(fus)} sent application(s) have had no response for {FOLLOWUP_DAYS}+ days.' if due_n
                   else f'No application has gone {FOLLOWUP_DAYS}+ days without a response.')
        fu_html = (f'<p class="muted">{esc(fu_lead)} Days quiet restart at the latest "followed up YYYY-MM-DD" note; '
                   f'at most {MAX_FOLLOWUPS} follow-ups per application.</p>'
                   f'<div class="card tablewrap"><table><thead><tr><th>Company</th><th>Role</th><th>Sent</th><th>Days since sent</th>'
                   f'<th>Days quiet</th><th>Follow-ups</th><th>Channel</th><th>Contact</th><th>Next step</th></tr></thead>'
                   f'<tbody>{fu_trs}</tbody></table></div>')
    else:
        fu_html = '<div class="card"><p class="muted" style="margin:0">No sent applications to chase yet.</p></div>'
    # ---- drafted, not sent
    dr_rows = []
    for r in drafted:
        d0 = parse_iso(r.get("date", ""))
        age = (today_d - d0).days if d0 else None
        dl = parse_iso(r.get("deadline", ""))
        dl_days = (dl - today_d).days if dl else None
        stale = age is not None and age >= DRAFT_STALE_DAYS
        dr_rows.append((r, age, dl, dl_days, stale))
    dr_rows.sort(key=lambda t: (t[3] if t[3] is not None else 10**6, -(t[1] or 0)))
    stale_n = sum(1 for t in dr_rows if t[4])
    dr_trs = []
    for r, age, dl, dl_days, stale in dr_rows:
        if dl_days is not None and dl_days < 0:
            dl_cell = f'{esc(dl.isoformat())} <span class="flag hot">closed</span>'
        elif dl_days is not None and dl_days <= 7:
            dl_cell = f'{esc(dl.isoformat())} <span class="flag hot">closes in {dl_days}d</span>'
        else:
            dl_cell = cell(r.get("deadline"))
        if dl_days is not None and dl_days < 0:
            step = "deadline passed: record it as withdrawn (/outcome) or drop it"
        elif stale:
            step = f'<span class="flag hot">{age}d unsent</span> submit it, or drop it from the tracker'
        elif age is None:
            step = "date does not parse"
        else:
            step = f"flags at {DRAFT_STALE_DAYS} days"
        pay = r.get("_pay") or parse_pay(r.get("notes", ""))
        dr_trs.append(
            f'<tr class="{"due" if stale else ""}"><td>{cell(r.get("company"))}</td><td>{cell(r.get("role"))}</td>'
            f'<td class="num-cell">{cell(r.get("fit_rating"))}</td><td class="nowrap">{pay_badge(pay)}</td>'
            f'<td class="nowrap">{cell(r.get("date"))}</td><td class="num-cell">{"&mdash;" if age is None else age}</td>'
            f'<td class="nowrap">{dl_cell}</td><td class="nowrap">{step}</td></tr>'
        )
    if dr_rows:
        lead = (f'{stale_n} of {len(dr_rows)} drafted application(s) have sat unsent for {DRAFT_STALE_DAYS}+ days.' if stale_n
                else f'{len(dr_rows)} drafted application(s), none unsent for {DRAFT_STALE_DAYS}+ days yet.')
        fu_html += (
            f'<h3 class="sub">Drafted, not sent</h3><p class="muted">{esc(lead)} The tracker date of a drafted row is its drafting date. '
            f'Once submitted, move it to applied with /outcome (or /gmail-sync) and set the date to the submission date.</p>'
            f'<div class="card tablewrap"><table><thead><tr><th>Company</th><th>Role</th><th>Fit</th><th>Pay</th><th>Drafted</th>'
            f'<th>Days unsent</th><th>Deadline</th><th>Next step</th></tr></thead><tbody>{"".join(dr_trs)}</tbody></table></div>'
        )
    if fu_skipped:
        fu_html += f'<p class="muted small">Skipped, date does not parse: {esc(", ".join(fu_skipped))}</p>'

    # ---- pay vs targets
    pay_rows, no_pay = [], []
    for r in tracker:
        p = parse_pay(r.get("notes", ""))
        if p:
            r["_pay"] = p
            r["_pay_class"], r["_pay_verdict"] = pay_verdict(p)
            pay_rows.append(r)
        else:
            no_pay.append(r)
    pay_rows.sort(key=lambda r: (-r["_pay"]["hi"], -r["_pay"]["lo"]))
    pay_trs = "".join(
        f'<tr><td>{cell(r.get("company"))}</td><td>{cell(r.get("role"))}</td>'
        f'<td><span class="pill" style="background:{BUCKET_COLOR[r["_bucket"]]}">{esc(r["_bucket"])}</span></td>'
        f'<td class="nowrap">{pay_range_text(r["_pay"])}</td>'
        f'<td>{basis_badge(r["_pay"])}</td>'
        f'<td class="nowrap"><span class="verdict v-{r["_pay_class"]}">{esc(r["_pay_verdict"])}</span></td></tr>'
        for r in pay_rows
    )
    tc_n = sum(1 for r in pay_rows if r["_pay"]["total_comp"])
    if pay_rows:
        pay_html = (
            f'<p class="muted">Salary ranges parsed from tracker notes, against the ${PAY_FLOOR}K floor, ${PAY_TARGET}K target and '
            f'${PAY_OPTIMUM}K optimum (base salary).{f" {tc_n} posting(s) list total comp, not base: striped bars." if tc_n else ""}</p>'
            f'<div class="card"><div class="tablewrap">{svg_pay(pay_rows)}</div><div class="tablewrap"><table><thead><tr><th>Company</th><th>Role</th><th>Status</th>'
            f'<th>Range</th><th>Basis</th><th>Verdict</th></tr></thead><tbody>{pay_trs}</tbody></table></div></div>'
        )
    else:
        pay_html = '<div class="card"><p class="muted" style="margin:0">No salary ranges found in tracker notes.</p></div>'
    if no_pay:
        pay_html += f'<p class="muted small">No range in notes: {esc(", ".join(r.get("company", "") + " (" + r.get("role", "") + ")" for r in no_pay))}</p>'

    # ---- pay across the top ranked matches (parsed from the ranking notes)
    rp_counts = Counter()
    rp_lists: dict[str, list[str]] = {"bad": [], "tc": [], "none": []}
    for e in ranked:
        p = e.get("_pay")
        name = f'{e.get("company", "")} ({e.get("title", "")})'
        if not p:
            rp_counts["none"] += 1
            rp_lists["none"].append(name)
            continue
        cls, _ = pay_verdict(p)
        rp_counts[cls] += 1
        if cls == "bad":
            rp_lists["bad"].append(name)
        if p["total_comp"]:
            rp_lists["tc"].append(name)
    if ranked:
        chips = "".join(
            f'<span class="paychip pc-{c}">{rp_counts[c]} {lab}</span>'
            for c, lab in (("great", f"reach ${PAY_OPTIMUM}K+"), ("good", f"reach ${PAY_TARGET}K"), ("warn", "below target or total comp"), ("bad", "below floor"))
            if rp_counts[c]
        ) + (f'<span class="flag pay-none">{rp_counts["none"]} no pay listed</span>' if rp_counts["none"] else "")
        details = "".join(
            f'<p class="small"><b>{lab}:</b> {esc("; ".join(rp_lists[k]))}</p>'
            for k, lab in (("bad", f"Below the ${PAY_FLOOR}K floor, skip before tailoring"), ("tc", "Total comp, not base"),
                           ("none", "No pay published, ask before investing"))
            if rp_lists[k]
        )
        pay_html += (
            f'<h3 class="sub">Top {len(ranked)} ranked matches</h3>'
            f'<div class="card"><div class="tags">{chips}</div>{details}'
            f'<p class="muted small" style="margin-bottom:0">Parsed from the ranking notes, so a single figure ("tops out at $160,000") '
            f'is shown as-is. Each card under Top ranked matches carries its own pay chip.</p></div>'
        )

    unknown_note = f'<p class="muted small">Unrecognised status values counted as Rejected/Closed: {esc(", ".join(unknown))}</p>' if unknown else ""

    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Job Search Dashboard</title>
<style>
:root{{--bg:#f6f7f9;--card:#fff;--text:#1f2937;--muted:#6b7280;--grid:#e5e7eb;--accent:#2563eb;--good:#16a34a;--muted-pill:#94a3b8;--row:#f9fafb;--flag:#fef3c7;--flagtext:#92400e}}
@media (prefers-color-scheme: dark){{:root:not([data-theme="light"]){{--bg:#0f1115;--card:#181b22;--text:#e5e7eb;--muted:#9ca3af;--grid:#2a2f3a;--accent:#60a5fa;--good:#22c55e;--muted-pill:#475569;--row:#1d2129;--flag:#422006;--flagtext:#fcd34d}}}}
:root[data-theme="dark"]{{--bg:#0f1115;--card:#181b22;--text:#e5e7eb;--muted:#9ca3af;--grid:#2a2f3a;--accent:#60a5fa;--good:#22c55e;--muted-pill:#475569;--row:#1d2129;--flag:#422006;--flagtext:#fcd34d}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}}
main{{max-width:1240px;margin:0 auto;padding:20px 16px 40px}}
header{{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px}}h1{{margin:0;font-size:24px}}
h2{{font-size:18px;margin:28px 0 10px}}h3{{font-size:14px;margin:0 0 8px}}h4{{font-size:12px;margin:8px 0 2px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}}
a{{color:var(--accent)}}.muted{{color:var(--muted)}}.small{{font-size:12px}}
.card{{background:var(--card);border-radius:10px;box-shadow:0 1px 3px rgba(0,0,0,.12);padding:14px}}
.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:12px;margin-top:16px}}
.stat{{border-left:5px solid}}.stat .num{{font-size:28px;font-weight:700}}.stat .lbl{{color:var(--muted)}}
.kpis{{margin:10px 0 0;color:var(--muted)}}
.charts{{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:12px;margin-top:12px}}
.chart{{width:100%;height:auto;max-height:260px}}.svgtext{{fill:var(--text);font-size:12px}}.svgbig{{fill:var(--text);font-size:28px;font-weight:700}}
.donut{{display:flex;align-items:center;gap:12px}}.donut svg{{max-width:180px}}.legend{{list-style:none;padding:0;margin:0}}.legend li{{margin:4px 0}}
.sw{{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px}}
.filters{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px}}select,input{{padding:6px 8px;border:1px solid var(--grid);border-radius:6px;background:var(--card);color:var(--text)}}
.tablewrap{{overflow-x:auto}}table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{text-align:left;padding:7px 8px;border-bottom:1px solid var(--grid);vertical-align:top}}
tbody tr:nth-child(even){{background:var(--row)}}th,.nowrap{{white-space:nowrap}}.num-cell{{text-align:right}}
.pill{{display:inline-block;color:#fff;border-radius:999px;padding:1px 9px;font-size:12px;white-space:nowrap}}
.jobs{{display:grid;gap:10px}}.jobhead{{display:flex;gap:12px;align-items:flex-start;flex-wrap:wrap}}.jobtitle{{flex:1;min-width:220px}}
.score{{font-weight:700;font-size:18px;min-width:44px;text-align:center;border-radius:8px;padding:6px 4px;color:#fff}}
.score.strong{{background:#16a34a}}.score.good{{background:#2563eb}}.score.mod{{background:#64748b}}
.tags{{display:flex;gap:6px;flex-wrap:wrap}}.flag{{background:var(--flag);color:var(--flagtext);border-radius:999px;padding:1px 8px;font-size:12px}}.flag.hot{{background:#dc2626;color:#fff}}
details summary{{cursor:pointer;margin-top:8px;color:var(--muted)}}.sg{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}}.sg ul{{margin:4px 0;padding-left:18px}}
.research{{margin-bottom:10px}}.research summary{{margin:0;color:var(--text)}}.src p{{margin:2px 0 6px}}.apps{{margin:8px 0;padding-left:18px}}
tr.due td{{background:var(--flag)}}.alert{{border-left:5px solid #dc2626;margin-bottom:10px}}.alert ul{{margin:6px 0 0;padding-left:18px}}h3.sub{{font-size:15px;margin:22px 0 6px}}
.paychip{{display:inline-block;border-radius:999px;padding:1px 9px;font-size:12px;white-space:nowrap;color:#fff;font-weight:600}}
.pc-great{{background:#16a34a}}.pc-good{{background:#2563eb}}.pc-warn{{background:#b45309}}.pc-bad{{background:#dc2626}}
.pc-tc{{background-image:repeating-linear-gradient(45deg,rgba(255,255,255,.22) 0 4px,transparent 4px 8px)}}
.benefits{{margin-bottom:12px}}.benefits td{{min-width:220px}}.benefits th[scope=row]{{white-space:nowrap}}
.bsrc{{font-size:11px;margin-top:3px}}.b-post,.b-post a{{color:var(--good)}}.b-co,.b-co a{{color:var(--accent)}}.b-3p,.b-3p a{{color:var(--flagtext)}}.b-unk{{color:var(--muted)}}
.locwhy{{margin-top:4px;font-size:12px;color:var(--flagtext);background:var(--flag);border-radius:6px;padding:3px 8px;display:inline-block}}
.flag.pay-none{{background:var(--grid);color:var(--muted)}}
.paychart{{max-height:none;max-width:860px;min-width:600px;display:block;margin-bottom:8px}}.svgtext.small{{font-size:11px}}.svgtext.tick{{font-size:10px;fill:var(--muted)}}
.ref{{stroke-width:1.5;stroke-dasharray:4 3}}.ref-floor{{stroke:#ef4444}}.ref-target{{stroke:#f59e0b}}.ref-optimum{{stroke:#16a34a}}
.bar-great{{fill:#16a34a}}.bar-good{{fill:#2563eb}}.bar-warn{{fill:#f59e0b}}.bar-bad{{fill:#ef4444}}.bar-tc{{fill:url(#tc-stripe)}}
.verdict{{font-weight:600}}.v-great{{color:var(--good)}}.v-good{{color:var(--accent)}}.v-warn{{color:var(--flagtext)}}.v-bad{{color:#ef4444}}
footer{{margin-top:30px;color:var(--muted);font-size:12px;text-align:center}}
</style></head><body><main>
<header><h1>Job Search Dashboard</h1><span class="muted">Generated {esc(today)}</span></header>
<section class="stats">{cards_html}</section>
<p class="kpis">Progressed past resume screen: <b>{esc(past_screen)}</b> · Rejection rate: <b>{esc(rej_rate)}</b> · Drafted rows are left out of every chart and rate.</p>
{unknown_note}
<section class="charts">
<div class="card"><h3>Status breakdown</h3>{svg_doughnut({k: buckets.get(k, 0) for k in BUCKET_ORDER}, "Status breakdown")}</div>
<div class="card"><h3>Sent, by sector</h3>{svg_hbars(sectors.most_common(), "Sent applications by sector")}</div>
<div class="card"><h3>Sent, by channel</h3>{svg_hbars(channels.most_common(), "Sent applications by channel", "#0ea5e9")}</div>
<div class="card"><h3>Funnel</h3>{svg_hbars(funnel, "Application funnel", "#8b5cf6")}</div>
</section>

<h2>Closing soon</h2>
{closing_html}

<h2>Follow-up reminders</h2>
{fu_html}

<h2>Applications</h2>
<div class="card">
<div class="filters"><select id="fStatus"><option value="">All statuses</option>{status_opts}</select>
<select id="fSector"><option value="">All sectors</option>{sector_opts}</select>
<input id="fText" type="search" placeholder="Search company, role, sector"></div>
<div class="tablewrap"><table><thead><tr><th>Date</th><th>Deadline</th><th>Company</th><th>Role</th><th>Sector</th><th>Fit</th><th>Status</th><th>CV</th><th>Cover letter</th><th>Notes</th><th>Source</th></tr></thead>
<tbody id="apps">{"".join(trs) or '<tr><td colspan="11">No applications yet.</td></tr>'}</tbody></table></div></div>

<h2>Pay vs targets</h2>
{pay_html}

<h2>Top ranked matches</h2>
<p class="muted">{esc(rank_summary)}</p>
<div class="jobs">{"".join(rk)}</div>

<h2>Company research</h2>
{research_head}
{"".join(rc) or '<p class="muted">No company research cached yet.</p>'}

<footer>Generated by Claude Code · ai-job-search · {esc(today)}</footer>
</main>
<script>
(function(){{
  var s=document.getElementById('fStatus'),c=document.getElementById('fSector'),t=document.getElementById('fText');
  function f(){{var sv=s.value,cv=c.value,tv=t.value.toLowerCase().trim();
    document.querySelectorAll('#apps tr[data-status]').forEach(function(r){{
      var ok=(!sv||r.dataset.status===sv)&&(!cv||r.dataset.sector===cv)&&(!tv||r.dataset.text.indexOf(tv)>-1);
      r.style.display=ok?'':'none';}});}}
  [s,c,t].forEach(function(e){{e.addEventListener('input',f);}});
}})();
</script></body></html>
"""
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path.write_text(page, encoding="utf-8")
    return {
        "out": str(out_path), "sent": len(sent), "drafted": len(drafted),
        "buckets": dict(buckets), "past_screen": past_screen, "ranked_shown": len(ranked),
        "ranked_eligible": rmeta.get("eligible", 0), "research": len(research),
        "followups_open": len(fus), "followups_due": due_n,
        "pay_parsed": len(pay_rows), "pay_total_comp": tc_n, "pay_missing": len(no_pay),
        "drafted_stale": stale_n, "ranked_pay": dict(rp_counts),
        "closing_listed": len(closing), "deadlines_tracker": n_dl_tracker, "deadlines_ranked": n_dl_ranked,
        "research_alerts": len(research_alerts),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "reports" / "application-dashboard.html"))
    ap.add_argument("--top", type=int, default=15)
    a = ap.parse_args()
    if PAY_FLOOR is None:
        sys.exit(f"build_dashboard: pay targets aren't set. Run /setup --section goals, or write {PAY_TARGETS_FILE} "
                 'as {"currency": "USD", "floor": 120, "target": 150, "optimum": 180} (yearly, thousands).')
    print(json.dumps(render(Path(a.out).resolve(), a.top), indent=1))


if __name__ == "__main__":
    main()
