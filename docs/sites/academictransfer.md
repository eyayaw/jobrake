# AcademicTransfer (`academictransfer`)

[AcademicTransfer](https://www.academictransfer.com) lists academic and research vacancies at
universities, medical centers, and research institutes, mostly in the Netherlands.
Searches return active vacancies newest first. Add `--details` for the description, salary, and
other fields:

```sh
jobrake academictransfer search -n 1000 -o academictransfer.jsonl
jobrake academictransfer search -q economics --vacancy-type scientific -n 10 --details
```

```python
import asyncio

from jobrake import scrape

jobs = asyncio.run(
    scrape(
        "academictransfer", query="economics", vacancy_type="scientific", results=10, details=True
    )
)
```

## Options

`--vacancy-type` matches the tabs on AcademicTransfer's jobs page: `scientific` for academic roles,
`non_scientific` for support and administrative roles, or `all` (the default).
If you want the entire active board, bump `--results` up (for example `-n 1000`).

## Fields

A search gives the title, employer, city, language, publication time, and deadline. With
`--details`, AcademicTransfer often provides the country, description, contract type, department,
required education, salary range, application URL, keywords, and weekly hours too. See the
[reference](../reference.md#fields-by-site) for the full field breakdown.

- `company` is the employer's English name on AcademicTransfer, or its name in another language if
  it has none. With `--details` it is the name in the vacancy itself, which can differ:
  `University of Amsterdam (UvA)` becomes `UvA`.
- `description` combines the description, requirements, terms of employment, additional
  information, and application instructions, skipping boilerplate about the employer or department.
- `salary_min` and `salary_max` come without a currency or pay period, because the API gives
  neither. In Dutch vacancies they are usually euros per month, which the description often states.
- `employment_type` is `permanent` or `temporary`; `language` is `en` or `nl`.
- `locations` contains a single entry with the `city`, plus the `country_code` with `--details`
  (such as `Rotterdam, NL`). Nearly all vacancies are in the Netherlands, but a few are abroad.
- `site_data` includes `min_weekly_hours` and `max_weekly_hours` when provided.

## Requests

A search looks up the employers' names, usually with one more request. `--details` sends one more
request for each vacancy, and [cached](../../README.md#requests-and-caching) vacancies are not
fetched again.

There is no `postings` command, because the API identifies a vacancy by a number that its web
address does not include. If some vacancies could not be fetched, rerun the search.

## Terms

AcademicTransfer's [`robots.txt`](https://www.academictransfer.com/robots.txt) asks for 10 seconds
between requests.
