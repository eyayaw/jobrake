# iCIMS (`icims`)

Employers such as Princeton University, Utah State University (USU), BrightSpring, Prime Healthcare,
and OneAdvanced run their career portals on [iCIMS](https://www.icims.com), at
`https://<portal>.icims.com`. jobrake reads a portal's search pages and posting pages, and we tested
it against those five portals.

```sh
jobrake icims search -b https://main-princeton.icims.com -q analyst
jobrake icims search -b https://main-princeton.icims.com -n 500 -d -o princeton.jsonl
jobrake icims postings https://main-princeton.icims.com/jobs/23591/sr.-business-intelligence-analyst/job
```

```python
import asyncio

from jobrake import scrape

board = "https://main-princeton.icims.com"
jobs = asyncio.run(scrape("icims", board=board, query="analyst", details=True))
```

## Options

`--board` takes the portal's address, `https://<portal>.icims.com`. The address of any page on
the portal works too, such as its job search page or one of its postings.

`--query` searches more than the titles, so a match may not have the keyword in its title. A
portal also filters by category, location, and position type, but each portal numbers those
choices differently, so jobrake offers `--query` only.

jobrake reads portals at `<portal>.icims.com` only. It refuses an employer's own domain, and it
cannot read a site on iCIMS's newer Career Sites product, such as `careers.icims.com`.

## Fields

A search returns each posting's title and, where the portal shows them, the names of its
locations, such as `US-UT-Logan`. Pass `--details` for the description, `posted_at`,
`expires_at`, `employment_type`, `company`, and each location's city, region, and country code; see
[Fields by site](../reference.md#fields-by-site) for the summary.

- `id` combines the portal's name and the posting's number, like `main-princeton:23591`.
- Locations come from the search result's field labeled `Job Locations` or `Job Location`. Each
  employer chooses and names its own fields, so `locations` is empty until `--details` on a portal
  that calls the field something else or leaves it out, as Princeton's does.
- `date` is `None` without `--details`. Where a search result shows a date, it is in the
  employer's own format (`11/21/2026` on USU's portal, `18/11/2026` on OneAdvanced's), and the
  page does not say which.
- `company` is what the portal names as the hiring organization: the employer on Princeton's and
  OneAdvanced's portals, one of the employer's business units on BrightSpring's and Prime
  Healthcare's, and nothing on USU's, which leaves `None`.
- `posted_at` has a time of day, but it was `05:00` UTC on every posting we read, so only the date
  is meaningful.
- `expires_at` was exactly one year after `posted_at` on every posting we read, so it is probably
  iCIMS's default and not a real deadline.
- `employment_type` is `full_time` on the Princeton posting we read, but often `other`, the only
  value USU's and OneAdvanced's portals sent.
- `site_data.category` is the posting's category on the portal, such as `Information Technology`.

The other fields an employer adds to its postings, such as a salary, a shift, or a department, are
not read.

### Fetching by posting URL

`jobrake icims postings` takes a posting's address on a portal, with or without its title slug,
and returns the same fields as a `--details` search.

## Requests

A search costs one request per page of results, and each employer sets its portal's page size. A
portal reports how many pages a search has, not how many postings, so the progress count is an
estimate until the last page. `--details` adds one request per posting.

## Terms

The five portals serve the same `robots.txt` rules. They allow the search and posting pages, disallow
the login, referral, and candidate pages, and set no crawl delay.
