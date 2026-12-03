# SuccessFactors (`successfactors`)

Many large employers build their career site with
[SAP SuccessFactors](https://www.sap.com/products/hcm.html) and serve it on their own domain,
such as `careers.ey.com` or `jobs.zf.com`. jobrake reads their job search and posting pages. We
tested it against the sites of EY, JTI, ZF, Ferrero, and Carlsberg.

```sh
jobrake successfactors search -b https://careers.ey.com -q analyst -l Berlin
jobrake successfactors search -b https://careers.carlsberg.com -d -o carlsberg.jsonl
```

```python
import asyncio

from jobrake import scrape

board = "https://careers.ey.com"
jobs = asyncio.run(scrape("successfactors", board=board, query="analyst", details=True))
```

## Options

`--board` takes the career site's address, such as `https://careers.ey.com`. The address of any
page on the site works too.

Nothing in an address says that a career site runs on SuccessFactors. Two signs in the browser do:
the job search is at `/search/`, and a posting's address ends in `/job/<title>/<number>/`. If the
address belongs to another kind of site, the search stops and says so.

Some SuccessFactors sites use a newer job search that loads its results from an address the
site's `robots.txt` disallows, as `jobs.bombardier.com` does. jobrake doesn't read those, and the
search stops with a message.

`--query` searches more than the titles, so a match may not have the keyword in its title.
`--location` takes a place name: `-l Berlin` cut EY's 9,544 postings to 304.

## Fields

A search returns each posting's title and its location as the site writes it, such as
`Berlin, BE, DE, 10117`. Pass `--details` for the description, `company`, `posted_at`,
`expires_at`, and every location of the posting; see
[Fields by site](../reference.md#fields-by-site) for the summary.

- `id` combines the site's host and the posting's number, like `careers.ey.com:1398273233`.
- `locations` has one location from a search, even when the posting has several: the search
  result names the first and only counts the rest. `--details` lists them all, in the posting
  page's order, which can differ. A location with a region comes with its city, region, and
  country code. One without a region stays a single label, such as `Diegem, BE, 1831` or
  `Valby, DK`.
- `date` is `None` until `--details` reads the posting page's date. Ferrero's and Carlsberg's
  search results do show a date, but each in its own format (`Nov 23, 2026` and `23 Nov 2026`).
- `company` is the hiring organization the posting page names, such as `EY` or
  `JT International S.A.`.
- `posted_at` is reliable as a date only. Its time of day was `00:00`, `02:00`, or `02:01` UTC on
  every posting we read.
- `expires_at` is set where the posting page gives an end date: on about two thirds of the EY and
  Carlsberg postings we read, and on none of JTI's, ZF's, or Ferrero's.

A posting's requisition number, salary, and the other fields an employer adds aren't extracted
separately. Where a posting page prints them in its text, as EY's does with `Requisition ID`, they
are part of the description.

There is no `postings` command, because a posting's address is on the employer's own domain and
looks like an address on any other website. For the same reason `jobrake.identify` does not
recognize a SuccessFactors link. If a `--details` search stops with unread postings, run it again:
the postings already read come from the cache.

A posting that closes while a `--details` search runs keeps the fields its search result had.

## Requests

A search costs one request per page of results. The employer sets the page size: 25 postings on
four of the sites we read and 10 on Carlsberg's. `--details` adds one request per posting.

## Terms

The five sites serve the same `robots.txt`. It allows the search and posting pages, disallows
`/services/` and the pages for applying and subscribing, and sets no crawl delay. An employer's own
terms apply to its career site as well.
