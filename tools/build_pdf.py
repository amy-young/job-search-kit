#!/usr/bin/env python3
"""Compile one CV or cover letter with shell escape off and no reads outside its folder.

    python3 tools/build_pdf.py cv/main_<company>_<role>.tex
    python3 tools/build_pdf.py cover_letters/cover_<company>_<role>.tex

The engine follows the folder, as /apply Step 5a documents: lualatex for cv/,
xelatex for cover_letters/. It always runs with -no-shell-escape and
-interaction=nonstopmode, from inside the folder, on the bare file name.

Why a script and not the bare engine command: shell escape off stops \\write18,
but TeX can still read any file the account can read (MiKTeX's
AllowUnsafeInputFiles and TeX Live's openin_any both default to allowing it),
and lualatex's \\directlua has Lua's io library. A posting-derived sentence that
ends up in a .tex could pull a private file into the PDF. So before compiling,
this script reads the .tex, and every file TeX would load from the folder by
name (.cls, .sty, .def, .cfg, .clo, .fd, .lua), and refuses:

- any path argument (\\input, \\include, \\includegraphics, \\documentclass,
  \\usepackage, fontspec Path = ...) that is absolute, climbs with "..", names a
  drive, a home folder or a pipe, or is not a plain literal;
- any command that reads, writes or runs outside that discipline: \\openin,
  \\read, \\write, \\immediate, \\directlua and the other Lua entry points,
  \\special, \\font, \\graphicspath, \\pdf... and \\XeTeX...file primitives,
  filecontents and Lua environments;
- anything that could disguise those from this scan: \\catcode, \\lccode,
  \\uccode, \\csname, \\scantokens and ^^ character notation.

A refusal names the file, line and command, and nothing is compiled. The stock
templates use none of these. A custom template registered with /add-template
keeps its own declared compile command.

Exit codes: 0 built (PDF written and starts with %PDF), 1 refused or the build
failed, 2 skipped (engine not on PATH).
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ENGINES = {"cv": "lualatex", "cover_letters": "xelatex"}
FLAGS = ("-no-shell-escape", "-interaction=nonstopmode", "-file-line-error")
# Files TeX looks up by name in the working folder before its own tree.
LOADED_BY_NAME = (".cls", ".sty", ".def", ".cfg", ".clo", ".fd", ".lua")
TIMEOUT_S = 300

# Commands whose argument is a file path or name: allowed when that argument is
# a safe literal inside the folder.
PATH_COMMANDS = {
    "input", "include", "includeonly", "InputIfFileExists", "IfFileExists",
    "import", "subimport", "includegraphics", "includepdf", "lstinputlisting", "verbatiminput",
    "documentclass", "usepackage", "RequirePackage", "LoadClass", "LoadClassWithOptions",
    "RequirePackageWithOptions", "photo",
}
# Harmless names that would otherwise match RISKY_PARTS.
SAFE_NAMES = {"endinput"}
# Primitives refused by exact name: \font takes a file path in xetex and luatex.
RISKY_NAMES = {"font"}
# Two-argument commands: both arguments are path parts.
TWO_PATH_ARGS = {"import", "subimport"}
# Any other command whose name contains one of these is refused outright.
RISKY_PARTS = ("input", "include", "import", "open", "read", "write", "lua", "shell", "file",
               "catcode", "lccode", "uccode", "csname", "scantokens", "immediate", "special", "path")
RISKY_PREFIXES = ("pdf", "xetex")
RISKY_ENVIRONMENTS = ("filecontents", "lua", "verbatimwrite", "verbatimout", "write")

CONTROL = re.compile(r"\\([A-Za-z@]+)\*?")
PATH_OPTION = re.compile(r"\bPath\s*=\s*([^,\]}]*)", re.IGNORECASE)
ENVIRONMENT = re.compile(r"\\(?:begin|end)\s*\{([^}]*)\}")
SAFE_PART = re.compile(r"[A-Za-z0-9_.\-+/ ]+")


class Refused(Exception):
    pass


def strip_comments(text: str) -> str:
    """Drop TeX comments: a % not escaped by an odd run of backslashes, to end of line."""
    out = []
    for line in text.splitlines():
        cut = len(line)
        for m in re.finditer(r"%", line):
            backslashes = len(line[:m.start()]) - len(line[:m.start()].rstrip("\\"))
            if backslashes % 2 == 0:
                cut = m.start()
                break
        out.append(line[:cut])
    return "\n".join(out)


def unsafe_path(value: str) -> str | None:
    """Why a path argument is unsafe, or None when it stays inside the folder."""
    v = value.strip()
    if not v:
        return "an empty path"
    if not SAFE_PART.fullmatch(v):
        return "characters other than letters, digits, spaces and _ . - + /"
    if v.startswith("/") or re.match(r"[A-Za-z]:", v):
        return "an absolute path"
    if any(part == ".." for part in v.split("/")):
        return 'a ".." step out of the folder'
    return None


def read_arg(text: str, pos: int, name: str) -> tuple[list[str], int]:
    """The literal path argument(s) after a path command at `pos`, and where they end.

    Skips a star, optional [..] arguments (fontspec Path= in them is checked
    separately). The argument must be a braced literal, or for \\input a bare
    word; anything else (a macro, a group, nothing) is refused.
    """
    i = pos
    while True:
        while i < len(text) and text[i] in " \t\n":
            i += 1
        if i < len(text) and text[i] == "[":
            depth, j = 0, i
            while j < len(text):
                depth += {"[": 1, "]": -1}.get(text[j], 0)
                if depth == 0:
                    break
                j += 1
            i = j + 1
            continue
        break
    args = []
    for _ in range(2 if name in TWO_PATH_ARGS else 1):
        while i < len(text) and text[i] in " \t\n":
            i += 1
        if i < len(text) and text[i] == "{":
            end = text.find("}", i)
            if end < 0:
                raise Refused(f"\\{name} has an unclosed argument")
            arg = text[i + 1:end]
            if "{" in arg or "\\" in arg:
                raise Refused(f"\\{name} takes a computed argument, not a literal path")
            args.append(arg)
            i = end + 1
        elif name == "input" and i < len(text) and re.match(r"[A-Za-z0-9_.\-/]", text[i]):
            m = re.match(r"[^\s{}\\%]+", text[i:])
            args.append(m.group(0))
            i += m.end()
        else:
            raise Refused(f"\\{name} is not followed by a literal path")
    return args, i


def scan(text: str, label: str) -> None:
    """Raise Refused naming the first construct that could read or run outside the folder."""
    body = strip_comments(text)

    def where(pos: int) -> str:
        return f"{label}:{body.count(chr(10), 0, pos) + 1}"

    if "^^" in body:
        raise Refused(f"{where(body.index('^^'))}: ^^ character notation can disguise commands")
    for m in ENVIRONMENT.finditer(body):
        env = m.group(1).strip().lower()
        if any(part in env for part in RISKY_ENVIRONMENTS):
            raise Refused(f"{where(m.start())}: the {m.group(1).strip()} environment reads, writes or runs code")
    for m in PATH_OPTION.finditer(body):
        why = unsafe_path(m.group(1))
        if why:
            raise Refused(f"{where(m.start())}: Path = {m.group(1).strip()!r} is {why}")
    for m in CONTROL.finditer(body):
        name = m.group(1)
        # A backslash escaped by another is the \\ line break, not a command.
        before = body[:m.start()]
        if (len(before) - len(before.rstrip("\\"))) % 2:
            continue
        if name in PATH_COMMANDS:
            try:
                args, _ = read_arg(body, m.end(), name)
            except Refused as e:
                raise Refused(f"{where(m.start())}: {e}") from None
            for arg in args:
                for part in arg.split(","):
                    if name in TWO_PATH_ARGS and not part.strip():
                        continue
                    why = unsafe_path(part)
                    if why:
                        raise Refused(f"{where(m.start())}: \\{name}{{{arg}}} is {why}")
            continue
        low = name.lower()
        if name in SAFE_NAMES:
            continue
        if "@" in name and low.strip("@") in ("input", "include", "read", "write"):
            raise Refused(f"{where(m.start())}: \\{name} is a raw file primitive")
        if name in RISKY_NAMES or any(part in low for part in RISKY_PARTS) or low.startswith(RISKY_PREFIXES):
            raise Refused(f"{where(m.start())}: \\{name} can read, write or run outside the folder, "
                          f"or hide a command from this check")


def check_folder(tex: Path) -> None:
    """Scan the document and every file TeX would load by name from its folder."""
    scan(tex.read_text(encoding="utf-8", errors="replace"), tex.name)
    for f in sorted(tex.parent.iterdir()):
        if f.suffix.lower() in LOADED_BY_NAME and f.is_file():
            scan(f.read_text(encoding="utf-8", errors="replace"), f.name)


def resolve_source(arg: str, root: Path) -> tuple[Path, str]:
    """The .tex to build and its engine; refuses anything but one file directly in cv/ or cover_letters/."""
    raw = Path(arg)
    path = raw if raw.is_absolute() else (Path.cwd() / raw)
    if path.is_symlink():
        raise Refused(f"{arg} is a link; build the file itself")
    path = path.resolve()
    if path.suffix != ".tex":
        raise Refused(f"{arg} is not a .tex file")
    folder = path.parent
    for name, engine in ENGINES.items():
        if folder == (root / name).resolve():
            if not path.is_file():
                raise Refused(f"{arg} does not exist")
            return path, engine
    raise Refused(f"{arg} is not directly inside cv/ or cover_letters/")


def engine_command(engine: str) -> list[str] | None:
    """The engine's command line prefix, or None when it is not on PATH."""
    found = shutil.which(engine)
    return [found] if found else None


def build(tex: Path, engine: str) -> tuple[int, str]:
    prefix = engine_command(engine)
    if prefix is None:
        return 2, f"skipped: {engine} is not on PATH"
    pdf = tex.with_suffix(".pdf")
    started = time.time()
    try:
        proc = subprocess.run([*prefix, *FLAGS, tex.name], cwd=tex.parent, capture_output=True,
                              timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return 1, f"failed: {engine} ran longer than {TIMEOUT_S}s on {tex.name}"
    log = proc.stdout.decode("utf-8", "replace")
    errors = [line for line in log.splitlines() if line.startswith("!") or ":" in line and " error" in line.lower()]
    if not pdf.is_file() or pdf.stat().st_mtime < started - 1:
        detail = "; ".join(errors[:3]) or f"exit {proc.returncode}"
        return 1, f"failed: {engine} wrote no new {pdf.name} ({detail})"
    with pdf.open("rb") as f:
        if f.read(5) != b"%PDF-":
            return 1, f"failed: {pdf.name} is not a PDF"
    if proc.returncode:
        detail = "; ".join(errors[:3]) or f"exit {proc.returncode}"
        return 1, f"failed: {engine} reported errors in {tex.name} ({detail}); see {tex.with_suffix('.log').name}"
    return 0, f"built {pdf.relative_to(tex.parent.parent).as_posix()} with {engine} (shell escape off)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compile one cv/ or cover_letters/ .tex with shell escape "
                                                 "off, after refusing reads outside its folder.")
    parser.add_argument("tex", help="cv/main_<company>_<role>.tex or cover_letters/cover_<company>_<role>.tex")
    parser.add_argument("--check", action="store_true", help="scan only; do not compile")
    parser.add_argument("--root", type=Path, default=REPO, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        tex, engine = resolve_source(args.tex, args.root.resolve())
        check_folder(tex)
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    if args.check:
        print(f"ok: {tex.name} reads nothing outside {tex.parent.name}/")
        return 0
    code, message = build(tex, engine)
    print(message, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
