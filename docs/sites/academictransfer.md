# AcademicTransfer (`academictransfer`)

[AcademicTransfer](https://www.academictransfer.com) lists academic and research vacancies at
universities, medical centers, and research institutes, mostly in the Netherlands.
Searches return active vacancies newest first. Add `--details` for the description, salary, and
other fields:

```sh
jobrake academictransfer search -n 2000 -o academictransfer.jsonl
jobrake academictransfer search -q economics --vacancy-type scientific -n 10 --details
jobrake academictransfer search --function-type PhD Postdoc --company-ids 710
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
If you want the entire active board, bump `--results` up (for example `-n 2000`).

`--function-type` filters by AcademicTransfer's job types, by code or label:

| Code  | Job type                                           |
| ----- | -------------------------------------------------- |
| `9`   | PhD                                                |
| `22`  | PhD scholarship                                    |
| `6`   | Postdoc                                            |
| `121` | Lecturer                                           |
| `122` | Assistant professor                                |
| `123` | Associate professor                                |
| `124` | Professor                                          |
| `18`  | Research, development, innovation                  |
| `19`  | Education                                          |
| `2`   | Technical and laboratory                           |
| `16`  | IT                                                 |
| `4`   | Policy and staff                                   |
| `20`  | Management                                         |
| `8`   | HRM                                                |
| `10`  | Marketing and communications                       |
| `11`  | Finance                                            |
| `21`  | Legal staff                                        |
| `3`   | Support staff (clerical, administrative, facility) |
| `7`   | Medical staff (resident, specialist, consultant)   |
| `1`   | Nursing and care                                   |
| `13`  | Paramedical care                                   |
| `5`   | Patient care: other                                |

`PhD` and `PhD scholarship` are separate types, so ask for both to see every PhD position. A vacancy
can have several types.

`--company-ids` takes employer numbers, which the [`companies` lookup](#lookups) finds.
`--function-type` and `--company-ids` each take several values and match any of them. Together, they
return only vacancies that match both:

```sh
jobrake academictransfer search --function-type PhD "PhD scholarship" --company-ids 710 676
```

## Lookups

`jobrake academictransfer companies <name>` finds employers by name, in English or Dutch:

```sh
jobrake academictransfer companies "Leiden University"
```
```json
[
  {
    "id": "267",
    "name": "University of Applied Sciences Leiden"
  },
  {
    "id": "359",
    "name": "Leiden University"
  },
  {
    "id": "376",
    "name": "Leiden University Medical Center (LUMC)"
  }
]
```

Pass the `id` you want to `--company-ids`. The lookup also finds employers with no open vacancies,
and an employer can be listed more than once.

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

A search looks up the employers' names at the end, usually with one more request. If that lookup
fails, or AcademicTransfer refuses the search with HTTP 429, postings may have no `company`.
`--details` sends one more request for each vacancy, and
[cached](../../README.md#requests-and-caching) vacancies are not fetched again.

There is no `postings` command, because the API identifies a vacancy by a number that its web
address does not include. If some vacancies could not be fetched, rerun the search.

## Terms

AcademicTransfer's [`robots.txt`](https://api.academictransfer.com/robots.txt) asks for 10 seconds
between requests.
