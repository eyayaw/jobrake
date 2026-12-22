<div align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/logo/svg/jobrake-stacked-color.svg">
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/logo/svg/jobrake-stacked-dark.svg">
    <img alt="jobrake" src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/logo/svg/jobrake-stacked-color.svg" width="240">
  </picture>
</div>

___The job boards shed new postings every day. Bring a rake.___

jobrake is a Python package and CLI tool for fetching job postings from [23 job boards](#supported-job-boards)
without sign-in, including LinkedIn, Indeed, StepStone, academic and UN listings, and employers'
own boards on major ATSs.
It returns each posting in [one shared format](https://github.com/eyayaw/jobrake/blob/main/docs/reference.md#the-record),
whichever site it came from.

> Read it as "**job-rake**".
>
> Say it quickly and you hear "**job break**"—a break from the search doomscroll. (^_~)
>
> _Did **Jo** show up? **Jo** hit the **brake**, too._

<table>
<tr>
<td valign="top" width="50%">

```sh
jobrake linkedin search \
  --query economist \
  --location Germany \
  --results 1
```

</td>
<td valign="top" width="50%">

```sh
jobrake greenhouse search \
  --board anthropic \
  --output anthropic.jsonl
```
</td>
</tr>
</table>

Here's one result from the LinkedIn search above.

```json
[
  {
    "site": "linkedin",
    "id": "4491606986",
    "url": "https://de.linkedin.com/jobs/view/senior-researcher-f-m-x-health-economics-at-wifor-institute-4491606986",
    "title": "Senior Researcher (f/m/x) Health Economics",
    "company": "WifOR Institute",
    "locations": [
      {
        "name": "Darmstadt, Hesse, Germany"
      }
    ],
    "date": "2026-11-19"
  }
]
```

Add `--details` to fetch the description, employment type, expiry date, and other fields
LinkedIn leaves out of search results.
Every key is in the [reference](https://github.com/eyayaw/jobrake/blob/main/docs/reference.md#the-record).

## Installation

Install from [PyPI](https://pypi.org/project/jobrake/) with `uv` or `pip`:

```sh
# Try it without installing
uvx jobrake -h
# Install as a CLI tool
uv tool install jobrake
# Add it to a project as a library
uv add jobrake  # or: pip install jobrake
```

For the development version, install from GitHub (for example, `uv tool install git+https://github.com/eyayaw/jobrake`).
Releases before 1.0 can break the API, so please pin a version in a project (`uv add "jobrake==<version>"`).

## Usage

### CLI

Every command has the form `jobrake <site> <command>`, and `--help` at any level lists what comes next.
Each site has `search`. Some add `postings`, which fetches postings by URL or ID,
and lookups, which turn a name into the ID a search takes.

```sh
# LinkedIn ----
## Search, with details
jobrake linkedin search \
        -q "research economist" \
        -l "London, England" \
        -n 5 \
        -a 24 \
        -d \
        -o jobs.csv

## Fetch details
# You can pass several urls/ids
jobrake linkedin postings \
        "https://uk.linkedin.com/jobs/view/senior-data-scientist-at-trust-payments-4498176248"
        # or just 4498176248
## Resolve place names
jobrake linkedin places "amsterdam" # then use the display name in search
                                    # -l "Amsterdam, North Holland, Netherlands"
# Use the geoId of the place directly (instead of location)
jobrake linkedin search -q "data scientist" -g 102011674 -n 2 # Amsterdam, Netherlands

# Indeed ----
## Search, details included
jobrake indeed search \
        -q "data analyst" \
        -c gb \
        -l "London" \
        -n 5 \
        -a 24 \
        -o jobs.jsonl
# Resolve place names
jobrake indeed places -c nl "amsterdam"

# StepStone ----
## Engineering jobs within 50 km of Munich
jobrake stepstone search -q Ingenieur -l München -r 50 -n 20 -d

# Greenhouse ----
## Every posting on one employer's board
jobrake greenhouse search -b airbnb -o airbnb.csv

# EconJobMarket ----
## Every open ad
jobrake econjobmarket search -o ejm.csv

# AEA JOE ----
## Labor economics listings posted this week
jobrake aea search --jel J --max-age-hours 168

# INOMICS ----
## Postdocs in Germany
jobrake inomics search -c de --category postdoc -d

# AcademicTransfer ----
## Scientific vacancies in economics, newest first
jobrake academictransfer search -q economics --vacancy-type scientific
```

Each site has its own options, which `--help` lists.
These options mean the same on every site that takes them:

| Option                  | Effect                                                                         |
| ----------------------- | ------------------------------------------------------------------------------ |
| `--query`, `-q`         | Job title or keywords                                                          |
| `--country`, `-c`       | A country's ISO 3166-1 code, alpha-2 or alpha-3, such as `de` or `deu`         |
| `--results`, `-n`       | The number of postings to return. The default is 10 on Indeed and LinkedIn, 20 on Workday, and 100 elsewhere |
| `--max-age-hours`, `-a` | Maximum posting age in hours. Some sites round up to days or count from the repost date. No age limit by default |
| `--radius`, `-r`        | The search radius around `--location`, in kilometers                           |
| `--details`, `-d`       | Fetch each posting for the fields a search result lacks, such as the description |
| `--output`, `-o`        | Write a new file instead of stdout. An existing file is an error               |
| `--format`, `-f`        | `json`, `jsonl`, or `csv`. Defaults to the `--output` extension, or JSON for stdout |

Sites without `--results` return all matching postings.

The default output is JSON, one array of records.
JSONL writes one record per line with the same keys.
CSV has the same columns for every site and leaves an absent value empty.
In CSV, `locations` joins the place names with `; ` and drops their parts, `keywords` joins the
keywords the same way, and `site_data` holds JSON.
A place name can itself contain `; `, such as Greenhouse's `Remote, Canada; Remote, United States`,
so read JSON or JSONL to count places.

### As a library

```python
import asyncio

from jobrake import scrape


async def main():
    return await scrape(
        "indeed",
        query="economist",
        country="de",
        results=3,
    )


for job in asyncio.run(main()):
    print(job["date"], job["title"], "|", job["company"])
```

```text
2026-11-11 Senior Economist - Research | The European Central Bank
2026-09-15 Economist (m/w/d) – Economic Consulting | Oxford Economics
2026-11-02 Economist (ESCB/IO) - EU Institutions and Fora | The European Central Bank
```

`scrape` takes the site's search options (using underscores instead of hyphens) and validates them
before making any requests. If a request fails partway through, it raises `jobrake.Stopped` with
the postings collected so far in `.partial`.
To [recover from `Stopped`](https://github.com/eyayaw/jobrake/blob/main/docs/guide.md#recover-from-a-stopped-search)
or [fetch details later](https://github.com/eyayaw/jobrake/blob/main/docs/guide.md#fetch-known-postings), see the guide.
See the [reference](https://github.com/eyayaw/jobrake/blob/main/docs/reference.md#python-api) for every function.

## Supported job boards

| Site | Search | Posting details | Requires |
| --- | --- | --- | --- |
| <a href="https://www.academictransfer.com"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/academictransfer.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/academictransfer.md">`academictransfer`</a> | The jobs page's API, Dutch academic and research vacancies | Optional and cached, one request per posting | — |
| <a href="https://www.adzuna.com"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/adzuna.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/adzuna.md">`adzuna`</a> | Mobile-app API, 19 country editions | Optional and cached, one request per posting | `--country` |
| <a href="https://www.aeaweb.org/joe/listings"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/aea.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/aea.md">`aea`</a> | JOE listings page and its XML export, every active listing | Included in search results | — |
| <a href="https://www.ashbyhq.com"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/ashby.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/ashby.md">`ashby`</a> | Public Job Posting API, one employer's board | Included in search results | `--board` |
| <a href="https://www.avature.net"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/avature.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/avature.md">`avature`</a> | Portal search pages, one employer's career portal | Optional and cached, one request per posting | `--board`, the portal URL on `avature.net` |
| <a href="https://www.cornerstoneondemand.com"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/cornerstone.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/cornerstone.md">`cornerstone`</a> | Career site search API, one employer's career site | Included in search results | `--board`, the career site URL |
| <a href="https://econjobmarket.org"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/econjobmarket.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/econjobmarket.md">`econjobmarket`</a> | Public ad feed, every open ad | Included in search results | — |
| <a href="https://www.greenhouse.com"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/greenhouse.svg" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/greenhouse.md">`greenhouse`</a> | Public Job Board API, one employer's board | Included in search results | `--board` |
| <a href="https://www.icims.com"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/icims.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/icims.md">`icims`</a> | Portal search pages, one employer's career portal | Optional and cached, one request per posting | `--board`, the portal URL |
| <a href="https://www.indeed.com"><picture><source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/indeed-light.svg"><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/indeed-dark.svg"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/indeed-light.svg" alt="" height="16"></picture></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/indeed.md">`indeed`</a> | Mobile-app GraphQL API | Included in search results | `--country` |
| <a href="https://inomics.com"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/inomics.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/inomics.md">`inomics`</a> | The search page's results endpoint, jobs for economists | Optional and cached, one request per posting | — |
| <a href="https://www.lever.co"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/lever.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/lever.md">`lever`</a> | Public Postings API, one employer's board | Included in search results | `--board` |
| <a href="https://www.linkedin.com/jobs"><picture><source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/linkedin-light.svg"><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/linkedin-dark.svg"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/linkedin-light.svg" alt="" height="16"></picture></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/linkedin.md">`linkedin`</a> | Login-free guest API | Optional, paced, and cached | `--location` or `--geoid` |
| <a href="https://www.personio.com"><picture><source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/personio-light.svg"><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/personio-dark.svg"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/personio-light.svg" alt="" height="16"></picture></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/personio.md">`personio`</a> | Public XML feed, one employer's career site | Included in search results | `--board` |
| <a href="https://reliefweb.int/jobs"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/reliefweb.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/reliefweb.md">`reliefweb`</a> | Documented API, humanitarian and development postings | Included in search results | `JOBRAKE_RELIEFWEB_APPNAME` |
| <a href="https://www.smartrecruiters.com"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/smartrecruiters.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/smartrecruiters.md">`smartrecruiters`</a> | Public Posting API, one employer's board | Optional and cached, one request per posting | `--board` |
| <a href="https://www.stepstone.de"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/stepstone.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/stepstone.md">`stepstone`</a> | Mobile-app listings API, German job board | Optional and cached, one request per posting | — |
| <a href="https://www.sap.com/products/hcm.html"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/successfactors.svg" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/successfactors.md">`successfactors`</a> | Career site search pages, one employer's career site | Optional and cached, one request per posting | `--board`, the career site URL |
| <a href="https://careers.un.org"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/uncareers.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/uncareers.md">`uncareers`</a> | Web app's list API, every UN Secretariat opening | Included in search results | — |
| <a href="https://wellfound.com"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/wellfound.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/wellfound.md">`wellfound`</a> | Public search pages, startup and tech jobs | Optional and cached, one request per posting | `--role`, `--location`, or `--remote` |
| <a href="https://www.workable.com"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/workable.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/workable.md">`workable`</a> | Public widget API, one employer's board | Included in search results | `--board` |
| <a href="https://www.workday.com"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/workday.png" alt="" height="16"></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/workday.md">`workday`</a> | Career site JSON API, one employer's career site | Optional and cached, one request per posting | `--board`, the career site URL |
| <a href="https://www.xing.com"><picture><source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/xing-light.svg"><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/xing-dark.svg"><img src="https://raw.githubusercontent.com/eyayaw/jobrake/refs/heads/main/docs/assets/sites/xing-light.svg" alt="" height="16"></picture></a> <a href="https://github.com/eyayaw/jobrake/blob/main/docs/sites/xing.md">`xing`</a> | Mobile-app GraphQL API, German-speaking job market | Optional and cached, one request per posting | — |

For employer-board sites, pass the employer's URL slug to `--board` (like `airbnb` in
`boards.greenhouse.io/airbnb`). Avature, Cornerstone, iCIMS, SuccessFactors, and Workday take the
full career site URL instead.

Glassdoor is not planned, as it is
[part of Indeed](https://web.archive.org/web/20260704043638/https://www.glassdoor.com/about/).

## Requests and caching

jobrake sends requests to most sites without delays. If a site answers HTTP 429 (too many requests),
jobrake waits as long as the site asks, or 10 seconds if it does not say, and tries again up to
three times. It then leaves 10 seconds between the remaining requests. If the site asks for more
than a minute, jobrake does not retry.

Only LinkedIn is paced from the start, with its own spacing and retries.

If a search stops early, you still get the postings collected so far.

Fetched posting details are cached locally for **seven days**, so repeat runs reuse cached postings
instead of refetching them. Set `JOBRAKE_CACHE_PATH` to move the cache file or `JOBRAKE_CACHE_TTL`
to change its lifetime ([configuration](https://github.com/eyayaw/jobrake/blob/main/docs/reference.md#configuration)).

> [!WARNING]
> LinkedIn can block requests for posting pages from data center IPs. On a Hetzner VPS,
> searches worked, but posting pages returned [HTTP 999](https://http.dev/999).
> When that happens, `--details` returns just the summaries and `jobrake linkedin postings`
> writes nothing.
> So use jobrake from the comfort of your home. :D

## Contributing

Issues and pull requests are welcome. Run the test suite and linters before opening a PR:
`uv run pytest`, `uv run ruff check`, `uv run ruff format --check`, and `uv run ty check` (or
`uvx prek run --all-files`, which CI runs).

## Disclaimer

> [!WARNING]
> jobrake has no affiliation with any of the supported sites,
> and its authors are not liable for how you use it.
> We do not recommend using it to collect postings at scale or to republish them.
> Scraping may violate their ToS, and any of them may rate-limit or block your IP address.
>
> jobrake is built to help job seekers, and following each site's rules is up to you.
> It does not enforce `robots.txt`, which may disallow some of the addresses it requests.
>
> You are responsible for checking and complying with their terms:
> [AcademicTransfer](https://www.academictransfer.com/en/terms-conditions-privacy/),
> [Adzuna](https://www.adzuna.co.uk/terms-and-conditions.html),
> [AEA JOE](https://www.aeaweb.org/joe/listings),
> [Ashby](https://www.ashbyhq.com/resources/terms-and-policies),
> [Avature](https://www.avature.net/avature-legal/),
> [Cornerstone](https://www.cornerstoneondemand.com/terms-of-use/),
> [EconJobMarket](https://backend.econjobmarket.org/docs/ad-redisplay/Ad-Redisplay.0.md),
> [Greenhouse](https://www.greenhouse.com/legal),
> [iCIMS](https://www.icims.com/legal/terms-of-use/),
> [Indeed](https://www.indeed.com/legal),
> [INOMICS](https://inomics.com/terms-and-conditions),
> [Lever](https://www.lever.co/legal),
> [LinkedIn](https://www.linkedin.com/legal/user-agreement),
> [Personio](https://www.personio.com/terms/),
> [ReliefWeb](https://reliefweb.int/terms-conditions),
> [SmartRecruiters](https://www.smartrecruiters.com/legal/terms-of-use/),
> [StepStone](https://www.stepstone.de/ueber-stepstone/general-terms-of-use-from-april-27th-2022/),
> [SuccessFactors](https://www.sap.com/about/legal/terms-of-use.html),
> [UN Careers](https://www.un.org/en/about-us/terms-of-use),
> [Wellfound](https://wellfound.com/terms),
> [Workable](https://www.workable.com/terms),
> [Workday](https://www.workday.com/en-us/legal/site-terms.html), and
> [XING](https://www.xing.com/terms).

---

Huge thanks to [python-jobspy](https://pypi.org/project/python-jobspy/) for inspiring jobrake's
Indeed and LinkedIn searches. We adapted JobSpy's
[Indeed API headers, GraphQL query, and country table](https://github.com/eyayaw/jobrake/blob/main/THIRD_PARTY_NOTICES).
