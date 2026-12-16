"""Daily music-education job scraper.

Reads scraper/sources.json, checks every district's job postings, keeps the
ones whose title or position type mentions a music keyword, and writes
docs/jobs.json for the website. Remembers when each job was first seen so
the site can mark new postings.
"""

import html
import json
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "scraper" / "sources.json"
OUTPUT = ROOT / "docs" / "jobs.json"

KEYWORDS = [
    "music", "musical", "band", "bands", "choir", "choirs", "choral", "chorus",
    "orchestra", "orchestral", "orchestras", "jazz", "mariachi", "vocal music",
    "strings", "guitar", "piano", "percussion",
]
KEYWORD_RE = re.compile(r"\b(" + "|".join(re.escape(k) for k in KEYWORDS) + r")\b", re.I)
# Titles that match a keyword but are not music teaching jobs.
EXCLUDE_RE = re.compile(r"\b(broadband|wristband|band\s*width|rubber band|band-aid|husband)\b", re.I)

HEADERS = {
    "User-Agent": "MusicEdJobBoard/1.0 (daily check for music teaching jobs)",
}
TIMEOUT = 40
DESCRIPTION_CHARS = 280


def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


def html_unescape(text):
    return clean(html.unescape(text or ""))


def is_music_job(*fields):
    text = " ".join(f for f in fields if f)
    return bool(KEYWORD_RE.search(text)) and not EXCLUDE_RE.search(text)


def matched_keywords(*fields):
    text = " ".join(f for f in fields if f)
    return sorted({m.lower() for m in KEYWORD_RE.findall(text)})


def parse_date(value):
    for fmt in ("%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(value.strip(), fmt).date().isoformat()
        except (ValueError, AttributeError):
            pass
    return None


def scrape_applitrack(district, session):
    """Parse an AppliTrack (Frontline) 'all openings' page."""
    slug = district["slug"]
    base = f"https://www.applitrack.com/{slug}/onlineapp/JobPostings/view.asp"
    resp = session.get(base, params={"all": "1", "embed": "1"}, timeout=TIMEOUT)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    postings = soup.select("ul.postingsList")
    jobs = []
    for post in postings:
        title_cell = post.select_one("table.title td#wrapword") or post.select_one("table.title td")
        title = clean(title_cell.get_text(" ")) if title_cell else ""
        job_id_match = re.search(r"JobID:\s*(\d+)", post.get_text(" "))
        if not job_id_match:
            continue
        job_id = job_id_match.group(1)

        fields = {}
        for li in post.select("li"):
            label = li.select_one("span.label")
            if not label:
                continue
            key = clean(label.get_text()).rstrip(":").strip().lower()
            value = clean(" ".join(s.get_text(" ") for s in li.select("span.normal")))
            fields[key] = value

        desc_el = post.select_one(f"#DescriptionText{job_id}_") or post.select_one("[id^=DescriptionText]")
        description = clean(desc_el.get_text(" ")) if desc_el else ""

        position_type = fields.get("position type", "").replace("/ ", "/")
        if not is_music_job(title, position_type):
            continue

        if len(description) > DESCRIPTION_CHARS:
            description = description[:DESCRIPTION_CHARS].rsplit(" ", 1)[0] + "…"

        jobs.append({
            "id": f"applitrack:{slug}:{job_id}",
            "title": title.title() if title.isupper() else title,
            "district": district["name"],
            "state": district["state"],
            "location": fields.get("location", ""),
            "position_type": position_type.strip("/"),
            "date_posted": parse_date(fields.get("date posted", "")),
            "closing_date": fields.get("closing date", ""),
            "description": description,
            "keywords": matched_keywords(title, position_type),
            "url": f"{base}?all=1&AppliTrackJobId={job_id}&AppliTrackLayoutMode=detail&AppliTrackViewPosting=1",
        })
    return jobs, len(postings)


TMEA_URL = "https://www.tmea.org/jobs/search/"


def scrape_tmea(_source, session):
    """TMEA (Texas) job vacancy list. Every posting is a music job."""
    jobs, skip, total = [], 0, None
    while True:
        data = {"submit": "Search", "Position": "*"} if skip else {
            "Academic_Level": "", "Academic_Level_Exact": "Yes", "Position": "",
            "ISD_School": "", "City": "", "Region": "", "submit": "Search"}
        if skip:
            data["skip"] = str(skip)
        resp = session.post(TMEA_URL, data=data, timeout=TIMEOUT)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        m = re.search(r"Displaying records \d+ through (\d+) of (\d+)", soup.get_text(" "))
        total = int(m.group(2)) if m else 0
        for box in soup.select("div.jobbox"):
            title = clean(box.find("h2").get_text()) if box.find("h2") else ""
            fields = {}
            for p in box.select("p"):
                strong = p.find("strong")
                if strong:
                    key = clean(strong.get_text()).rstrip(":").lower()
                    fields[key] = clean(p.get_text(" ").replace(strong.get_text(), "", 1)).lstrip(": ")
            link = box.select_one("a.viewjob")
            url = link["href"] if link else TMEA_URL
            jid = re.search(r"jid=(\d+)", url)
            level = fields.get("academic level", "")
            if "college" in level.lower() or "community" in level.lower():
                continue  # keep the board about K-12 school jobs
            jobs.append({
                "id": f"tmea:{jid.group(1) if jid else url}",
                "title": title,
                "district": fields.get("isd / school", ""),
                "state": "TX",
                "location": fields.get("city", ""),
                "position_type": level,
                "date_posted": parse_date(fields.get("posted", "")),
                "closing_date": "",
                "description": f"{title} ({level})" if level else "",
                "keywords": matched_keywords(title) or ["music"],
                "url": url,
                "source": "TMEA job board",
            })
        if not m or int(m.group(1)) >= total:
            break
        skip = int(m.group(1))
        time.sleep(1)
    return jobs, total


FMEA_URL = "https://flmusiced.org/FLmusicApps/JobBank/"
FMEA_DUTIES = {"1": "Band", "2": "Chorus", "3": "Orchestra", "4": "Guitar",
               "5": "General Music", "7": "Percussion", "8": "Other"}


def scrape_fmea(_source, session):
    """FMEA (Florida) Music Education Job Bank, searched once per job duty."""
    page = session.get(FMEA_URL, timeout=TIMEOUT)
    page.raise_for_status()
    soup = BeautifulSoup(page.text, "html.parser")
    hidden = {i["name"]: i.get("value", "") for i in soup.select("input[type=hidden]") if i.get("name")}
    jobs, seen = [], set()
    for duty_id, duty in FMEA_DUTIES.items():
        data = dict(hidden)
        data.update({
            "ctl00$ContentPlaceHolder1$ddlJobType": duty_id,
            "ctl00$ContentPlaceHolder1$ddlGradeLevels": "all",
            "ctl00$ContentPlaceHolder1$ddlCounty": "all",
            "ctl00$ContentPlaceHolder1$btnSearch": "Search Jobs",
        })
        resp = session.post(FMEA_URL, data=data, timeout=TIMEOUT)
        resp.raise_for_status()
        result = BeautifulSoup(resp.text, "html.parser")
        for card in result.select("#ctl00_ContentPlaceHolder1_GridView1 div.rounded-xl, #ctl00_ContentPlaceHolder1_GridView1 td > div"):
            title_el = card.select_one("span[id$=_Label1]")
            if not title_el:
                continue
            title = clean(title_el.get_text())
            school = clean((card.select_one("span[id$=_Label2]") or title_el).get_text())
            county_el = card.select_one("a[id$=_hlCountyName]")
            county = clean(county_el.get_text()).title() if county_el else ""
            submitted = clean((card.select_one("span[id$=_Label3]") or title_el).get_text()).replace("Submitted", "").strip()
            fields = {}
            for label in card.select("label"):
                nxt = label.find_next_sibling()
                fields[clean(label.get_text()).rstrip(":").lower()] = clean(nxt.get_text(" ")) if nxt else ""
            key = (title, school, submitted)
            if key in seen:
                continue
            seen.add(key)
            web = card.select_one("a[id$=_hlWebPage], a[href^=http]:not([id$=_hlCountyName])")
            grades = fields.get("grade levels", "")
            if grades.lower() in ("college", "university"):
                continue
            jobs.append({
                "id": "fmea:" + re.sub(r"\W+", "-", "-".join(key)).lower()[:120],
                "title": title,
                "district": school,
                "state": "FL",
                "location": county,
                "position_type": f"{duty} / {grades}".strip(" /"),
                "date_posted": parse_date(submitted),
                "closing_date": "",
                "description": ", ".join(x for x in [fields.get("primary job", duty), grades and f"grades: {grades}", fields.get("salary") and f"salary: {fields['salary']}"] if x),
                "keywords": matched_keywords(title, duty) or ["music"],
                "url": web["href"] if web and "google.com/search" not in web["href"] else FMEA_URL,
                "source": "FMEA Job Bank",
            })
        time.sleep(1)
    return jobs, len(jobs)


SS_API = "https://api.schoolspring.com/api/Jobs"
SS_HEADERS = {"Origin": "https://www.schoolspring.com", "Referer": "https://www.schoolspring.com/",
              "Accept": "application/json"}
SS_STATES = {"UT": "Utah", "NV": "Nevada", "NM": "New Mexico", "CO": "Colorado",
             "WY": "Wyoming", "ID": "Idaho"}
SS_KEYWORDS = ["music", "band", "choir", "choral", "orchestra", "jazz", "mariachi", "strings"]
SS_MAX_AGE_DAYS = 240  # SchoolSpring keeps some very old postings; skip those


def scrape_schoolspring(source, session):
    """SchoolSpring/PowerSchool national job search, one search per keyword and state."""
    found = {}
    searched = 0
    for code, state in SS_STATES.items():
        for kw in SS_KEYWORDS:
            params = {"domainName": "", "keyword": kw, "location": state, "category": "",
                      "gradelevel": "", "jobtype": "", "organization": "", "swLat": "", "swLon": "",
                      "neLat": "", "neLon": "", "page": 1, "size": 100, "sortDateAscending": "false"}
            resp = session.get(f"{SS_API}/GetPagedJobsWithSearch", params=params,
                               headers=SS_HEADERS, timeout=TIMEOUT)
            resp.raise_for_status()
            for job in (resp.json().get("value") or {}).get("jobsList") or []:
                searched += 1
                loc = html_unescape(job.get("location", ""))
                if not loc.lower().endswith(state.lower()):
                    continue
                title = html_unescape(job.get("title", ""))
                if not is_music_job(title):
                    continue
                shown = (job.get("displayDate") or "")[:10]
                if shown and (date.today() - date.fromisoformat(shown)).days > SS_MAX_AGE_DAYS:
                    continue
                found[job["jobId"]] = (code, title, html_unescape(job.get("employer", "")), loc, shown)
            time.sleep(0.5)

    jobs = []
    for job_id, (code, title, employer, loc, shown) in found.items():
        info, description, deadline = {}, "", ""
        try:
            detail = session.get(f"{SS_API}/{job_id}", params={"domainName": ""},
                                 headers=SS_HEADERS, timeout=TIMEOUT).json()
            info = (detail.get("value") or {}).get("jobInfo") or {}
            description = clean(BeautifulSoup(info.get("jobDescription") or "", "html.parser").get_text(" "))
            deadline = (info.get("applicationDeadline") or "")[:10]
            time.sleep(0.5)
        except Exception:
            pass
        if len(description) > DESCRIPTION_CHARS:
            description = description[:DESCRIPTION_CHARS].rsplit(" ", 1)[0] + "…"
        jobs.append({
            "id": f"schoolspring:{job_id}",
            "title": title,
            "district": employer,
            "state": code,
            "location": loc.rsplit(",", 1)[0].strip().title(),
            "position_type": "",
            "date_posted": shown or None,
            "closing_date": deadline,
            "description": description,
            "keywords": matched_keywords(title),
            "url": info.get("infoURL") or f"https://www.schoolspring.com/jobs?jobid={job_id}",
            "source": "SchoolSpring",
        })
    return jobs, searched


def scrape_taleo(source, session):
    """Oracle Taleo career section (e.g. Clark County School District)."""
    host, section, portal = source["host"], source.get("section", "2"), source["portal"]
    url = f"https://{host}/careersection/rest/jobboard/searchjobs"
    headers = {"Content-Type": "application/json", "tz": "GMT-07:00", "tzname": "America/Denver"}
    jobs, page, total = [], 1, 0
    while True:
        body = {"multilineEnabled": False,
                "sortingSelection": {"sortBySelectionParam": "3", "ascendingSortingOrder": "false"},
                "fieldData": {"fields": {"KEYWORD": "", "LOCATION": "", "CATEGORY": ""}, "valid": True},
                "filterSelectionParam": {"searchFilterSelections": []},
                "advancedSearchFiltersSelectionParam": {"searchFilterSelections": []},
                "pageNo": page}
        resp = session.post(url, params={"lang": "en", "portal": portal}, json=body,
                            headers=headers, timeout=TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        total = data.get("pagingData", {}).get("totalCount", 0)
        reqs = data.get("requisitionList") or []
        for req in reqs:
            cols = req.get("column") or []
            title = clean(cols[0]) if cols else ""
            if not is_music_job(title):
                continue
            location = ""
            if len(cols) > 1:
                try:
                    location = ", ".join(json.loads(cols[1]))
                except (ValueError, TypeError):
                    location = clean(cols[1])
            posted = None
            if len(cols) > 2:
                try:
                    posted = datetime.strptime(cols[2], "%b %d, %Y").date().isoformat()
                except ValueError:
                    pass
            jobs.append({
                "id": f"taleo:{host}:{req.get('jobId')}",
                "title": title.title() if title.isupper() else title,
                "district": source["name"],
                "state": source["state"],
                "location": location.title(),
                "position_type": "",
                "date_posted": posted,
                "closing_date": "",
                "description": "",
                "keywords": matched_keywords(title),
                "url": f"https://{host}/careersection/{section}/jobdetail.ftl?job={req.get('contestNo')}&lang=en",
            })
        if not reqs or page * data.get("pagingData", {}).get("pageSize", 25) >= total:
            break
        page += 1
        time.sleep(1)
    return jobs, total


def scrape_canyons(source, session):
    """Canyons School District's own job site (DataTables JSON feed)."""
    base = "https://jobs.canyonsdistrict.org/hr/"
    params = {"jf": 0, "cat": 0, "loc": 0, "jt": 0, "sEcho": 1, "iColumns": 7,
              "iDisplayStart": 0, "iDisplayLength": 1000, "sSearch": "",
              "iSortCol_0": 4, "sSortDir_0": "desc", "iSortingCols": 1}
    resp = session.get(base + "server_home.cfm", params=params, timeout=TIMEOUT)
    resp.raise_for_status()
    rows = resp.json().get("aaData") or []
    jobs = []
    for row in rows:
        title, category, location, job_type, posted, closing, link = (row + [""] * 7)[:7]
        title = clean(title)
        if not is_music_job(title, category):
            continue
        jid = re.search(r"jid=(\d+)", link or "")
        jobs.append({
            "id": f"canyons:{jid.group(1) if jid else title}",
            "title": title,
            "district": source["name"],
            "state": source["state"],
            "location": clean(location),
            "position_type": " / ".join(x for x in [clean(category), clean(job_type)] if x),
            "date_posted": parse_date(posted),
            "closing_date": clean(closing),
            "description": "",
            "keywords": matched_keywords(title, category),
            "url": base + (f"viewjob.cfm?jid={jid.group(1)}" if jid else "home.cfm"),
        })
    return jobs, len(rows)


def scrape_davis(source, session):
    """Davis School District's own job site (dsdjobs.net JSON list)."""
    jobs, page, total = [], 1, 0
    while True:
        resp = session.get("https://dsdjobs.net/Jobs/GetList",
                           params={"page": page, "keywords": ""}, timeout=TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        total = data.get("total", 0)
        items = data.get("announcements") or []
        for item in items:
            title = clean(item.get("title"))
            if item.get("inHouse") or not is_music_job(title):
                continue
            jobs.append({
                "id": f"davis:{item['id']}",
                "title": title,
                "district": source["name"],
                "state": source["state"],
                "location": clean(item.get("location")),
                "position_type": clean(item.get("category")).title(),
                "date_posted": None,
                "closing_date": (item.get("closingDate") or "")[:10],
                "description": "",
                "keywords": matched_keywords(title),
                "url": f"https://dsdjobs.net/announcement/{item['id']}",
            })
        if not items or page * (data.get("pageSize") or 50) >= total:
            break
        page += 1
        time.sleep(1)
    return jobs, total


ORACLE_KEYWORDS = ["music", "band", "choir", "choral", "orchestra", "jazz", "mariachi"]


def scrape_oracle(source, session):
    """Oracle Recruiting Cloud candidate site (e.g. Denver Public Schools)."""
    api = f"https://{source['api_host']}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    found, searched = {}, 0
    for kw in ORACLE_KEYWORDS:
        finder = (f"findReqs;siteNumber={source['site']},facetsList=NONE,limit=100,offset=0,"
                  f'keyword="{kw}",sortBy=POSTING_DATES_DESC')
        resp = session.get(api, params={"onlyData": "true", "expand": "requisitionList",
                                        "finder": finder}, timeout=TIMEOUT)
        resp.raise_for_status()
        for item in resp.json().get("items") or []:
            for req in item.get("requisitionList") or []:
                searched += 1
                title = clean(req.get("Title"))
                if is_music_job(title):
                    found[req["Id"]] = req
        time.sleep(1)
    jobs = []
    for job_id, req in found.items():
        title = clean(req.get("Title"))
        desc = clean(req.get("ShortDescriptionStr"))
        if len(desc) > DESCRIPTION_CHARS:
            desc = desc[:DESCRIPTION_CHARS].rsplit(" ", 1)[0] + "…"
        jobs.append({
            "id": f"oracle:{source['site']}:{job_id}",
            "title": title.title() if title.isupper() else title,
            "district": source["name"],
            "state": source["state"],
            "location": clean(req.get("PrimaryLocation")).replace(", United States", ""),
            "position_type": "",
            "date_posted": (req.get("PostedDate") or "")[:10] or None,
            "closing_date": "",
            "description": desc,
            "keywords": matched_keywords(title),
            "url": f"{source['site_url'].rstrip('/')}/job/{job_id}",
        })
    return jobs, searched or 1


def scrape_winocular(source, session):
    """WinOcular job posting site (e.g. Boise School District)."""
    url = source["url"]
    jobs, total = [], 0
    for category in source.get("categories", ["1", "2", "3", "4", "5", "6"]):
        data = {"Action": "page3", "JobCategory": category, "JobType": "ALL", "Type": "Postings",
                "ini": "jobs", "jobsearch": "", "Session": "", "DisplayPage": "Page1"}
        resp = session.post(url, data=data, timeout=TIMEOUT)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        for row in soup.select("tr"):
            if not row.select_one("a[href*=OnClickJobID]"):
                continue
            total += 1
            cells = [clean(td.get_text(" ")) for td in row.find_all("td")]
            title, status, number, posted, closing, location = (cells + [""] * 6)[:6]
            if not is_music_job(title):
                continue
            jobs.append({
                "id": f"winocular:{source['name']}:{number}",
                "title": title,
                "district": source["name"],
                "state": source["state"],
                "location": location,
                "position_type": f"Posting {number}" if number else "",
                "date_posted": parse_date(posted),
                "closing_date": closing or status.title(),
                "description": "",
                "keywords": matched_keywords(title),
                "url": source.get("public_url", url),
            })
        time.sleep(1)
    return jobs, total


def scrape_powerschool_ats(source, session):
    """PowerSchool Applicant Tracking Enterprise job board (e.g. Washoe County)."""
    base = f"https://{source['host']}/ats/"
    jobs, total = [], 0
    for app_type in source.get("applicant_types", ["00000001"]):
        start = 0
        while True:
            params = {"APPLICANT_TYPE_ID": app_type, "COMPANY_ID": source["company_id"]}
            if start:
                params["start_index"] = start
            resp = session.get(base + "job_board", params=params, timeout=TIMEOUT)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            rows = [r for r in soup.select("tr") if r.select_one("a[href*=JOB_ID]")]
            if not rows and not start and not total:
                title_tag = clean(soup.title.get_text()) if soup.title else ""
                raise RuntimeError(f"HTTP {resp.status_code}, {len(resp.text)} bytes, page title '{title_tag[:80]}'")
            for row in rows:
                total += 1
                cells = [clean(td.get_text(" ")) for td in row.find_all("td")]
                _, _, kind, number, title, location, opened, closing = (cells + [""] * 8)[:8]
                if not is_music_job(title):
                    continue
                href = row.select_one("a[href*=JOB_ID]")["href"]
                job_id = re.search(r"JOB_ID=(\d+)", href)
                jobs.append({
                    "id": f"psats:{source['host']}:{job_id.group(1) if job_id else number}",
                    "title": title,
                    "district": source["name"],
                    "state": source["state"],
                    "location": location,
                    "position_type": kind,
                    "date_posted": parse_date(opened),
                    "closing_date": closing,
                    "description": "",
                    "keywords": matched_keywords(title),
                    "url": base + f"job_board_form?op=view&JOB_ID={job_id.group(1)}&COMPANY_ID={source['company_id']}" if job_id else resp.url,
                })
            next_link = soup.find("a", href=re.compile(rf"start_index={start + len(rows)}\b"))
            if not rows or not next_link:
                break
            start += len(rows)
            time.sleep(1)
    return jobs, total


def _field(chunk, pattern):
    m = re.search(pattern, chunk)
    return m.group(1) if m else ""


def scrape_redrover(source, session):
    """Red Rover K12 job board (e.g. West Ada). Postings are embedded in the page."""
    url = f"https://jobs.redroverk12.com/org/{source['org']}"
    resp = session.get(url, timeout=TIMEOUT)
    resp.raise_for_status()
    text = resp.text.replace('\\\\\\"', "'").replace('\\"', '"')
    jobs, seen = [], set()
    for chunk in text.split('"__typename":"SimpleJobPosting"')[1:]:
        job_id = _field(chunk, r'^,"id":"(\d+)"')
        name = _field(chunk, r'"name":"([^"]*)"')
        if not job_id or job_id in seen:
            continue
        seen.add(job_id)
        category = _field(chunk, r'"category":\{[^}]*?"name":"([^"]*)"')
        location = _field(chunk, r'"location":\{[^}]*?"name":"([^"]*)"')
        posted = _field(chunk, r'"activePublicOnDateUtc":"([^"]*)"')
        title = clean(name)
        if not is_music_job(title, category):
            continue
        jobs.append({
            "id": f"redrover:{source['org']}:{job_id}",
            "title": title,
            "district": source["name"],
            "state": source["state"],
            "location": clean(location).title(),
            "position_type": category,
            "date_posted": (posted or "")[:10] or None,
            "closing_date": "",
            "description": "",
            "keywords": matched_keywords(title, category),
            "url": f"{url}/opening/{job_id}",
        })
    return jobs, len(seen)


def scrape_wspace(source, session):
    """WinOcular WorkSpace job list (e.g. Albuquerque Public Schools)."""
    url = source["url"]
    resp = session.get(url, params={"Action": "wsJobsMain"}, timeout=TIMEOUT)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    rows = [r for r in soup.select("tr") if r.select_one("a[href*=ViewJobPosting]") and not r.find("table")]
    jobs = []
    for row in rows:
        cells = [clean(td.get_text(" ")) for td in row.find_all("td")]
        _, category, job_type, title, number, year, posted, closing, location = (cells + [""] * 9)[:9]
        if not is_music_job(title):
            continue
        jobs.append({
            "id": f"wspace:{source['name']}:{number}",
            "title": title.title() if title.isupper() else title,
            "district": source["name"],
            "state": source["state"],
            "location": location.split(":", 1)[-1].title(),
            "position_type": " / ".join(x for x in [category, job_type.title(), year] if x),
            "date_posted": parse_date(posted),
            "closing_date": closing,
            "description": f"Posting number {number}" if number else "",
            "keywords": matched_keywords(title),
            "url": f"{url}?Action=wsJobsMain",
        })
    return jobs, len(rows)


def scrape_schoolspring_domain(source, session):
    """One district's own SchoolSpring job site (e.g. wsd.schoolspring.com for Weber)."""
    domain = source["domain"]
    headers = {"Origin": f"https://{domain}", "Referer": f"https://{domain}/", "Accept": "application/json"}
    jobs, page, total = [], 1, 0
    while True:
        params = {"domainName": domain, "keyword": "", "location": "", "category": "", "gradelevel": "",
                  "jobtype": "", "organization": "", "swLat": "", "swLon": "", "neLat": "", "neLon": "",
                  "page": page, "size": 100, "sortDateAscending": "false"}
        resp = session.get(f"{SS_API}/GetPagedJobsWithSearch", params=params, headers=headers, timeout=TIMEOUT)
        resp.raise_for_status()
        items = (resp.json().get("value") or {}).get("jobsList") or []
        total += len(items)
        for job in items:
            title = html_unescape(job.get("title", ""))
            if not is_music_job(title):
                continue
            jobs.append({
                "id": f"schoolspring:{job['jobId']}",
                "title": title,
                "district": source["name"],
                "state": source["state"],
                "location": html_unescape(job.get("employer", "")),
                "position_type": "",
                "date_posted": (job.get("displayDate") or "")[:10] or None,
                "closing_date": "",
                "description": "",
                "keywords": matched_keywords(title),
                "url": f"https://{domain}/?jobid={job['jobId']}",
            })
        if len(items) < 100 or page >= 10:
            break
        page += 1
        time.sleep(1)
    return jobs, total


def scrape_rss(source, session):
    """A job RSS feed (e.g. Wasatch County's ERPLinq applicant portal)."""
    resp = session.get(source["feed"], timeout=TIMEOUT)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.content, "xml")
    items = soup.find_all("item")
    jobs = []
    for item in items:
        title = clean(item.title.get_text()) if item.title else ""
        desc = clean(BeautifulSoup(item.description.get_text() if item.description else "", "html.parser").get_text(" "))
        if not is_music_job(title):
            continue
        link = clean((item.link or item.guid).get_text()) if (item.link or item.guid) else source["url"]
        name, _, where = title.partition(", ")
        jobs.append({
            "id": f"rss:{link}",
            "title": name,
            "district": source["name"],
            "state": source["state"],
            "location": where,
            "position_type": "",
            "date_posted": None,
            "closing_date": "",
            "description": desc[:DESCRIPTION_CHARS],
            "keywords": matched_keywords(title),
            "url": link,
        })
    return jobs, len(items)


def scrape_squarespace(source, session):
    """A Squarespace job-board collection (e.g. Colorado Rural Education Collaborative)."""
    url, offset, jobs, total = source["feed"], None, [], 0
    for _ in range(10):
        params = {"format": "json"}
        if offset:
            params["offset"] = offset
        resp = session.get(url, params=params, timeout=TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        items = data.get("items") or []
        total += len(items)
        base = url.split("/", 3)
        for item in items:
            title = clean(item.get("title"))
            district = ", ".join(item.get("categories") or []) or source["name"]
            if not is_music_job(title):
                continue
            posted = item.get("publishOn")
            jobs.append({
                "id": f"squarespace:{item.get('id')}",
                "title": title,
                "district": district.title() if district.isupper() else district,
                "state": source["state"],
                "location": "",
                "position_type": "",
                "date_posted": datetime.fromtimestamp(posted / 1000, timezone.utc).date().isoformat() if posted else None,
                "closing_date": "",
                "description": "",
                "keywords": matched_keywords(title),
                "url": f"{base[0]}//{base[2]}{item.get('fullUrl', '')}",
                "source": source["name"],
            })
        offset = (data.get("pagination") or {}).get("nextPageOffset")
        if not offset:
            break
        time.sleep(1)
    return jobs, total


def scrape_cba(source, session):
    """Colorado Bandmasters Association job postings page (Wix). Every posting is a music job."""
    resp = session.get(source["url"], timeout=TIMEOUT)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    postings, current = [], None
    for block in soup.select('[data-testid="richTextElement"]'):
        heading = block.find(["h1", "h2", "h3"])
        heading_text = clean(heading.get_text()) if heading else ""
        if heading_text and heading_text.upper() != "JOB POSTINGS" and len(heading_text) < 120:
            current = {"title": heading_text, "parts": []}
            postings.append(current)
        elif current is not None:
            current["parts"] += [clean(p.get_text(" ")) for p in block.find_all(["p", "li"]) if clean(p.get_text(" "))]
    jobs = []
    for post in postings:
        parts = post["parts"]
        body = " | ".join(parts)
        if not parts or not re.search(r"Close Date|Apply|Description:", body):
            continue  # skip page headings and the footer
        closes = re.search(r"Close Date:\s*(\d{1,2}/\d{1,2}/\d{4})", body)
        if closes and parse_date(closes.group(1)) and parse_date(closes.group(1)) < date.today().isoformat():
            continue  # posting has expired
        org = parts[0][:80]
        close = re.search(r"Close Date:\s*([^|]+)", body)
        apply = re.search(r"(?:Learn More/Apply|Apply):\s*(https?://[^\s|]+)", body)
        desc_parts = [x for x in parts[1:] if not re.match(r"(Description:|Close Date|Learn More|Salary)", x)]
        after = re.search(r"Description:\s*\|?\s*([^|]+)", body)
        description = clean(after.group(1)) if after else " ".join(desc_parts)
        if len(description) > DESCRIPTION_CHARS:
            description = description[:DESCRIPTION_CHARS].rsplit(" ", 1)[0] + "…"
        slug = re.sub(r"\W+", "-", post["title"] + "-" + org).lower()[:100]
        jobs.append({
            "id": f"cba:{slug}",
            "title": post["title"],
            "district": org or "Colorado Bandmasters Association",
            "state": "CO",
            "location": "",
            "position_type": "",
            "date_posted": None,
            "closing_date": clean(close.group(1)) if close else "",
            "description": description,
            "keywords": matched_keywords(post["title"]) or ["band"],
            "url": apply.group(1).rstrip(".,)") if apply else source["url"],
            "source": "Colorado Bandmasters Association",
        })
    return jobs, len(jobs)


def scrape_page_watch(source, session):
    """A plain district job page with no job system. Lists short lines that mention music."""
    resp = session.get(source["url"], timeout=TIMEOUT)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer"]):
        tag.decompose()
    main = soup.find("main") or soup.body or soup
    lines = [clean(x) for x in main.get_text("\n").split("\n")]
    lines = [x for x in lines if 4 <= len(x) <= 140]
    jobs = []
    for line in dict.fromkeys(lines):
        if is_music_job(line):
            jobs.append({
                "id": f"page:{source['name']}:{line[:80]}",
                "title": line,
                "district": source["name"],
                "state": source["state"],
                "location": source.get("city", ""),
                "position_type": "",
                "date_posted": None,
                "closing_date": "",
                "description": "Found on the district's employment page. Open the page for details.",
                "keywords": matched_keywords(line),
                "url": source["url"],
            })
    return jobs, max(len(lines), 1)


def scrape_omea(source, session):
    """Ohio Music Education Association job board (loads its list from classifieds4_content.php)."""
    resp = session.get(source["feed"], params={"org_id": "OMEA", "ad_cat_id": "0", "type": "ALL",
                                               "state": "ALL", "sort": "0", "keyword": ""}, timeout=TIMEOUT)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    entries = soup.select(".class-entry")
    jobs = []
    for entry in entries:
        title_el, detail = entry.find("span"), entry.select_one("[id^=detail_]")
        if not title_el or not detail or not detail.get("id", "").replace("detail_", "").isdigit():
            continue
        ad_id = detail["id"].replace("detail_", "")
        title = clean(title_el.get_text(" "))
        text = entry.get_text("\n")
        def grab(label):
            m = re.search(label + r":\s*([^\n]+)", text)
            return clean(m.group(1)) if m else ""
        employer, city = grab("Employer"), grab("City")
        full = entry.select_one(f"#detail_value_{ad_id}")
        description = clean(full.get_text(" ") if full else "")
        # This board also carries church, community-choir and private-studio ads: keep schools only.
        if not re.search(r"school|district|academy|k-?12", employer, re.I):
            continue
        if not is_music_job(title, description):
            continue
        posted = re.search(r"Posted\s+(\d{1,2}/\d{1,2}/\d{4})", text)
        expires = re.search(r"Expires\s+(\d{1,2}/\d{1,2}/\d{4})", text)
        jobs.append({
            "id": f"omea:{ad_id}",
            "title": title,
            "district": employer,
            "state": "OH",
            "location": city,
            "position_type": "",
            "date_posted": parse_date(posted.group(1)) if posted else None,
            "closing_date": parse_date(expires.group(1)) if expires else "",
            "description": description[:280],
            "keywords": matched_keywords(title, description),
            "url": source["url"],
            "source": source["name"],
        })
    return jobs, len(entries)


BOARD_KINDS = {"tmea", "fmea", "schoolspring", "squarespace", "cba", "omea"}


# Each source in sources.json names its scraper; districts default to AppliTrack.
SCRAPERS = {"applitrack": scrape_applitrack, "tmea": scrape_tmea, "fmea": scrape_fmea,
            "schoolspring": scrape_schoolspring, "taleo": scrape_taleo,
            "canyons": scrape_canyons, "davis": scrape_davis,
            "oracle": scrape_oracle, "winocular": scrape_winocular,
            "powerschool_ats": scrape_powerschool_ats,
            "redrover": scrape_redrover, "wspace": scrape_wspace,
            "schoolspring_domain": scrape_schoolspring_domain, "rss": scrape_rss,
            "squarespace": scrape_squarespace, "cba": scrape_cba, "page_watch": scrape_page_watch,
            "omea": scrape_omea}


def load_previous():
    if OUTPUT.exists():
        try:
            data = json.loads(OUTPUT.read_text())
            return {j["id"]: j for j in data.get("jobs", [])}
        except (json.JSONDecodeError, KeyError):
            pass
    return {}


def main():
    sources = json.loads(SOURCES.read_text())
    previous = load_previous()
    today = date.today().isoformat()

    session = requests.Session()
    session.headers.update(HEADERS)

    all_jobs, report = [], []
    to_check = [(d, "applitrack") for d in sources.get("applitrack", [])]
    to_check += [(d, d["scraper"]) for d in sources.get("other_districts", [])]
    to_check += [(b, b["scraper"]) for b in sources.get("music_boards", [])]
    for district, kind in to_check:
        scraper = SCRAPERS[kind]
        try:
            jobs, total = scraper(district, session)
            status = "ok"
            report.append({"district": district["name"], "state": district["state"],
                           "city": district.get("city", ""), "url": district.get("url", ""),
                           "kind": "board" if kind in BOARD_KINDS else "district",
                           "postings": total, "music": len(jobs), "status": status})
            all_jobs.extend(jobs)
        except Exception as exc:  # keep going if one district fails
            report.append({"district": district["name"], "state": district["state"],
                           "city": district.get("city", ""), "url": district.get("url", ""),
                           "kind": "board" if kind in BOARD_KINDS else "district",
                           "postings": 0, "music": 0, "status": f"error: {exc}"})
        time.sleep(1)  # be polite to district servers

    unique = {}
    for job in all_jobs:  # the same SchoolSpring job can come from two searches
        unique.setdefault(job["id"], job)
    all_jobs = list(unique.values())

    for job in all_jobs:
        job["first_seen"] = previous.get(job["id"], {}).get("first_seen", today)

    all_jobs.sort(key=lambda j: (j["date_posted"] or j["first_seen"]), reverse=True)

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps({
        "updated": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "jobs": all_jobs,
        "other_boards": sources.get("other_boards", []),
        "sources": report,
    }, indent=1))

    failed = [r for r in report if r["status"] != "ok"]
    print(f"{len(all_jobs)} music jobs from {len(report)} districts; {len(failed)} districts had problems.")
    for r in failed:
        print(f"  - {r['state']} {r['district']}: {r['status']}")

    # Fail the run (GitHub emails the owner) only if most districts broke.
    if report and len(failed) > len(report) / 2:
        sys.exit(1)


if __name__ == "__main__":
    main()
