# Music Education Graduate Resources

A small website for graduating music education students: a job board that checks school
districts in Utah, Nevada, New Mexico, Colorado, Wyoming and Idaho (plus the TMEA and FMEA
music job boards) every day, and guides for the job hunt timeline, emailing schools,
resumes, cover letters and interviews.

- `site/pages/*.html`: page content. Run `python site/build.py` to rebuild `docs/` with the shared header and footer.
- `docs/`: the published site (GitHub Pages). `docs/style.css` holds the Utah Tech colors and layout.
- `scraper/sources.json`: every district and job board checked, with nearest city and job-site link.
  To add a district on Frontline/AppliTrack, copy a line and change the name, state, city and slug.
- `scraper/scrape.py`: the daily check; writes `docs/jobs.json`.
- `.github/workflows/daily.yml`: runs the check every morning. GitHub emails the owner if a run fails.
