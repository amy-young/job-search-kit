"""A kit change that a filled-in profile couldn't take is caught before it is merged."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "check_profile_merge.py"
EVALUATION = ".claude/skills/job-application-assistant/04-job-evaluation.md"
QUERIES = ".claude/skills/job-scraper/search-queries.md"


class CheckProfileMerge(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.git("init", "-q", "-b", "main")
        # The shipped files themselves, so the made-up profiles are tried on what people really have.
        for name in (EVALUATION, QUERIES, "CLAUDE.md"):
            self.write(name, (REPO / name).read_text(encoding="utf-8"))
        self.commit()
        self.git("branch", "base")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
                       cwd=self.folder.name, check=True, capture_output=True)

    def write(self, name, text):
        path = Path(self.folder.name, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def change(self, name, old, new):
        text = Path(self.folder.name, name).read_text(encoding="utf-8")
        self.assertIn(old, text)
        self.write(name, text.replace(old, new, 1))
        self.commit()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "change")

    def check(self, base="base"):
        done = subprocess.run([sys.executable, str(TOOL), "--base", base], cwd=self.folder.name,
                              capture_output=True, env={**os.environ, "PYTHONUTF8": "1"})
        return done.returncode, done.stdout.decode("utf-8")

    def test_a_change_away_from_the_profile_passes(self):
        self.change(EVALUATION, "\n", "\n\nA new note near the top.\n")
        self.assertEqual(self.check()[0], 0)

    def test_a_change_among_the_location_rules_fails_and_names_the_file(self):
        self.change(EVALUATION, "- Requires relocation: FAIL (deal-breaker)\n", "- Requires relocation: FAIL (deal-breaker)\n- New rule: FLAG\n")
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn(EVALUATION, out)

    def test_a_section_added_right_after_a_list_people_add_to_fails(self):
        self.change(QUERIES, "## Roles and pay to avoid\n", "## Another list\n\nText.\n\n## Roles and pay to avoid\n")
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn(QUERIES, out)

    def test_a_base_that_does_not_exist_is_an_error_not_a_pass(self):
        self.assertEqual(self.check("nowhere")[0], 2)


if __name__ == "__main__":
    unittest.main()
