# Wellfound (`wellfound`)

[Wellfound](https://wellfound.com) lists jobs at startups and tech companies. You can search its
public pages by role, location, or both. For remote jobs, use `--remote` alone or with a role.

```sh
jobrake wellfound search --role data-scientist -l new-york -n 10
jobrake wellfound search --role data-scientist --remote -n 1 --details
jobrake wellfound postings https://wellfound.com/jobs/5276420-data-scientist
```

```python
import asyncio

from jobrake import scrape

jobs = asyncio.run(scrape("wellfound", location="berlin", results=10))
```

## Options

Copy the last part of a link from Wellfound's [role directory](https://wellfound.com/browse/tech-jobs)
or [location directory](https://wellfound.com/browse/tech-job-locations). For example,
`/role/data-scientist` gives you `--role data-scientist`. Roles cover related titles, too.
The public pages don't support free-text searches or combining `--remote` with `--location`.

## Fields

In search results, check `site_data.acceptedRemoteLocationNames` to see where the employer hires
remotely. A job based in Berlin can list Berlin in `locations` and accept remote applicants
anywhere in Germany. When you can choose between the office and remote work, `workplace_type` is
`remote`.

`site_data.compensation` preserves Wellfound's pay label, which can include equity.
Use `--details` for the description and numeric salary range when available.
`experience_months` is the minimum experience requested. When Wellfound lists a range,
`site_data.yearsExperienceMax` is the upper end in years.

## Requests

Wellfound groups results by employer and highlights only some of each employer's openings.
If you reach the last page with fewer postings than Wellfound counts, jobrake returns the ones
shown and logs a warning. Check the employer's Wellfound page for other openings.

For `postings`, copy the full URL. Wellfound checks the title after the numeric ID, so a link
with the wrong title can look like a removed posting.

Wellfound can block requests from data center IPs. On a Hetzner VPS, both searches and individual
posting pages returned HTTP 403. When three posting pages in a row are refused, `--details` and
`postings` stop reading the rest. Run from a home connection or wait and rerun later.

## Terms

[Wellfound's terms](https://wellfound.com/terms) prohibit copying content by scraping unless
the terms expressly allow it.
