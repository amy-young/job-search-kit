#!/usr/bin/env python3
"""Convert cover.cls cover letters (.tex) to editable Word (.docx) files that match the PDF layout.

Usage:  python tools/cover_to_docx.py <out_dir> cover_letters/cover_<role>.tex [...]

- The date is today's date as plain text (the .tex uses \\today); edit it in Word before sending.
- A letter that carries the \\enlargethispage page-fit line gets a smaller bottom margin, as in its PDF.
- Bullet labels stay unbolded, matching the PDF (Raleway-Medium has no bold face there).
- Check the result: open in Word (or render to PDF), confirm 1 page, and compare its words with
  the letter's PDF. Word output is a separate copy; edits made in Word don't flow back to the .tex.
- Needs python-docx (pip install python-docx). Fonts: Raleway Medium and Lato Light must be
  installed for Word to show the same look.
"""
import re, sys, pathlib
from datetime import date
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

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

def convert(tex, out_dir):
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

    # Header: name + contact line
    para(doc, "Amy Young", WD_ALIGN_PARAGRAPH.CENTER, after=2, size=32, name=NAME)
    p = para(doc, align=WD_ALIGN_PARAGRAPH.CENTER, after=20)
    for i, (url, txt) in enumerate(re.findall(r"\\href\{([^}]*)\}\{([^}]*)\}", body[:body.index("\\currentdate")])):
        if i: font(p.add_run(" | "), BODY, 11, "6A6A6A")
        link(p, url, txt)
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
    out = pathlib.Path(out_dir) / (tex.stem + ".docx")
    doc.save(out); print(out)

for t in sys.argv[2:]:
    convert(pathlib.Path(t), sys.argv[1])
