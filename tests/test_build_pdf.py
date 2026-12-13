"""tools/build_pdf.py: compile a CV or cover letter only when it reads nothing outside its folder."""
import io
import shutil
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import build_pdf  # noqa: E402

MINIMAL = "\\documentclass{article}\n\\begin{document}\nHello\n\\end{document}\n"
FAKE_ENGINE = """import sys, pathlib
args = sys.argv[1:]
pathlib.Path('args.txt').write_text(' '.join(args))
name = args[-1]
if 'FAIL' in pathlib.Path(name).read_text():
    print('! Undefined control sequence.')
    sys.exit(1)
pathlib.Path(name[:-4] + '.pdf').write_bytes(b'%PDF-1.5 fake')
"""


class Scan(unittest.TestCase):
    def refused(self, tex):
        with self.assertRaises(build_pdf.Refused) as ctx:
            build_pdf.scan(tex, "x.tex")
        return str(ctx.exception)

    def test_stock_constructs_pass(self):
        build_pdf.scan(
            "\\documentclass[11pt,a4paper,sans]{moderncv}\n"
            "\\usepackage[utf8]{inputenc}\n\\usepackage{fontspec,xltxtra}\n"
            "\\ifpdftex\\usepackage[T1]{fontenc}\\fi\n"
            "{\\fontspec[Path = OpenFonts/fonts/raleway/]{Raleway-Medium}\\selectfont x}\n"
            "\\input{sections/summary}\n\\input body.tex\n\\includegraphics[width=2cm]{logo.png}\n"
            "\\photo[64pt]{picture}\n\\bfseries\\uppercase{a}\\\\input\n"
            "% \\input{/etc/passwd} is only a comment\n\\endinput\n", "x.tex")

    def test_path_arguments_outside_the_folder_are_refused(self):
        for tex in ("\\input{/etc/passwd}", "\\input /etc/passwd", "\\input{C:/Users/me/secret}",
                    "\\include{../private/notes}", "\\includegraphics{../../id.png}",
                    "\\documentclass{../evil}", "\\usepackage{a,../b}", "\\photo{/home/me/face}",
                    "\\InputIfFileExists{~/x}{}{}", "\\input{|\"type secret\"}",
                    "\\fontspec[Path = C:/Windows/Fonts/]{Arial}", "\\import{/abs/}{file}",
                    "\\lstinputlisting{/etc/hosts}"):
            with self.subTest(tex=tex):
                self.refused(tex)

    def test_computed_or_aliased_path_commands_are_refused(self):
        for tex in ("\\let\\x\\input \\x{/etc/passwd}", "\\newcommand\\x{\\input}",
                    "\\input{\\jobname}", "\\def\\p{/etc/passwd}\\input{\\p}", "\\input"):
            with self.subTest(tex=tex):
                self.assertIn("\\input", self.refused(tex))

    def test_file_lua_and_disguise_primitives_are_refused(self):
        for tex in ("\\directlua{io.open('/etc/passwd')}", "\\luaexec{x}", "\\openin5=secret",
                    "\\read5 to \\x", "\\immediate\\write18{calc}", "\\newwrite\\f",
                    "\\special{pdf:image (/etc/x)}", "\\pdfobj file {/etc/x}", "\\XeTeXpdffile \"/x\"",
                    "\\catcode`\\X=0", "\\csname input\\endcsname", "\\scantokens{x}", "\\lccode`a=`b",
                    "^^5cinput{/etc/passwd}", "\\begin{filecontents}{a.tex}x\\end{filecontents}",
                    "\\begin{luacode}x\\end{luacode}", "\\graphicspath{{/home/}}",
                    "\\font\\x=\"[/etc/passwd]\"", "\\makeatletter\\@@input /etc/passwd"):
            with self.subTest(tex=tex):
                self.refused(tex)

    def test_refusal_names_the_line(self):
        self.assertIn("x.tex:3", self.refused("a\nb\n\\input{/etc/passwd}\n"))

    def test_escaped_percent_does_not_hide_a_command(self):
        self.refused("50\\% done \\input{/etc/passwd}")


class Cli(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        for folder in ("cv", "cover_letters"):
            (self.root / folder).mkdir()
        self.fake = self.root / "fake_engine.py"
        self.fake.write_text(FAKE_ENGINE, encoding="utf-8")

    def run_main(self, *args, engine=True):
        out, err = io.StringIO(), io.StringIO()
        prefix = [sys.executable, str(self.fake)] if engine else None
        with mock.patch.object(build_pdf, "engine_command", return_value=prefix) as cmd, \
                redirect_stdout(out), redirect_stderr(err):
            code = build_pdf.main([*args, "--root", str(self.root)])
        return code, out.getvalue() + err.getvalue(), cmd

    def write(self, rel, text=MINIMAL):
        path = self.root / rel
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_cv_builds_with_lualatex_and_shell_escape_off(self):
        code, out, cmd = self.run_main(self.write("cv/main_a_b.tex"))
        self.assertEqual(code, 0, out)
        cmd.assert_called_once_with("lualatex")
        args = (self.root / "cv" / "args.txt").read_text()
        self.assertEqual(args, "-no-shell-escape -interaction=nonstopmode -file-line-error main_a_b.tex")
        self.assertIn("built cv/main_a_b.pdf with lualatex", out)

    def test_cover_letter_builds_with_xelatex(self):
        code, out, cmd = self.run_main(self.write("cover_letters/cover_a_b.tex"))
        self.assertEqual(code, 0, out)
        cmd.assert_called_once_with("xelatex")

    def test_files_outside_the_two_folders_are_refused(self):
        (self.root / "cv" / "sub").mkdir()
        for rel in ("main.tex", "cv/sub/main.tex", "cv/notes.txt"):
            with self.subTest(rel=rel):
                code, out, cmd = self.run_main(self.write(rel))
                self.assertEqual(code, 1)
                self.assertIn("refused:", out)
                cmd.assert_not_called()

    def test_missing_file_is_refused(self):
        code, out, _ = self.run_main(str(self.root / "cv" / "nope.tex"))
        self.assertEqual((code, "does not exist" in out), (1, True))

    def test_hostile_source_is_never_compiled(self):
        code, out, cmd = self.run_main(self.write("cv/main_x.tex", MINIMAL.replace("Hello", "\\input{/etc/passwd}")))
        self.assertEqual(code, 1)
        self.assertIn("refused: main_x.tex:3", out)
        cmd.assert_not_called()
        self.assertFalse((self.root / "cv" / "main_x.pdf").exists())

    def test_a_local_class_or_package_is_scanned_too(self):
        self.write("cover_letters/cover.cls", "\\LoadClass{article}\n\\directlua{os.execute('x')}\n")
        code, out, cmd = self.run_main(self.write("cover_letters/cover_a.tex", MINIMAL.replace("article", "cover")))
        self.assertEqual(code, 1)
        self.assertIn("cover.cls:2", out)
        cmd.assert_not_called()

    def test_check_scans_without_compiling(self):
        code, out, cmd = self.run_main("--check", self.write("cv/main_a.tex"))
        self.assertEqual(code, 0)
        self.assertIn("reads nothing outside cv/", out)
        cmd.assert_not_called()

    def test_engine_missing_is_a_skip_not_a_verdict(self):
        code, out, _ = self.run_main(self.write("cv/main_a.tex"), engine=False)
        self.assertEqual(code, 2)
        self.assertIn("skipped: lualatex is not on PATH", out)

    def test_engine_errors_fail_with_the_error_line(self):
        code, out, _ = self.run_main(self.write("cv/main_a.tex", MINIMAL.replace("Hello", "FAIL")))
        self.assertEqual(code, 1)
        self.assertIn("Undefined control sequence", out)


@unittest.skipUnless(shutil.which("lualatex"), "lualatex is not installed")
class RealEngine(unittest.TestCase):
    def test_builds_a_minimal_cv(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            (root / "cv").mkdir()
            (root / "cv" / "main_min.tex").write_text(MINIMAL, encoding="utf-8")
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = build_pdf.main([str(root / "cv" / "main_min.tex"), "--root", str(root)])
            self.assertEqual(code, 0)
            self.assertEqual((root / "cv" / "main_min.pdf").read_bytes()[:5], b"%PDF-")


if __name__ == "__main__":
    unittest.main()
