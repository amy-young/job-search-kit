"""tools/cover_to_docx.py: what it refuses, how it compares, and one round trip.

The guards and the comparison need nothing installed. The round trip needs
python-docx (not installed in CI), so it is skipped there.
"""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import cover_to_docx as c2d  # noqa: E402

LETTER = r"""\documentclass{cover}
\begin{document}
\name{Pat Example}
\contact{\href{mailto:pat@example.com}{pat@example.com} | \href{https://example.com}{example.com}}
\currentdate{\today}
\lettercontent{Dear Hiring Manager,}
\lettercontent{I am applying for the Analyst role at Example Co.}
\begin{itemize}
\item \textbf{Research:} I ran a survey of 40 teams and reported the results.
\item \textbf{Tools:} SQL, R and Tableau.
\end{itemize}
\closing{Kind regards,}
\signature{Pat Example}
\end{document}
"""


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = c2d.main(argv)
    return code, out.getvalue() + err.getvalue()


class Folder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "cover_letters").mkdir()
        (self.root / "cv").mkdir()
        self.tex = self.root / "cover_letters" / "cover_example_analyst.tex"
        self.tex.write_text(LETTER, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()


class Refusals(Folder):
    def test_only_cover_letters_folder(self):
        other = self.root / "cv" / "cover_x.tex"
        other.write_text(LETTER, encoding="utf-8")
        code, msg = run(["--root", str(self.root), str(other)])
        self.assertEqual(code, 1)
        self.assertIn("not directly inside cover_letters/", msg)

    def test_no_subfolder(self):
        sub = self.root / "cover_letters" / "old"
        sub.mkdir()
        (sub / "cover_x.tex").write_text(LETTER, encoding="utf-8")
        code, msg = run(["--root", str(self.root), str(sub / "cover_x.tex")])
        self.assertEqual(code, 1)
        self.assertIn("not directly inside", msg)

    def test_only_tex(self):
        md = self.root / "cover_letters" / "notes.md"
        md.write_text("x", encoding="utf-8")
        code, msg = run(["--root", str(self.root), str(md)])
        self.assertEqual(code, 1)
        self.assertIn("not a .tex file", msg)

    def test_missing_tex(self):
        code, msg = run(["--root", str(self.root), str(self.root / "cover_letters" / "nope.tex")])
        self.assertEqual(code, 1)
        self.assertIn("does not exist", msg)

    def test_needs_the_pdf_first(self):
        code, msg = run(["--root", str(self.root), str(self.tex)])
        self.assertEqual(code, 1)
        self.assertIn("build it first", msg)
        self.assertFalse(self.tex.with_suffix(".docx").exists())

    def test_link_refused(self):
        link = self.root / "cover_letters" / "cover_link.tex"
        try:
            link.symlink_to(self.tex)
        except (OSError, NotImplementedError):
            self.skipTest("this system can't make symlinks")
        code, msg = run(["--root", str(self.root), str(link)])
        self.assertEqual(code, 1)
        self.assertIn("is a link", msg)

    def test_skips_without_python_docx(self):
        self.tex.with_suffix(".pdf").write_bytes(b"%PDF-1.5")
        with mock.patch.object(c2d, "Document", None):
            code, msg = run(["--root", str(self.root), str(self.tex)])
        self.assertEqual(code, 2)
        self.assertIn("python-docx", msg)


class Compare(unittest.TestCase):
    def test_fold_ignores_date_bullets_spaces_and_line_end_hyphens(self):
        word = "December 13, 2026\nI ran a follow-up survey of 40 teams.\n• Tools: SQL"
        pdf = "November 24, 2026 I ran a fol-\nlow-up sur- vey of 40 teams. � Tools:  SQL"
        self.assertEqual(c2d.fold(word), c2d.fold(pdf))

    def test_fold_keeps_a_changed_number(self):
        self.assertNotEqual(c2d.fold("a survey of 40 teams"), c2d.fold("a survey of 4 teams"))

    def test_compare_names_where_they_part(self):
        with mock.patch.object(c2d, "docx_text", return_value="I led research for clients"), \
             mock.patch.object(c2d, "pdf_text", return_value="I led research for boards"):
            note = c2d.compare(Path("a.docx"), Path("a.pdf"))
        self.assertIn("clients", note)
        self.assertIn("boards", note)

    def test_compare_none_when_equal(self):
        with mock.patch.object(c2d, "docx_text", return_value="Same words."), \
             mock.patch.object(c2d, "pdf_text", return_value="Same  words."):
            self.assertIsNone(c2d.compare(Path("a.docx"), Path("a.pdf")))


@unittest.skipIf(c2d.Document is None, "python-docx is not installed")
class Header(unittest.TestCase):
    """The Word copy's name and contact line come from the letter, never from the tool."""

    def test_name_and_contact_commands(self):
        name, contacts = c2d.header(LETTER[LETTER.index("\\begin{document}"):])
        self.assertEqual(name, "Pat Example")
        self.assertIn("pat@example.com", contacts)

    def test_template_namesection(self):
        body = r"\begin{document}\namesection{}{\Huge{Sam Sample}}{ \href{mailto:s@example.com}{s@example.com} | +1 555 0100 }\currentdate{\today}"
        name, contacts = c2d.header(body)
        self.assertEqual(name, "Sam Sample")
        self.assertIn("+1 555 0100", contacts)

    def test_signature_fallback(self):
        name, contacts = c2d.header(r"\begin{document}\currentdate{\today}\signature{Lee Doe}")
        self.assertEqual((name, contacts), ("Lee Doe", ""))


class RoundTrip(Folder):
    def setUp(self):
        super().setUp()
        self.tex.with_suffix(".pdf").write_bytes(b"%PDF-1.5")

    def test_writes_next_to_the_tex_and_matches(self):
        def pdf_like_the_docx(_):
            return c2d.docx_text(self.tex.with_suffix(".docx"))
        with mock.patch.object(c2d, "pdf_text", side_effect=pdf_like_the_docx):
            code, msg = run(["--root", str(self.root), str(self.tex)])
        self.assertEqual(code, 0, msg)
        out = self.tex.with_suffix(".docx")
        self.assertTrue(out.is_file())
        self.assertEqual(sorted(p.name for p in (self.root / "cover_letters").iterdir()),
                         ["cover_example_analyst.docx", "cover_example_analyst.pdf", "cover_example_analyst.tex"])
        text = c2d.docx_text(out)
        self.assertIn("I ran a survey of 40 teams and reported the results.", text)
        self.assertIn("Kind regards,", text)

    def test_mismatch_fails(self):
        with mock.patch.object(c2d, "pdf_text", return_value="Dear Hiring Manager, something else entirely"):
            code, msg = run(["--root", str(self.root), str(self.tex)])
        self.assertEqual(code, 1)
        self.assertIn("mismatch", msg)

    def test_open_in_word_is_a_plain_message(self):
        with mock.patch.object(c2d, "convert", side_effect=PermissionError):
            code, msg = run(["--root", str(self.root), str(self.tex)])
        self.assertEqual(code, 1)
        self.assertIn("open in Word", msg)


if __name__ == "__main__":
    unittest.main()
