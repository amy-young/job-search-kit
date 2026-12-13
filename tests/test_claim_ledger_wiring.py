"""Where the one-claim-one-source rule (03-writing-style.md rule 7) is wired.

A draft can get every number and name right and still be wrong: a sentence that
joins a client from one profile line to work from another passes a fact-by-fact
check. These tests pin the claim ledger at each step that drafts, reviews or
presents a letter, so removing it anywhere fails loudly.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APPLY = (ROOT / ".claude/commands/apply.md").read_text(encoding="utf-8")
STYLE = (ROOT / ".claude/skills/job-application-assistant/03-writing-style.md").read_text(encoding="utf-8")
SKILL = (ROOT / ".claude/skills/job-application-assistant/SKILL.md").read_text(encoding="utf-8")
REVIEWER = (ROOT / ".claude/agents/application-reviewer.md").read_text(encoding="utf-8")
CLAUDE = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")


def section(text, heading):
    """The text under a markdown heading, up to the next heading of the same or higher level."""
    m = re.search(rf"^(#+) {re.escape(heading)}\s*$", text, re.M)
    if not m:
        raise AssertionError(f"heading not found: {heading}")
    level = len(m.group(1))
    rest = text[m.end():]
    end = re.search(rf"^#{{1,{level}}} ", rest, re.M)
    return rest[: end.start()] if end else rest


class ClaimLedgerWiringTest(unittest.TestCase):
    def test_style_rule_names_the_failure_modes(self):
        rule = re.search(r"^7\. \*\*One claim, one source line\.\*\*.*?(?=^\S|\Z)", STYLE, re.M | re.S)
        self.assertIsNotNone(rule, "03-writing-style.md must carry rule 7")
        body = rule.group(0)
        for phrase in ("single line", "Move a detail between lines", "Widen a scope",
                       "Relabel an employer", "Add a conclusion", "sources disagree"):
            self.assertIn(phrase, body)
        self.assertIn("never sources", body, "tailored drafts must be ruled out as sources")

    def test_apply_step2_builds_the_ledger_before_writing(self):
        step2 = section(APPLY, "Step 2: DRAFTER - Draft CV + Cover Letter")
        ledger = section(step2, "Claim ledger (both documents)")
        self.assertIn("rule 7", ledger)
        self.assertIn("ask the user", ledger)
        self.assertLess(step2.index("### Claim ledger"), step2.index("Write both files to disk"))

    def test_reviewer_gets_the_ledger_and_audits_whole_claims(self):
        self.assertIn("<CLAIM_LEDGER>", section(APPLY, "4. Drafts to Review"))
        audit = section(APPLY, "3. Factual Grounding Audit")
        self.assertIn("whole claims", audit)
        self.assertIn('"source"', audit)
        self.assertIn("whole claims", REVIEWER)

    def test_revision_keeps_the_ledger_in_step(self):
        self.assertIn("claim ledger", section(APPLY, "Step 4: DRAFTER - Revise Based on Feedback").lower())

    def test_user_sees_the_ledger(self):
        sources = section(APPLY, "Claim Sources")
        self.assertIn("source line", sources)
        self.assertIn("claim ledger", section(SKILL, "Step 3: Write Cover Letter"))
        self.assertIn("claim ledger", section(CLAUDE, "Factual accuracy"))


if __name__ == "__main__":
    unittest.main()
