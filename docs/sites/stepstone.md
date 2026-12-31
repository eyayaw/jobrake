# StepStone (`stepstone`)

jobrake queries [StepStone](https://www.stepstone.de)'s German job board through the undocumented
listings API used by its mobile app.

```sh
jobrake stepstone search -q "data scientist" -l Mannheim -n 20
jobrake stepstone search -q "data analyst" -l 68159 -r 50 -a 168 -o stepstone.jsonl
jobrake stepstone search -q "data engineer" --remote --details
jobrake stepstone postings https://www.stepstone.de/job/14816324
```

```python
import asyncio

from jobrake import scrape

jobs = asyncio.run(scrape("stepstone", query="data scientist", location="Mannheim", details=True))
```

Search results omit job descriptions, so pass `--details` when you need full text.

## Options

StepStone covers Germany only: pass a German city or postal code to `--location` (defaulting to all
of Germany) and an optional `--radius` in kilometers (default 30 km). `--results` defaults to 100;
`--max-age-hours` filters by posting age. Run `jobrake stepstone search -h` for the full flag list.

### Place and radius

Results can include postings outside your radius. `site_data.section` is `main` for postings inside
it and `regionalExtended` for those outside.

### Remote

`--remote` maps to StepStone's "Nur Home-Office" filter for fully remote roles. With `--location`,
the results can also include remote roles from the rest of Germany, under `regionalExtended`.

## Fields

Search results include `title`, `company`, `locations`, dates, `language` (such as `de`),
`company_logo`, and StepStone's tags. Adding `--details` fetches each posting page for the
description, `employment_type`, `company_url`, and the contract type. Every supported key is listed
in the [reference](../reference.md#fields-by-site).

- `--details` can shift `posted_at` and `date` slightly: the posting page timestamps when the ad
  went online, which can be hours after the search listing's timestamp.
- `locations` contains a single entry with StepStone's location text as its `name`. `--details` adds
  `city`. For a posting in several cities, `name` lists them all and `city` is usually the first, but
  can be the whole list.
- `employment_type` is the working time, `full_time` or `part_time`. It is omitted when StepStone
  lists both or neither. A full-time apprenticeship is `full_time` too.
- `site_data.contract_type` is the kind of contract in StepStone's words, such as
  `Permanent contract` or `Temporary contract`. It can name several, as in `Apprenticeship, Studies`.
- `site_data.labels` keeps StepStone's badges (`REMOTE`, `EASY_APPLY`, `NO_COVER_LETTER`, etc.).
  `REMOTE` indicates home-office eligibility, though not every eligible role includes the badge.
- Salary fields are omitted because StepStone's API only returns its own salary estimates.
- `apply_url` is omitted. `workplace_type` is also omitted because StepStone's home-office wording
  doesn't reliably distinguish hybrid from fully remote roles.
- `expires_at` is when StepStone expects to take the ad offline.

### Looking up known URLs

`jobrake stepstone postings` accepts short URLs (`https://www.stepstone.de/job/14816324`) or the
longer `--<id>-inline.html` form. Because it reads only the posting page, `site_data` has no
`section` or `labels`, which only come from search results.

## Terms

[StepStone's `robots.txt`](https://www.stepstone.de/robots.txt) disallows most addresses with a query
string, including those jobrake's searches use. It allows the posting pages that `--details` and
`postings` read.
