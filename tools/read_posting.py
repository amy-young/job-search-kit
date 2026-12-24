#!/usr/bin/env python3
"""Read one job posting from its link, for /add-job, and print it for the posting check.

This is the one way /add-job fetches a page. Its stdout is meant to be piped
straight into the posting check, never saved:

  python3 tools/read_posting.py '<posting URL>' | python3 tools/posting_guard.py --html --json

What it reads, in order:

  1. An applicant-tracking system's public job API, when the link is a job on
     Greenhouse, Lever, Ashby or Workday (boards.greenhouse.io,
     job-boards.greenhouse.io, jobs.lever.co, jobs.ashbyhq.com,
     <tenant>.wd<N>.myworkdayjobs.com), or a company careers page that embeds
     exactly one job from one of them (a `gh_jid` or `ashby_jid` in the link
     with that board's embed on the page, or a single Lever or Workday job link
     on the page). Only these fixed API hosts are ever derived from a page; no
     other URL found in a page is fetched.
  2. A schema.org JobPosting in the page's JSON-LD, which most careers sites
     publish for search engines.
  3. The page itself.

Output is UTF-8 HTML on stdout: a short header of the fields it found (Title,
Company, Location, Pay, Work style, Posted, Closes), each escaped so it is
text, then the posting's description as the source published it. The
description stays markup so the posting check can find and remove hidden
content and report it; this script never cleans, judges or follows anything
in the page. Nothing is written to disk: bodies are held in memory.

Every request is a GET with a fixed argv, http(s) only, gated by robots.txt
(tools/robots_check.py) on every hop including redirects and API calls, and
bounded: 45 s, 5 redirects, 10 MB.

When the page can't be read, stdout is empty and one line goes to stderr:

  read_posting: couldn't read it (<reason>): <what happened>

<reason> is one of:
  sign_in      the page asks you to sign in (a login wall)
  blocked      the site refused to serve the page to a reader (403, 429,
               LinkedIn's 999, a bot challenge such as Cloudflare's)
  closed       the posting says it is closed, or its closing date has passed
  removed      the job board has no open job at that link (its API answers
               404 or 410, or the board no longer lists the job): the posting
               may have closed or been removed
  not_found    there is no page at that link (404, 410)
  no_posting   a page came back, but it holds no posting text (often a page
               built by JavaScript)
  robots       the site's robots.txt does not allow reading it
  failed       the request failed (timeout, connection, a server error)

Exit codes: 0 read; 3 couldn't read it (stderr says why); 2 usage error.
Stdlib only, Python 3.10+.
"""

from __future__ import annotations

import argparse
import gzip
import html
import json
import re
import shutil
import string
import subprocess
import sys
import time
import zlib
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parent))
from page_decode import decode_page  # noqa: E402
from robots_check import BROWSER, gate  # noqa: E402

ACCEPT_HTML = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
ACCEPT_JSON = "application/json"
ACCEPT_LANGUAGE = "en-US,en;q=0.9"
TIMEOUT_SECONDS = 45
MAX_REDIRECTS = 5
MAX_BYTES = 10 * 1024 * 1024
MARK = b"\n@@read_posting "

# The public job APIs. Tests point these at a local server.
GREENHOUSE_API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{id}?pay_transparency=true"
LEVER_API = "https://api.lever.co/v0/postings/{slug}/{id}"
LEVER_EU_API = "https://api.eu.lever.co/v0/postings/{slug}/{id}"
ASHBY_API = "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
WORKDAY_API = "https://{host}/wday/cxs/{tenant}/{site}/job/{path}"

REASONS = ("sign_in", "blocked", "closed", "removed", "not_found", "no_posting", "robots", "failed")

SLUG = r"[A-Za-z0-9][A-Za-z0-9._-]*"
UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
GREENHOUSE_HOSTS = ("boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io")
GH_JOB_PATH = re.compile(rf"^/(?:embed/job_app)?/?({SLUG})?/jobs/(\d+)")
GH_EMBED = re.compile(rf"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/embed/job_(?:board|app)(?:/js)?\?(?:[^\"'<> ]*&(?:amp;)?)?for=({SLUG})", re.I)
GH_BOARD_LINK = re.compile(rf"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?!embed/)({SLUG})/jobs/\d+", re.I)
LEVER_JOB = re.compile(rf"https?://jobs(\.eu)?\.lever\.co/({SLUG})/({UUID})", re.I)
ASHBY_JOB_PATH = re.compile(rf"^/({SLUG})/({UUID})")
ASHBY_EMBED = re.compile(rf"jobs\.ashbyhq\.com/({SLUG})/embed", re.I)
WORKDAY_HOST = re.compile(r"^([a-z0-9-]+)\.wd\d+\.myworkdayjobs(?:-impl)?\.com$", re.I)
WORKDAY_JOB = re.compile(r"https?://[a-z0-9-]+\.wd\d+\.myworkdayjobs\.com/[^\"'<>\s]*?/job/[^\"'<>\s?#]+", re.I)
LANG_SEGMENT = re.compile(r"^[a-z]{2}(?:-[A-Z]{2})?$")

CLOSED_TEXT = re.compile(
    r"no longer (?:accepting applications|available|open|active|posted)"
    r"|(?:job|position|posting|role|requisition) (?:has been|is|was) (?:filled|closed|expired|removed)"
    r"|(?:job|position|posting) (?:has )?expired"
    r"|this (?:job|position|posting|role) (?:is )?(?:closed|no longer exists)"
    r"|(?:job|position|posting|page) you(?:'|’)?re looking for (?:is )?(?:no longer |not )available",
    re.I,
)
BLOCK_TEXT = re.compile(
    r"<title>\s*(?:just a moment|attention required|access denied|security check|are you a robot|"
    r"verify you are human|blocked)\b"
    r"|cf-chl-|challenge-platform|px-captcha|captcha-delivery|hcaptcha\.com|_incapsula_|"
    r"request unsuccessful\. incapsula",
    re.I,
)
SIGN_IN_URL = re.compile(r"/(?:login|log-in|signin|sign-in|authwall|uas/login|checkpoint|auth/)", re.I)
SIGN_IN_TITLE = re.compile(r"<title>[^<]{0,80}\b(?:sign in|log in|login|sign up)\b", re.I)


class Unreadable(Exception):
    def __init__(self, reason: str, detail: str):
        assert reason in REASONS
        super().__init__(detail)
        self.reason, self.detail = reason, detail


# ------------------------------------------------------------------ fetching

def _curl(url: str, accept: str, timeout: float) -> tuple[int, str | None, bytes]:
    """One GET without automatic redirects. The body comes back on stdout, in memory."""
    argv = [
        "curl", "-sS",
        "--max-redirs", "0",
        "--max-time", str(max(1, int(timeout))),
        "--max-filesize", str(MAX_BYTES),
        "--compressed",
        "-A", BROWSER,
        "-H", f"Accept: {accept}",
        "-H", f"Accept-Language: {ACCEPT_LANGUAGE}",
        "-o", "-",
        "-w", "\n@@read_posting %{http_code} %{redirect_url}",
        "--", url,
    ]
    proc = subprocess.run(argv, capture_output=True, timeout=timeout + 15)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"curl exit {proc.returncode}: {err}")
    body, _, tail = proc.stdout.rpartition(MARK)
    code, _, location = tail.decode("ascii", "replace").partition(" ")
    if len(body) > MAX_BYTES:
        raise RuntimeError(f"response exceeds {MAX_BYTES} bytes after decompression")
    return int(code), (location.strip() or None), body


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _urllib(url: str, accept: str, timeout: float) -> tuple[int, str | None, bytes]:
    request = Request(url, headers={
        "User-Agent": BROWSER, "Accept": accept,
        "Accept-Language": ACCEPT_LANGUAGE, "Accept-Encoding": "gzip, deflate",
    })
    try:
        response = build_opener(_NoRedirects()).open(request, timeout=timeout)  # noqa: S310
    except HTTPError as exc:
        response = exc
    with response:
        code = response.status if hasattr(response, "status") else response.code
        location = response.headers.get("Location")
        encoding = (response.headers.get("Content-Encoding") or "").lower()
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise RuntimeError(f"response exceeds {MAX_BYTES} bytes")
    if encoding == "gzip":
        body = gzip.decompress(body)
    elif encoding == "deflate":
        body = zlib.decompress(body, -zlib.MAX_WBITS)
    return code, location, body


def get(url: str, accept: str = ACCEPT_HTML) -> tuple[int, str, bytes]:
    """GET with robots.txt checked on every hop. Returns (status, final URL, body)."""
    deadline = time.monotonic() + TIMEOUT_SECONDS
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        if urlsplit(current).scheme.lower() not in ("http", "https"):
            raise Unreadable("failed", f"a redirect went to a link that isn't http(s): {current}")
        rc, message = gate(current)
        if rc != 0:
            # gate()'s message ends with /rank's escalation advice, which means nothing here.
            raise Unreadable("robots", f"robots.txt does not allow reading {current} ({message.split(' - ')[0]})")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Unreadable("failed", "the site took longer than 45 seconds")
        try:
            fetch = _curl if shutil.which("curl") else _urllib
            code, location, body = fetch(current, accept, remaining)
        except (RuntimeError, OSError, URLError, subprocess.TimeoutExpired, ValueError) as exc:
            raise Unreadable("failed", f"the request failed ({type(exc).__name__}: {exc})") from exc
        if code in (301, 302, 303, 307, 308) and location:
            if hop == MAX_REDIRECTS:
                raise Unreadable("failed", f"more than {MAX_REDIRECTS} redirects")
            current = urljoin(current, quote(location, encoding="iso-8859-1", safe=string.punctuation))
            continue
        return code, current, body
    raise Unreadable("failed", "too many redirects")


def get_json(url: str):
    code, _, body = get(url, ACCEPT_JSON)
    if code in (404, 410):
        raise Unreadable("removed", f"the posting may have closed or been removed (the job board answered HTTP {code})")
    if code != 200:
        raise _status_error(code, url)
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except json.JSONDecodeError as exc:
        raise Unreadable("failed", f"the job board's answer wasn't readable ({exc.msg})") from exc


def _status_error(code: int, url: str) -> Unreadable:
    if code in (404,):
        return Unreadable("not_found", f"there is no page at this link (HTTP {code})")
    if code == 410:
        return Unreadable("closed", "the site says this posting is gone (HTTP 410)")
    if code in (401,):
        return Unreadable("sign_in", f"the site asks you to sign in (HTTP {code})")
    if code in (403, 429, 999):
        return Unreadable("blocked", f"the site refused to serve the page to a reader (HTTP {code})")
    return Unreadable("failed", f"the site answered HTTP {code}")


# ------------------------------------------------------------------ values

def _t(v) -> str:
    return "" if v is None else re.sub(r"\s+", " ", html.unescape(str(v))).strip()


def _markup(v) -> str:
    """A description as published. Some APIs send HTML entity-escaped once (&lt;p&gt;)."""
    s = "" if v is None else str(v)
    if "<" not in s and "&lt;" in s:
        s = html.unescape(s)
    return s


def _money(n) -> str:
    try:
        x = float(n)
    except (TypeError, ValueError):
        return ""
    return f"{x:,.0f}" if x == int(x) else f"{x:,.2f}"


def _range(lo, hi, currency="", unit="") -> str:
    lo_s, hi_s = _money(lo), _money(hi)
    if not lo_s and not hi_s:
        return ""
    span = f"{lo_s}-{hi_s}" if lo_s and hi_s and lo_s != hi_s else (lo_s or hi_s)
    unit = {"YEAR": "a year", "HOUR": "an hour", "MONTH": "a month", "WEEK": "a week", "DAY": "a day"}.get(
        str(unit).upper(), _t(unit).lower())
    return " ".join(p for p in (_t(currency).upper(), span, unit) if p)


def _iso(v) -> str:
    s = _t(v)
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"\d{10,13}", s):  # epoch seconds or milliseconds
        n = int(s) / (1000 if len(s) == 13 else 1)
        return datetime.fromtimestamp(n, timezone.utc).date().isoformat()
    return ""


# ------------------------------------------------------------------ the posting

def posting(fields: dict, description: str, via: str) -> dict:
    return {"fields": {k: _t(v) for k, v in fields.items() if _t(v)}, "description": description, "via": via}


def render(p: dict) -> str:
    order = ("Title", "Company", "Location", "Pay", "Work style", "Posted", "Closes")
    lines = ["<!doctype html><html><head><meta charset=\"utf-8\"></head><body>"]
    for k in order:
        if k in p["fields"]:
            lines.append(f"<p>{k}: {html.escape(p['fields'][k])}</p>")
    lines.append("<p>Description:</p>")
    lines.append(p["description"])
    lines.append("</body></html>")
    return "\n".join(lines)


def _check_closes(closes: str) -> None:
    if closes:
        try:
            if date.fromisoformat(closes) < date.today():
                raise Unreadable("closed", f"the posting's closing date, {closes}, has passed")
        except ValueError:
            pass


def greenhouse(slug: str, job_id: str) -> dict:
    d = get_json(GREENHOUSE_API.format(slug=quote(slug), id=quote(job_id)))
    pay = ""
    for r in d.get("pay_input_ranges") or []:
        lo, hi = r.get("min_cents"), r.get("max_cents")
        pay = _range(lo and lo / 100, hi and hi / 100, r.get("currency_type", ""), "")
        if pay:
            break
    return posting({
        "Title": d.get("title"),
        "Company": d.get("company_name"),
        "Location": (d.get("location") or {}).get("name"),
        "Pay": pay,
        "Posted": _iso(d.get("first_published") or d.get("updated_at")),
    }, _markup(d.get("content")), "greenhouse")


def lever(slug: str, job_id: str, eu: bool = False) -> dict:
    d = get_json((LEVER_EU_API if eu else LEVER_API).format(slug=quote(slug), id=quote(job_id)))
    cats = d.get("categories") or {}
    sal = d.get("salaryRange") or {}
    parts = [_markup(d.get("description"))]
    for block in d.get("lists") or []:
        parts.append(f"<h3>{html.escape(_t(block.get('text')))}</h3><ul>{_markup(block.get('content'))}</ul>")
    parts.append(_markup(d.get("additional")))
    return posting({
        "Title": d.get("text"),
        "Location": cats.get("location") or ", ".join(cats.get("allLocations") or []),
        "Pay": _range(sal.get("min"), sal.get("max"), sal.get("currency", ""),
                      {"per-year-salary": "YEAR", "per-hour-wage": "HOUR"}.get(sal.get("interval"), "")),
        "Work style": d.get("workplaceType"),
        "Posted": _iso(d.get("createdAt")),
    }, "\n".join(p for p in parts if p), "lever")


def ashby(slug: str, job_id: str) -> dict:
    d = get_json(ASHBY_API.format(slug=quote(slug)))
    job = next((j for j in d.get("jobs") or [] if str(j.get("id", "")).lower() == job_id.lower()), None)
    if job is None:
        raise Unreadable("removed", "the posting may have closed or been removed (the company's Ashby board no longer lists it)")
    comp = job.get("compensation") or {}
    work = job.get("workplaceType") or ("Remote" if job.get("isRemote") else "")
    return posting({
        "Title": job.get("title"),
        "Location": job.get("location"),
        "Pay": comp.get("compensationTierSummary") or comp.get("scrapeableCompensationSalarySummary"),
        "Work style": work,
        "Posted": _iso(job.get("publishedAt")),
    }, _markup(job.get("descriptionHtml") or html.escape(_t(job.get("descriptionPlain")))), "ashby")


def workday(url: str) -> dict:
    parts = urlsplit(url)
    m = WORKDAY_HOST.match(parts.hostname or "")
    segs = [s for s in parts.path.split("/") if s]
    if segs and LANG_SEGMENT.match(segs[0]):
        segs = segs[1:]
    if not m or "job" not in segs or segs.index("job") == 0:
        raise Unreadable("no_posting", "this Workday link isn't a single job")
    i = segs.index("job")
    site, path = segs[i - 1], "/".join(segs[i + 1:])
    d = get_json(WORKDAY_API.format(host=parts.netloc, tenant=m.group(1), site=site, path=path))
    info = d.get("jobPostingInfo") or {}
    if info.get("canApply") is False:
        raise Unreadable("closed", "Workday says this job no longer takes applications")
    org = (d.get("hiringOrganization") or {}).get("name")
    return posting({
        "Title": info.get("title"),
        "Company": org,
        "Location": info.get("location"),
        "Work style": info.get("remoteType"),
        "Posted": _iso(info.get("startDate")),
        "Closes": _iso(info.get("endDate")),
    }, _markup(info.get("jobDescription")), "workday")


def _ld_items(node):
    if isinstance(node, list):
        for x in node:
            yield from _ld_items(x)
    elif isinstance(node, dict):
        yield node
        yield from _ld_items(node.get("@graph") or [])


def json_ld(page: str) -> dict | None:
    for raw in re.findall(r"(?is)<script[^>]+type=[\"']?application/ld\+json[\"']?[^>]*>(.*?)</script>", page):
        try:
            data = json.loads(raw.strip())
        except json.JSONDecodeError:
            continue
        for item in _ld_items(data):
            kind = item.get("@type")
            kinds = kind if isinstance(kind, list) else [kind]
            if "JobPosting" not in kinds:
                continue
            org = item.get("hiringOrganization")
            org = org.get("name") if isinstance(org, dict) else org
            places = []
            jl = item.get("jobLocation")
            for loc in jl if isinstance(jl, list) else [jl] if jl else []:
                addr = (loc or {}).get("address") if isinstance(loc, dict) else None
                if isinstance(addr, dict):
                    places.append(", ".join(_t(addr.get(k)) for k in ("addressLocality", "addressRegion", "addressCountry")
                                            if _t(addr.get(k)) and not isinstance(addr.get(k), dict)))
                elif isinstance(addr, str):
                    places.append(addr)
            remote = "Remote" if str(item.get("jobLocationType", "")).upper() == "TELECOMMUTE" else ""
            sal = item.get("baseSalary") or {}
            val = sal.get("value") if isinstance(sal, dict) else None
            pay = ""
            if isinstance(val, dict):
                pay = _range(val.get("minValue", val.get("value")), val.get("maxValue"),
                             sal.get("currency", ""), val.get("unitText", ""))
            closes = _iso(item.get("validThrough"))
            _check_closes(closes)
            return posting({
                "Title": item.get("title"),
                "Company": org,
                "Location": "; ".join(p for p in places if p) or (remote and "Remote"),
                "Pay": pay,
                "Work style": remote,
                "Posted": _iso(item.get("datePosted")),
                "Closes": closes,
            }, _markup(item.get("description")), "json-ld")
    return None


def _visible_chars(page: str) -> int:
    text = re.sub(r"(?is)<(script|style|noscript|svg|template)[^>]*>.*?</\1>", " ", page)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return len(re.sub(r"\s+", "", html.unescape(text)))


def from_ats_link(url: str) -> dict | None:
    """A link that is itself a job on a known applicant-tracking system."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in GREENHOUSE_HOSTS:
        q = parse_qs(parts.query)
        m = GH_JOB_PATH.match(parts.path)
        slug = (m and m.group(1)) or (q.get("for") or [None])[0]
        job_id = (m and m.group(2)) or (q.get("token") or [None])[0]
        if slug and job_id:
            return greenhouse(slug, job_id)
    m = LEVER_JOB.match(url)
    if m:
        return lever(m.group(2), m.group(3), eu=bool(m.group(1)))
    if host == "jobs.ashbyhq.com":
        m = ASHBY_JOB_PATH.match(parts.path)
        if m:
            return ashby(m.group(1), m.group(2))
    if WORKDAY_HOST.match(host):
        return workday(url)
    return None


def from_embed(url: str, page: str) -> dict | None:
    """A careers page that embeds exactly one job from a known board."""
    q = parse_qs(urlsplit(url).query)
    gh = (q.get("gh_jid") or [None])[0]
    if gh and re.fullmatch(r"\d+", gh):
        # The board the page embeds, or the one board its job links all point at.
        slugs = {s.lower() for s in GH_EMBED.findall(page)} or {s.lower() for s in GH_BOARD_LINK.findall(page)}
        if len(slugs) == 1:
            return greenhouse(slugs.pop(), gh)
    ab = (q.get("ashby_jid") or [None])[0]
    if ab and re.fullmatch(UUID, ab):
        slugs = {s.lower() for s in ASHBY_EMBED.findall(page)}
        if len(slugs) == 1:
            return ashby(slugs.pop(), ab)
    levers = {(bool(m.group(1)), m.group(2), m.group(3).lower()) for m in LEVER_JOB.finditer(page)}
    if len(levers) == 1:
        eu, slug, job_id = levers.pop()
        return lever(slug, job_id, eu=eu)
    workdays = {m.group(0).rstrip("/") for m in WORKDAY_JOB.finditer(html.unescape(page))}
    if len(workdays) == 1:
        return workday(workdays.pop())
    return None


def read(url: str) -> dict:
    found = from_ats_link(url)
    if found:
        return found
    code, final, body = get(url)
    page = decode_page(body)
    if code != 200:
        if code in (401, 403) and (SIGN_IN_URL.search(final) or SIGN_IN_TITLE.search(page)):
            raise Unreadable("sign_in", f"the site asks you to sign in (HTTP {code})")
        raise _status_error(code, final)
    if final != url:
        found = from_ats_link(final)
        if found:
            return found
    if BLOCK_TEXT.search(page[:20000]):
        raise Unreadable("blocked", "the site showed a bot check instead of the posting")
    found = from_embed(final, page) or json_ld(page)
    if found:
        return found
    if SIGN_IN_URL.search(urlsplit(final).path) or SIGN_IN_TITLE.search(page[:5000]):
        raise Unreadable("sign_in", "the site showed a sign-in page instead of the posting")
    if CLOSED_TEXT.search(html.unescape(re.sub(r"(?s)<[^>]+>", " ", page))):
        raise Unreadable("closed", "the page says this posting is closed")
    if _visible_chars(page) < 400:
        raise Unreadable("no_posting", "the page holds no posting text; it may be built by JavaScript")
    return {"fields": {}, "description": page, "via": "page"}


def _force_utf8_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8")


def main(argv=None) -> int:
    _force_utf8_output()
    parser = argparse.ArgumentParser(prog="read_posting.py",
                                     description="Read one job posting from its link; see the module docstring.")
    parser.add_argument("url")
    args = parser.parse_args(argv)
    parts = urlsplit(args.url)
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        print(f"read_posting: only http(s) posting links are read, got {args.url!r}", file=sys.stderr)
        return 2
    try:
        p = read(args.url)
        if not p["description"].strip() and not p["fields"].get("Title"):
            raise Unreadable("no_posting", "the job board returned an empty posting")
    except Unreadable as exc:
        print(f"read_posting: couldn't read it ({exc.reason}): {exc.detail}", file=sys.stderr)
        return 3
    print(f"read_posting: read via {p['via']}", file=sys.stderr)
    sys.stdout.write(render(p))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
