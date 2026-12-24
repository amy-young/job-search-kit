"""tools/export_snapshot.py: the data contract between the workspace and the JobSleuth app.

The app renders every snapshot string as text, so the exporter's job is to keep
the snapshot plain data: http(s) URLs or null, document paths that stay inside
cv/ and cover_letters/, nothing written to a tracked path, and output that
matches jobsleuth/schema/snapshot.schema.json. Each case runs the real CLI
against a fictional workspace built in a temp folder.
"""
import csv
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tests import jobsleuth_demo as demo

sys.path.insert(0, str(demo.REPO / "tools"))
import export_snapshot  # noqa: E402

SCHEMA = json.loads((demo.REPO / "jobsleuth" / "schema" / "snapshot.schema.json").read_text(encoding="utf-8"))
HOSTILE = '<img src=x onerror="alert(1)"><script>alert(2)</script>'


class ExportSnapshot(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.root = demo.build_demo_repo(self.tmp / "ws")

    def run_export(self, *extra, root=None):
        out = self.tmp / "snap.json"
        proc = demo.export(root or self.root, out, *extra)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        return json.loads(out.read_text(encoding="utf-8"))

    def rewrite_tracker(self, **changes):
        rows = [dict(r) for r in demo.TRACKER]
        rows[0].update(changes)
        with (self.root / "job_search_tracker.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=demo.TRACKER_FIELDS)
            w.writeheader()
            w.writerows(rows)

    # ---- contract

    def test_demo_snapshot_matches_schema(self):
        snap = self.run_export()
        self.assertEqual(export_snapshot.validate(snap, SCHEMA), [])

    def test_committed_demo_fixture_is_current(self):
        """jobsleuth/fixtures/demo-snapshot.json is what the demo workspace exports today.
        If this fails after an intended change, regenerate it (see tests/jobsleuth_demo.py)."""
        committed = json.loads(demo.DEMO_OUT.read_text(encoding="utf-8"))
        self.assertEqual(committed, self.run_export())

    def test_counts_and_derived_fields(self):
        snap = self.run_export()
        self.assertEqual(snap["ranking"]["eligible"], 6)
        self.assertEqual(snap["ranking"]["vetoed"], 1)
        self.assertEqual(snap["ranking"]["unreachable"], 1)
        self.assertEqual([j["score"] for j in snap["jobs"]], sorted((j["score"] for j in snap["jobs"]), reverse=True))
        self.assertEqual(snap["candidate"]["name"], "Jordan Rivera")
        top = snap["jobs"][0]
        self.assertEqual((top["company"], top["tracked"], top["pay"]["verdict"]), ("Northwind Analytics", "role", "target"))
        larkspur = next(j for j in snap["jobs"] if j["company"] == "Larkspur Health AI")
        self.assertEqual(larkspur["locationFlag"]["category"], "heavy travel")
        larkspur_app = next(a for a in snap["applications"] if a["company"] == "Larkspur Health AI")
        self.assertEqual(larkspur_app["stageReached"], 2)
        self.assertEqual(larkspur_app["coverLetter"], None)
        cedar = next(a for a in snap["applications"] if a["company"].startswith("Cedar"))
        self.assertEqual(cedar["pay"]["verdict"], "total_comp")
        self.assertEqual(cedar["cv"], {"path": "cv/main_cedar_pine_rpm.pdf", "compiled": False})
        self.assertEqual({a["reason"] for a in snap["researchAlerts"]}, {"stale", "missing"})
        self.assertTrue(any(c["where"] == "ranked" and c["jobId"] for c in snap["closingSoon"]["items"]))
        self.assertTrue(any(f["due"] is False for f in snap["followups"]))

    def test_work_arrangement_and_office_days(self):
        jobs = {j["company"]: j for j in self.run_export()["jobs"]}
        self.assertEqual((jobs["Northwind Analytics"]["workArrangement"], jobs["Northwind Analytics"]["officeDays"]),
                         ("remote", None))
        self.assertEqual((jobs["Larkspur Health AI"]["workArrangement"], jobs["Larkspur Health AI"]["officeDays"]),
                         ("hybrid", 2))
        self.assertEqual((jobs["Bluefin Robotics"]["workArrangement"], jobs["Bluefin Robotics"]["officeDays"]),
                         ("hybrid", None))
        # Ranked before rank.md asked for it: "unstated", never a guess.
        self.assertEqual((jobs["Quillmark"]["workArrangement"], jobs["Quillmark"]["officeDays"]), ("unstated", None))

    def test_bad_stored_arrangement_exports_unstated_and_validates(self):
        path = self.root / "job_scraper" / "seen_jobs.json"
        seen = json.loads(path.read_text(encoding="utf-8"))
        seen["seen"]["northwind-enable"].update(work_arrangement="flexible", office_days=3)
        seen["seen"]["larkspur-deploy"].update(office_days=9)
        seen["seen"]["quillmark-pmm"].update(work_arrangement="remote", office_days=2)
        path.write_text(json.dumps(seen), encoding="utf-8")
        snap = self.run_export()
        self.assertEqual(export_snapshot.validate(snap, SCHEMA), [])
        jobs = {j["company"]: j for j in snap["jobs"]}
        self.assertEqual((jobs["Northwind Analytics"]["workArrangement"], jobs["Northwind Analytics"]["officeDays"]),
                         ("unstated", None))
        self.assertIsNone(jobs["Larkspur Health AI"]["officeDays"])
        self.assertEqual((jobs["Quillmark"]["workArrangement"], jobs["Quillmark"]["officeDays"]), ("remote", None))

    def test_a_job_the_candidate_added_exports_added_by_and_no_other_job_does(self):
        """/add-job marks its job `added_by: candidate`; the snapshot says so (JobSleuth #249)."""
        self.assertFalse(any("addedBy" in j for j in self.run_export()["jobs"]))
        path = self.root / "job_scraper" / "seen_jobs.json"
        seen = json.loads(path.read_text(encoding="utf-8"))
        seen["seen"]["larkspur-deploy"]["added_by"] = "candidate"
        seen["seen"]["quillmark-pmm"]["added_by"] = "someone else"
        path.write_text(json.dumps(seen), encoding="utf-8")
        snap = self.run_export()
        self.assertEqual(export_snapshot.validate(snap, SCHEMA), [])
        self.assertEqual({j["company"]: j.get("addedBy") for j in snap["jobs"] if "addedBy" in j},
                         {"Larkspur Health AI": "candidate"})

    def test_the_schema_refuses_any_other_added_by(self):
        job = self.run_export()["jobs"][0]
        for value in ("me", "Candidate"):
            with self.subTest(value=value):
                errors = export_snapshot.validate({**job, "addedBy": value}, SCHEMA["$defs"]["job"], SCHEMA)
                self.assertTrue(any("addedBy" in e for e in errors), errors)

    def test_targets_come_from_pay_targets_json(self):
        self.assertEqual(self.run_export()["targets"]["floor"], demo.DEMO_PAY_TARGETS["floor"])
        (self.root / "pay_targets.json").write_text('{"currency": "USD", "floor": 90, "target": 100, "optimum": 110}', encoding="utf-8")
        self.assertEqual(self.run_export()["targets"]["optimum"], 110)

    def test_no_pay_targets_writes_nothing_and_says_how_to_set_them(self):
        for content in (None, "not json", '{"floor": 200, "target": 150, "optimum": 180}', '{"floor": "150"}'):
            with self.subTest(content=content):
                f = self.root / "pay_targets.json"
                if content is None:
                    f.unlink(missing_ok=True)
                else:
                    f.write_text(content, encoding="utf-8")
                out = self.tmp / "none.json"
                proc = demo.export(self.root, out)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("/setup --section goals", proc.stderr.decode("utf-8"))
                self.assertFalse(out.exists())

    def test_partial_target_arguments_are_refused(self):
        proc = demo.export(self.root, self.tmp / "p.json", "--floor", "100")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("all three", proc.stderr.decode("utf-8"))

    def test_posting_check_follows_the_recorded_guard(self):
        path = self.root / "job_scraper" / "seen_jobs.json"
        seen = json.loads(path.read_text(encoding="utf-8"))
        for entry in seen["seen"].values():
            entry.pop("guard", None)
        seen["seen"]["northwind-enable"]["guard"] = "clean"
        seen["seen"]["larkspur-deploy"]["guard"] = "⚠ 1 instruction-like line - review before continuing"
        seen["seen"]["quillmark-pmm"]["guard"] = "not run: redirect to a file was refused"
        path.write_text(json.dumps(seen), encoding="utf-8")
        snap = self.run_export()
        self.assertEqual(export_snapshot.validate(snap, SCHEMA), [])
        jobs = {j["company"]: j for j in snap["jobs"]}
        self.assertEqual(jobs["Northwind Analytics"]["postingCheck"], "clean")
        self.assertEqual(jobs["Larkspur Health AI"]["postingCheck"], "flagged")
        self.assertEqual(jobs["Quillmark"]["postingCheck"], "not_run")
        # Nothing recorded: left out, never "not_run".
        self.assertNotIn("postingCheck", jobs["Bluefin Robotics"])

    def test_fit_score_parts(self):
        jobs = {j["company"]: j for j in self.run_export()["jobs"]}
        self.assertEqual(jobs["Northwind Analytics"]["scores"],
                         {"technical": 88, "experience": 78, "behavioral": 84, "career": 85})
        # A part may have a decimal, and it is exported as given.
        self.assertEqual(jobs["Bluefin Robotics"]["scores"]["technical"], 72.5)
        # Ranked before /rank saved them: left out.
        self.assertNotIn("scores", jobs["Quillmark"])

    def test_parts_that_do_not_explain_the_score_are_left_out(self):
        good = {"technical": 88, "experience": 78, "behavioral": 84, "career": 85}
        path = self.root / "job_scraper" / "seen_jobs.json"
        for bad in ({**good, "career": 20}, {**good, "career": 185}, {**good, "career": "85"},
                    {**good, "career": True}, {"technical": 84}, [84, 84, 84, 84], "84", None):
            with self.subTest(parts=bad):
                seen = json.loads(path.read_text(encoding="utf-8"))
                seen["seen"]["northwind-enable"]["rank_scores"] = bad
                path.write_text(json.dumps(seen), encoding="utf-8")
                snap = self.run_export()
                self.assertEqual(export_snapshot.validate(snap, SCHEMA), [])
                top = next(j for j in snap["jobs"] if j["company"] == "Northwind Analytics")
                self.assertNotIn("scores", top)
                self.assertEqual(top["score"], 84)

    def test_schema_refuses_bad_parts(self):
        for career in (101, -1, "85", None):
            with self.subTest(career=career):
                snap = self.run_export()
                snap["jobs"][0]["scores"]["career"] = career
                self.assertNotEqual(export_snapshot.validate(snap, SCHEMA), [])

    def test_pay_verdicts_follow_the_given_targets(self):
        """Nothing assumes one candidate's numbers: the same job changes verdict with --floor/--target/--optimum."""
        default = self.run_export()["jobs"][0]["pay"]["verdict"]
        low = self.run_export("--floor", "100", "--target", "120", "--optimum", "150")
        self.assertEqual((default, low["jobs"][0]["pay"]["verdict"]), ("target", "optimum"))
        self.assertEqual(low["targets"]["floor"], 100)

    # ---- hostile input

    def test_markup_in_text_passes_through_verbatim(self):
        """Text is data; the app escapes it. The exporter must not render or half-sanitise it."""
        self.rewrite_tracker(notes=HOSTILE, role=HOSTILE)
        app = self.run_export()["applications"][0]
        self.assertEqual((app["notes"], app["role"]), (HOSTILE, HOSTILE))

    def test_non_http_urls_become_null(self):
        for bad in ("javascript:alert(1)", "file:///C:/Windows/win.ini", "data:text/html,<b>x</b>",
                    "https://ok.example.com/a b", "//evil.example.com/x", 'https://x.example.com/"onmouseover=1'):
            with self.subTest(url=bad):
                self.rewrite_tracker(source=bad)
                self.assertIsNone(self.run_export()["applications"][0]["source"])

    def test_document_paths_stay_inside_cv_and_cover_letters(self):
        for bad in ("../../secrets.tex", "/etc/passwd.tex", "C:/Windows/win.tex", "documents/cv/master.tex",
                    "cv/../documents/cv/master.tex", "job_search_tracker.tex"):
            with self.subTest(path=bad):
                self.rewrite_tracker(cv_file=bad)
                self.assertIsNone(self.run_export()["applications"][0]["cv"])

    def test_research_source_urls_are_filtered(self):
        p = self.root / "company_research" / "northwind_analytics.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        d["sources"]["website"]["url"] = "javascript:alert(1) ; https://good.example.com/x ; file:///etc/passwd"
        d["benefits"]["items"]["pto"]["url"] = "javascript:alert(1)"
        p.write_text(json.dumps(d), encoding="utf-8")
        nw = next(c for c in self.run_export()["research"] if c["company"] == "Northwind Analytics")
        self.assertEqual(nw["sources"][0]["urls"], ["https://good.example.com/x"])
        self.assertIsNone(nw["benefits"]["items"]["pto"]["url"])

    # ---- where output may go

    def test_refuses_tracked_paths_inside_the_workspace(self):
        for rel in ("job_search_tracker.csv", "jobsleuth/fixtures/leak.json", "cv/snap.json"):
            with self.subTest(out=rel):
                proc = demo.export(self.root, self.root / rel)
                self.assertEqual(proc.returncode, 2)
                self.assertIn(b"refusing", proc.stderr)
        self.assertEqual(demo.export(self.root, self.root / "reports" / "s.json").returncode, 0)

    def test_bad_arguments_are_refused(self):
        for extra in (("--floor", "300"), ("--today", "20-11-2026")):
            with self.subTest(args=extra):
                self.assertEqual(demo.export(self.root, self.tmp / "x.json", *extra).returncode, 2)
                self.assertFalse((self.tmp / "x.json").exists())

    def test_utf8_stdout_on_a_legacy_code_page(self):
        self.rewrite_tracker(company="Яндекс 腾讯 Żabka")
        env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
        proc = subprocess.run([sys.executable, str(demo.EXPORTER), "--root", str(self.root), "--out", "-",
                               "--today", demo.DEMO_TODAY], env=env, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        snap = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(snap["applications"][0]["company"], "Яндекс 腾讯 Żabka")

    def test_empty_workspace_exports_a_valid_snapshot(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        (empty / "pay_targets.json").write_text(json.dumps(demo.DEMO_PAY_TARGETS), encoding="utf-8")
        snap = self.run_export(root=empty)
        self.assertEqual((snap["jobs"], snap["applications"], snap["ranking"]["scraped"]), ([], [], False))
        self.assertEqual(export_snapshot.validate(snap, SCHEMA), [])


class SchemaValidator(unittest.TestCase):
    """The stdlib validator must actually reject drift, or the schema check is decorative."""

    def setUp(self):
        with TemporaryDirectory() as tmp:
            proc = demo.export(demo.build_demo_repo(Path(tmp) / "ws"), Path(tmp) / "s.json")
            self.assertEqual(proc.returncode, 0)
            self.snap = json.loads((Path(tmp) / "s.json").read_text(encoding="utf-8"))

    def errors_after(self, mutate):
        snap = json.loads(json.dumps(self.snap))
        mutate(snap)
        return export_snapshot.validate(snap, SCHEMA)

    def test_rejects_unknown_key(self):
        self.assertTrue(self.errors_after(lambda s: s["jobs"][0].update(detailsHtml="<b>x</b>")))

    def test_rejects_wrong_type(self):
        self.assertTrue(self.errors_after(lambda s: s["jobs"][0].update(score="79")))

    def test_rejects_non_http_url(self):
        self.assertTrue(self.errors_after(lambda s: s["jobs"][0].update(url="javascript:alert(1)")))

    def test_rejects_document_outside_allowed_folders(self):
        self.assertTrue(self.errors_after(
            lambda s: s["applications"][0].update(cv={"path": "documents/cv/x.pdf", "compiled": True})))

    def test_rejects_missing_required(self):
        self.assertTrue(self.errors_after(lambda s: s.pop("targets")))


if __name__ == "__main__":
    unittest.main()
