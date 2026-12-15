#!/usr/bin/env python3
"""Make an editable Word (.docx) copy of a cover.cls cover letter that matches its PDF layout.

Usage:  python3 tools/cover_to_docx.py cover_letters/cover_<company>_<role>.tex

- Takes one .tex directly inside cover_letters/ and writes cover_<company>_<role>.docx next to it.
  Refuses links, other folders and other file types, so /apply (and JobSleuth's Apply run) can run
  it without a prompt: it writes nothing but that one .docx.
- Then checks the copy: its words must match the letter's PDF (build that first with
  tools/build_pdf.py). The date line and bullet characters are ignored, and so are spaces and
  hyphens, because PDF text extraction splits words at line ends. Exit 0 = written and matching,
  1 = refused, failed or mismatched, 2 = skipped (python-docx is not installed).
- The date is today's date as plain text (the .tex uses \\today); edit it in Word before sending.
- A letter that carries the \\enlargethispage page-fit line gets a smaller bottom margin, as in its PDF.
- Bullet labels stay unbolded, matching the PDF (Raleway-Medium has no bold face there).
- The page count can't be checked without Word: open the copy once and confirm it is 1 page.
  Word output is a separate copy; edits made in Word don't flow back to the .tex.
- Needs python-docx (pip install python-docx). Fonts: Raleway Medium and Lato Light must be
  installed for Word to show the same look.
"""
import argparse, re, sys, pathlib, unicodedata
from datetime import date

try:
    from docx import Document
    from docx.shared import Pt, Cm, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
except ImportError:  # reported by main() as a skip, so importing this file for tests still works
    Document = None

REPO = pathlib.Path(__file__).resolve().parent.parent
FOLDER = "cover_letters"

BODY, NAME = "Raleway Medium", "Lato Light"
DATE = f"{date.today():%B} {date.today().day}, {date.today().year}"

def brace(s, i):
    """Return (content, end) for the {...} group starting at s[i] == '{'."""
    depth = 0
    for j in range(i, len(s)):
        if s[j] == "{": depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0: return s[i + 1:j], j + 1
    raise ValueError("unbalanced")

def clean(t):
    t = t.replace("\\%", "%").replace("\\$", "$").replace("\\&", "&").replace("~", "\u00a0")
    t = t.replace("---", "\u2014").replace("--", "\u2013")
    t = re.sub(r"``|''", '"', t)
    return re.sub(r"\s+", " ", t).strip()

def latex_text(t):
    """Plain text of a short LaTeX fragment: \\cmd{x} -> x, bare \\cmd dropped, braces removed."""
    t = re.sub(r"\\[a-zA-Z]+\*?\s*", "", t)
    return clean(t.replace("{", "").replace("}", ""))

def group(body, cmd):
    """Content of the first {...} after \\cmd, or None if the letter doesn't use it."""
    i = body.find("\\" + cmd + "{")
    return brace(body, i + len(cmd) + 1)[0] if i >= 0 else None

def header(body):
    """(name, raw contact line) from \\namesection{first}{last}{contacts} (cover.cls's
    template) or from \\name{...} and \\contact{...}; the name falls back to \\signature."""
    i = body.find("\\namesection{")
    if i >= 0:
        first, j = brace(body, i + len("\\namesection"))
        last, j = brace(body, j)
        return latex_text(first + " " + last), brace(body, j)[0]
    name = group(body, "name") or group(body, "signature") or ""
    return latex_text(name), group(body, "contact") or ""

def font(run, name=BODY, size=11, color=None, bold=None):
    run.font.name = name; run.font.size = Pt(size)
    run._element.rPr.rFonts.set(qn("w:hAnsi"), name); run._element.rPr.rFonts.set(qn("w:cs"), name)
    if color: run.font.color.rgb = RGBColor.from_string(color)
    if bold is not None: run.font.bold = bold

def para(doc, text="", align=None, after=13, size=11, name=BODY, color="2B2B2B"):
    p = doc.add_paragraph(); pf = p.paragraph_format
    pf.space_before = Pt(0); pf.space_after = Pt(after); pf.line_spacing = Pt(13 if size == 11 else size * 1.2)
    if align: p.alignment = align
    if text: font(p.add_run(text), name, size, color)
    return p

def link(p, url, text, color="6A6A6A"):
    rid = p.part.relate_to(url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True)
    h = OxmlElement("w:hyperlink"); h.set(qn("r:id"), rid)
    r = p.add_run(text); font(r, BODY, 11, color)
    h.append(r._element); p._p.append(h)

def bullet(doc, label, rest):
    p = doc.add_paragraph(style="List Bullet"); pf = p.paragraph_format
    pf.space_before = Pt(0); pf.space_after = Pt(6); pf.line_spacing = Pt(13)
    p.paragraph_format.element.get_or_add_pPr().append(OxmlElement("w:contextualSpacing")); p._p.pPr[-1].set(qn("w:val"), "0")
    pf.left_indent = Cm(1.0); pf.first_line_indent = Cm(-0.5)
    font(p.add_run(label), BODY, 11, "2B2B2B", bold=False)  # PDF shows labels unbolded (Raleway-Medium has no bold face)
    font(p.add_run(rest), BODY, 11, "2B2B2B")

def convert(tex, out):
    s = tex.read_text(encoding="utf-8")
    body = s[s.index("\\begin{document}"):]
    enlarge = "\\enlargethispage" in body
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.59), Cm(27.94)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"): setattr(sec, side, Cm(2.3))
    if enlarge: sec.bottom_margin = Cm(1.4)  # mirrors the .tex page-fit line
    st = doc.styles["Normal"]; st.font.name = BODY; st.font.size = Pt(11)
    st.element.rPr.rFonts.set(qn("w:hAnsi"), BODY)

    # Header: name + contact line, both read from the letter itself
    name, contacts = header(body)
    para(doc, name, WD_ALIGN_PARAGRAPH.CENTER, after=2, size=32, name=NAME)
    p = para(doc, align=WD_ALIGN_PARAGRAPH.CENTER, after=20)
    for i, item in enumerate(x for x in contacts.split("|") if latex_text(x)):
        if i: font(p.add_run(" | "), BODY, 11, "6A6A6A")
        m = re.search(r"\\href\{([^}]*)\}\{(.*)\}", item)
        if m: link(p, m.group(1), latex_text(m.group(2)))
        else: font(p.add_run(latex_text(item)), BODY, 11, "6A6A6A")
    para(doc, DATE, WD_ALIGN_PARAGRAPH.RIGHT, after=0)

    i = body.index("\\currentdate")
    while True:
        m = re.compile(r"\\(lettercontent|begin\{itemize\}|closing|signature)").search(body, i)
        if not m: break
        kind = m.group(1)
        if kind == "begin{itemize}":
            end = body.index("\\end{itemize}", m.end())
            for item in re.split(r"\\item\s+", body[m.end():end])[1:]:
                lab, j = brace(item, item.index("\\textbf") + 7)
                bullet(doc, clean(lab) + " ", clean(item[j:]))
            doc.paragraphs[-1].paragraph_format.space_after = Pt(13)
            i = end
        else:
            txt, i = brace(body, m.end())
            after = {"lettercontent": 13, "closing": 26, "signature": 0}[kind]
            para(doc, clean(txt), after=after)
    doc.save(out)


class Refused(Exception):
    pass


def resolve_source(arg, root):
    """The .tex to convert; refuses anything but one existing file directly in cover_letters/."""
    raw = pathlib.Path(arg)
    path = raw if raw.is_absolute() else pathlib.Path.cwd() / raw
    if path.is_symlink():
        raise Refused(f"{arg} is a link; convert the file itself")
    path = path.resolve()
    if path.suffix != ".tex":
        raise Refused(f"{arg} is not a .tex file")
    if path.parent != (root / FOLDER).resolve():
        raise Refused(f"{arg} is not directly inside {FOLDER}/")
    if not path.is_file():
        raise Refused(f"{arg} does not exist")
    out = path.with_suffix(".docx")
    if out.is_symlink():
        raise Refused(f"{out.name} is a link; remove it first")
    return path, out


BULLETS = "\u2022\u2023\u25cf\u25e6\u2219\u2027\u00b7\ufffd"
DATE_RE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December)"
                     r"\s+\d{1,2},\s+\d{4}")


def fold(text):
    """Letters, digits and punctuation only: no date, bullets, spaces or hyphens."""
    text = unicodedata.normalize("NFKC", text)
    text = DATE_RE.sub("", text)
    text = text.translate({ord(c): None for c in BULLETS})
    text = re.sub(r"[\u2010\u2011\u00ad-]", "", text)
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", "", text)


def docx_text(path):
    return "\n".join(p.text for p in Document(str(path)).paragraphs)


def pdf_text(path):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    from verify_pdf import extract_text_layer
    return extract_text_layer(path)[0]


def compare(docx_path, pdf_path):
    """None when the words match, else a short note showing where they part."""
    a, b = fold(docx_text(docx_path)), fold(pdf_text(pdf_path))
    if a == b:
        return None
    i = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), min(len(a), len(b)))
    return f"Word copy has ...{a[max(0, i - 30):i + 30]}... where the PDF has ...{b[max(0, i - 30):i + 30]}..."


def main(argv=None):
    parser = argparse.ArgumentParser(description="Write cover_letters/<name>.docx from cover_letters/<name>.tex "
                                                 "and check its words against the letter's PDF.")
    parser.add_argument("tex", help="cover_letters/cover_<company>_<role>.tex")
    parser.add_argument("--root", type=pathlib.Path, default=REPO, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        tex, out = resolve_source(args.tex, args.root.resolve())
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    pdf = tex.with_suffix(".pdf")
    if not pdf.is_file():
        print(f"refused: {pdf.name} not found; build it first with tools/build_pdf.py", file=sys.stderr)
        return 1
    if Document is None:
        print("skipped: python-docx is not installed (pip install python-docx)", file=sys.stderr)
        return 2
    try:
        convert(tex, out)
    except PermissionError:
        print(f"failed: {out.name} is open in Word or locked; close it and run again", file=sys.stderr)
        return 1
    except (ValueError, OSError) as e:
        print(f"failed: could not convert {tex.name} ({e})", file=sys.stderr)
        return 1
    diff = compare(out, pdf)
    if diff:
        print(f"mismatch: {out.name} does not match {pdf.name}. {diff}", file=sys.stderr)
        return 1
    print(f"ok: {out.relative_to(args.root.resolve()).as_posix()} written; its words match {pdf.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
