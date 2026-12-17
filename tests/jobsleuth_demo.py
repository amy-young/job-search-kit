"""A fictional ai-job-search workspace for the JobSleuth exporter and app.

Every company, role, person and number here is invented. The workspace is built
in a temp folder at test time (the repo's .gitignore excludes tracker, scrape
and research files at any depth, so it cannot be committed as files), and
jobsleuth/fixtures/demo-snapshot.json is exported from it with DEMO_TODAY:

  python -c "from tests.jobsleuth_demo import regenerate; regenerate()"

Use the demo snapshot for UI work, screenshots and any user-testing session
with someone other than the workspace owner.
"""
from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parent.parent
EXPORTER = REPO / "tools" / "export_snapshot.py"
DEMO_OUT = REPO / "jobsleuth" / "fixtures" / "demo-snapshot.json"
DEMO_TODAY = "2026-11-20"

TRACKER_FIELDS = ["date", "company", "sector", "role", "role_type", "channel", "status", "contact_person",
                  "fit_rating", "notes", "cv_file", "cover_letter_file", "source", "deadline"]

TRACKER = [
    {"date": "2026-11-02", "company": "Northwind Analytics", "sector": "AI", "role": "AI Enablement Lead",
     "role_type": "AI enablement", "channel": "Company site", "status": "applied", "contact_person": "",
     "fit_rating": "82", "notes": "Remote US; $185K-$230K; followed up 2026-11-12",
     "cv_file": "cv/main_northwind_ai_enablement_lead.tex",
     "cover_letter_file": "cover_letters/cover_northwind_ai_enablement_lead.tex",
     "source": "https://jobs.example.com/northwind/ai-enablement-lead", "deadline": ""},
    {"date": "2026-10-28", "company": "Larkspur Health AI", "sector": "Health", "role": "Deployment Strategist",
     "role_type": "Deployment", "channel": "Referral", "status": "interview", "contact_person": "Recruiter (Larkspur)",
     "fit_rating": "76", "notes": "Hybrid Denver 2 days; $170K-$210K", "cv_file": "cv/main_larkspur_deployment_strategist.tex",
     "cover_letter_file": "", "source": "https://jobs.example.com/larkspur/deployment-strategist", "deadline": ""},
    {"date": "2026-11-15", "company": "Quillmark", "sector": "Software", "role": "Product Marketing Manager, AI",
     "role_type": "Marketing", "channel": "", "status": "drafted", "contact_person": "", "fit_rating": "68",
     "notes": "Denver hybrid; $140K-$185K", "cv_file": "cv/main_quillmark_pmm_ai.tex",
     "cover_letter_file": "cover_letters/cover_quillmark_pmm_ai.tex",
     "source": "https://jobs.example.com/quillmark/pmm-ai", "deadline": "2026-11-27"},
    {"date": "2026-11-10", "company": "Cedar & Pine Research", "sector": "Research", "role": "Research Program Manager",
     "role_type": "Program management", "channel": "", "status": "drafted", "contact_person": "", "fit_rating": "71",
     "notes": "Remote; OTE $150K-$190K", "cv_file": "cv/main_cedar_pine_rpm.tex", "cover_letter_file": "",
     "source": "https://jobs.example.com/cedar-pine/rpm", "deadline": ""},
    {"date": "2026-09-30", "company": "Halcyon Data", "sector": "AI", "role": "Solutions Consultant",
     "role_type": "Solutions", "channel": "LinkedIn", "status": "rejected", "contact_person": "", "fit_rating": "64",
     "notes": "$160K-$200K", "cv_file": "", "cover_letter_file": "",
     "source": "https://jobs.example.com/halcyon/solutions", "deadline": ""},
]


def _job(title, company, score, verdict, location, posted, strengths, gaps, loc="PASS", deadline=None, status="ranked",
         arrangement=None, office_days=None):
    slug = "-".join("".join(c if c.isalnum() else " " for c in title.lower()).split())
    return {"title": title, "company": company, "url": f"https://jobs.example.com/{company.split()[0].lower()}/{slug}",
            "location": location, "first_seen": posted, "posted_date": posted, "deadline": deadline, "fit": "high",
            "status": status, "portal": "demo", "source": "cli", "rank_score": score, "rank_verdict": verdict,
            "rank_date": "2026-11-16", "location_verdict": loc, "language_gate": "PASS",
            "strengths": strengths, "gaps": gaps, "guard": "clean",
            # Jobs ranked before rank.md asked for the arrangement carry neither key.
            **({"work_arrangement": arrangement} if arrangement else {}),
            **({"office_days": office_days} if office_days else {})}


SEEN = {
    "northwind-enable": _job("AI Enablement Lead", "Northwind Analytics", 84, "Strong Fit", "United States", "2026-10-30",
                             ["Runs an AI champions network and internal training, which matches the candidate's enablement work",
                              "Base pay is $185K to $230K, remote across the US"],
                             ["Wants 8+ years at a SaaS company"], arrangement="remote"),
    "larkspur-deploy": _job("Deployment Strategist", "Larkspur Health AI", 78, "Strong Fit", "Denver, CO", "2026-10-25",
                            ["Healthcare AI deployment with workflow discovery and adoption playbooks",
                             "Pay is $170K-$210K"],
                            ["Travel of 25 to 40 percent; heavy travel is flagged"], loc="FLAG",
                            arrangement="hybrid", office_days=2),
    "bluefin-ops": _job("AI Operations Program Manager", "Bluefin Robotics", 74, "Good Fit", "Boulder, CO", "2026-11-12",
                        ["Program management across research and product teams", "Range $195K-$250K"],
                        ["The location is Boulder, CO, but office days are not stated"], loc="FLAG",
                        deadline="2026-11-24", arrangement="hybrid"),
    "quillmark-pmm": _job("Product Marketing Manager, AI", "Quillmark", 69, "Good Fit", "Denver, CO", "2026-11-11",
                          ["Positioning and competitive intelligence for an AI product"],
                          ["Pay is $140K-$185K, below the target", "3-5 years of B2B PMM launch ownership"]),
    "orchard-research": _job("Senior UX Researcher, AI Products", "Orchard Labs", 66, "Good Fit", "United States", "2026-11-14",
                             ["Mixed-methods research program for AI features"],
                             ["No pay range published"], deadline="2026-12-05"),
    "tidewater-insights": _job("Consumer Insights Manager", "Tidewater Systems", 61, "Good Fit", "Denver, CO", "2026-09-01",
                               ["Survey design and insight storytelling"],
                               ["Total cash is $110,500-$150,000 in Denver"]),
    "halcyon-veto": _job("Field Strategist", "Halcyon Data", 70, "Good Fit", "Austin, TX", "2026-11-01",
                         ["Strong AI fit"], ["On-site in Austin; relocation required"], loc="FAIL"),
    "unreached": {"title": "Unknown role", "company": "Somewhere", "status": "unreachable"},
    "new-one": {"title": "Fresh posting", "company": "Elsewhere", "status": "new"},
}

RESEARCH = {
    "northwind_analytics": {
        "company": "Northwind Analytics", "fetched_date": "2026-11-10",
        "sources": {"website": {"url": "https://northwind.example.com/about ; https://northwind.example.com/careers",
                                "notes": "Fictional analytics company. Mission: make data useful for small teams."},
                    "reviews": {"url": "", "notes": "Not checked."}},
        "network_contacts_note": "None identified.",
        "benefits": {"checked_date": "2026-11-10", "region": "US", "notes": "From the careers page.",
                     "items": {"pto": {"value": "Flexible PTO plus two company recharge days", "basis": "company_page",
                                       "url": "https://northwind.example.com/careers"},
                               "health": {"value": "Medical, dental, vision; mental health support", "basis": "posting"},
                               "retirement": {"value": "401(k) with 4% matching", "basis": "company_page"},
                               "parental_leave": {"value": "16 weeks paid parental leave", "basis": "company_page"},
                               "equity": {"value": "Stock options", "basis": "posting"},
                               "other": {"value": "Home office stipend", "basis": "company_page"}},
                     "ask_recruiter": ["Vesting schedule", "Health plan premiums"]},
    },
    "larkspur_health_ai": {
        "company": "Larkspur Health AI", "fetched_date": "2026-10-01",
        "sources": {"website": {"url": "https://larkspur.example.com", "notes": "Fictional healthcare AI startup."}},
        "network_contacts_note": "",
        "benefits": {"checked_date": "2026-10-01", "region": "US", "notes": "",
                     "items": {"pto": {"value": "Unlimited PTO", "basis": "posting"},
                               "health": {"value": "Comprehensive health coverage", "basis": "posting"},
                               "retirement": {"value": "", "basis": "unknown"},
                               "parental_leave": {"value": "Paid parental leave (length not published)", "basis": "third_party"},
                               "equity": {"value": "Equity", "basis": "posting"},
                               "other": {"value": "", "basis": "unknown"}},
                     "ask_recruiter": ["Retirement match", "Parental leave length"]},
    },
}


# The demo candidate's pay targets, as /setup writes them (yearly base pay, thousands).
DEMO_PAY_TARGETS = {"currency": "USD", "floor": 155, "target": 190, "optimum": 235}


# The four parts of the fit score (rank.md Step 2) for the jobs ranked since /rank saved them; the others carry none.
for _key, _parts in {"northwind-enable": (88, 78, 84, 85), "larkspur-deploy": (80, 72, 76, 82),
                     "bluefin-ops": (72.5, 70, 76, 78)}.items():
    SEEN[_key]["rank_scores"] = dict(zip(("technical", "experience", "behavioral", "career"), _parts))


def build_demo_repo(root: Path) -> Path:
    """Write the fictional workspace into `root` and return it."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "CLAUDE.md").write_text("# Demo\n\n- **Name:** Jordan Rivera\n", encoding="utf-8")
    (root / "pay_targets.json").write_text(json.dumps(DEMO_PAY_TARGETS), encoding="utf-8")
    with (root / "job_search_tracker.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=TRACKER_FIELDS)
        w.writeheader()
        w.writerows(TRACKER)
    (root / "job_scraper").mkdir(exist_ok=True)
    (root / "job_scraper" / "seen_jobs.json").write_text(json.dumps({"seen": SEEN}, indent=1), encoding="utf-8")
    (root / "company_research").mkdir(exist_ok=True)
    for name, d in RESEARCH.items():
        (root / "company_research" / f"{name}.json").write_text(json.dumps(d, indent=1), encoding="utf-8")
    for folder in ("cv", "cover_letters"):
        (root / folder).mkdir(exist_ok=True)
    for rel in ("cv/main_northwind_ai_enablement_lead.pdf", "cover_letters/cover_northwind_ai_enablement_lead.pdf",
                "cv/main_larkspur_deployment_strategist.pdf", "cv/main_quillmark_pmm_ai.pdf"):
        (root / rel).write_bytes(b"%PDF-1.4 demo\n")
    outcome = root / "documents" / "applications" / "larkspur_health_ai_deployment_strategist" / "outcome.md"
    outcome.parent.mkdir(parents=True, exist_ok=True)
    outcome.write_text("- [x] Applied\n- [x] Recruiter screen\n- [ ] Offer\n", encoding="utf-8")
    return root


def export(root: Path, out: Path | str, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(EXPORTER), "--root", str(root), "--out", str(out),
                           "--today", DEMO_TODAY, *extra], capture_output=True)


def regenerate() -> None:
    with TemporaryDirectory() as tmp:
        proc = export(build_demo_repo(Path(tmp) / "demo"), DEMO_OUT)
        sys.stdout.write(proc.stdout.decode("utf-8") + proc.stderr.decode("utf-8"))
        if proc.returncode:
            raise SystemExit(proc.returncode)
