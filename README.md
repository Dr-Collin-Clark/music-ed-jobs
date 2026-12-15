# Dr. Clark's Music Education Job Board

A job board that checks school districts in Utah, Nevada, New Mexico, Colorado, Wyoming
and Idaho every day for music, band, choir, orchestra and jazz openings.

- `scraper/sources.json`: the districts and extra job-board links. To add a district on
  Frontline/AppliTrack, copy a line and change the name, state and slug (the word after
  `applitrack.com/` in the district's job link).
- `scraper/scrape.py`: does the daily check and writes `docs/jobs.json`.
- `docs/index.html`: the page students visit (served by GitHub Pages from `docs/`).
- `.github/workflows/daily.yml`: runs the check every morning. GitHub emails the repository
  owner if a run fails. You can also run it by hand from the **Actions** tab.

At the bottom of the page, "Districts checked" lists any district whose link stopped working.
