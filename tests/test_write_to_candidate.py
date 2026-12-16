"""The person job hunting reads /rank's notes, so they are written to that person.

The wording also matters to tools/build_dashboard.py, which reads pay from these
notes and must skip the reader's own thresholds ("below your $200K").
"""
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import build_dashboard as bd  # noqa: E402

RANK = REPO / ".claude" / "commands" / "rank.md"
SCORER = REPO / ".claude" / "agents" / "posting-scorer.md"


class WriteToTheCandidate(unittest.TestCase):
    def test_both_instructions_say_you_and_never_the_third_person(self):
        for path in (RANK, SCORER):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertIn('"you" and "your"', text)
                self.assertRegex(text, r'never (by|their) name, (as )?"the candidate", or (as )?he, she or they')

    def test_the_orchestrator_passes_the_rule_to_every_agent(self):
        text = RANK.read_text(encoding="utf-8")
        rule = text[text.index("**Write to the candidate.**"):].split("\n\n")[0]
        self.assertIn("every scoring agent's prompt", rule)

    def test_your_own_threshold_is_never_read_as_the_job_s_pay(self):
        for who in ("your", "her", "the"):
            with self.subTest(who=who):
                self.assertIsNone(bd.parse_pay(f"The published pay is well below {who} $200K"))

    def test_the_job_s_pay_is_still_read_beside_your_threshold(self):
        pay = bd.parse_pay("Pay tops out at $150,000, below your $200K target")
        self.assertEqual((pay["lo"], pay["hi"]), (150, 150))


if __name__ == "__main__":
    unittest.main()
