# Avature (`avature`)

Employers such as Bloomberg, Maximus, Siemens, Macquarie, and the European Central Bank run their
career portals on [Avature](https://www.avature.net). jobrake reads a portal's search pages and
posting pages. We tested it against pages from those five portals and Avature's own.

```sh
jobrake avature search -b https://bloomberg.avature.net/careers -q analyst
jobrake avature search -b https://ecb.avature.net/careers -d -o ecb.jsonl
jobrake avature postings https://bloomberg.avature.net/careers/JobDetail/Senior-Quant-Analyst-Trading-Decision-Tools/46409
```

```python
import asyncio

from jobrake import scrape

board = "https://bloomberg.avature.net/careers"
jobs = asyncio.run(scrape("avature", board=board, query="analyst", details=True))
```

## Options

`--board` takes the portal's address on `avature.net`, `https://<tenant>.avature.net/<portal>`,
such as `https://bloomberg.avature.net/careers`. Some portals put a language before the portal's
name, as in `https://careers.avature.net/en_US/main`. The address of any page on the portal works
too, such as its job search page or one of its postings.

Some employers serve their portal on their own domain, which jobrake doesn't accept. The same
portal also answers on `avature.net`, where it redirects to the employer's domain, so pass that
address instead:

| Career site | `--board` |
| --- | --- |
| `https://talent.ecb.europa.eu/careers` | `https://ecb.avature.net/careers` |
| `https://recruitment.macquarie.com/en_US/careers` | `https://mgl.avature.net/en_US/careers` |
| `https://jobs.siemens.com/en_US/externaljobs` | `https://siemens.avature.net/en_US/externaljobs` |

To find the `avature.net` host, open the career site's `robots.txt`, such as
`https://talent.ecb.europa.eu/robots.txt`, and look for a `Sitemap:` line on `avature.net`. The
path after the host stays the same.

`--query` is the portal's keyword search. Each employer sets up and numbers its portal's other
filters itself, so jobrake offers `--query` only.

## Fields

A search returns each posting's title and, on some portals, its location. Pass
`--details` for the description and the employer's name; see
[Fields by site](../reference.md#fields-by-site) for the summary. Each employer designs its own
search results and posting pages, so what else you get depends on the portal.

- `id` combines the tenant and the posting's number, like `bloomberg:46409`.
- `url` is on the tenant's `avature.net` host. Where the employer has a domain of its own, the
  link redirects to the posting there.
- `locations` is the location as the search result writes it, such as
  `New York, New York, United States of America`, on portals that mark it the way Bloomberg's and
  Siemens' do. It is empty on other portals, which show the location under their own label or not
  at all.
- `date` is `None` from a search. Some portals show a posting or closing date there, each in its
  own format and under its own label.
- `company` is the name the portal gives its site, such as `Bloomberg` or `Macquarie Group`. It
  needs `--details`, and stays `None` if the portal doesn't set one, as on the ECB's.
- `description` is the text of the posting page's sections. Fields in Avature's label-and-value
  layout, such as a location, a business area, or a reference number, are left out. Where an
  employer lays such facts out its own way, as the ECB does under `General Information`, they stay
  in the description.
- `posted_at`, `employment_type`, and a location with its city, region, and country code come
  only from a posting page with structured data. Only Maximus' portal had it.

### Fetching by posting URL

`jobrake avature postings` takes a posting's address on `avature.net` in any form a portal uses:
with or without its title slug, or as `JobDetail?jobId=<id>`. It returns the same fields as a
`--details` search, except a location that only the search result shows.

## Requests

A search costs one request per page of results. The employer sets the page size, which was 6 to 12
postings on the portals we read, and a portal ignores a request for more. 100 postings from
Bloomberg's portal take nine requests. `--details` adds one request per posting. For a portal on
an employer's domain, the first page and each posting also follow one extra redirect.

A large portal stops counting its results at `999+`, as Siemens' does. The progress total is then
a lower bound, and the search runs until `--results` or the portal's last posting.

## Terms

The six portals generate their `robots.txt` the same way. It allows each portal's pages, disallows
addresses with a `qtvc` parameter, which jobrake never sends, and sets no crawl delay. An employer's
own terms apply to its career site as well.
