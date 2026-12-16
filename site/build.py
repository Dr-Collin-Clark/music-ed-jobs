"""Builds the static pages in docs/ from site/pages/*.html fragments.

Each fragment starts with three comment lines:
<!-- title: Page title -->
<!-- nav: key -->
<!-- head: optional extra <head> markup on one line -->
Run: python site/build.py
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGES = ROOT / "site" / "pages"
DOCS = ROOT / "docs"
SITE = "Music Education Graduate Resources"

NAV = [
    ("home", "index.html", "Home"),
    ("jobs", "jobs.html", "Job Board"),
    ("timeline", "timeline.html", "Job Hunt Timeline"),
    ("reaching-out", "reaching-out.html", "Emailing Schools"),
    ("resume", "resume.html", "Resume"),
    ("cover-letter", "cover-letter.html", "Cover Letter"),
    ("interview", "interview.html", "Interviews"),
]

TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="Resources for graduating music education students: a daily job board, job hunt timeline, and guides for emails, resumes, cover letters and interviews.">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Archivo:wght@400;600;700;800&family=Lora:ital,wght@0,400;0,600;1,400&display=swap" rel="stylesheet">
<link rel="stylesheet" href="style.css?v=3">
{head}
</head>
<body>
<header class="topbar">
  <div class="wrap">
    <a class="brand" href="index.html">Music Education <span>Graduate Resources</span></a>
    <nav class="nav" aria-label="Site">{nav}</nav>
  </div>
</header>
<div class="stripe"></div>
{body}
<footer class="site">
  <div class="wrap">
    <span>Made by Utah Tech University music education faculty for graduating music teachers. Not an official university publication.</span>
    <span><a href="jobs.html">Job Board</a> · <a href="sources.html">Where jobs come from</a></span>
  </div>
</footer>
</body>
</html>
"""


def build():
    for frag in sorted(PAGES.glob("*.html")):
        text = frag.read_text()
        meta = dict(re.findall(r"<!--\s*(\w+):\s*(.*?)\s*-->", text.split("\n\n", 1)[0]))
        body = re.sub(r"\A(?:<!--.*?-->\s*)+", "", text, flags=re.S)
        key = meta.get("nav", "")
        nav = " ".join(
            f'<a href="{href}"{" aria-current=page" if k == key else ""}>{label}</a>'
            for k, href, label in NAV)
        title = meta.get("title", SITE)
        if title != SITE:
            title = f"{title} | {SITE}"
        html = TEMPLATE.format(title=title, nav=nav, head=meta.get("head", ""), body=body.strip())
        (DOCS / frag.name).write_text(html)
        print("built", frag.name)


if __name__ == "__main__":
    build()
