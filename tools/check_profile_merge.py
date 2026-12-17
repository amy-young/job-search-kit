#!/usr/bin/env python3
"""Would a change reach people who have already run /setup?

/setup writes the profile into tracked files, and an update has to combine those with
the new version. When both changed the same lines, the update can't be applied, and
that person stays on the old version. This fills in a made-up profile on the base
version, in a few styles /setup really produces, and tries the combination inside Git.
No file in the working tree is read or changed.

Usage: python tools/check_profile_merge.py [--base origin/main] [--head HEAD]
Exit 0: every profile combines. 1: at least one conflicts. 2: it couldn't be checked.
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile

ASSISTANT = ".claude/skills/job-application-assistant/"
EVALUATION = ASSISTANT + "04-job-evaluation.md"
QUERIES = ".claude/skills/job-scraper/search-queries.md"
LINKEDIN = ".agents/skills/linkedin-search/SKILL.md"
PERSONAL = [ASSISTANT, "CLAUDE.md", "cv/main_example.tex", QUERIES, LINKEDIN]
PLACEHOLDER = re.compile(r"\[[A-Z][A-Z0-9_]{3,}\]")


class GitError(Exception):
    pass


def git(*args, stdin=None, env=None, ok=(0,)):
    done = subprocess.run(
        ["git", "-c", "user.name=Check", "-c", "user.email=check@example.com", *args],
        input=stdin, capture_output=True, env={**os.environ, **(env or {})},
    )
    if done.returncode not in ok:
        raise GitError(done.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return done.returncode, done.stdout.decode("utf-8", "replace").strip()


def fill_placeholders(path, text):
    """Every [PLACEHOLDER] answered, and LinkedIn search switched on."""
    if path == LINKEDIN:
        return text.replace("enabled: false", "enabled: true", 1)
    return PLACEHOLDER.sub("Made-up answer", text)


def rewrite_location_rules(path, text):
    """The location rules replaced with the candidate's own, as /setup sometimes does."""
    text = fill_placeholders(path, text)
    if path != EVALUATION:
        return text
    own = "- Remote: PASS\n- Commute over 45 minutes: FAIL\n- Example City: FLAG (borderline)\n"
    return re.sub(r"(?m)(^### \d+\. Location[^\n]*\n)(?:- [^\n]*\n)+", lambda m: m.group(1) + own, text)


def add_to_lists(path, text):
    """A line under Companies to skip and under Roles and pay to avoid, as JobSleuth adds them."""
    text = fill_placeholders(path, text)
    if path != QUERIES:
        return text
    return re.sub(r"(?m)(^## (?:Companies to skip|Roles and pay to avoid)\n\n[^\n]+\n)", r"\1\n- Made-up line\n", text)


PROFILES = [fill_placeholders, rewrite_location_rules, add_to_lists]


def personalized(base, style):
    """A commit on top of `base` with the made-up profile filled in."""
    with tempfile.TemporaryDirectory() as folder:
        env = {"GIT_INDEX_FILE": os.path.join(folder, "index")}
        git("read-tree", base, env=env)
        for path in git("ls-tree", "-r", "--name-only", base, "--", *PERSONAL)[1].splitlines():
            _, text = git("show", f"{base}:{path}")
            # git() trims the end; the file's own ending doesn't matter to a made-up profile.
            _, blob = git("hash-object", "-w", "--stdin", stdin=(style(path, text + "\n")).encode("utf-8"))
            git("update-index", "--cacheinfo", f"100644,{blob},{path}", env=env)
        _, tree = git("write-tree", env=env)
    return git("commit-tree", tree, "-p", base, "-m", "made-up profile")[1]


def conflicts(base, head, style):
    """The files an update from `base` to `head` couldn't combine with this profile."""
    code, out = git("merge-tree", "--write-tree", "--name-only", "--no-messages", head, personalized(base, style), ok=(0, 1))
    return out.splitlines()[1:] if code == 1 else []


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args(argv)
    try:
        found = [(style, conflicts(args.base, args.head, style)) for style in PROFILES]
    except GitError as error:
        print(f"check_profile_merge: couldn't check: {error}", file=sys.stderr)
        return 2
    failed = [(style, files) for style, files in found if files]
    for style, files in failed:
        print(f"CONFLICT with a filled-in profile ({style.__doc__.splitlines()[0]})")
        for name in files:
            print(f"  {name}")
    if failed:
        print("People with a profile like this won't get this update. Move the change away from the lines /setup or JobSleuth writes.")
        return 1
    print(f"OK: {len(found)} made-up profiles combine with this change.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
