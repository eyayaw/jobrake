# Personio (`personio`)

[Personio](https://www.personio.com) publishes a public XML feed for each employer's career site.
jobrake reads that feed and returns every active opening on the board:

```sh
jobrake personio search -b 1komma5grad
```

```python
import asyncio

from jobrake import scrape

jobs = asyncio.run(scrape("personio", board="1komma5grad"))
```

## Options

Pass just the employer's subdomain to `--board`, for example `1komma5grad` for
`1komma5grad.jobs.personio.de` or `1komma5grad.jobs.personio.com`.

Because the XML feed is unfiltered, pipe the output if you want a subset (like working-student
roles):

```sh
jobrake personio search -b 1komma5grad | jq '[.[] | select(.employment_type == "working_student")]'
```

## Fields

Openings include title, office locations, creation timestamp, and contract type, plus description,
subcompany, department, keywords, and salary when present. Workplace type and separate application
links are not published in the feed. See the [reference](../reference.md#fields-by-site) for the
full column breakdown.

- Personio gives each description in one language, so a posting's description can be missing from the
  board's default feed. jobrake then takes it from the English feed, so the title and the
  description can be in different languages. If neither feed has it, `description` is left out.
- `company` is populated from Personio's subcompany field (e.g., `1KOMMA5° Berlin GmbH`) when
  configured.
- `employment_type` slugifies Personio's contract type (`permanent`, `internship`, `fixed_term`,
  `working_student`, etc.).
- `salary_period` is `YEAR`, `MONTH`, or `HOUR`; salaries without an upper bound set only
  `salary_min`.
- `keywords` splits Personio's comma-separated tag list (e.g., `Werkstudent:in,Accounting`).
- `site_data` passes through `seniority`, `schedule`, `occupation`, `occupationCategory`, and
  (when set) `recruitingCategory` and `yearsOfExperience`.
