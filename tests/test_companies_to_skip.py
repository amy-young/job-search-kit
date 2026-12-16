"""A company the owner rules out stays out of both searching and ranking."""
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILLS = REPO / ".claude" / "skills"


class CompaniesToSkip(unittest.TestCase):
    def test_the_list_has_one_section_of_its_own(self):
        text = (SKILLS / "job-scraper" / "search-queries.md").read_text(encoding="utf-8")
        self.assertEqual(text.splitlines().count("## Companies to skip"), 1)

    def test_rank_reads_the_list_and_passes_it_to_the_scoring_agents(self):
        text = (REPO / ".claude" / "commands" / "rank.md").read_text(encoding="utf-8")
        line = next(line for line in text.splitlines() if line.startswith("- the **Companies to skip** section"))
        self.assertIn("job-scraper/search-queries.md", line)
        self.assertIn("every scoring agent's prompt", line)

    def test_the_evaluation_treats_a_listed_company_as_a_deal_breaker(self):
        text = (SKILLS / "job-application-assistant" / "04-job-evaluation.md").read_text(encoding="utf-8")
        line = next(line for line in text.splitlines() if "**Companies to skip** list" in line)
        self.assertIn("FAIL (deal-breaker)", line)

    def test_role_and_pay_rules_are_followed_the_same_way(self):
        queries = (SKILLS / "job-scraper" / "search-queries.md").read_text(encoding="utf-8")
        self.assertEqual(queries.splitlines().count("## Roles and pay to avoid"), 1)
        rank = (REPO / ".claude" / "commands" / "rank.md").read_text(encoding="utf-8")
        line = next(line for line in rank.splitlines() if line.startswith("- the **Roles and pay to avoid** section"))
        self.assertIn("every scoring agent's prompt", line)
        self.assertIn("when the posting doesn't say, the rule doesn't apply", line)
        evaluation = (SKILLS / "job-application-assistant" / "04-job-evaluation.md").read_text(encoding="utf-8")
        self.assertIn("**Roles and pay to avoid**", evaluation)


if __name__ == "__main__":
    unittest.main()
