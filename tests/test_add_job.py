"""tools/add_job.py puts one job the candidate found on the job list, once.

/add-job relies on it for two promises: a posting already on the list is never
added twice (and the job already there is named), and an added job is marked
as the candidate's, which the exporter writes as the snapshot's addedBy. The
cases run the CLI on a fictional job list in a temp folder.
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))
import add_job  # noqa: E402

SEEN = {"seen": {
    "brightwater_logistics-coordinator": {
        "title": "Logistics Coordinator", "company": "Brightwater", "status": "ranked", "rank_score": 71,
        "url": "https://www.linkedin.com/jobs/view/4400000001/", "portal": "linkedin-search", "source": "cli",
    },
    "orchard-labs_research-manager": {
        "title": "Research Manager", "company": "Orchard Labs", "status": "new",
        "url": "https://careers.orchardlabs.example/jobs/77?utm_source=feed", "portal": "freehire-search", "source": "cli",
    },
}}
TRACKER = "company,role,status\nHarbor Point,Solutions Consultant,applied\n"


class AddJob(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.state = self.dir / "job_scraper" / "seen_jobs.json"
        self.state.parent.mkdir()
        self.state.write_text(json.dumps(SEEN), encoding="utf-8")
        self.tracker = self.dir / "job_search_tracker.csv"
        self.tracker.write_text(TRACKER, encoding="utf-8")

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = add_job.main([*argv, "--state", str(self.state), "--tracker", str(self.tracker), "--today", "2026-12-23"])
        return code, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()

    def add(self, **job):
        path = self.dir / "add-job.json"
        path.write_text(json.dumps({"read": "link", **job}), encoding="utf-8")
        return self.cli("add", "--job", str(path))

    def seen(self):
        return json.loads(self.state.read_text(encoding="utf-8"))["seen"]

    # ---- clean

    def test_clean_deletes_the_two_working_files_and_nothing_else(self):
        folder = self.state.parent
        for name in ("add-job.json", "add-job-score.json", "rank-results.json", "notes.txt"):
            (folder / name).write_text("{}", encoding="utf-8")
        before = self.seen()
        code, out, err = self.cli("clean")
        self.assertEqual(code, 0, err)
        self.assertEqual(out, {"removed": ["add-job.json", "add-job-score.json"]})
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["notes.txt", "rank-results.json", "seen_jobs.json"])
        self.assertEqual(self.seen(), before)
        self.assertEqual(self.cli("clean")[1], {"removed": []}, "a second clean finds nothing to remove")

    def test_the_working_files_are_git_ignored(self):
        ignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        for name in add_job.WORKING_FILES:
            self.assertIn(f"**/job_scraper/{name}", ignore)

    # ---- find

    def test_a_link_already_on_the_list_is_found_whatever_its_spelling(self):
        for url in ("https://linkedin.com/jobs/view/4400000001",
                    "https://www.linkedin.com/jobs/view/logistics-coordinator-at-brightwater-4400000001/?trk=public",
                    "https://www.linkedin.com/jobs/search/?currentJobId=4400000001&keywords=ai",
                    "HTTPS://careers.orchardlabs.example/jobs/77/#apply"):
            with self.subTest(url=url):
                code, out, _ = self.cli("find", "--url", url)
                self.assertEqual(code, 0)
                self.assertTrue(out["found"], out)
                self.assertEqual(out["matched_by"], "url")

    def test_a_board_job_is_the_same_job_on_the_board_and_on_a_careers_page(self):
        seen = json.loads(self.state.read_text(encoding="utf-8"))
        seen["seen"]["kestrel_pm"] = {"title": "Program Manager", "company": "Kestrel (Kestrel Labs)", "status": "ranked",
                                      "url": "https://job-boards.greenhouse.io/kestrel/jobs/8384601"}
        seen["seen"]["wren_pm"] = {"title": "PM", "company": "Wren", "status": "ranked",
                                   "url": "https://jobs.ashbyhq.com/wren/0b5c1a2e-3d4f-4a5b-8c6d-7e8f9a0b1c2d"}
        self.state.write_text(json.dumps(seen), encoding="utf-8")
        for url, key in (("https://kestrel.example/careers?gh_jid=8384601", "kestrel_pm"),
                         ("https://boards.greenhouse.io/kestrel/jobs/8384601?utm=x", "kestrel_pm"),
                         ("https://wren.example/jobs?ashby_jid=0B5C1A2E-3D4F-4A5B-8C6D-7E8F9A0B1C2D", "wren_pm")):
            with self.subTest(url=url):
                _, out, _ = self.cli("find", "--url", url)
                self.assertEqual((out["found"], out["key"]), (True, key))
        _, out, _ = self.cli("find", "--url", "https://kestrel.example/careers?gh_jid=8384602")
        self.assertFalse(out["found"])

    def test_find_names_the_job_already_there(self):
        _, out, _ = self.cli("find", "--url", "https://careers.orchardlabs.example/jobs/77")
        self.assertEqual((out["key"], out["title"], out["company"], out["status"]),
                         ("orchard-labs_research-manager", "Research Manager", "Orchard Labs", "new"))

    def test_another_job_on_the_same_site_is_not_found(self):
        _, out, _ = self.cli("find", "--url", "https://careers.orchardlabs.example/jobs/78")
        self.assertEqual(out, {"found": False, "in_tracker": False})

    def test_company_and_title_find_a_job_with_another_link(self):
        _, out, _ = self.cli("find", "--url", "https://jobs.example/x", "--company", "brightwater", "--title", "logistics coordinator")
        self.assertEqual(out["matched_by"], "company_title")

    def test_find_says_when_the_role_is_already_in_the_tracker(self):
        _, out, _ = self.cli("find", "--company", "Harbor Point", "--title", "Solutions Consultant")
        self.assertEqual(out, {"found": False, "in_tracker": True})

    def set_status(self, key, **fields):
        doc = json.loads(self.state.read_text(encoding="utf-8"))
        doc["seen"][key].update(fields)
        self.state.write_text(json.dumps(doc), encoding="utf-8")

    def test_find_records_a_lookup_of_a_skipped_or_expired_job(self):
        """JobSleuth #271: the exporter lists such a job once it was looked up."""
        for status in ("skipped", "expired"):
            with self.subTest(status=status):
                self.set_status("orchard-labs_research-manager", status=status)
                self.set_status("orchard-labs_research-manager", looked_up=None)
                _, out, _ = self.cli("find", "--url", "https://careers.orchardlabs.example/jobs/77")
                self.assertEqual((out["found"], out["status"]), (True, status))
                self.assertEqual(self.seen()["orchard-labs_research-manager"]["looked_up"], "2026-12-23")

    def test_find_writes_nothing_for_any_other_job(self):
        before = self.state.read_bytes()
        self.cli("find", "--url", "https://careers.orchardlabs.example/jobs/77")  # new
        self.cli("find", "--url", "https://www.linkedin.com/jobs/view/4400000001/")  # ranked
        self.cli("find", "--url", "https://careers.orchardlabs.example/jobs/78")  # not on the list
        self.assertEqual(self.state.read_bytes(), before)
        self.set_status("orchard-labs_research-manager", status="skipped", added_by="candidate")
        before = self.state.read_bytes()
        self.cli("find", "--url", "https://careers.orchardlabs.example/jobs/77")
        self.assertEqual(self.state.read_bytes(), before)

    def test_a_second_lookup_the_same_day_writes_nothing(self):
        self.set_status("orchard-labs_research-manager", status="expired")
        self.cli("find", "--url", "https://careers.orchardlabs.example/jobs/77")
        before = self.state.read_bytes()
        self.cli("find", "--company", "Orchard Labs", "--title", "Research Manager")
        self.assertEqual(self.state.read_bytes(), before)

    def test_an_add_refused_as_a_duplicate_records_the_lookup(self):
        self.set_status("brightwater_logistics-coordinator", status="skipped")
        code, out, _ = self.add(title="Logistics Coordinator", company="Brightwater",
                                url="https://www.linkedin.com/jobs/view/4400000001")
        self.assertEqual((code, out["added"], out["reason"]), (0, False, "already_on_list"))
        entry = self.seen()["brightwater_logistics-coordinator"]
        self.assertEqual((entry["status"], entry["looked_up"]), ("skipped", "2026-12-23"))
        self.assertEqual(len(self.seen()), 2)

    # ---- add

    def test_add_stores_the_job_once_as_new_and_marks_it_as_the_candidates(self):
        code, out, err = self.add(title="Head of Field Operations", company="Fernhill Labs",
                                  url="https://fernhill.example/careers/field-operations", location="Lakeport, WA",
                                  posted_date="2026-12-20", deadline=None)
        self.assertEqual(code, 0, err)
        self.assertTrue(out["added"])
        entry = self.seen()[out["key"]]
        self.assertEqual(entry, {
            "title": "Head of Field Operations", "company": "Fernhill Labs",
            "url": "https://fernhill.example/careers/field-operations", "location": "Lakeport, WA",
            "first_seen": "2026-12-23", "posted_date": "2026-12-20", "deadline": None,
            "status": "new", "portal": "fernhill.example", "source": "link", "added_by": "candidate",
        })

    def test_a_second_add_of_the_same_posting_adds_nothing(self):
        job = dict(title="Head of Field Operations", company="Fernhill Labs", url="https://fernhill.example/careers/ops")
        self.assertTrue(self.add(**job)[1]["added"])
        before = self.state.read_bytes()
        code, out, _ = self.add(**job)
        self.assertEqual(code, 0)
        self.assertEqual((out["added"], out["reason"]), (False, "already_on_list"))
        self.assertEqual(self.state.read_bytes(), before)

    def test_pasted_text_for_a_job_on_the_list_adds_nothing(self):
        code, out, _ = self.add(title="Logistics Coordinator", company="Brightwater", url=None, read="pasted")
        self.assertEqual((code, out["added"]), (0, False))
        self.assertEqual(out["existing"]["key"], "brightwater_logistics-coordinator")

    def test_pasted_text_with_no_link_is_stored_without_one(self):
        code, out, _ = self.add(title="Field Researcher", company="Kestrel Survey", url=None, read="pasted")
        self.assertEqual(code, 0)
        entry = self.seen()[out["key"]]
        self.assertEqual((entry["url"], entry["portal"], entry["source"], entry["added_by"]),
                         (None, "pasted", "pasted", "candidate"))

    def test_a_bad_job_file_is_refused_and_nothing_is_written(self):
        before = self.state.read_bytes()
        for job in ({"title": "", "company": "X"}, {"title": "A", "company": "B", "url": "javascript:alert(1)"},
                    {"title": "A", "company": "B", "deadline": "next week"}, {"title": "A", "company": "B", "read": "guess"}):
            with self.subTest(job=job):
                path = self.dir / "bad.json"
                path.write_text(json.dumps({"read": "link", **job}), encoding="utf-8")
                code, out, err = self.cli("add", "--job", str(path))
                self.assertEqual((code, out), (1, None))
                self.assertTrue(err.startswith("add_job: "))
        self.assertEqual(self.state.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
